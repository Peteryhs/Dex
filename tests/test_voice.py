from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from dex.adapters.hex_bridge import HexBridge, HexError
from dex.config import VoiceConfig, parse_config
from dex.voice import (
    HOLD,
    IDLE,
    LOCKED,
    STARTING,
    TRANSCRIBING,
    VoiceSession,
    is_paste_like,
    matches_hex_dictation,
)


class World:
    """Fake clock + key state; scheduled hooks fire as the clock advances."""

    def __init__(self) -> None:
        self.now = 0.0
        self.key = False
        self.hooks: list[tuple[float, Callable[[], None]]] = []

    def at(self, t: float, fn: Callable[[], None]) -> None:
        self.hooks.append((t, fn))

    def advance(self, dt: float) -> None:
        self.now += dt
        due = sorted((h for h in self.hooks if h[0] <= self.now), key=lambda h: h[0])
        self.hooks = [h for h in self.hooks if h[0] > self.now]
        for _t, fn in due:
            fn()


class FakeWake:
    def __init__(self, world: World) -> None:
        self.world = world
        self.flag = False

    def set(self) -> None:
        self.flag = True

    def clear(self) -> None:
        self.flag = False

    def wait(self, timeout: float) -> bool:
        if self.flag:
            return True
        self.world.advance(min(timeout, 100.0))
        return self.flag


class FakeHex:
    def __init__(self, world: World) -> None:
        self.world = world
        self.calls: list[str] = []
        self.start_errors: list[Exception] = []
        self.ensure_error: Exception | None = None
        self.stop_text: str | None = "open learn"
        self.stop_error: Exception | None = None
        self.start_cost = 0.0

    def start(self) -> None:
        self.calls.append("start")
        self.world.advance(self.start_cost)
        if self.start_errors:
            raise self.start_errors.pop(0)

    def ensure_running(self) -> None:
        self.calls.append("ensure_running")
        if self.ensure_error:
            raise self.ensure_error

    def stop(self) -> str | None:
        self.calls.append("stop")
        if self.stop_error:
            raise self.stop_error
        return self.stop_text

    def cancel(self) -> None:
        self.calls.append("cancel")


class Rig:
    def __init__(self, holds: bool = True, **cfg: Any) -> None:
        self.world = World()
        self.hex = FakeHex(self.world)
        self.states: list[str] = []
        self.results: list[tuple[str | None, str | None]] = []
        self.tasks: list[Callable[[], None]] = []
        self.session = VoiceSession(
            self.hex,
            VoiceConfig(**cfg),
            hotkey_vk=0x44 if holds else None,
            key_down=(lambda vk: self.world.key) if holds else None,
            clock=lambda: self.world.now,
            on_state=self.states.append,
            on_result=lambda text, error: self.results.append((text, error)),
            spawn=self.tasks.append,
            wake=FakeWake(self.world),
        )

    def run_all(self) -> None:
        while self.tasks:
            self.tasks.pop(0)()

    def press(self, at: float | None = None) -> str:
        if at is not None:
            self.world.now = at
        self.world.key = True
        return self.session.press()


def test_holding_past_hold_ms_stops_and_runs_on_release() -> None:
    rig = Rig()
    assert rig.press() == "start"
    rig.world.at(0.6, lambda: setattr(rig.world, "key", False))
    rig.run_all()
    assert rig.hex.calls == ["start", "stop"]
    assert rig.results == [("open learn", None)]
    assert rig.states == [STARTING, HOLD, TRANSCRIBING, IDLE]
    assert rig.session.state == IDLE


def test_a_tap_locks_and_the_next_press_stops_and_runs() -> None:
    rig = Rig()
    rig.press()
    rig.world.at(0.1, lambda: setattr(rig.world, "key", False))
    rig.world.at(3.0, lambda: rig.session.press())  # second press while locked
    rig.run_all()
    assert rig.states == [STARTING, HOLD, LOCKED, TRANSCRIBING, IDLE]
    assert rig.hex.calls == ["start", "stop"] and rig.results == [("open learn", None)]


def test_release_exactly_at_the_threshold_counts_as_a_hold() -> None:
    rig = Rig(hold_ms=350)
    rig.press()
    rig.world.at(0.35, lambda: setattr(rig.world, "key", False))
    rig.run_all()
    assert rig.hex.calls == ["start", "stop"]
    rig2 = Rig(hold_ms=350)
    rig2.press()
    rig2.world.at(0.3, lambda: setattr(rig2.world, "key", False))
    rig2.world.at(1.0, lambda: rig2.session.cancel())
    rig2.run_all()
    assert LOCKED in rig2.states and rig2.hex.calls == ["start", "cancel"]


def test_release_during_a_slow_start_is_judged_by_when_the_key_went_up() -> None:
    rig = Rig()
    rig.hex.start_cost = 0.5  # hex.start() is slow; the key is released after 0.1 s
    rig.press()
    rig.world.at(0.1, lambda: setattr(rig.world, "key", False))
    start_task, watch_task = rig.tasks[0], rig.tasks[1]
    rig.tasks.clear()
    rig.world.at(0.3, start_task)  # start finishes (and advances the clock) after the release
    rig.world.at(5.0, lambda: rig.session.press())
    watch_task()
    rig.run_all()
    assert rig.states[:3] == [STARTING, HOLD, LOCKED]  # a tap, not a 0.5 s hold
    assert rig.hex.calls == ["start", "stop"] and rig.results == [("open learn", None)]


def test_max_s_stops_a_held_recording() -> None:
    rig = Rig(max_s=45)
    rig.press()
    rig.run_all()  # the key is never released
    assert rig.hex.calls == ["start", "stop"] and rig.results == [("open learn", None)]
    assert rig.world.now == pytest.approx(45.0, abs=0.1)


def test_max_s_stops_a_locked_recording_without_polling() -> None:
    rig = Rig(max_s=45)
    rig.press()
    waits: list[float] = []
    original = rig.session._wake.wait

    def spy(timeout: float) -> bool:
        waits.append(timeout)
        return original(timeout)

    rig.session._wake.wait = spy  # type: ignore[method-assign]
    rig.world.at(0.1, lambda: setattr(rig.world, "key", False))
    rig.world.at(0.2, lambda: rig.session._voice_activity("speech"))
    rig.run_all()
    assert rig.hex.calls == ["start", "stop"]
    locked_waits = [w for w in waits if w > 1]
    assert any(w > 30 for w in locked_waits)
    assert len([w for w in waits if w <= 0.025]) < 10  # polled only until the release


def test_cancel_while_holding_and_while_locked() -> None:
    rig = Rig()
    rig.press()
    rig.world.at(0.2, lambda: rig.session.cancel())
    rig.run_all()
    assert rig.hex.calls == ["start", "cancel"] and rig.results == []
    assert rig.states == [STARTING, HOLD, IDLE]
    rig = Rig()
    rig.press()
    rig.world.at(0.1, lambda: setattr(rig.world, "key", False))
    rig.world.at(4.0, lambda: rig.session.cancel())
    rig.run_all()
    assert rig.hex.calls == ["start", "cancel"] and rig.results == []
    assert rig.states[-2:] == [LOCKED, IDLE]


def test_cancel_before_the_recording_has_started() -> None:
    rig = Rig()
    rig.press()
    assert rig.session.cancel() is True
    rig.run_all()
    assert rig.hex.calls == ["start", "cancel"] and rig.session.state == IDLE
    assert rig.results == []
    assert rig.session.cancel() is False  # nothing to cancel any more


def test_cannot_cancel_while_transcribing() -> None:
    rig = Rig()
    rig.press()
    rig.world.at(0.6, lambda: setattr(rig.world, "key", False))
    rig.world.at(0.7, lambda: assert_no_cancel(rig))
    rig.run_all()
    assert "cancel" not in rig.hex.calls


def assert_no_cancel(rig: Rig) -> None:
    rig.session.state = TRANSCRIBING
    assert rig.session.cancel() is False
    rig.session.state = HOLD


def test_hex_not_running_is_started_once_and_retried() -> None:
    rig = Rig()
    rig.hex.start_errors = [HexError("Hex isn't running")]
    rig.press()
    rig.world.at(0.6, lambda: setattr(rig.world, "key", False))
    rig.run_all()
    assert rig.hex.calls == ["start", "ensure_running", "start", "stop"]
    assert rig.results == [("open learn", None)]


def test_hex_that_stays_down_reports_the_error() -> None:
    rig = Rig()
    rig.hex.start_errors = [HexError("Hex isn't running"), HexError("Hex isn't running")]
    rig.press()
    rig.run_all()
    assert rig.hex.calls == ["start", "ensure_running", "start"]
    assert rig.results == [(None, "Hex isn't running")] and rig.session.state == IDLE
    rig = Rig()
    rig.hex.start_errors = [HexError("Hex isn't running")]
    rig.hex.ensure_error = HexError("couldn't run hex")
    rig.press()
    rig.run_all()
    assert rig.results == [(None, "couldn't run hex")]


def test_auto_start_can_be_turned_off_and_other_errors_do_not_retry() -> None:
    rig = Rig(auto_start_hex=False)
    rig.hex.start_errors = [HexError("Hex isn't running")]
    rig.press()
    rig.run_all()
    assert rig.hex.calls == ["start"] and rig.results == [(None, "Hex isn't running")]
    rig = Rig()
    rig.hex.start_errors = [HexError("microphone busy")]
    rig.press()
    rig.run_all()
    assert rig.hex.calls == ["start"] and rig.results == [(None, "microphone busy")]


def test_presses_while_busy_are_ignored() -> None:
    rig = Rig()
    assert rig.press() == "start"
    assert rig.session.press() == "ignored"  # starting
    rig.tasks[0]()  # start completes -> holding
    assert rig.session.state == HOLD and rig.session.press() == "ignored"
    rig.world.key = False
    rig.session.state = TRANSCRIBING
    assert rig.session.press() == "ignored"
    assert rig.hex.calls == ["start"]


def test_no_speech_and_transcription_failure() -> None:
    rig = Rig()
    rig.hex.stop_text = None
    rig.press()
    rig.world.at(0.6, lambda: setattr(rig.world, "key", False))
    rig.run_all()
    assert rig.results == [(None, None)] and rig.session.state == IDLE
    rig = Rig()
    rig.hex.stop_error = HexError("transcription failed")
    rig.press()
    rig.world.at(0.6, lambda: setattr(rig.world, "key", False))
    rig.run_all()
    assert rig.results == [(None, "transcription failed")] and rig.session.state == IDLE
    assert rig.session.press() == "start"  # usable again


def test_without_key_state_support_it_is_toggle_only() -> None:
    rig = Rig(holds=False)
    assert not rig.session.holds
    rig.press()
    rig.world.at(2.0, lambda: rig.session.press())
    rig.run_all()
    assert rig.states == [STARTING, LOCKED, TRANSCRIBING, IDLE]
    assert rig.hex.calls == ["start", "stop"]


def test_voice_config_defaults_and_parsing(tmp_path: Path) -> None:
    default = parse_config({}, env={"DEX_DATA_DIR": str(tmp_path)}).voice
    assert (default.hold_ms, default.max_s) == (350, 45)
    assert default.submit_hex_paste is True and default.auto_start_hex is True
    cfg = parse_config(
        {
            "voice": {
                "hold_ms": 200,
                "max_s": 10,
                "submit_hex_paste": False,
                "auto_start_hex": False,
            }
        },
        env={"DEX_DATA_DIR": str(tmp_path)},
    ).voice
    assert (cfg.hold_ms, cfg.max_s, cfg.submit_hex_paste, cfg.auto_start_hex) == (
        200, 10, False, False,
    )  # fmt: skip


# ---- Hex's own paste
@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        ("", "open learn", True), ("", "abc", True), ("   ", "hello there", True),
        ("", "ab", False), ("", "", False), ("o", "open", False), ("open", "open learn", False),
        ("x", "", False),
    ],
)  # fmt: skip
def test_paste_like_changes(before: str, after: str, expected: bool) -> None:
    assert is_paste_like(before, after) is expected


def test_only_a_fresh_identical_dictation_is_submitted() -> None:
    assert matches_hex_dictation("open learn", ("open learn", 2.0))
    assert matches_hex_dictation("  open learn ", (" open learn", 0.0))
    assert matches_hex_dictation("open learn", ("open learn", 5.0))
    assert not matches_hex_dictation("open learn", ("open learn", 5.1))  # too old
    assert not matches_hex_dictation("open learn", ("open spotify", 1.0))  # a manual paste
    assert not matches_hex_dictation("open learn", None)
    assert not matches_hex_dictation("   ", ("   ", 1.0))


def fake_hex_command(tmp_path: Path) -> list[str]:
    script = tmp_path / "fakehex.py"
    script.write_text(
        "import os, sys\n"
        "sys.stdout.write(os.environ.get('FAKE_OUT', ''))\n"
        "open(os.environ['FAKE_LOG'], 'a').write(' '.join(sys.argv[1:]) + chr(10))\n"
        "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n",
        encoding="utf-8",
    )
    return [sys.executable, str(script)]


def entries(text: str, kind: str = "dictation", stamp_ms: int = 998_000) -> str:
    return json.dumps(
        {"entries": [{"id": "1", "timestamp_ms": stamp_ms, "application": "python", "kind": kind,
                      "final_text": text}]}
    )  # fmt: skip


def test_last_dictation_parses_hex_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.txt"))
    bridge = HexBridge(fake_hex_command(tmp_path))
    now = lambda: 1000.0  # noqa: E731
    monkeypatch.setenv("FAKE_OUT", entries("open learn"))
    assert bridge.last_dictation(now) == ("open learn", pytest.approx(2.0))
    assert (tmp_path / "log.txt").read_text().strip() == "history --limit 1 --json"
    monkeypatch.setenv("FAKE_OUT", entries("x", kind="record"))
    assert bridge.last_dictation(now) is None
    monkeypatch.setenv("FAKE_OUT", entries("x", stamp_ms=2_000_000))
    assert bridge.last_dictation(now) == ("x", 0.0)  # a future timestamp is not negative
    for bad in (
        '{"entries": []}',
        "{}",
        "not json",
        "[]",
        '{"entries": [{"kind": "dictation"}]}',
        "",
    ):
        monkeypatch.setenv("FAKE_OUT", bad)
        assert bridge.last_dictation(now) is None, bad
    monkeypatch.setenv("FAKE_OUT", entries("open learn"))
    monkeypatch.setenv("FAKE_EXIT", "3")
    assert bridge.last_dictation(now) is None
    assert HexBridge([]).last_dictation() is None


def test_ensure_running_runs_hex_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    log = tmp_path / "log.txt"
    monkeypatch.setenv("FAKE_LOG", str(log))
    bridge = HexBridge(fake_hex_command(tmp_path))
    bridge.ensure_running()
    assert log.read_text().strip() == "start"
    monkeypatch.setenv("FAKE_EXIT", "1")
    with pytest.raises(HexError):
        bridge.ensure_running()


def test_locked_initial_silence_cancels_without_result() -> None:
    rig = Rig(holds=False)
    rig.hex.lock_recording = lambda callback: None  # type: ignore[attr-defined]
    rig.press()
    rig.run_all()
    assert rig.hex.calls == ["start", "cancel"]
    assert rig.results == []
    assert rig.world.now == pytest.approx(5.0)


def test_cancel_during_transcription_discards_result() -> None:
    import threading

    rig = Rig(holds=False)
    rig.session.state = TRANSCRIBING
    entered = threading.Event()
    finish = threading.Event()

    def stop() -> str:
        entered.set()
        assert finish.wait(2)
        return "stale text"

    rig.hex.stop = stop  # type: ignore[method-assign]
    worker = threading.Thread(target=rig.session._do_stop, args=(rig.session._generation,))
    worker.start()
    assert entered.wait(2)
    assert rig.session.cancel()
    finish.set()
    worker.join(2)
    assert rig.results == []
    assert rig.session.state == IDLE
