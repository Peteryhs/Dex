"""Learning from use: remembered choices with decay, plus cheap implicit signals.

No model, no embedder, no timers: everything is evaluated when the engine is next called.
See docs/DESIGN.md "Learning" for the rules this implements.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from dex.config import LearningConfig
from dex.storage.db import Database

KIND = "target"
PENDING_MAX_AGE_S = 30.0
DESTRUCTIVE_STEPS = {"proc_kill", "proc_close", "proc_restart"}
MAX_TABS = 50
MAX_SEEN = 200
DAY_S = 86400.0


@dataclass
class Target:
    key: str
    value: str
    family: str
    remembered: bool = False
    strength: float = 0.0
    picked: bool = False
    default_value: str = ""
    has_options: bool = False


@dataclass
class RunTargets:
    targets: list[Target] = field(default_factory=list)
    eligible: bool = True


@dataclass
class _Memo:
    log_id: int
    finished: float
    info: RunTargets
    ok: bool
    rated_good: bool = False


@dataclass
class _Pending:
    log_id: int
    ts: float
    targets: list[Target]


@dataclass
class _Tab:
    value: str
    key: str
    remembered: bool
    picked: bool
    log_id: int | None = None


def _value_of(step: dict[str, Any]) -> tuple[str, bool]:
    """(stable target value, makes_run_ineligible) for one plan step dict."""
    kind = step.get("kind", "")
    if kind in DESTRUCTIVE_STEPS or (kind == "window" and step.get("action") == "close"):
        return "", True
    if kind == "url_open":
        if step.get("novel") or step.get("query"):
            return "", True
        return f"url:{step.get('url', '')}", False
    if kind in ("app_open", "app_focus"):
        return f"app:{step.get('app') or step.get('name', '')}", False
    if kind in ("file_open", "file_reveal", "folder_open"):
        return f"file:{step.get('path', '')}", False
    return "", False


def targets_from_steps(steps: list[dict[str, Any]]) -> RunTargets:
    out = RunTargets()
    for step in steps:
        value, bad = _value_of(step)
        if bad:
            out.eligible = False
        key = step.get("alt_key") or ""
        if not value or not key:
            continue
        alts = step.get("alternatives") or []
        first = alts[0] if alts else {}
        out.targets.append(
            Target(
                key=key,
                value=value,
                family=value.split(":", 1)[0],
                remembered=bool(first.get("remembered")),
                strength=float(first.get("strength") or 0.0),
                picked=bool(step.get("pick_value")),
                default_value=step.get("default_value") or "",
                has_options=len(alts) > 1,
            )
        )
    return out


class Learner:
    def __init__(
        self, db: Database, cfg: LearningConfig, clock: Callable[[], float] = time.time
    ) -> None:
        self.db = db
        self.cfg = cfg
        self.clock = clock
        self.pending: _Pending | None = None
        self._last: _Memo | None = None
        self._tabs: dict[int, _Tab] = {}
        self._seen: dict[str, tuple[str, ...]] = {}

    # ---- helpers
    def _change(
        self,
        action: str,
        t: Target | tuple[str, str],
        before: float,
        after: float,
        reason: str,
        signal_id: int | None = None,
    ) -> None:
        key, value = (t.key, t.value) if isinstance(t, Target) else t
        self.db.log_learn(action, key, KIND, value, before, after, reason, signal_id, self.clock())

    def _reinforce(self, t: Target, reason: str, origin: str, signal_id: int | None = None) -> None:
        before, after = self.db.reinforce_choice(t.key, KIND, t.value, self.clock(), origin)
        self._change("create" if before <= 0 else "reinforce", t, before, after, reason, signal_id)

    def _weaken(
        self, t: Target | tuple[str, str], reason: str, signal_id: int | None = None
    ) -> None:
        key, value = (t.key, t.value) if isinstance(t, Target) else t
        before, after = self.db.weaken_choice(key, KIND, value, self.clock())
        if before > 0:
            self._change("weaken", (key, value), before, after, reason, signal_id)

    def _delete(self, t: Target, reason: str) -> None:
        row = self.db.choice_row(t.key, KIND, t.value, self.clock())
        if row is not None:
            self.db.delete_choice(t.key, KIND, t.value)
            self._change("delete", t, row.strength, 0.0, reason)

    # ---- after each real run
    def after_run(
        self,
        log_id: int,
        utterance_key: str,
        steps: list[dict[str, Any]],
        step_ok: list[bool],
        run_ok: bool,
        started: float,
        finished: float,
    ) -> None:
        now = self.clock()
        info = targets_from_steps(steps)
        # explicit picks always work, learning on or off
        for index, step in enumerate(steps):
            value = step.get("pick_value") or ""
            key = step.get("alt_key") or ""
            if not (value and key and index < len(step_ok) and step_ok[index]):
                continue
            if not self.cfg.enabled:
                self.db.reinforce_choice(key, KIND, value, now, "pick")
                for other in self.db.get_choices(key, KIND, now):
                    if other.value != value:
                        self.db.weaken_choice(key, KIND, other.value, now)
                continue
            target = Target(key, value, value.split(":", 1)[0])
            sid = self.db.add_signal(
                "pick",
                {"query": key, "value": value, "default_value": step.get("default_value", "")},
                log_id,
                now,
            )
            self._reinforce(target, "picked an alternative", "pick", sid)
            for other in self.db.get_choices(key, KIND, now):
                if other.value != value:
                    self._weaken((key, other.value), "pick over remembered default", sid)
        if not self.cfg.enabled:
            return
        prev_pending, self.pending = self.pending, None
        memo = _Memo(log_id, finished, info, run_ok)
        rephrase = self._detect_rephrase(memo, started, run_ok)
        if prev_pending is not None and not rephrase:
            self._settle(prev_pending, "unchallenged success")
        if run_ok and info.eligible:
            held = [t for t in info.targets if t.remembered and not t.picked]
            if held:
                self.pending = _Pending(log_id, finished, held)
            values = tuple(t.value for t in info.targets)
            if values and self._seen.get(utterance_key) == values:
                self.db.add_signal(
                    "repeat", {"query": utterance_key, "value": values[0]}, log_id, now
                )
            if values:
                self._seen[utterance_key] = values
                while len(self._seen) > MAX_SEEN:
                    self._seen.pop(next(iter(self._seen)))
        self._last = memo

    def _settle(self, pending: _Pending, reason: str) -> None:
        for t in pending.targets:
            if self.db.choice_row(t.key, KIND, t.value, self.clock()) is not None:
                self._reinforce(t, reason, "pick")

    def flush_stale(self) -> None:
        """Reinforce a choice that has gone unchallenged for 30 s (evaluated lazily)."""
        p = self.pending
        if self.cfg.enabled and p is not None and self.clock() - p.ts >= PENDING_MAX_AGE_S:
            self.pending = None
            self._settle(p, "unchallenged success")

    def _detect_rephrase(self, b: _Memo, started: float, b_ok: bool) -> bool:
        a = self._last
        if (
            a is None
            or not b_ok
            or not (a.info.eligible and b.info.eligible)
            or len(a.info.targets) != 1
            or len(b.info.targets) != 1
            or a.rated_good
        ):
            return False
        ta, tb = a.info.targets[0], b.info.targets[0]
        gap = started - a.finished
        if gap < 0 or gap > self.cfg.rephrase_window_s:
            return False
        if ta.family != tb.family or ta.value == tb.value:
            return False
        sid = self.db.add_signal(
            "rephrase",
            {
                "prev_log_id": a.log_id,
                "prev_query": ta.key,
                "prev_value": ta.value,
                "new_query": tb.key,
                "new_value": tb.value,
                "gap_s": round(gap, 2),
            },
            a.log_id,
            self.clock(),
        )
        if ta.remembered and not ta.picked:
            self._weaken(ta, "rephrased within the window", sid)
        pairs = sum(
            1
            for r in self.db.signals("rephrase")
            if (d := json.loads(r["data_json"])).get("prev_query") == ta.key
            and d.get("new_value") == tb.value
        )
        if pairs >= self.cfg.promote_after and (
            self.db.choice_row(ta.key, KIND, tb.value, self.clock()) is None
        ):
            promoted = Target(ta.key, tb.value, tb.family)
            before, after = self.db.reinforce_choice(
                ta.key, KIND, tb.value, self.clock(), "rephrase"
            )
            self._change("promote", promoted, before, after, f"rephrased {pairs}x", sid)
            self.db.add_signal(
                "learned",
                {"query": ta.key, "value": tb.value, "from": "rephrase"},
                b.log_id,
                self.clock(),
            )
        return True

    # ---- ratings
    def on_rating(self, log_id: int, rating: str) -> None:
        if not self.cfg.enabled:
            return
        self.flush_stale()
        self.db.add_signal("rated", {"rating": rating}, log_id, self.clock())
        if self.pending is not None and self.pending.log_id == log_id:
            self.pending = None
        if self._last is not None and self._last.log_id == log_id:
            self._last.rated_good = rating == "good"
        row = self.db._one("SELECT plan_json FROM log WHERE id=?", (log_id,))
        if row is None:
            return
        try:
            steps = json.loads(row["plan_json"] or "{}").get("steps", [])
        except ValueError:
            return
        info = targets_from_steps(steps)
        if not info.eligible:
            return
        for t in info.targets:
            if rating == "good":
                if t.remembered or t.picked:
                    self._reinforce(t, "rated good", "pick")
                elif t.has_options:
                    self._reinforce(t, "rated good: confirmed the default", "rating")
            elif t.remembered and not t.picked:
                self._delete(t, "rated bad")
            elif t.picked:
                self._weaken(t, "rated bad")

    # ---- browser tabs
    def register_tab(self, tab_id: int | None, step: dict[str, Any]) -> None:
        if tab_id is None or not self.cfg.enabled:
            return
        value, _bad = _value_of(step)
        if not value:
            value = f"url:{step.get('url', '')}"
        alts = step.get("alternatives") or []
        first = alts[0] if alts else {}
        self._tabs[tab_id] = _Tab(
            value,
            step.get("alt_key") or "",
            bool(first.get("remembered")),
            bool(step.get("pick_value")),
        )
        while len(self._tabs) > MAX_TABS:
            self._tabs.pop(next(iter(self._tabs)))

    def attach_log(self, log_id: int) -> None:
        for tab in self._tabs.values():
            if tab.log_id is None:
                tab.log_id = log_id

    def on_tab_closed(self, tab_id: int, alive_ms: float) -> None:
        tab = self._tabs.pop(tab_id, None)
        if tab is None or not self.cfg.enabled:
            return
        alive_s = alive_ms / 1000.0
        if alive_s > self.cfg.quick_close_s:
            return
        sid = self.db.add_signal(
            "quick_close", {"value": tab.value, "alive_s": round(alive_s, 2)}, tab.log_id,
            self.clock(),
        )  # fmt: skip
        if tab.remembered and not tab.picked and tab.key:
            self._weaken((tab.key, tab.value), "tab closed within seconds", sid)
        p = self.pending
        if p is not None and p.log_id == tab.log_id:
            p.targets = [t for t in p.targets if t.value != tab.value]
            if not p.targets:
                self.pending = None

    # ---- inspection and undo
    def status(self) -> dict[str, Any]:
        now = self.clock()
        choices = [
            {
                "query": c.query,
                "value": c.value,
                "strength": round(c.strength, 3),
                "picks": c.picks,
                "age_days": round(max(0.0, now - c.ts) / DAY_S, 2),
                "origin": c.origin,
            }
            for c in self.db.choices_list(now)
        ]
        pairs: dict[tuple[str, str], int] = {}
        for r in self.db.signals("rephrase"):
            d = json.loads(r["data_json"])
            k = (d.get("prev_query", ""), d.get("new_value", ""))
            pairs[k] = pairs.get(k, 0) + 1
        pending = [
            {"query": q, "value": v, "seen": n}
            for (q, v), n in pairs.items()
            if n < self.cfg.promote_after
        ]
        return {
            "enabled": self.cfg.enabled,
            "choices": choices,
            "pending_pairs": pending,
            "signals_7d": self.db.signal_counts_since(now - 7 * DAY_S),
            "signals_30d": self.db.signal_counts_since(now - 30 * DAY_S),
        }

    def log(self, limit: int = 50) -> list[dict[str, Any]]:
        return [vars(e) for e in self.db.learn_entries(limit)]

    def undo(self, entry_id: int, force: bool = False) -> str:
        entry = self.db.learn_entry(entry_id)
        if entry is None:
            raise ValueError(f"no learning entry #{entry_id}")
        if entry.kind == "workflow":
            raise ValueError("workflow overrides are managed with `dex workflows`, not undo")
        later = self.db.learn_later_touch(entry)
        if later is not None and not force:
            raise ValueError(
                f"entry #{later.id} changed the same choice later; undo that first or use --force"
            )
        now = self.clock()
        current = self.db.choice_row(entry.query, entry.kind, entry.value, now)
        self.db.restore_choice(entry.query, entry.kind, entry.value, entry.before, now)
        self.db.log_learn(
            "undo", entry.query, entry.kind, entry.value,
            current.strength if current else 0.0, entry.before, f"undo #{entry_id}", None, now,
        )  # fmt: skip
        return f"restored {entry.query!r} -> {entry.value} to strength {entry.before:.2f}"
