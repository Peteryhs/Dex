"""Offline push-to-talk adapter, optionally sharing the wake listener's microphone."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from dex.adapters.hex_bridge import HexError
from dex.voice_capture import FRAME_BYTES, RATE, microphone
from dex.voice_vad import make_vad


class ManualVoice:
    def __init__(self, root: Path, max_s: float, shared: Callable[[], bool] | None = None) -> None:
        self.root = root
        self.limit = max(FRAME_BYTES, int(max_s * RATE * 2))
        self.shared = shared or (lambda: False)
        self._lock = threading.RLock()
        self._active = False
        self._finishing = False
        self._generation = 0
        self._audio = bytearray()
        self._error: str | None = None
        self._event: threading.Event | None = None
        self._thread: threading.Thread | None = None

    def ensure_running(self) -> None:
        pass

    def start(self) -> None:
        try:
            shared = self.shared()
        except Exception as exc:
            raise HexError(f"Could not check microphone: {exc}") from exc
        with self._lock:
            if self._active or self._finishing or self._thread is not None:
                raise HexError("Voice recording already active")
            self._generation += 1
            generation = self._generation
            self._audio = bytearray()
            self._error = None
            self._active = True
            if not shared:
                event = threading.Event()
                self._event = event
                self._thread = threading.Thread(
                    target=self._capture,
                    args=(event, generation),
                    name="dex-manual-mic",
                    daemon=True,
                )
                self._thread.start()

    def _capture(self, event: threading.Event, generation: int) -> None:
        try:
            for chunk, gap in microphone(event):
                with self._lock:
                    if generation != self._generation or not self._active:
                        break
                    self._append(chunk, gap)
        except Exception as exc:
            with self._lock:
                if generation == self._generation and self._active:
                    self._error = f"Microphone failed: {exc}"

    def _append(self, chunk: bytes, gap: bool) -> None:
        if gap:
            self._error = "Microphone audio was interrupted"
        if len(self._audio) + len(chunk) > self.limit + FRAME_BYTES * 4:
            self._error = "Voice recording exceeded its time limit"
            return
        self._audio.extend(chunk)

    def feed(self, chunk: bytes, gap: bool) -> None:
        with self._lock:
            if self._active and self._thread is None:
                self._append(chunk, gap)

    def _finish(self) -> tuple[bytes, str | None, int]:
        with self._lock:
            if not self._active:
                return b"", None, self._generation
            self._active = False
            self._finishing = True
            event, thread = self._event, self._thread
            if event:
                event.set()
        if thread:
            thread.join(timeout=3)
            if thread.is_alive():
                with self._lock:
                    self._error = "Microphone did not close in time"
        with self._lock:
            audio, error, generation = bytes(self._audio), self._error, self._generation
            self._audio.clear()
            self._event = None
            self._thread = None
            self._finishing = False
            return audio, error, generation

    def stop(self) -> str | None:
        audio, error, generation = self._finish()
        if error:
            raise HexError(error)
        if not audio:
            return None
        try:
            vad = make_vad(self.root)
            speech = False
            for pos in range(0, len(audio) - FRAME_BYTES + 1, FRAME_BYTES):
                speech = vad(audio[pos : pos + FRAME_BYTES]) or speech
            if not speech:
                return None
            from dex.offline_voice import Whisper

            text = Whisper(self.root).transcribe(audio)
        except Exception as exc:
            raise HexError(f"Voice transcription failed: {exc}") from exc
        with self._lock:
            return text if generation == self._generation else None

    def cancel(self) -> None:
        with self._lock:
            self._generation += 1
        self._finish()
