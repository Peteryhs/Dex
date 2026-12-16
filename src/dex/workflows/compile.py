"""Turn recorded events into a workflow draft with slots. Pure: no I/O, no clock."""

from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from dex.labels import url_text
from dex.ui.format import format_combo
from dex.workflows.events import RecEvent, Surface

MAX_STEPS = 40
CLICK_CONSEQUENCE_S = 1.5
NAME_DROP_LEADING = {"open", "run", "do", "start", "the", "my", "a"}
UNNAMED_FLAG = "unnamed element - this step will not replay"
_TOKEN = re.compile(r"[^\W_]+")
_PLACEHOLDER = re.compile(r"\{([nw]\d+)\}")


def tokens(text: str) -> list[str]:
    return [t.lower() for t in _TOKEN.findall(text)]


def clean_name(name: str) -> list[str]:
    words = tokens(name)
    while words and words[0] in NAME_DROP_LEADING:
        words.pop(0)
    return [w for w in words if w != "workflow"]


def _whole(example: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![0-9A-Za-z]){re.escape(example)}(?![0-9A-Za-z])", re.I)


def fill_template(text: str, values: dict[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: values.get(m.group(1), m.group(0)), text)


@dataclass
class Slot:
    name: str
    example: str
    kind: str  # "number" | "word"


@dataclass
class WfStep:
    kind: str  # open_page | page_click | keys | app_focus | ui_click
    text: str
    descriptor: dict[str, Any] = field(default_factory=dict)
    expect_nav: bool = False
    flags: list[str] = field(default_factory=list)


@dataclass
class _Raw:
    kind: str
    data: dict[str, Any]
    expect_nav: bool = False
    flags: list[str] = field(default_factory=list)


def _http(url: str) -> bool:
    return url.lower().startswith(("http://", "https://"))


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def _build_raw(events: list[RecEvent]) -> tuple[list[_Raw], list[str]]:
    evs = sorted(events, key=lambda e: e.ts)
    out: list[_Raw] = []
    warnings: list[str] = []
    last_click: tuple[float, _Raw] | None = None
    last_nav: dict[int | None, _Raw] = {}
    pending_context: dict[int | None, str | None] = {}
    last_process = ""
    prev_key: str | None = None
    anchor: int | None = None  # the tab the steps so far act on
    seen_surface: dict[int | None, Surface] = {}

    def window_anchor(s: Surface) -> None:
        nonlocal last_process
        if s.process and s.process != last_process:
            out.append(_Raw("app_focus", {"process": s.process, "title": s.title}))
            last_process = s.process

    def page_anchor(ev: RecEvent) -> None:
        """Make sure a click/keys step acts on the right tab: switching to an already-open
        tab leaves no open event, so synthesize the open_page for it."""
        nonlocal anchor
        s = ev.surface
        if anchor == s.tab_id:
            return
        spawned = (
            last_click is not None
            and last_click[1].expect_nav
            and ev.ts - last_click[0] <= CLICK_CONSEQUENCE_S
        )
        if not spawned and _http(s.url):
            known = seen_surface.get(s.tab_id)
            earlier = last_nav.get(s.tab_id)
            title = (
                s.title
                or (known.title if known else "")
                or (earlier.data.get("title", "") if earlier else "")
            )
            raw = _Raw(
                "open_page",
                {"url": s.url, "title": title, "host": s.host or _host(s.url),
                 "context": s.context or (known.context if known and known.context else "")},
            )  # fmt: skip
            out.append(raw)
            last_nav[s.tab_id] = raw
        anchor = s.tab_id

    def consequence(ev: RecEvent) -> bool:
        if last_click is None or ev.ts - last_click[0] > CLICK_CONSEQUENCE_S:
            return False
        last_click[1].expect_nav = True
        return True

    for ev in evs:
        s = ev.surface
        key = json.dumps(
            [ev.kind, s.kind, s.tab_id, s.process, ev.data], sort_keys=True, default=str
        )
        if key == prev_key:
            continue
        prev_key = key
        if s.kind == "window":
            if ev.kind in ("open", "focus"):
                window_anchor(s)
            elif ev.kind == "click":
                window_anchor(s)
                out.append(
                    _Raw(
                        "ui_click",
                        {
                            "name": str(ev.data.get("name") or ""),
                            "role": str(ev.data.get("role") or ""),
                        },
                    )
                )
                if not ev.data.get("name"):
                    out[-1].flags.append(UNNAMED_FLAG)
            elif ev.kind == "keys" and ev.data.get("combo"):
                window_anchor(s)
                out.append(_Raw("keys", {"combo": str(ev.data["combo"])}))
            continue
        # page surface
        tab = s.tab_id
        if ev.kind == "focus":
            seen_surface[tab] = s
            continue
        if ev.kind == "open":
            if consequence(ev):
                anchor = tab  # the click opened a new tab: later steps act there
                continue
            if _http(s.url):
                raw = _Raw(
                    "open_page",
                    {"url": s.url, "title": s.title, "host": s.host or _host(s.url),
                     "context": s.context or ""},
                )  # fmt: skip
                out.append(raw)
                last_nav[tab] = raw
                anchor = tab
            else:
                pending_context[tab] = s.context
            continue
        if ev.kind == "navigate":
            cause = str(ev.data.get("cause") or "other")
            url = str(ev.data.get("url") or s.url)
            title = str(ev.data.get("title") or s.title)
            if cause == "reload":
                continue
            if cause == "redirect":
                target = last_nav.get(tab)
                if target is not None and _http(url):
                    target.data.update(url=url, title=title or target.data.get("title", ""),
                                       host=_host(url))  # fmt: skip
                continue
            if cause != "typed":
                if consequence(ev):
                    if tab != anchor and tab is not None:
                        anchor = tab  # navigation in a tab the click opened
                    continue
                if out and tab in last_nav and out[-1] is last_nav[tab]:
                    last_nav[tab].data.update(url=url, title=title, host=_host(url))
                continue
            if not _http(url):
                continue
            if out and tab in last_nav and out[-1] is last_nav[tab] and out[-1].kind == "open_page":
                out[-1].data.update(url=url, title=title, host=_host(url))
                if s.context:
                    out[-1].data["context"] = s.context
                anchor = tab
                continue
            raw = _Raw(
                "open_page",
                {"url": url, "title": title, "host": _host(url),
                 "context": s.context or pending_context.get(tab) or ""},
            )  # fmt: skip
            out.append(raw)
            last_nav[tab] = raw
            anchor = tab
            continue
        if ev.kind == "click":
            page_anchor(ev)
            name = str(ev.data.get("name") or "").strip()
            raw = _Raw(
                "page_click",
                {"name": name, "role": str(ev.data.get("role") or ""),
                 "href_host": _host(str(ev.data.get("href") or ""))},
                expect_nav=bool(ev.data.get("nav")),
            )  # fmt: skip
            if not name:
                raw.flags.append(UNNAMED_FLAG)
            out.append(raw)
            last_click = (ev.ts, raw)
            continue
        if ev.kind == "keys" and ev.data.get("combo"):
            page_anchor(ev)
            out.append(_Raw("keys", {"combo": str(ev.data["combo"])}))
            continue
        if ev.kind == "download":
            clicks = [r for r in out if r.kind == "page_click"]
            if clicks:
                clicks[-1].flags.append(f"downloads {ev.data.get('filename') or 'a file'}")
    collapsed: list[_Raw] = []
    for raw in out:
        if collapsed and collapsed[-1].kind == raw.kind and collapsed[-1].data == raw.data:
            collapsed[-1].expect_nav = collapsed[-1].expect_nav or raw.expect_nav
            collapsed[-1].flags.extend(f for f in raw.flags if f not in collapsed[-1].flags)
            continue
        collapsed.append(raw)
    if len(collapsed) > MAX_STEPS:
        collapsed = collapsed[:MAX_STEPS]
        warnings.append(f"only the first {MAX_STEPS} steps were kept")
    return collapsed, warnings


def _fields(raw: _Raw) -> list[str]:
    d = raw.data
    if raw.kind in ("page_click", "ui_click"):
        return [d.get("name", "")]
    if raw.kind == "open_page":
        return [d.get("title", ""), d.get("url", "")]
    return []


@dataclass
class WorkflowDraft:
    name: str
    template: str = ""
    slots: list[Slot] = field(default_factory=list)
    steps: list[WfStep] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    events: list[RecEvent] = field(default_factory=list, repr=False)
    _raw: list[_Raw] = field(default_factory=list, repr=False)
    _base_warnings: list[str] = field(default_factory=list, repr=False)
    _toggles: dict[str, bool] = field(default_factory=dict, repr=False)

    _undo: list[tuple[list[_Raw], int]] = field(default_factory=list, repr=False)

    # ---- slots
    def _occurs(self, token: str) -> bool:
        return any(token in tokens(f) for raw in self._raw for f in _fields(raw))

    def _is_slot(self, token: str) -> bool:
        if token in self._toggles:
            return self._toggles[token]
        return token.isdigit() and self._occurs(token)

    def toggle_slot(self, token: str) -> None:
        """Turn a name token into a slot (words and numbers) or back into a constant."""
        token = token.lower()
        if token not in clean_name(self.name):
            return
        self._toggles[token] = not self._is_slot(token)
        self._recompute()

    def rename(self, name: str) -> None:
        self.name = name
        self._recompute()

    def remove_step(self, index: int) -> None:
        if 0 <= index < len(self._raw):
            self._undo.append((self._raw.copy(), index))
            del self._raw[index]
            self._recompute()

    def move_step(self, index: int, delta: int) -> bool:
        target = index + delta
        if not (0 <= index < len(self._raw) and 0 <= target < len(self._raw)):
            return False
        self._undo.append((self._raw.copy(), index))
        self._raw.insert(target, self._raw.pop(index))
        self._recompute()
        return True

    def undo_step(self) -> int | None:
        """Restore step order and selection, keeping any subsequent name edits."""
        if not self._undo:
            return None
        self._raw, index = self._undo.pop()
        self._recompute()
        return index

    def _recompute(self) -> None:
        words = clean_name(self.name)
        slots: list[Slot] = []
        parts: list[str] = []
        counters = {"number": 0, "word": 0}
        warnings = list(self._base_warnings)
        for word in words:
            if self._is_slot(word):
                kind = "number" if word.isdigit() else "word"
                counters[kind] += 1
                slot = Slot(f"{'n' if kind == 'number' else 'w'}{counters[kind]}", word, kind)
                slots.append(slot)
                parts.append("{" + slot.name + "}")
                if not self._occurs(word):
                    warnings.append(
                        f"{word} does not appear in any recorded step; "
                        "this workflow will not vary with it"
                    )
            else:
                parts.append(word)
                if word.isdigit() and not self._occurs(word):
                    warnings.append(
                        f"{word} does not appear in any recorded step; "
                        "this workflow will not vary with it"
                    )
        self.slots = slots
        self.template = " ".join(parts)
        self.steps = [_template_step(raw, slots) for raw in self._raw]
        self.warnings = warnings

    def to_record(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "template": self.template,
            "slots": [vars(s) for s in self.slots],
            "steps": [
                {"kind": s.kind, "text": s.text, "descriptor": s.descriptor,
                 "expect_nav": s.expect_nav, "flags": s.flags}
                for s in self.steps
            ],
        }  # fmt: skip


def _template_step(raw: _Raw, slots: list[Slot]) -> WfStep:
    data = copy.deepcopy(raw.data)
    if raw.kind in ("page_click", "ui_click"):
        name = data.get("name", "")
        for slot in slots:
            name = _whole(slot.example).sub("{" + slot.name + "}", name)
        data["name"] = name
        return WfStep(raw.kind, name, data, raw.expect_nav, list(raw.flags))
    if raw.kind == "open_page":
        url, title = data.get("url", ""), data.get("title", "")
        mode = "url"
        for slot in slots:
            pattern = _whole(slot.example)
            if pattern.search(url):
                url = pattern.sub("{" + slot.name + "}", url)
            elif pattern.search(title):
                mode = "by_title"
                title = pattern.sub("{" + slot.name + "}", title)
        data.update(mode=mode, url=url, title=title)
        text = title if mode == "by_title" else (title or url)
        return WfStep(raw.kind, text, data, False, list(raw.flags))
    if raw.kind == "keys":
        return WfStep(raw.kind, data.get("combo", ""), data, False, list(raw.flags))
    return WfStep(raw.kind, data.get("process", ""), data, False, list(raw.flags))


def compile_events(name: str, events: list[RecEvent]) -> WorkflowDraft:
    raw, warnings = _build_raw(events)
    draft = WorkflowDraft(name=name, events=list(events), _raw=raw, _base_warnings=warnings)
    draft._recompute()
    return draft


def describe_wf_step(step: WfStep) -> str:
    """Human text for review rows; slot placeholders stay visible as {n1}."""
    d = step.descriptor
    if step.kind == "open_page":
        ctx = f" [{d['context']}]" if d.get("context") else ""
        if d.get("mode") == "by_title":
            return f'open the "{d.get("title", "")}" page on {d.get("host", "")}{ctx}'
        return f"open {url_text(d.get('url', ''))}{ctx}"
    if step.kind in ("page_click", "ui_click"):
        return f'click "{d.get("name", "")}"'
    if step.kind == "keys":
        return f"press {format_combo(d.get('combo', ''))}"
    if step.kind == "app_focus":
        return f"focus {d.get('title') or d.get('process', '')}"
    return step.text
