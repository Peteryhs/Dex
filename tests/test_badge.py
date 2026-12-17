from __future__ import annotations

import time
from typing import Any

import pytest

from dex.ui.badge import (
    LISTENING_HOLD,
    LISTENING_LOCKED,
    TRANSCRIBING,
    Badge,
    recording_text,
    truncate,
)


@pytest.fixture
def badge(tk_root: Any, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    shown: list[bool] = []

    def fake_present(self: Badge) -> None:
        self.visible = True  # never deiconify: nothing may appear on the real desktop
        shown.append(True)

    monkeypatch.setattr(Badge, "_present", fake_present)
    b = Badge(tk_root, "Ctrl+Alt+Space")
    b.presented = shown  # type: ignore[attr-defined]
    yield b
    b.destroy()


def pump(root: Any, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        root.update()
        time.sleep(0.005)


def test_texts() -> None:
    assert recording_text("exam 115", 3, "Ctrl+Alt+Space") == (
        'recording "exam 115" \u00b7 3 steps \u00b7 Ctrl+Alt+Space to finish'
    )
    assert "1 step \u00b7" in recording_text("x", 1, "F9")
    assert LISTENING_HOLD == "listening\u2026 release to run"
    assert LISTENING_LOCKED == "listening\u2026 press again to run"
    assert TRANSCRIBING == "transcribing\u2026"
    assert truncate("a  b\nc") == "a b c"
    assert len(truncate("x" * 200)) == 90 and truncate("x" * 200).endswith("\u2026")


def test_listening_states(badge: Badge) -> None:
    badge.set_listening(locked=False)
    assert (badge.mode, badge.text()) == ("listening", LISTENING_HOLD)
    assert badge.dot_color() == badge.colors["fail"] and badge.dot.cget("text") == "\u25cf"
    badge.set_listening(locked=True)
    assert badge.text() == LISTENING_LOCKED
    badge.set_transcribing()
    assert (badge.mode, badge.text()) == ("transcribing", TRANSCRIBING)
    assert badge.dot_color() == badge.colors["info"]
    assert len(badge.presented) == 3  # type: ignore[attr-defined]
    badge.stop_transient()
    assert badge.mode == "idle" and badge.visible is False


def test_flash_is_one_shot_and_disappears(badge: Badge, tk_root: Any) -> None:
    badge.flash("\u2713 opened learn.uwaterloo.ca [School]", "ok", ms=40)
    assert badge.mode == "flash" and badge.text().startswith("\u2713 opened")
    assert badge.dot_color() == badge.colors["ok"]
    pump(tk_root, 0.2)
    assert badge.mode == "idle" and badge.visible is False
    badge.flash("x " * 100, "fail", ms=10_000)
    assert len(badge.text()) == 90 and badge.dot_color() == badge.colors["fail"]
    badge.flash("no speech heard", "warn", ms=10_000)  # replaces the pending timer
    assert badge.text() == "no speech heard" and badge.dot_color() == badge.colors["warn"]
    badge.hide()
    assert badge._job is None and badge.visible is False


def test_recording_text_survives_transient_states(badge: Badge, tk_root: Any) -> None:
    badge.update("exam 115", 0)
    badge.show()
    assert (badge.mode, badge.text()) == (
        "recording",
        'recording "exam 115" \u00b7 0 steps \u00b7 Ctrl+Alt+Space to finish',
    )
    badge.update("exam 115", 4)
    assert "4 steps" in badge.text()
    badge.flash("done", "ok", ms=30)
    badge.update("exam 115", 5)  # an event arrives while the flash shows: text stays the flash
    assert badge.text() == "done"
    pump(tk_root, 0.2)
    assert badge.mode == "recording" and "5 steps" in badge.text() and badge.visible
    badge.set_listening(locked=False)
    badge.stop_transient()
    assert badge.mode == "recording" and "5 steps" in badge.text()
    badge.hide()
    assert badge.mode == "idle" and not badge.visible


def test_the_badge_window_is_a_withdrawn_borderless_topmost_toplevel(badge: Badge) -> None:
    assert badge.window.state() == "withdrawn"
    assert badge.window.overrideredirect() is True
    if badge.window.tk.call("tk", "windowingsystem") != "x11":
        assert bool(badge.window.attributes("-topmost"))
    # On X11 Tk reports what the window manager applied, which is always false
    # for an unmapped window. Verify the actual request separately below.


def test_badge_requests_topmost(tk_root: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import tkinter as tk

    requests = []
    original = tk.Toplevel.attributes

    def spy(window: Any, *args: Any, **kwargs: Any) -> Any:
        requests.append(args)
        return original(window, *args, **kwargs)

    monkeypatch.setattr(tk.Toplevel, "attributes", spy)
    window = Badge(tk_root, "F9")
    try:
        assert ("-topmost", True) in requests
    finally:
        window.destroy()


def test_wake_cue_returns_after_flash_and_hides_on_timeout(badge: Badge) -> None:
    badge.set_awake(True)
    assert badge.mode == "awake" and "Hey Dex" in badge.text()
    badge.flash("Opened", "ok", 10)
    pump(badge.root, 0.06)
    assert badge.mode == "awake"
    badge.set_awake(False)
    assert not badge.visible


def test_short_session_clears_listening_cue_during_result(badge: Badge) -> None:
    badge.set_awake(True)
    badge.flash("volume 25%", "ok", 5000)
    assert "Listening" in badge.dot.cget("text")
    badge.set_awake(False)
    assert "Listening" not in badge.dot.cget("text")
    assert badge.text() == "volume 25%"


def test_transcript_disappears_when_cue_returns(badge: Badge, tk_root: Any) -> None:
    badge.set_awake(True)
    badge.flash("Volume down 5%", ms=30)
    badge.show_transcript("Another  five.")
    assert badge.heard.cget("text") == "“Another five.”"
    pump(tk_root, 0.1)
    assert badge.heard.cget("text") == ""
    assert badge.mode == "awake"


@pytest.mark.parametrize("mode", ["awake", "manual", "transcribing", "flash"])
def test_outside_click_ends_current_session(badge: Badge, mode: str) -> None:
    from unittest.mock import Mock

    if mode == "manual":
        badge.set_listening(True)
    elif mode == "transcribing":
        badge.set_transcribing()
    else:
        badge.set_awake(True)
        if mode == "flash":
            badge.flash("Opened browser")
            badge.show_transcript("Hey Dex, open the browser.")
    badge.on_dismiss = cancel = Mock()
    badge._watch = Mock(clicked_outside=Mock(return_value=True))
    badge._check_click()
    cancel.assert_called_once()
    assert not badge.visible and badge.mode == "idle" and badge.heard.cget("text") == ""
    assert badge._click_job is None and badge._job is None


def test_held_and_injected_clicks_do_not_interrupt(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from dex.adapters import ui_win
    from dex.ui.dismiss import Watcher

    watcher = Watcher.__new__(Watcher)
    watcher._down = set()
    watcher._injected_clicks = ui_win.injected_clicks
    watcher._user32 = Mock()
    monkeypatch.setattr(watcher, "_pointer_outside", lambda: True)
    left = iter([0x8001, 0x8000, 0, 1, 0x8001])
    watcher._user32.GetAsyncKeyState.side_effect = lambda vk: next(left) if vk == 1 else 0
    watcher._clicked()  # The button was already down when the pill appeared.
    assert not watcher.clicked_outside()
    assert not watcher.clicked_outside()
    monkeypatch.setattr(ui_win, "injected_clicks", ui_win.injected_clicks + 1)
    assert not watcher.clicked_outside()
    assert watcher.clicked_outside()
