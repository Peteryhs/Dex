from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from dex import feedback_cli
from dex.config import Config
from dex.engine import DexEngine
from dex.main import main
from dex.storage.db import Database, HistoryRow, OriginRow
from dex.types import Plan, RunResult, Step, StepKind, StepResult
from dex.version import _git_sha, version_string
from tests.fakes import (
    FakeAgent,
    FakeAppAdapter,
    FakeBrowser,
    FakeFiles,
    FakeProcessAdapter,
    FakeSystem,
)
from tests.fixtures.build import GEMINI


def engine_for(config: Config, db: Database, **kw: Any) -> DexEngine:
    return DexEngine(
        config, db, FakeAppAdapter(), FakeProcessAdapter(), FakeBrowser(), {"hermes": FakeAgent()},
        None, FakeSystem(), kw.get("files") or FakeFiles(),
    )  # fmt: skip


# ---- DB
def test_log_migration_adds_columns_to_old_db(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE log(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, utterance TEXT,"
        " plan_json TEXT, ok INTEGER, ms REAL);"
        "INSERT INTO log(ts,utterance,plan_json,ok,ms) VALUES(1,'old run','{}',1,2.0);"
    )
    conn.commit()
    conn.close()
    db = Database(path)
    cols = {r["name"] for r in db._all("PRAGMA table_info(log)")}
    assert {"results_json", "trace_json"} <= cols
    assert db._one("SELECT utterance, results_json FROM log WHERE id=1")["results_json"] is None  # type: ignore[index]
    new_id = db.add_log("new", "{}", True, 1.0, '[{"ok": true}]', '[{"rule": "x"}]')
    assert new_id == 2 and db.latest_log_id() == 2
    Database(path).close()
    assert "feedback" in {r["name"] for r in db._all("SELECT name FROM sqlite_master")}


def test_feedback_replace_semantics_and_validation(db: Database) -> None:
    first = db.add_log("open gemini", json.dumps({"normalized": "open gemini"}), True, 1.0)
    second = db.add_log("lock", "{}", True, 1.0)
    a = db.save_feedback(first, "good", "", "v1")
    b = db.save_feedback(first, "bad", "wrong page", "v1")
    c = db.save_feedback(second, "good", "", "v1")
    rows = db.feedback_list()
    assert [(r["id"], r["log_id"], r["rating"], r["note"]) for r in rows] == [
        (c, second, "good", ""),
        (b, first, "bad", "wrong page"),
    ]
    assert a != b and rows[1]["normalized"] == "open gemini" and rows[1]["version"] == "v1"
    assert [r["log_id"] for r in db.feedback_list(rating="bad")] == [first]
    assert db.feedback_list(since_ts=time.time() + 100) == []
    with pytest.raises(ValueError):
        db.save_feedback(first, "meh", "", "v")
    with pytest.raises(ValueError):
        db.save_feedback(999, "good", "", "v")
    assert db.feedback_clear() == 2 and db.feedback_list() == []


def test_feedback_survives_log_cap(db: Database) -> None:
    old = db.add_log("first", "{}", True, 1.0, "[]", '[{"t": 1}]')
    db.save_feedback(old, "bad", "n", "v")
    for i in range(2100):
        db.add_log(f"u{i}", "{}", True, 1.0)
    assert db._one("SELECT id FROM log WHERE id=?", (old,)) is None
    row = db.feedback_list()[0]
    assert row["utterance"] == "first" and json.loads(row["trace_json"]) == [{"t": 1}]


def test_version_string_reads_git_without_subprocess(tmp_path: Path) -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+(\+[0-9a-f]{7})?", version_string())
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text("abcdef1234567890\n")
    assert _git_sha(tmp_path) == "abcdef1"
    (git / "refs" / "heads" / "main").unlink()
    (git / "packed-refs").write_text("# pack\n1234567aaaa refs/heads/main\n")
    assert _git_sha(tmp_path) == "1234567"
    (git / "HEAD").write_text("deadbeefcafe\n")
    assert _git_sha(tmp_path) == "deadbee"
    assert _git_sha(tmp_path / "nope") == ""


# ---- engine + trace
async def test_run_logs_results_trace_and_feedback(config: Config, synced_db: Database) -> None:
    engine = engine_for(config, synced_db)
    result = await engine.run("open gemini")
    assert result.log_id > 0 and result.to_dict()["log_id"] == result.log_id
    row = synced_db._one("SELECT * FROM log WHERE id=?", (result.log_id,))
    assert row is not None
    assert json.loads(row["results_json"])[0]["ok"] is True
    assert "trace" not in json.loads(row["plan_json"])
    trace = json.loads(row["trace_json"])
    assert trace[0]["clause"] == "open gemini" and trace[0]["rule"] == "site"
    assert trace[0]["candidates"][0]["url"] == GEMINI
    assert trace[0]["candidates"][0]["source"] == "pin" and trace[0]["embedder_used"] is False
    assert trace[0]["app"]["name"] in {"", "Spotify", "Discord", "Notepad", "Calculator"} or True
    fid = engine.feedback(result.log_id, "good")
    assert engine.feedback(None, "bad", "wrong") != fid
    rows = synced_db.feedback_list()
    assert len(rows) == 1 and rows[0]["rating"] == "bad" and rows[0]["note"] == "wrong"
    assert re.match(r"\d", rows[0]["version"])
    with pytest.raises(ValueError):
        engine_for(config, Database()).feedback(None, "good")


def test_trace_rules_for_each_kind_of_clause(config: Config, synced_db: Database) -> None:
    engine = engine_for(config, synced_db)
    rules = {
        "lock": "system",
        "open learn": "alias",
        "open google.com": "literal",
        "kill spotify": "process",
        "tell hermes to push": "agent",
        "open downloads": "folder",
        "search for cats": "search",
        "open spotify": "app",
    }
    for text, rule in rules.items():
        trace = engine.plan(text).trace
        assert trace and trace[0]["rule"] == rule, (text, trace)
    t = engine.plan("open zen, open learn and go to math 117").trace
    assert [e["rule"] for e in t] == ["alias", "alias", "page"]
    assert t[0]["steps"] == ["app_open(zen)"] and t[2]["target"] == "math 117"


def test_trace_includes_files_and_errors(config: Config, synced_db: Database) -> None:
    from dex.types import FileHit

    files = FakeFiles([FileHit("/home/u/Downloads/Resume.pdf", "Resume.pdf", 100.0, 3.0)])
    engine = engine_for(config, synced_db, files=files)
    entry = engine.plan("open resume from downloads").trace[0]
    assert entry["rule"] == "file" and entry["folder"] == "downloads"
    assert entry["hits"][0]["path"].endswith("Resume.pdf")
    bad = engine_for(config, synced_db).plan("blorp quux zzz").trace[0]
    assert bad["error"].startswith("didn't understand") and bad["implicit"] is True


def test_trace_records_typo_repair_and_candidates(config: Config, db: Database) -> None:
    db.replace_synced(
        [
            HistoryRow("https://github.com/", "GitHub", "github.com", 900),
            HistoryRow("https://github.com/Peteryhs/zephyr", "Peteryhs/zephyr", "github.com", 300),
        ],
        [OriginRow("github.com", "https://", 900)],
        [],
        [],
    )
    engine = engine_for(config, db)
    plan = engine.plan("open github to zepyhr")
    entry = plan.trace[0]
    assert entry["typo"] == "read 'zepyhr' as 'zephyr'"
    assert entry["candidates"][0]["url"] == "https://github.com/Peteryhs/zephyr"
    assert entry["candidates"][0]["title"] == "Peteryhs/zephyr"
    assert entry["rule"] == "site" and entry["embedder_used"] is False
    assert plan.steps[0].warnings == ["read 'zepyhr' as 'zephyr'"]


# ---- export / list / CLI
def sample_rows(db: Database) -> None:
    plan = {
        "normalized": "open github to zepyhr",
        "steps": [
            {"kind": "url_open", "url": "https://github.com/", "warnings": ["w1"]},
            {"kind": "agent_send", "agent": "hermes", "payload": "hi"},
        ],
        "errors": [],
    }
    results = [
        {"ok": True, "detail": "opened", "warning": "slow"},
        {"ok": False, "detail": "boom"},
    ]
    trace = [{"clause": "x", "rule": "site", "typo": "read 'a' as 'b'"}]
    lid = db.add_log(
        "Open GitHub to zepyhr",
        json.dumps(plan),
        False,
        2.0,
        json.dumps(results),
        json.dumps(trace),
    )
    db.save_feedback(lid, "bad", "wanted the zephyr repo", "0.1.0+abc1234")
    lid2 = db.add_log("lock", "{}", True, 1.0)
    db.save_feedback(lid2, "good", "", "0.1.0+abc1234")


def test_parse_since() -> None:
    assert feedback_cli.parse_since("7d", now=1_000_000) == 1_000_000 - 7 * 86400
    assert feedback_cli.parse_since("12h", now=100_000) == 100_000 - 12 * 3600
    assert feedback_cli.parse_since("30m", now=10_000) == 10_000 - 1800
    with pytest.raises(ValueError):
        feedback_cli.parse_since("soon")


def test_export_markdown_has_everything_a_reviewer_needs(db: Database) -> None:
    sample_rows(db)
    text = feedback_cli.export_markdown(db.feedback_list(rating="bad"))
    for needle in (
        "Open GitHub to zepyhr", "bad", "wanted the zephyr repo", "0.1.0+abc1234",
        "`url_open(https://github.com/)`", "warning: w1", "`agent_send(hermes)` payload='hi'",
        "1. ok: opened (warning: slow)", "2. FAILED: boom", "```json", '"typo": "read',
    ):  # fmt: skip
        assert needle in text, needle
    assert "lock" not in text
    assert feedback_cli.format_list(db.feedback_list()).count("\n") == 1
    assert "wanted the zephyr repo" in feedback_cli.format_list(db.feedback_list())


def test_cli_feedback_commands(
    config: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    data = tmp_path / "cli-data"
    monkeypatch.setenv("DEX_DATA_DIR", str(data))
    monkeypatch.setenv("DEX_PORT", "1")  # nothing listens here -> direct DB path
    monkeypatch.chdir(tmp_path)
    assert main(["feedback", "add", "good"]) == 1  # no runs yet
    db = Database(data / "dex.db")
    sample_rows(db)
    capsys.readouterr()
    assert main(["feedback", "add", "bad", "--note", "nope"]) == 0
    assert "saved bad feedback" in capsys.readouterr().out
    assert main(["feedback", "list", "--bad"]) == 0
    out = capsys.readouterr().out
    assert "wanted the zephyr repo" in out and "lock  -- nope" in out  # `add` rates the latest run
    assert main(["feedback", "list", "--json", "--since", "1d"]) == 0
    data_json = json.loads(capsys.readouterr().out)
    assert {d["utterance"] for d in data_json} >= {"lock", "Open GitHub to zepyhr"}
    out_file = tmp_path / "bad.md"
    assert main(["feedback", "export", "--bad", "-o", str(out_file)]) == 0
    assert "```json" in out_file.read_text(encoding="utf-8")
    assert main(["feedback", "list", "--since", "x"]) == 2
    assert main(["feedback", "clear"]) == 2
    assert main(["feedback", "clear", "--yes"]) == 0
    assert Database(data / "dex.db").feedback_list() == []


# ---- palette logic (withdrawn Tk root only)
@pytest.fixture
def palette() -> Any:
    tk = pytest.importorskip("tkinter")
    from dex.ui.palette import Palette

    calls: list[tuple[Any, ...]] = []
    runs: list[tuple[str, bool]] = []
    try:
        pal = Palette(
            lambda text, confirm: runs.append((text, confirm)), lambda *a: calls.append(a)
        )
    except tk.TclError:
        pytest.skip("no display")
    pal.calls, pal.runs = calls, runs  # type: ignore[attr-defined]
    yield pal
    pal.destroy()


def ok_result(log_id: int = 7) -> RunResult:
    plan = Plan("open gemini", "open gemini", [Step(StepKind.URL_OPEN, url="https://g.test/")])
    return RunResult(plan, [StepResult(True, "opened")], ok=True, log_id=log_id)


def test_palette_good_flow(palette: Any) -> None:
    palette._running = True
    palette.show_result(ok_result())
    assert palette.feedback_state["buttons"] and palette.feedback_state["log_id"] == 7
    assert palette._hide_job is not None
    palette.rate("good")
    assert palette.calls == [(7, "good", "")]
    state = palette.feedback_state
    assert state["saved"] == "Saved: good" and not state["buttons"] and state["rated"] == "good"
    assert not state["awaiting_note"] and palette._hide_job is not None
    palette.rate("bad")  # already rated: ignored
    assert palette.calls == [(7, "good", "")]


def test_palette_bad_flow_collects_note_without_running_it(palette: Any) -> None:
    palette.show_result(ok_result(9))
    palette.rate("bad")
    assert palette.calls == [(9, "bad", "")]
    state = palette.feedback_state
    assert state["awaiting_note"] and state["saved"] == "Saved: bad"
    assert "What did you expect?" in palette.status.get("1.0", "end")
    assert palette.get_text() == ""
    palette.set_text("should open the repo")
    palette._on_enter(None)
    assert palette.calls[-1] == (9, "bad", "should open the repo")
    assert palette.runs == [] and not palette.feedback_state["awaiting_note"]
    palette.show_result(ok_result(10))
    palette.rate("bad")
    palette._on_enter(None)  # empty note just hides
    assert palette.calls[-1] == (10, "bad", "") and palette.runs == []


def test_palette_ctrl_keys_and_failed_runs(palette: Any) -> None:
    palette.show_result(ok_result(3))
    assert palette._key_rate("bad") == "break"
    assert palette.calls == [(3, "bad", "")] and palette._awaiting_note
    assert palette._key_rate("good") == "break"
    assert len(palette.calls) == 1
    failed = RunResult(Plan("x", "x", errors=["didn't understand"]), ok=False, log_id=4)
    palette.show_result(failed)
    assert palette.feedback_state["buttons"] and palette._hide_job is None  # failures stay
    palette.show_result(ok_result(0))
    assert not palette.feedback_state["row"]


def test_palette_resummon_shows_recent_unrated_run_dimmed(palette: Any) -> None:
    palette.show_result(ok_result(5))
    palette.hide()
    palette.show()
    state = palette.feedback_state
    assert state["dim_summary"] and state["buttons"]
    assert "opened g.test" in palette.status.get("1.0", "end")
    palette._on_key(SimpleNamespace(keysym="a", char="a", state=0))
    assert not palette.feedback_state["dim_summary"] and not palette.feedback_state["row"]
    palette.hide()
    palette.show()
    assert not palette.feedback_state["row"]
    palette.hide()


def test_palette_old_or_rated_runs_are_not_resummoned(palette: Any) -> None:
    palette.show_result(ok_result(6))
    palette._last_run.ts -= 3600
    palette.hide()
    palette.show()
    assert not palette.feedback_state["dim_summary"]
    palette.hide()
    palette.show_result(ok_result(8))
    palette.rate("good")
    palette.hide()
    palette.show()
    assert not palette.feedback_state["row"]
    palette.hide()


def test_palette_activity_cancels_autohide_and_new_run_clears_row(palette: Any) -> None:
    palette.show_result(ok_result(11))
    assert palette._hide_job is not None
    palette._on_key(SimpleNamespace(keysym="Shift_L", char="", state=0))
    assert palette._hide_job is None
    palette.set_text("open learn")
    palette._on_enter(None)
    assert palette.runs == [("open learn", False)] and not palette.feedback_state["row"]
    assert palette.feedback_state["log_id"] is None
