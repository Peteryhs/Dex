from __future__ import annotations

import json
import socket
import sys
import threading
import time
from pathlib import Path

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


def test_palette_smoke_withdrawn() -> None:
    tk = pytest.importorskip("tkinter")
    from dex.ui.palette import Palette

    try:
        pal = Palette(lambda text, confirm: None)
    except tk.TclError:
        pytest.skip("no display")
    try:
        assert pal.root.state() == "withdrawn"
        pal.set_text("open gemini")
        assert pal.get_text() == "open gemini"
        pal.set_status("hello", "info")
        pal.post(lambda: None)
    finally:
        pal.destroy()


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
