from __future__ import annotations

import asyncio
import json
import math
import sqlite3
from pathlib import Path
from typing import Any

import pytest
import websockets

from dex.adapters.browser import Bridge
from dex.config import Config, parse_config
from dex.engine import DexEngine
from dex.main import main
from dex.storage.db import (
    DECAY_PER_DAY,
    Database,
)
from dex.types import ProcResult
from tests.fakes import (
    FakeAgent,
    FakeAppAdapter,
    FakeBrowser,
    FakeProcessAdapter,
)
from tests.fixtures.build import GEMINI

DAY = 86400.0
T0 = 1_000_000.0


class Clock:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FailingApps(FakeAppAdapter):
    def launch(self, app: str) -> ProcResult:
        self.calls.append(("launch", app))
        return ProcResult(False, f"couldn't launch {app}")


def world(
    config: Config, db: Database, apps: FakeAppAdapter | None = None
) -> tuple[DexEngine, Clock]:
    engine = DexEngine(
        config,
        db,
        apps or FakeAppAdapter(apps=["Spotify", "Winamp", "Gemini", "Discord"]),
        FakeProcessAdapter(),
        FakeBrowser(),
        {"hermes": FakeAgent()},
    )
    clock = Clock()
    engine.learner.clock = clock
    return engine, clock


def signal_kinds(db: Database) -> list[str]:
    return [r["kind"] for r in reversed(db.signals())]


def choice_values(db: Database, query: str, now: float) -> dict[str, float]:
    return {c.value: round(c.strength, 3) for c in db.get_choices(query, "target", now)}


# ---- strength math
def test_reinforce_weaken_and_asymptote(db: Database) -> None:
    assert db.reinforce_choice("q", "target", "app:x", T0) == (0.0, 1.0)
    before, after = db.reinforce_choice("q", "target", "app:x", T0)
    assert (before, after) == (1.0, pytest.approx(1.9))
    assert db.reinforce_choice("q", "target", "app:x", T0)[1] == pytest.approx(2.71)
    for _ in range(200):
        db.reinforce_choice("q", "target", "app:x", T0)
    top = db.choice_row("q", "target", "app:x", T0)
    assert top is not None and 9.99 < top.strength < 10.0 and top.picks == 203
    assert db.weaken_choice("q", "target", "app:x", T0)[1] == pytest.approx(top.strength * 0.5)
    assert db.weaken_choice("q", "target", "app:none", T0) == (0.0, 0.0)


def test_decay_is_lazy_and_exact(db: Database) -> None:
    db.reinforce_choice("q", "target", "app:x", T0)
    for days in (0, 1, 30, 60):
        row = db.get_choice("q", "target", T0 + days * DAY)
        assert row is not None and row.strength == pytest.approx(DECAY_PER_DAY**days)
    # reinforcing a decayed row starts from its effective strength
    now = T0 + 30 * DAY
    before, after = db.reinforce_choice("q", "target", "app:x", now)
    assert before == pytest.approx(0.975**30) and after == pytest.approx(before * 0.9 + 1)
    stored = db._one("SELECT strength, ts FROM choices")
    assert stored is not None and stored["ts"] == now


def test_faded_choices_are_ignored_and_deleted_lazily(db: Database) -> None:
    db.reinforce_choice("q", "target", "app:x", T0)
    limit_days = math.log(0.1) / math.log(DECAY_PER_DAY)
    assert db.get_choice("q", "target", T0 + (limit_days - 1) * DAY, prune=False) is not None
    late = T0 + (limit_days + 1) * DAY
    assert db.get_choice("q", "target", late, prune=False) is None
    assert db._one("SELECT COUNT(*) AS n FROM choices")["n"] == 1  # type: ignore[index]
    assert db.get_choice("q", "target", late) is None
    assert db._one("SELECT COUNT(*) AS n FROM choices")["n"] == 0  # type: ignore[index]
    db.reinforce_choice("a", "target", "app:x", T0)
    db.reinforce_choice("b", "target", "app:x", T0 + 100 * DAY)
    assert db.sweep_choices(T0 + 100 * DAY) == 1
    assert [c.query for c in db.choices_list(T0 + 100 * DAY)] == ["b"]


def test_strongest_value_wins_among_several(db: Database) -> None:
    for _ in range(3):
        db.reinforce_choice("q", "target", "app:strong", T0)
    db.reinforce_choice("q", "target", "app:weak", T0)
    assert [c.value for c in db.get_choices("q", "target", T0)] == ["app:strong", "app:weak"]
    assert db.get_choice("q", "target", T0).value == "app:strong"  # type: ignore[union-attr]
    # time passes: the older, stronger one decays below a fresher one
    db.reinforce_choice("q", "target", "app:weak", T0 + 60 * DAY)
    db.reinforce_choice("q", "target", "app:weak", T0 + 60 * DAY)
    assert db.get_choice("q", "target", T0 + 60 * DAY).value == "app:weak"  # type: ignore[union-attr]


def test_old_choices_table_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE choices(query TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL,"
        " count INTEGER NOT NULL DEFAULT 1, ts REAL NOT NULL, PRIMARY KEY (query, kind));"
        f"INSERT INTO choices VALUES('gemini','target','url:https://g/',3,{T0});"
        f"INSERT INTO choices VALUES('spotify','target','app:Spotify',1,{T0});"
    )
    conn.commit()
    conn.close()
    db = Database(path)
    rows = {c.query: c for c in db.choices_list(T0)}
    assert rows["gemini"].strength == 1.0 and rows["gemini"].picks == 3
    assert rows["spotify"].value == "app:Spotify" and rows["spotify"].origin == "pick"
    tables = {r["name"] for r in db._all("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"signals", "learn_log"} <= tables and "choices_old" not in tables
    db.reinforce_choice("gemini", "target", "url:https://g2/", T0)  # several values now allowed
    assert len(db.get_choices("gemini", "target", T0)) == 2
    Database(path).close()


# ---- reinforcement paths
async def test_pick_success_reinforces_and_records_a_pick_signal(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    picks = {"gemini": "app:Gemini"}
    assert (await engine.run("open gemini", picks=picks)).ok
    row = synced_db.get_choice("gemini", "target", clock())
    assert row is not None and (row.value, row.strength, row.picks) == ("app:Gemini", 1.0, 1)
    sig = synced_db.signals("pick")[0]
    data = json.loads(sig["data_json"])
    assert data == {"query": "gemini", "value": "app:Gemini", "default_value": f"url:{GEMINI}"}
    entry = synced_db.learn_entries()[0]
    assert (entry.action, entry.before, entry.after) == ("create", 0.0, 1.0)
    clock.advance(100)
    assert (await engine.run("open gemini", picks=picks)).ok
    assert synced_db.get_choice("gemini", "target", clock()).picks == 2  # type: ignore[union-attr]


async def test_failed_pick_changes_nothing(config: Config, synced_db: Database) -> None:
    apps = FailingApps(apps=["Gemini", "Spotify"])
    engine, _ = world(config, synced_db, apps)
    assert not (await engine.run("open gemini", picks={"gemini": "app:Gemini"})).ok
    assert synced_db.choices_list() == [] and synced_db.signals("pick") == []


async def test_a_pick_over_a_remembered_default_weakens_that_default(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    for _ in range(3):
        synced_db.reinforce_choice("gemini", "target", f"url:{GEMINI}", clock())
    assert (await engine.run("open gemini", picks={"gemini": "app:Gemini"})).ok
    values = choice_values(synced_db, "gemini", clock())
    assert values == {f"url:{GEMINI}": pytest.approx(1.355, abs=1e-3), "app:Gemini": 1.0}
    reasons = [e.reason for e in synced_db.learn_entries()]
    assert "pick over remembered default" in reasons


async def test_unchallenged_choice_success_is_reinforced_on_the_next_call(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    assert (await engine.run("open spotify")).ok
    assert engine.learner.pending is not None
    assert choice_values(synced_db, "spotify", clock()) == {"app:Spotify": 1.0}
    clock.advance(25)  # a later run that is not a rephrase settles it
    assert (await engine.run("open learn")).ok
    assert engine.learner.pending is None
    assert choice_values(synced_db, "spotify", clock()) == {
        "app:Spotify": pytest.approx(1.9, abs=1e-3)
    }
    assert synced_db.learn_entries()[0].reason == "unchallenged success"


async def test_unchallenged_choice_is_reinforced_after_30s_on_any_engine_call(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    await engine.run("open spotify")
    clock.advance(10)
    engine.learner.flush_stale()
    assert engine.learner.pending is not None  # not yet
    clock.advance(25)
    engine.feedback(None, "good")  # any engine call settles it first...
    # ...and the Good rating reinforces once more, instead of twice for the same run
    assert choice_values(synced_db, "spotify", clock())["app:Spotify"] == pytest.approx(
        2.71, abs=1e-3
    )


async def test_good_rating_confirms_a_default_and_creates_the_choice(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    assert (await engine.run("open gemini")).ok
    assert synced_db.choices_list() == []
    engine.feedback(None, "good")
    row = synced_db.get_choice("gemini", "target", clock())
    assert row is not None and row.value == f"url:{GEMINI}" and row.strength == 1.0
    assert row.origin == "rating"
    assert synced_db.learn_entries()[0].action == "create"
    assert signal_kinds(synced_db)[-1] == "rated"
    # a run with no alternatives has nothing to confirm
    clock.advance(100)
    assert (await engine.run("open learn")).ok
    engine.feedback(None, "good")
    assert [c.query for c in synced_db.choices_list(clock())] == ["gemini"]


async def test_good_rating_on_a_choice_run_reinforces_once(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    await engine.run("open spotify")
    engine.feedback(None, "good")
    assert engine.learner.pending is None
    assert choice_values(synced_db, "spotify", clock()) == {"app:Spotify": pytest.approx(1.9)}
    clock.advance(60)
    engine.learner.flush_stale()
    assert choice_values(synced_db, "spotify", clock())["app:Spotify"] == pytest.approx(
        1.9, abs=1e-3
    )


async def test_bad_rating_deletes_a_remembered_choice_and_weakens_a_pick(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    await engine.run("open spotify")
    engine.feedback(None, "bad")
    assert synced_db.get_choices("spotify", "target", clock()) == []
    assert synced_db.learn_entries()[0].action == "delete"
    assert engine.learner.pending is None
    clock.advance(100)
    await engine.run("open gemini", picks={"gemini": "app:Gemini"})
    engine.feedback(None, "bad")
    assert choice_values(synced_db, "gemini", clock()) == {"app:Gemini": 0.5}


# ---- rephrase
async def run_pair(engine: DexEngine, clock: Clock, a: str, b: str, gap: float = 5.0) -> None:
    assert (await engine.run(a)).ok
    clock.advance(gap)
    assert (await engine.run(b)).ok


def rephrases(db: Database) -> list[dict[str, Any]]:
    return [json.loads(r["data_json"]) for r in db.signals("rephrase")]


async def test_rephrase_is_detected_and_weakens_a_remembered_choice(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    for _ in range(3):
        synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    await run_pair(engine, clock, "open spotify", "open winamp")
    [data] = rephrases(synced_db)
    assert data["prev_query"] == "spotify" and data["prev_value"] == "app:Spotify"
    assert data["new_query"] == "winamp" and data["new_value"] == "app:Winamp"
    assert data["gap_s"] == 5.0
    sig = synced_db.signals("rephrase")[0]
    assert sig["log_id"] == data["prev_log_id"]
    assert choice_values(synced_db, "spotify", clock()) == {
        "app:Spotify": pytest.approx(1.355, abs=1e-3)
    }
    assert engine.learner.pending is None  # the challenged run is never reinforced
    assert synced_db.choice_row("spotify", "target", "app:Winamp") is None  # seen once


async def test_rephrase_pair_is_promoted_on_the_second_sighting(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    await run_pair(engine, clock, "open spotify", "open winamp")
    assert len(rephrases(synced_db)) == 1
    assert synced_db.get_choices("spotify", "target", clock()) == []
    status = engine.learner.status()
    assert status["pending_pairs"] == [{"query": "spotify", "value": "app:Winamp", "seen": 1}]
    clock.advance(3 * DAY)  # any time apart
    await run_pair(engine, clock, "open spotify", "open winamp")
    assert len(rephrases(synced_db)) == 2
    row = synced_db.get_choice("spotify", "target", clock())
    assert row is not None and row.value == "app:Winamp" and row.origin == "rephrase"
    assert row.strength == 1.0
    learned = synced_db.signals("learned")
    assert json.loads(learned[0]["data_json"]) == {
        "query": "spotify", "value": "app:Winamp", "from": "rephrase",
    }  # fmt: skip
    assert synced_db.learn_entries()[0].action == "promote"
    assert engine.learner.status()["pending_pairs"] == []
    clock.advance(60)
    assert engine.plan("open spotify").steps[0].app == "Winamp"
    clock.advance(10)
    await run_pair(engine, clock, "open spotify", "open winamp")  # no duplicate promotion
    assert len(synced_db.signals("learned")) == 1


@pytest.mark.parametrize("promote_after", [1, 3])
async def test_promote_after_is_configurable(
    config: Config, synced_db: Database, promote_after: int
) -> None:
    config.learning.promote_after = promote_after
    engine, clock = world(config, synced_db)
    await run_pair(engine, clock, "open spotify", "open winamp")
    assert (len(synced_db.signals("learned")) == 1) is (promote_after == 1)


async def test_rephrase_negative_gap_too_long(config: Config, synced_db: Database) -> None:
    engine, clock = world(config, synced_db)
    await run_pair(engine, clock, "open spotify", "open winamp", gap=21)
    assert rephrases(synced_db) == []
    config.learning.rephrase_window_s = 30
    clock.advance(100)
    await run_pair(engine, clock, "open spotify", "open winamp", gap=21)
    assert len(rephrases(synced_db)) == 1


async def test_rephrase_negative_different_kind_family(config: Config, synced_db: Database) -> None:
    engine, clock = world(config, synced_db)
    await run_pair(engine, clock, "open spotify", "open learn")
    assert rephrases(synced_db) == []


async def test_rephrase_negative_same_target_is_a_repeat(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    await run_pair(engine, clock, "open spotify", "open spotify")
    assert rephrases(synced_db) == []
    repeat = synced_db.signals("repeat")
    assert len(repeat) == 1 and json.loads(repeat[0]["data_json"]) == {
        "query": "open spotify", "value": "app:Spotify",
    }  # fmt: skip


async def test_rephrase_negative_when_b_fails(config: Config, synced_db: Database) -> None:
    class Flaky(FakeAppAdapter):
        def launch(self, app: str) -> ProcResult:
            return ProcResult(app != "Winamp", "x")

    engine, clock = world(config, synced_db, Flaky(apps=["Spotify", "Winamp"]))
    assert (await engine.run("open spotify")).ok
    clock.advance(5)
    assert not (await engine.run("open winamp")).ok
    assert rephrases(synced_db) == []


async def test_rephrase_negative_when_a_was_rated_good(config: Config, synced_db: Database) -> None:
    engine, clock = world(config, synced_db)
    assert (await engine.run("open spotify")).ok
    engine.feedback(None, "good")
    clock.advance(5)
    assert (await engine.run("open winamp")).ok
    assert rephrases(synced_db) == []


async def test_rephrase_negative_for_destructive_intents_and_novel_urls(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    await run_pair(engine, clock, "kill spotify", "open winamp")
    assert rephrases(synced_db) == []
    clock.advance(100)
    await run_pair(engine, clock, "open spotify", "close winamp")
    assert rephrases(synced_db) == []
    clock.advance(100)
    assert (await engine.run("open the quarterly llama benchmarks page", confirm=True)).ok
    clock.advance(5)
    assert (await engine.run("open winamp")).ok
    assert rephrases(synced_db) == []
    assert synced_db.choices_list(clock()) == []  # nothing learned from any of it


async def test_rephrase_needs_exactly_one_target_clause_each(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    assert (await engine.run("open spotify and open discord")).ok
    clock.advance(5)
    assert (await engine.run("open winamp")).ok
    assert rephrases(synced_db) == []


async def test_no_token_overlap_is_required_for_a_rephrase(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    await run_pair(engine, clock, "open spotify", "open the winamp app")
    [data] = rephrases(synced_db)
    assert data["new_value"] == "app:Winamp"


# ---- quick close
async def test_quick_close_weakens_the_choice_that_opened_the_tab(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    for _ in range(3):
        synced_db.reinforce_choice("gemini", "target", f"url:{GEMINI}", clock())
    assert (await engine.run("open gemini")).ok
    log_id = synced_db.latest_log_id()
    assert engine.learner.pending is not None
    engine.handle_event("tab.closed", {"tabId": 1, "aliveMs": 3000})
    [sig] = synced_db.signals("quick_close")
    assert json.loads(sig["data_json"]) == {"value": f"url:{GEMINI}", "alive_s": 3.0}
    assert sig["log_id"] == log_id
    assert choice_values(synced_db, "gemini", clock()) == {
        f"url:{GEMINI}": pytest.approx(1.355, abs=1e-3)
    }
    assert engine.learner.pending is None
    engine.handle_event("tab.closed", {"tabId": 1, "aliveMs": 3000})  # reported once
    assert len(synced_db.signals("quick_close")) == 1


async def test_late_close_unknown_tab_and_unremembered_choices(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    assert (await engine.run("open gemini")).ok  # default, no stored choice
    engine.handle_event("tab.closed", {"tabId": 99, "aliveMs": 1000})
    assert synced_db.signals("quick_close") == []
    engine.handle_event("tab.closed", {"tabId": 1, "aliveMs": 9000})
    assert synced_db.signals("quick_close") == []
    assert (await engine.run("open gemini")).ok
    engine.handle_event("tab.closed", {"tabId": 2, "aliveMs": 7000})
    assert len(synced_db.signals("quick_close")) == 1  # recorded only
    assert synced_db.learn_entries() == []
    engine.handle_event("tab.closed", {"nonsense": True})
    engine.handle_event("something.else", {})


async def test_bridge_delivers_extension_events_to_the_engine(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    for _ in range(2):
        synced_db.reinforce_choice("gemini", "target", f"url:{GEMINI}", clock())
    await engine.run("open gemini")
    seen: list[tuple[str, dict[str, Any]]] = []
    bridge = Bridge("tok", port=0)
    bridge.on_event = lambda name, data: (
        seen.append((name, data)),
        engine.handle_event(name, data),
    )[0]
    await bridge.start()
    try:
        async with websockets.connect(f"ws://127.0.0.1:{bridge.port}") as ws:
            await ws.send(json.dumps({"type": "hello", "role": "extension", "token": "tok"}))
            assert json.loads(await ws.recv())["type"] == "hello_ok"
            await ws.send(json.dumps({"type": "event", "event": "bogus", "data": 3}))
            await ws.send(
                json.dumps(
                    {"type": "event", "event": "tab.closed", "data": {"tabId": 1, "aliveMs": 2500}}
                )
            )
            for _ in range(100):
                if synced_db.signals("quick_close"):
                    break
                await asyncio.sleep(0.02)
    finally:
        await bridge.stop()
    assert seen == [("tab.closed", {"tabId": 1, "aliveMs": 2500})]
    assert len(synced_db.signals("quick_close")) == 1


# ---- log, undo, switches
async def test_learn_log_and_undo(config: Config, synced_db: Database) -> None:
    engine, clock = world(config, synced_db)
    learner = engine.learner
    for _ in range(2):
        synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    await run_pair(engine, clock, "open spotify", "open winamp")  # weakens spotify
    entries = synced_db.learn_entries()
    weaken = next(e for e in entries if e.action == "weaken")
    assert weaken.before == pytest.approx(1.9, abs=1e-3)
    assert weaken.after == pytest.approx(0.95, abs=1e-3)
    assert weaken.signal_id is not None and weaken.reason == "rephrased within the window"
    msg = learner.undo(weaken.id)
    assert "restored" in msg
    assert choice_values(synced_db, "spotify", clock())["app:Spotify"] == pytest.approx(
        1.9, abs=1e-3
    )
    undo_entry = synced_db.learn_entries()[0]
    assert undo_entry.action == "undo" and undo_entry.after == pytest.approx(1.9, abs=1e-3)


async def test_undo_refuses_when_a_later_entry_touched_the_row(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    learner = engine.learner
    synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    await engine.run("open spotify", picks={"spotify": "app:Spotify"})  # create-ish entry #1
    clock.advance(1)
    await engine.run("open spotify", picks={"spotify": "app:Spotify"})  # entry #2 same row
    first, second = sorted(synced_db.learn_entries(), key=lambda e: e.id)[:2]
    with pytest.raises(ValueError, match="changed the same choice later"):
        learner.undo(first.id)
    assert choice_values(synced_db, "spotify", clock()) != {}
    learner.undo(first.id, force=True)
    restored = synced_db.choice_row("spotify", "target", "app:Spotify", clock())
    assert restored is not None and restored.strength == pytest.approx(first.before, abs=1e-3)
    learner.undo(synced_db.learn_entries()[0].id)  # undoing the undo is allowed (latest entry)
    with pytest.raises(ValueError, match="no learning entry"):
        learner.undo(9999)
    assert second.id > first.id


async def test_undo_of_a_creation_removes_the_choice(config: Config, synced_db: Database) -> None:
    engine, clock = world(config, synced_db)
    await engine.run("open gemini", picks={"gemini": "app:Gemini"})
    [entry] = synced_db.learn_entries()
    engine.learner.undo(entry.id)
    assert synced_db.choices_list(clock()) == []


async def test_learning_disabled_records_nothing_but_picks_still_work(
    config: Config, synced_db: Database
) -> None:
    config.learning.enabled = False
    engine, clock = world(config, synced_db)
    assert (await engine.run("open gemini", picks={"gemini": "app:Gemini"})).ok
    assert choice_values(synced_db, "gemini", clock()) == {"app:Gemini": 1.0}
    await run_pair(engine, clock, "open spotify", "open winamp")
    engine.feedback(None, "good")
    engine.handle_event("tab.closed", {"tabId": 1, "aliveMs": 10})
    assert synced_db.signals() == [] and synced_db.learn_entries() == []
    assert engine.plan("open gemini").steps[0].app == "Gemini"  # stored choices still apply


async def test_dry_runs_and_previews_never_learn(config: Config, synced_db: Database) -> None:
    engine, clock = world(config, synced_db)
    synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    engine.preview("open spotify")
    engine.preview("open winamp")
    assert (await engine.run("open spotify", dry_run=True)).ok
    assert (await engine.run("open winamp", dry_run=True)).ok
    assert synced_db.signals() == [] and synced_db.learn_entries() == []
    assert engine.learner.pending is None


def test_preview_does_not_prune_faded_choices(config: Config, synced_db: Database) -> None:
    engine, clock = world(config, synced_db)
    synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    clock.advance(200 * DAY)
    engine.preview("open spotify")
    assert synced_db._one("SELECT COUNT(*) AS n FROM choices")["n"] == 1  # type: ignore[index]
    engine.plan("open spotify")
    assert synced_db._one("SELECT COUNT(*) AS n FROM choices")["n"] == 0  # type: ignore[index]


def test_trace_records_the_choice_and_its_effective_strength(
    config: Config, synced_db: Database
) -> None:
    engine, clock = world(config, synced_db)
    for _ in range(2):
        synced_db.reinforce_choice("spotify", "target", "app:Spotify", clock())
    clock.advance(30 * DAY)
    plan = engine.plan("open spotify")
    entry = plan.trace[0]
    assert entry["rule"] == "choice"
    assert entry["choice"]["value"] == "app:Spotify"
    assert entry["choice"]["strength"] == pytest.approx(1.9 * 0.975**30, abs=0.01)
    alt = plan.steps[0].alternatives[0]
    assert alt.remembered and alt.strength == pytest.approx(entry["choice"]["strength"], abs=0.01)
    synced_db.reinforce_choice("gemini", "target", f"url:{GEMINI}", clock())
    shown = engine.preview("open gemini").alternatives[0]
    assert shown.remembered and shown.strength > 0


async def test_signals_are_linked_to_runs_and_exported(
    config: Config, synced_db: Database, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    engine, clock = world(config, synced_db)
    await run_pair(engine, clock, "open spotify", "open winamp")
    first_log = json.loads(synced_db.signals("rephrase")[0]["data_json"])["prev_log_id"]
    engine.feedback(first_log, "bad", "wanted spotify")
    assert {r["kind"] for r in synced_db.signals(log_id=first_log)} == {"rephrase", "rated"}
    from dex import feedback_cli

    rows = synced_db.feedback_list()
    sigs = {
        first_log: [
            {"kind": s["kind"], "data": json.loads(s["data_json"])}
            for s in reversed(synced_db.signals(log_id=first_log))
        ]
    }
    text = feedback_cli.export_markdown(rows, sigs)
    assert "### Signals" in text and "- rephrase:" in text and "- rated:" in text


def test_learning_config_parses(tmp_path: Path) -> None:
    cfg = parse_config(
        {
            "learning": {
                "enabled": False,
                "rephrase_window_s": 10,
                "quick_close_s": 4,
                "promote_after": 3,
            }
        },
        env={"DEX_DATA_DIR": str(tmp_path)},
    )
    assert (
        cfg.learning.enabled,
        cfg.learning.rephrase_window_s,
        cfg.learning.quick_close_s,
        cfg.learning.promote_after,
    ) == (False, 10, 4, 3)
    default = parse_config({}, env={"DEX_DATA_DIR": str(tmp_path)}).learning
    assert (default.enabled, default.rephrase_window_s, default.quick_close_s) == (True, 20, 8)
    assert default.promote_after == 2


# ---- CLI
def test_learn_cli_status_log_undo_and_choices_strength(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv("DEX_DATA_DIR", str(data))
    monkeypatch.setenv("DEX_PORT", "1")
    monkeypatch.chdir(tmp_path)
    db = Database(data / "dex.db")
    import time

    now = time.time()
    db.reinforce_choice("gemini", "target", "url:https://g/", now, "pick")
    db.log_learn("create", "gemini", "target", "url:https://g/", 0.0, 1.0, "picked", None, now)
    db.add_signal("rephrase", {"prev_query": "a", "new_value": "app:B"}, 1, now)
    assert main(["learn", "status"]) == 0
    out = capsys.readouterr().out
    assert "gemini" in out and "strength 1.00" in out and "pending rephrase pairs" in out
    assert "rephrase 1" in out and "'a' -> app:B" in out
    assert main(["learn", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["choices"][0]["origin"] == "pick"
    assert main(["learn", "log"]) == 0
    assert "create" in capsys.readouterr().out
    assert main(["learn", "log", "--json", "--limit", "5"]) == 0
    entry_id = json.loads(capsys.readouterr().out)["entries"][0]["id"]
    assert main(["choices", "list"]) == 0
    assert "strength 1.00" in capsys.readouterr().out
    assert main(["learn", "undo", str(entry_id)]) == 0
    assert "restored" in capsys.readouterr().out
    assert Database(data / "dex.db").choices_list() == []
    assert main(["learn", "undo", "999"]) == 1
    assert main(["learn", "undo", str(entry_id)]) == 1  # the undo entry touched the row later
    assert main(["learn", "undo", str(entry_id), "--force"]) == 0


def test_feedback_add_via_cli_triggers_rating_learning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv("DEX_DATA_DIR", str(data))
    monkeypatch.setenv("DEX_PORT", "1")
    monkeypatch.chdir(tmp_path)
    db = Database(data / "dex.db")
    plan = {
        "normalized": "open gemini",
        "steps": [
            {
                "kind": "url_open", "url": "https://g/", "alt_key": "gemini", "novel": False,
                "query": "", "pick_value": "",
                "alternatives": [
                    {"kind": "url", "value": "https://g/", "chosen": True},
                    {"kind": "app", "value": "Gemini"},
                ],
            }
        ],
    }  # fmt: skip
    db.add_log("open gemini", json.dumps(plan), True, 1.0)
    assert main(["feedback", "add", "good"]) == 0
    row = Database(data / "dex.db").get_choice("gemini", "target")
    assert row is not None and row.value == "url:https://g/" and row.origin == "rating"
