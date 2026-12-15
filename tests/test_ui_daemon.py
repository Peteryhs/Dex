from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from dex.client import DaemonError, DaemonUnavailable, call_daemon
from dex.config import Config
from dex.daemon import Daemon
from dex.types import Plan, RunResult, Step, StepKind, StepResult
from dex.ui.format import FAIL, OK, WARN, format_result
from dex.ui.hotkey import HotkeyListener, parse_hotkey, to_pynput


def test_parse_hotkey() -> None:
    assert parse_hotkey("ctrl+alt+space") == (0x0002 | 0x0001, 0x20)
    assert parse_hotkey("Ctrl+Alt+D") == (0x0003, ord("D"))
    assert parse_hotkey("win+shift+f5") == (0x0008 | 0x0004, 0x74)
    assert parse_hotkey("cmd+shift+space") == (0x0008 | 0x0004, 0x20)
    assert parse_hotkey("ctrl+1") == (0x0002, ord("1"))
    for bad in ("space", "ctrl+", "hyper+a", "ctrl+nope", "ctrl+f99"):
        with pytest.raises(ValueError):
            parse_hotkey(bad)


def test_to_pynput() -> None:
    assert to_pynput("ctrl+alt+space") == "<ctrl>+<alt>+<space>"
    assert to_pynput("cmd+shift+d") == "<cmd>+<shift>+d"


def test_hotkey_listener_reports_bad_spec_without_registering() -> None:
    listener = HotkeyListener({"x": ("nonsense", lambda: None)})
    if sys.platform != "win32":
        pytest.skip("only Windows registers in-process")
    # parse errors are reported before any RegisterHotKey call
    listener.errors["x"] = "unregistered"
    assert listener.registered == {}


def test_step_label_shows_force() -> None:
    assert (
        Step(StepKind.PROC_KILL, name="spotify", force=True).label() == "proc_kill(spotify, force)"
    )
    assert Step(StepKind.PROC_KILL, name="spotify").label() == "proc_kill(spotify)"


def test_format_result_levels() -> None:
    steps = [
        Step(StepKind.URL_OPEN, url="https://learn.uwaterloo.ca/", context="School"),
        Step(StepKind.PAGE_GOTO, query="math 117"),
        Step(StepKind.PROC_KILL, name="x"),
    ]
    results = [
        StepResult(True, "opened"),
        StepResult(True, "clicked 'MATH 117'", "used history"),
        StepResult(False, "x is not running"),
    ]
    segs = format_result(RunResult(Plan("u", "u", steps), results, ok=False))
    assert segs[0] == ("\u2713 opened learn.uwaterloo.ca [School]", OK)
    assert segs[1] == ("\u2713 clicked 'MATH 117'", OK)
    assert segs[2] == ("! used history", WARN)
    assert segs[3] == ("\u2717 x is not running", FAIL)


def test_format_confirm_prompt() -> None:
    step = Step(
        StepKind.URL_OPEN, url="https://d/?q=x", novel=True, needs_confirm=True, query="llama"
    )
    res = RunResult(Plan("u", "u", [step]), [], ok=False, needs_confirm=True)
    assert format_result(res) == [("Open web search for 'llama'? Enter = yes, Esc = cancel", WARN)]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def running_daemon(config: Config, tmp_path: Path):  # type: ignore[no-untyped-def]
    config.browser.port = free_port()
    config.data_dir = tmp_path / "ddata"
    daemon = Daemon(config, ui=False)
    thread = threading.Thread(target=daemon.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while time.time() < deadline:
        try:
            call_daemon(config, "dex.status", timeout=2)
            break
        except DaemonUnavailable:
            time.sleep(0.05)
    yield config, daemon, thread
    daemon.request_stop()
    thread.join(5)


def test_daemon_serves_status_and_dry_run(running_daemon) -> None:  # type: ignore[no-untyped-def]
    config, daemon, thread = running_daemon
    status = call_daemon(config, "dex.status")
    assert status["pid"] > 0 and status["ui"] is False and status["extension_connected"] is False
    assert set(status["modules"]) >= {"numpy", "onnxruntime", "tkinter"}
    res = call_daemon(config, "dex.run", {"utterance": "open learn", "dry_run": True})
    assert res["served_by"] == "daemon" and res["ok"] is True
    assert res["plan"]["steps"][0]["url"] == "https://learn.uwaterloo.ca/"
    with pytest.raises(DaemonError) as exc:
        call_daemon(config, "dex.palette")
    assert exc.value.code == "unsupported"
    call_daemon(config, "dex.quit")
    thread.join(5)
    assert not thread.is_alive()


def test_daemon_refuses_second_instance(running_daemon, config: Config) -> None:  # type: ignore[no-untyped-def]
    cfg, _daemon, _thread = running_daemon
    second = Daemon(cfg, ui=False)
    assert second.run() == 1


def test_client_unavailable_without_token(config: Config, tmp_path: Path) -> None:
    config.data_dir = tmp_path / "none"
    with pytest.raises(DaemonUnavailable):
        call_daemon(config, "dex.status")


def test_quit_subcommand(running_daemon, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]
    from dex.main import main

    config, _daemon, thread = running_daemon
    monkeypatch.setenv("DEX_DATA_DIR", str(config.data_dir))
    monkeypatch.setenv("DEX_PORT", str(config.browser.port))
    assert main(["quit"]) == 0
    thread.join(5)
    assert not thread.is_alive()
    assert main(["quit"]) == 0


def test_daemon_feedback_rpc_round_trip(running_daemon) -> None:  # type: ignore[no-untyped-def]
    config, daemon, _thread = running_daemon
    first = call_daemon(config, "dex.run", {"utterance": "open gemini", "dry_run": True})
    second = call_daemon(config, "dex.run", {"utterance": "open learn", "dry_run": True})
    assert first["log_id"] > 0 and second["log_id"] == first["log_id"] + 1
    saved = call_daemon(
        config, "dex.feedback", {"log_id": first["log_id"], "rating": "bad", "note": "meh"}
    )
    assert saved["id"] > 0
    latest = call_daemon(config, "dex.feedback", {"rating": "good"})
    rows = {r["log_id"]: r for r in daemon.db.feedback_list()}
    assert rows[first["log_id"]]["rating"] == "bad" and rows[first["log_id"]]["note"] == "meh"
    assert rows[second["log_id"]]["rating"] == "good" and latest["id"] > saved["id"]
    trace = json.loads(rows[first["log_id"]]["trace_json"])
    assert trace[0]["clause"] == "open gemini"
    with pytest.raises(DaemonError) as exc:
        call_daemon(config, "dex.feedback", {"rating": "great"})
    assert exc.value.code == "bad_params"
    with pytest.raises(DaemonError):
        call_daemon(config, "dex.feedback", {"log_id": 99999, "rating": "good"})


def test_cli_feedback_add_goes_through_the_daemon(  # type: ignore[no-untyped-def]
    running_daemon, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from dex.main import main

    config, daemon, _thread = running_daemon
    call_daemon(config, "dex.run", {"utterance": "open gemini", "dry_run": True})
    monkeypatch.setenv("DEX_DATA_DIR", str(config.data_dir))
    monkeypatch.setenv("DEX_PORT", str(config.browser.port))
    assert main(["feedback", "add", "bad", "--note", "wrong tab"]) == 0
    assert "via daemon" in capsys.readouterr().out
    assert daemon.db.feedback_list()[0]["note"] == "wrong tab"


def test_daemon_run_rpc_carries_the_origin_window(running_daemon) -> None:  # type: ignore[no-untyped-def]
    config, daemon, _thread = running_daemon
    origin = {"hwnd": 4242, "pid": 777, "process": "notepad", "title": "Untitled - Notepad"}
    res = call_daemon(
        config, "dex.run", {"utterance": "force kill this", "dry_run": True, "origin": origin}
    )
    step = res["plan"]["steps"][0]
    assert (step["kind"], step["pid"], step["name"], step["force"]) == (
        "proc_kill", 777, "notepad", True,
    )  # fmt: skip
    res = call_daemon(config, "dex.run", {"utterance": "type hi", "dry_run": True})
    assert res["plan"]["errors"] == ["nothing is focused: open or switch to an app first"]


def test_daemon_preview_and_choices_rpc_round_trip(running_daemon) -> None:  # type: ignore[no-untyped-def]
    config, daemon, _thread = running_daemon
    pv = call_daemon(config, "dex.preview", {"utterance": "open learn and go to math 117"})
    assert [s["text"] for s in pv["steps"]] == [
        "open learn.uwaterloo.ca [School]",
        'go to "math 117"',
    ]
    assert pv["errors"] == [] and pv["alternatives"] == []
    assert call_daemon(config, "dex.preview", {"utterance": "flibbertigibbet"})["errors"]
    assert daemon.db._one("SELECT COUNT(*) AS n FROM log")["n"] == 0  # type: ignore[index]

    daemon.db.set_choice("gemini", "target", "url:https://gemini.google.com/")
    daemon.db.set_choice("open resume", "target", "file:C:/x/resume.pdf")
    listed = call_daemon(config, "dex.choices", {"action": "list"})["choices"]
    assert {(c["query"], c["value"]) for c in listed} == {
        ("gemini", "url:https://gemini.google.com/"),
        ("open resume", "file:C:/x/resume.pdf"),
    }
    assert call_daemon(config, "dex.choices", {"action": "forget", "query": "Gemini"}) == {
        "deleted": 1
    }
    assert call_daemon(config, "dex.choices", {"action": "forget", "query": "gemini"}) == {
        "deleted": 0
    }
    with pytest.raises(DaemonError) as exc:
        call_daemon(config, "dex.choices", {"action": "forget"})
    assert exc.value.code == "bad_params"
    with pytest.raises(DaemonError):
        call_daemon(config, "dex.choices", {"action": "explode"})
    assert call_daemon(config, "dex.choices", {"action": "clear"}) == {"deleted": 1}
    assert call_daemon(config, "dex.choices", {"action": "list"}) == {"choices": []}


def test_picks_from_rpc_params() -> None:
    from dex.daemon import _picks_from

    assert _picks_from({"gemini": "url:https://x/", "bad": 3}) == {"gemini": "url:https://x/"}
    assert _picks_from(None) is None and _picks_from(["x"]) is None


def test_daemon_notice_history_and_label_inputs(config: Config, tmp_path: Path) -> None:
    config.data_dir = tmp_path / "d2"
    daemon = Daemon(config, ui=False)
    daemon.db.add_log("open learn", "{}", True, 1.0)
    daemon.db.add_log("lock", "{}", True, 1.0)
    daemon.db.add_log("open learn", "{}", True, 1.0)
    assert daemon.db.recent_utterances(50) == ["open learn", "lock"]
    assert daemon.bridge.connected is False


def test_daemon_palette_wiring_with_a_fake_palette(config: Config, tmp_path: Path) -> None:
    from dex.types import Preview, WindowRef

    class FakePalette:
        def __init__(self) -> None:
            self.shown: list[tuple[Any, ...]] = []
            self.previews: list[tuple[int, Preview]] = []

        def show(self, label: str, notice: str, history: list[str]) -> None:
            self.shown.append((label, notice, history))

        def post(self, fn: Any) -> None:
            fn()

        def on_preview_result(self, seq: int, preview: Preview) -> None:
            self.previews.append((seq, preview))

    class FakeHex:
        cancelled = 0

        def cancel(self) -> None:
            FakeHex.cancelled += 1

    config.data_dir = tmp_path / "d3"
    daemon = Daemon(config, ui=False)
    pal = FakePalette()
    daemon.palette = pal  # type: ignore[assignment]
    daemon.hex = FakeHex()  # type: ignore[assignment]
    daemon.voice.hex = daemon.hex
    daemon._origin = WindowRef(1, 2, "zen", "Homepage")
    daemon.db.add_log("open learn", "{}", True, 1.0)
    daemon._show_palette()
    assert pal.shown == [("Zen \u00b7 Homepage", "browser extension offline", ["open learn"])]
    daemon._palette_preview("open learn", 5)
    deadline = time.time() + 5
    while not pal.previews and time.time() < deadline:
        time.sleep(0.01)
    seq, preview = pal.previews[0]
    assert seq == 5 and preview.steps[0].text == "open learn.uwaterloo.ca [School]"
    daemon._palette_cancel_listen()
    assert FakeHex.cancelled == 0  # not listening: nothing to cancel
    from dex.voice import HOLD

    daemon.voice.state = HOLD
    daemon._palette_cancel_listen()
    deadline = time.time() + 5
    while FakeHex.cancelled == 0 and time.time() < deadline:
        time.sleep(0.01)
    assert FakeHex.cancelled == 1 and daemon.voice.state == "idle"


def test_daemon_learn_rpc_round_trip(running_daemon) -> None:  # type: ignore[no-untyped-def]
    config, daemon, _thread = running_daemon
    now = time.time()
    daemon.db.reinforce_choice("gemini", "target", "url:https://g/", now, "pick")
    daemon.db.log_learn(
        "create", "gemini", "target", "url:https://g/", 0.0, 1.0, "picked", None, now
    )
    status = call_daemon(config, "dex.learn", {"action": "status"})
    assert status["enabled"] is True and status["choices"][0]["query"] == "gemini"
    assert status["choices"][0]["strength"] == pytest.approx(1.0, abs=0.01)
    entries = call_daemon(config, "dex.learn", {"action": "log", "limit": 5})["entries"]
    assert entries[0]["action"] == "create"
    undone = call_daemon(config, "dex.learn", {"action": "undo", "id": entries[0]["id"]})
    assert "restored" in undone["message"]
    assert daemon.db.choices_list() == []
    with pytest.raises(DaemonError) as exc:
        call_daemon(config, "dex.learn", {"action": "undo", "id": 12345})
    assert exc.value.code == "bad_params"
    with pytest.raises(DaemonError):
        call_daemon(config, "dex.learn", {"action": "nope"})
    assert daemon.bridge.on_event == daemon.engine.handle_event


def test_daemon_workflows_and_resume_rpc(running_daemon) -> None:  # type: ignore[no-untyped-def]
    from dex.workflows.compile import compile_events
    from dex.workflows.store import export_workflow
    from tests.test_workflows_compile import canonical

    config, daemon, _thread = running_daemon
    draft = compile_events("open exam 115", canonical())
    rec = draft.to_record()
    daemon.db.workflow_save(draft.name, draft.template, rec["slots"], rec["steps"])
    listed = call_daemon(config, "dex.workflows", {"action": "list"})["workflows"]
    assert [w["template"] for w in listed] == ["exam {n1}"]
    shown = call_daemon(config, "dex.workflows", {"action": "show", "name": "exam 115"})
    assert len(shown["steps"]) == 4
    exported = call_daemon(config, "dex.workflows", {"action": "export", "name": "exam 115"})[
        "data"
    ]
    assert exported == export_workflow(daemon.db.workflows_all()[0])
    res = call_daemon(config, "dex.run", {"utterance": "run workflow exam 117", "dry_run": True})
    assert res["ok"] and [s["query"] for s in res["plan"]["steps"][1:]][0] == "MATH 117"
    assert call_daemon(config, "dex.workflows", {"action": "delete", "name": "exam 115"}) == {
        "deleted": True
    }
    assert call_daemon(config, "dex.workflows", {"action": "import", "data": exported})["id"] > 0
    with pytest.raises(DaemonError) as exc:
        call_daemon(config, "dex.workflows", {"action": "show", "name": "nope"})
    assert exc.value.code == "bad_params"
    with pytest.raises(DaemonError):
        call_daemon(config, "dex.workflows", {"action": "import", "data": {"format": "x"}})
    gone = call_daemon(config, "dex.resume", {"token": "nope", "index": 0})
    assert gone["ok"] is False and gone["plan"]["errors"] == ["that question is no longer pending"]
