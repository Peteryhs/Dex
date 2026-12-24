from __future__ import annotations

import ctypes
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from dex import handsfree, power_win, voice_capture
from dex.config import VoiceConfig
from dex.handsfree import FRAME_BYTES, HandsFree
from dex.voice_capture import MicrophoneLost

SILENCE = bytes(FRAME_BYTES)


def until(check: Callable[[], bool], timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.002)


class Mic:
    """Fake microphone that records how many streams are open."""

    def __init__(self) -> None:
        self.opens = self.live = 0
        self.failing = False

    def __call__(self, stop: Any) -> Any:
        self.opens += 1
        if self.failing:
            raise MicrophoneLost("lost input")
        self.live += 1
        try:
            while not stop.is_set():
                time.sleep(0.002)
                yield SILENCE, False
        finally:
            self.live -= 1


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    mic = Mic()
    monkeypatch.setattr(handsfree, "microphone", mic)
    monkeypatch.setattr(handsfree, "make_vad", lambda root: lambda _: False)
    monkeypatch.setattr(handsfree, "OfflineVoice", lambda *_: SimpleNamespace(release=lambda: None))
    monkeypatch.setattr(handsfree, "RESUME_DELAY", 0.01)
    monkeypatch.setattr(handsfree, "RETRY_DELAYS", (0.01,))
    listener = HandsFree(tmp_path, VoiceConfig(), Mock(), Mock(), lambda: False)
    yield listener, mic
    listener.stop()
    if listener.thread:
        listener.thread.join(5)
        assert not listener.thread.is_alive()
    assert mic.live == 0


def test_display_off_releases_and_display_on_reopens(rig: Any) -> None:
    listener, mic = rig
    listener.start()
    until(lambda: listener.status == "armed")
    listener.on_power("display_off")
    until(lambda: listener.status == "asleep")
    assert mic.live == 0
    listener.on_power("display_on")
    until(lambda: listener.status == "armed")
    assert mic.opens == 2


def test_background_wake_keeps_microphone_closed(rig: Any) -> None:
    listener, mic = rig
    listener.start()
    until(lambda: listener.status == "armed")
    listener.on_power("display_off")
    listener.on_power("suspend")
    listener.on_power("resume")
    until(lambda: listener.status == "asleep")
    time.sleep(0.05)
    assert mic.live == 0 and mic.opens == 1


def test_suspend_returns_only_after_the_microphone_closed(rig: Any) -> None:
    listener, mic = rig
    listener.start()
    until(lambda: listener.status == "armed")
    listener.on_power("suspend")
    assert mic.live == 0


def test_repeated_sleeps_do_not_use_up_retries(rig: Any) -> None:
    listener, mic = rig
    listener.start()
    for _ in range(6):
        until(lambda: listener.status == "armed")
        listener.on_power("display_off")
        until(lambda: listener.status == "asleep")
        listener.on_power("display_on")
    until(lambda: listener.status == "armed")
    assert mic.opens == 7


def test_recovers_by_itself_after_many_failures(rig: Any) -> None:
    listener, mic = rig
    mic.failing = True
    listener.start()
    until(lambda: mic.opens >= 6)
    assert listener.status == "error" and listener.error == "lost input"
    mic.failing = False
    until(lambda: listener.status == "armed")
    assert listener.error == ""


def test_refused_start_is_retryable(monkeypatch: pytest.MonkeyPatch) -> None:
    stream = Mock(start=Mock(side_effect=OSError("Access is denied")))
    monkeypatch.setitem(sys.modules, "sounddevice", Mock())
    monkeypatch.setattr(voice_capture, "_open_input", lambda *_: stream)
    with pytest.raises(MicrophoneLost, match="Access is denied"):
        next(voice_capture.microphone(threading.Event()))
    stream.close.assert_called_once()


def test_manual_retry_skips_the_wait(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    listener, mic = rig
    monkeypatch.setattr(handsfree, "RETRY_DELAYS", (0.01, 0.01, 60))
    mic.failing = True
    listener.start()
    until(lambda: listener.status == "error")
    mic.failing = False
    listener.start()
    until(lambda: listener.status == "armed")


def test_pause_while_asleep_stays_paused(rig: Any) -> None:
    listener, mic = rig
    listener.start()
    until(lambda: listener.status == "armed")
    listener.on_power("display_off")
    until(lambda: listener.status == "asleep")
    listener.stop()
    until(lambda: listener.status == "paused")
    listener.on_power("display_on")
    time.sleep(0.05)
    assert listener.status == "paused" and mic.opens == 1


def test_decode_notifications() -> None:
    def display(value: int, guid: power_win.GUID = power_win.SESSION_DISPLAY_STATUS) -> str | None:
        data = power_win.SETTING(guid, 4, value)
        return power_win.decode(power_win.PBT_POWERSETTINGCHANGE, ctypes.addressof(data))

    assert [display(v) for v in (0, 1, 2)] == ["display_off", "display_on", "display_on"]
    assert display(0, power_win.GUID()) is None
    assert power_win.decode(power_win.PBT_APMSUSPEND, None) == "suspend"
    assert power_win.decode(power_win.PBT_APMRESUMEAUTOMATIC, None) == "resume"
    assert power_win.decode(power_win.PBT_POWERSETTINGCHANGE, None) is None
    assert power_win.decode(0x000A, None) is None


@pytest.mark.skipif(not power_win.available(), reason="Windows only")
def test_windows_reports_display_state_on_registration() -> None:
    events: list[str] = []
    seen = threading.Event()
    watcher = power_win.PowerWatcher(lambda e: (events.append(e), seen.set()))
    try:
        assert watcher.start()
        assert len(watcher._handles) == 2
        assert seen.wait(3)
        assert events[0] in ("display_on", "display_off")
    finally:
        watcher.stop()
    assert not watcher._handles
