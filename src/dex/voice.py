"""Push-to-talk voice: hold the hotkey to talk, tap it to lock the recording.

`VoiceSession` is a state machine (idle -> starting -> listening_hold | listening_locked ->
transcribing -> idle). Hex, the key-state getter, the clock and the callbacks are injected, so it
is testable without threads or a microphone. There is no permanent polling: the watcher thread
lives only while a dictation is active (polling the key every 25 ms while it is held, sleeping on
an Event with the `max_s` timeout once the recording is locked).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

from dex.adapters.hex_bridge import HexError
from dex.config import VoiceConfig

log = logging.getLogger("dex.voice")

IDLE = "idle"
STARTING = "starting"
HOLD = "listening_hold"
LOCKED = "listening_locked"
TRANSCRIBING = "transcribing"
POLL_S = 0.025
PASTE_WINDOW_S = 5.0
MIN_PASTE_CHARS = 3
HEX_NOT_RUNNING = "Hex isn't running"


class HexLike(Protocol):
    def start(self) -> None: ...

    def stop(self) -> str | None: ...

    def cancel(self) -> None: ...

    def ensure_running(self) -> None: ...


def is_paste_like(previous: str, current: str) -> bool:
    """An empty entry that suddenly holds 3+ characters was filled by a paste, not by typing."""
    return not previous.strip() and len(current.strip()) >= MIN_PASTE_CHARS


def matches_hex_dictation(
    entry_text: str, last: tuple[str, float] | None, window_s: float = PASTE_WINDOW_S
) -> bool:
    """True when Hex's newest dictation is exactly what sits in the entry and is fresh."""
    if last is None:
        return False
    text, age = last
    return text.strip() == entry_text.strip() and bool(text.strip()) and age <= window_s


def _spawn_thread(fn: Callable[[], None]) -> None:
    threading.Thread(target=fn, name="dex-voice", daemon=True).start()


class VoiceSession:
    def __init__(
        self,
        hex_bridge: HexLike,
        config: VoiceConfig,
        hotkey_vk: int | None = None,
        key_down: Callable[[int], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_state: Callable[[str], None] | None = None,
        on_result: Callable[[str | None, str | None], None] | None = None,
        spawn: Callable[[Callable[[], None]], None] = _spawn_thread,
        wake: Any = None,
    ) -> None:
        self.hex = hex_bridge
        self.config = config
        self.vk = hotkey_vk
        self.key_down = key_down
        self.clock = clock
        self.on_state = on_state or (lambda state: None)
        self.on_result = on_result or (lambda text, error: None)
        self.spawn = spawn
        self._wake = wake if wake is not None else threading.Event()
        self._lock = threading.RLock()
        self.state = IDLE
        self.pressed_at = 0.0
        self.released_at: float | None = None
        self.started_at = 0.0
        self._cancelled = False

    @property
    def holds(self) -> bool:
        return self.vk is not None and self.key_down is not None

    @property
    def listening(self) -> bool:
        return self.state in (STARTING, HOLD, LOCKED)

    def _set(self, state: str) -> None:
        self.state = state
        self._wake.set()
        self.on_state(state)

    # ---- inputs
    def press(self) -> str:
        """The voice hotkey went down. Returns what it did (for logging)."""
        with self._lock:
            if self.state == IDLE:
                self.pressed_at = self.clock()
                self.released_at = None
                self._cancelled = False
                self._set(STARTING)
                self.spawn(self._do_start)
                self.spawn(self._watch)
                return "start"
            if self.state == LOCKED:
                self._set(TRANSCRIBING)
                self.spawn(self._do_stop)
                return "stop"
            return "ignored"

    def cancel(self) -> bool:
        """Esc / the palette hotkey while listening: drop the recording."""
        with self._lock:
            if self.state == STARTING:
                self._cancelled = True
                return True
            if self.state in (HOLD, LOCKED):
                self._set(IDLE)
                self.spawn(self._do_cancel)
                return True
            return False

    # ---- workers
    def _do_start(self) -> None:
        try:
            try:
                self.hex.start()
            except HexError as exc:
                if HEX_NOT_RUNNING not in str(exc) or not self.config.auto_start_hex:
                    raise
                log.info("Hex isn't running; starting it")
                self.hex.ensure_running()
                self.hex.start()
        except HexError as exc:
            log.warning("voice: couldn't start dictation: %s", exc)
            with self._lock:
                self._set(IDLE)
            self.on_result(None, str(exc))
            return
        with self._lock:
            if self._cancelled or self.state != STARTING:
                cancelled = True
            else:
                cancelled = False
                self.started_at = self.clock()
                self._set(HOLD if self.holds else LOCKED)
        if cancelled:
            if self.state != IDLE:
                with self._lock:
                    self._set(IDLE)
            self._do_cancel()
            return
        if self.released_at is not None:
            self._on_release()

    def _do_cancel(self) -> None:
        try:
            self.hex.cancel()
        except HexError as exc:
            log.warning("voice: couldn't cancel dictation: %s", exc)

    def _on_release(self) -> None:
        with self._lock:
            if self.state != HOLD or self.released_at is None:
                return
            held_ms = (self.released_at - self.pressed_at) * 1000.0
            if held_ms >= self.config.hold_ms:
                self._set(TRANSCRIBING)
                run = True
            else:
                self._set(LOCKED)
                run = False
        if run:
            self._do_stop()

    def _do_stop(self) -> None:
        with self._lock:
            self.state = TRANSCRIBING
        try:
            text = self.hex.stop()
        except HexError as exc:
            log.warning("voice: transcription failed: %s", exc)
            with self._lock:
                self._set(IDLE)
            self.on_result(None, str(exc))
            return
        with self._lock:
            self._set(IDLE)
        self.on_result(text, None)

    def _stop_and_run(self) -> None:
        with self._lock:
            if self.state not in (HOLD, LOCKED):
                return
            log.info("voice: %ss limit reached; stopping", self.config.max_s)
            self._set(TRANSCRIBING)
        self._do_stop()

    def _watch(self) -> None:
        """Alive only while a dictation is active."""
        while True:
            with self._lock:
                state = self.state
            if state in (IDLE, TRANSCRIBING):
                return
            if state == LOCKED:
                remaining = self.config.max_s - (self.clock() - self.started_at)
                if remaining <= 0:
                    self._stop_and_run()
                    return
                self._wake.wait(remaining)
                self._wake.clear()
                continue
            if self.holds and self.released_at is None:
                assert self.key_down is not None and self.vk is not None
                if not self.key_down(self.vk):
                    self.released_at = self.clock()
                    if state == HOLD:
                        self._on_release()
                    continue
            if state == HOLD and self.clock() - self.started_at > self.config.max_s:
                self._stop_and_run()
                return
            self._wake.wait(POLL_S)
            self._wake.clear()
