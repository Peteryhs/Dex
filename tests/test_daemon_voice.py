# ruff: noqa: F811
from __future__ import annotations

import time
from typing import Any

import pytest

from dex import install_win
from dex.types import Plan, RunResult, Step, StepKind, StepResult, WindowRef
from dex.ui.tray_menu import TrayStatus
from dex.voice import HOLD, IDLE, LOCKED, STARTING, TRANSCRIBING
from tests.test_ui_daemon import running_daemon  # noqa: F401  (pytest fixture)


class Pal:
    shown = False

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.text = ""

    def post(self, fn: Any) -> None:
        fn()

    def quit(self) -> None:
        return None

    def show(self, *a: Any) -> None:
        self.calls.append(("show",))

    def set_text(self, text: str) -> None:
        self.text = text
        self.calls.append(("set_text", text))

    def get_text(self) -> str:
        return self.text

    def show_result(self, result: RunResult) -> None:
        self.calls.append(("show_result", result.ok))

    def record_result(self, result: RunResult) -> None:
        self.calls.append(("record_result", result.ok))

    def show_error(self, message: str) -> None:
        self.calls.append(("show_error", message))

    def submit(self) -> None:
        self.calls.append(("submit",))


class FakeBadge:
    transcript = ""

    def show_transcript(self, text: str) -> None:
        self.transcript = text

    mode = "idle"

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def flash(self, text: str, level: str = "info", ms: int = 1800) -> None:
        self.calls.append(("flash", text, level, ms))

    def set_awake(self, awake: bool, phase: str = "") -> None:
        self.calls.append(("awake", awake))

    def set_listening(self, locked: bool) -> None:
        self.mode = "listening"
        self.calls.append(("listening", locked))

    def set_transcribing(self) -> None:
        self.mode = "transcribing"
        self.calls.append(("transcribing",))

    def stop_transient(self) -> None:
        self.mode = "idle"
        self.calls.append(("stop",))


def result(ok: bool = True, **kw: Any) -> RunResult:
    plan = Plan("x", "x", [Step(StepKind.APP_OPEN, app="Spotify")], errors=kw.pop("errors", []))
    return RunResult(plan, [StepResult(ok, "opened")] if ok else [], ok, **kw)


def wire(daemon: Any, ran: list[tuple[str, Any]], outcome: Any) -> tuple[Pal, FakeBadge]:
    pal, badge = Pal(), FakeBadge()
    daemon.palette, daemon.badge = pal, badge

    async def fake_run(
        utterance: str, dry_run: bool, confirm: bool, origin: Any = None, picks: Any = None
    ) -> RunResult:
        ran.append((utterance, origin))
        if isinstance(outcome, Exception):
            raise outcome
        return outcome  # type: ignore[no-any-return]

    daemon.run_utterance = fake_run
    return pal, badge


def settle(predicate: Any, seconds: float = 5.0) -> None:
    deadline = time.time() + seconds
    while not predicate() and time.time() < deadline:
        time.sleep(0.01)
    assert predicate()


def test_a_clean_run_shows_the_result_on_the_badge_and_never_the_palette(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    _config, daemon, _thread = running_daemon
    origin = WindowRef(7, 70, "zen", "Page")
    daemon._origin = origin
    ran: list[tuple[str, Any]] = []
    pal, badge = wire(daemon, ran, result())
    daemon._on_voice_result("open spotify", None)
    settle(lambda: badge.calls)
    assert ran == [("open spotify", origin)]  # run with the origin captured on the key press
    assert badge.calls == [("flash", "\u2713 opened Spotify", "ok", 2500)]
    assert badge.transcript == "open spotify"
    assert pal.calls == [("record_result", True)]  # still rate-able from the next summon


@pytest.mark.parametrize(
    "outcome",
    [
        result(False, needs_confirm=True),
        result(False, errors=["didn't understand 'blorp'"]),
        result(False),
    ],
)
def test_runs_that_need_the_user_open_the_palette_with_the_transcript(
    running_daemon, outcome
) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    _config, daemon, _thread = running_daemon
    pal, badge = wire(daemon, [], outcome)
    daemon._on_voice_result("blorp", None)
    settle(lambda: ("show_result", False) in pal.calls)
    assert pal.calls == [("show",), ("set_text", "blorp"), ("show_result", False)]
    assert badge.calls == []


def test_a_workflow_that_asks_a_question_opens_the_palette(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    from dex.types import Choice

    _config, daemon, _thread = running_daemon
    choice = Choice(1, 2, "n1=1", "Which one?", ["a", "b"], "tok")
    pal, badge = wire(daemon, [], RunResult(Plan("x", "x"), [], False, needs_choice=choice))
    daemon._on_voice_result("run workflow exam 117", None)
    settle(lambda: ("show_result", False) in pal.calls)
    assert pal.calls[0] == ("show",) and badge.calls == []


def test_no_speech_errors_and_exceptions(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    _config, daemon, _thread = running_daemon
    pal, badge = wire(daemon, [], RuntimeError("boom"))
    daemon._on_voice_result(None, None)
    assert badge.calls == [("flash", "no speech heard", "warn", 1200)]
    daemon._on_voice_result(None, "Hex isn't running")
    assert badge.calls[-1] == ("flash", "Hex isn't running", "fail", 3000)
    assert pal.calls == []
    daemon._on_voice_result("open spotify", None)  # the run itself raises
    settle(lambda: ("show_error", "boom") in pal.calls)
    assert pal.calls[:2] == [("show",), ("set_text", "open spotify")]


def test_voice_states_drive_the_badge(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    _config, daemon, _thread = running_daemon
    _pal, badge = wire(daemon, [], result())
    for state in (STARTING, HOLD, LOCKED, TRANSCRIBING, IDLE):
        daemon._on_voice_state(state)
    assert badge.calls == [
        ("listening", False), ("listening", False), ("listening", True),
        ("transcribing",), ("stop",),
    ]  # fmt: skip


def test_hex_pastes_are_submitted_only_when_they_are_hexs_latest_dictation(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    _config, daemon, _thread = running_daemon

    class FakeHex:
        available = True
        asked = 0
        latest: tuple[str, float] | None = ("open learn", 1.2)

        def last_dictation(self) -> tuple[str, float] | None:
            FakeHex.asked += 1
            return FakeHex.latest

    pal, _badge = wire(daemon, [], result())
    daemon.hex = FakeHex()
    pal.text = "open learn"
    daemon._palette_paste("open learn")
    settle(lambda: ("submit",) in pal.calls)
    pal.calls.clear()
    FakeHex.latest = ("open spotify", 1.0)  # a manual paste of something else
    daemon._palette_paste("open learn")
    settle(lambda: FakeHex.asked == 2)
    FakeHex.latest = ("open learn", 9.0)  # an old dictation
    daemon._palette_paste("open learn")
    settle(lambda: FakeHex.asked == 3)
    pal.text = "open learn now"  # edited before the check returned
    FakeHex.latest = ("open learn", 1.0)
    daemon._palette_paste("open learn")
    settle(lambda: FakeHex.asked == 4)
    time.sleep(0.1)
    assert pal.calls == []
    daemon.config.voice.submit_hex_paste = False
    daemon._palette_paste("open learn")
    time.sleep(0.1)
    assert FakeHex.asked == 4


def test_the_palette_hotkey_cancels_a_dictation_instead_of_toggling(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    _config, daemon, _thread = running_daemon
    pal, _badge = wire(daemon, [], result())
    posted: list[Any] = []
    pal.post = posted.append  # type: ignore[method-assign]
    cancelled: list[bool] = []
    daemon.voice.cancel = lambda: cancelled.append(True) or True  # type: ignore[method-assign]
    daemon.voice.state = HOLD
    daemon._on_palette_hotkey()
    assert cancelled == [True] and posted == []
    daemon.voice.state = IDLE
    daemon._foreground = lambda: WindowRef(1, 2, "zen", "x")
    daemon._on_palette_hotkey()
    assert len(posted) == 1 and daemon._origin == WindowRef(1, 2, "zen", "x")


def test_the_voice_hotkey_captures_the_origin_before_pressing(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    _config, daemon, _thread = running_daemon
    wire(daemon, [], result())
    order: list[str] = []
    daemon._foreground = lambda: (order.append("origin"), WindowRef(5, 6, "zen", "t"))[1]
    daemon.voice.press = lambda: order.append("press") or "start"  # type: ignore[method-assign]
    daemon._on_voice_hotkey()
    assert order == ["origin", "press"] and daemon._origin == WindowRef(5, 6, "zen", "t")
    daemon.voice.state = LOCKED  # the second press of a locked recording: no new origin
    daemon._foreground = lambda: order.append("again") or None
    daemon._on_voice_hotkey()
    assert order == ["origin", "press", "press"]


def test_tray_status_and_commands(running_daemon, monkeypatch: pytest.MonkeyPatch) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    _config, daemon, _thread = running_daemon
    pal, _badge = wire(daemon, [], result())
    monkeypatch.setattr(install_win, "startup_enabled", lambda *a: True)
    status = daemon._tray_status()
    assert status == TrayStatus(
        extension_connected=False, listening=False, recording=False,
        startup_enabled=True, palette_hotkey="Ctrl+Alt+Space",
    )  # fmt: skip
    daemon.voice.state = LOCKED
    daemon.recorder.active = True
    assert daemon._tray_status().listening and daemon._tray_status().recording
    daemon.recorder.active = False
    daemon.voice.state = IDLE

    daemon._foreground = lambda: WindowRef(1, 2, "zen", "t")
    pressed: list[bool] = []
    daemon.voice.press = lambda: pressed.append(True) or "start"  # type: ignore[method-assign]
    daemon._tray_command("toggle_listening")
    assert pressed == [True] and daemon._origin == WindowRef(1, 2, "zen", "t")

    daemon._tray_command("record_workflow")
    assert pal.calls[-2:] == [("show",), ("set_text", "learn workflow ")]

    toggled: list[bool] = []
    monkeypatch.setattr(install_win, "set_startup", lambda enable, cfg, *a: toggled.append(enable))
    daemon._tray_command("startup")
    assert toggled == [False]  # it was enabled, so the click disables it

    stopped: list[bool] = []
    daemon.request_stop = lambda: stopped.append(True)  # type: ignore[method-assign]
    daemon._tray_command("quit")
    assert stopped == [True]
    daemon._tray_command("something unknown")  # ignored


def test_handsfree_serial_execution_tracks_focus_and_respects_busy_ui(
    running_daemon: Any,
) -> None:
    from tests.fakes import FakeSystem, FakeUi

    _cfg, daemon, _thread = running_daemon
    pal, badge = wire(daemon, [], result())
    system = FakeSystem()
    daemon.engine.system = system
    ui = FakeUi()
    daemon.engine.ui = ui
    windows = iter((WindowRef(1, 12, "one", "One"), WindowRef(2, 13, "two", "Two")))
    daemon._foreground = lambda: next(windows)
    assert daemon.status()["wake"]["state"] == "off" and daemon.wake.thread is None
    assert daemon._handsfree_run("check battery").ok
    assert daemon._handsfree_run("scroll down").ok
    assert system.calls == [("battery",)]
    assert ("focus", 2) in ui.calls
    assert all(c[0] == "flash" for c in badge.calls)
    assert all(c[0] != "show" for c in pal.calls)
    pal.shown = True
    assert daemon._handsfree_run("check battery") is None
    assert system.calls == [("battery",)]


def test_handsfree_hotkey_interrupts_and_tray_can_pause(running_daemon: Any) -> None:
    _cfg, daemon, _thread = running_daemon
    pal, badge = wire(daemon, [], result())
    daemon.config.voice.wake_enabled = True
    daemon.wake.status = "listening"
    old_epoch = daemon.wake.epoch
    daemon._on_palette_hotkey()
    assert daemon.wake.epoch > old_epoch and not pal.calls
    assert badge.calls == [("awake", False)]
    daemon._tray_command("toggle_wake")
    assert daemon.wake.stop_event.is_set()


def test_stalled_worker_and_late_ui_events_cannot_revive_wake(
    running_daemon: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    _cfg, daemon, _thread = running_daemon
    pal, badge = wire(daemon, [], result())
    root = Mock()
    monkeypatch.setattr(pal, "root", root, raising=False)
    callbacks: list[Any] = []
    monkeypatch.setattr(pal, "post", callbacks.append)
    daemon.wake._state("listening")
    daemon.wake.interrupt()
    for fn in callbacks:
        fn()
    assert not any(c == ("awake", True) for c in badge.calls)
    callbacks.clear()
    daemon.wake._state("listening")
    callbacks.pop()()
    assert badge.calls[-1] == ("awake", True)
    daemon.wake.valid_until = time.monotonic() - 1
    watchdog = root.after.call_args.args[1]
    watchdog()
    callbacks.pop()()
    assert daemon.wake.status == "armed" and badge.calls[-1] == ("awake", False)


def test_followup_shows_actual_words_and_respects_privacy(running_daemon: Any) -> None:
    cfg, daemon, _thread = running_daemon
    _, badge = wire(daemon, [], result())
    daemon._voice_finished("volume down 5", result(), "Another five.")
    assert badge.transcript == "Another five."
    cfg.voice.show_transcript = False
    badge.transcript = ""
    daemon._voice_finished("open spotify", result())
    assert badge.transcript == ""
