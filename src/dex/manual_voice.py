"""Offline push-to-talk adapter, optionally sharing the wake listener's microphone."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path

from dex.adapters.hex_bridge import HexError
from dex.voice_capture import FRAME_BYTES, RATE, microphone
from dex.voice_vad import make_vad


class ManualVoice:
    def __init__(
        self,
        root: Path,
        max_s: float,
        shared: Callable[[], bool] | None = None,
        transcribe: Callable[[bytes], str] | None = None,
    ) -> None:
        self.root = root
        self.limit = max(FRAME_BYTES, int(max_s * RATE * 2))
        self.shared = shared or (lambda: False)
        self.transcribe = transcribe
        self.on_audio: Callable[[bytes], None] | None = None
        self._vad: Callable[[bytes], bool] | None = None
        self._locked_callback: Callable[[str], None] | None = None
        self._pending = bytearray()
        self._heard = False
        self._silence_frames = 0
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
            self._vad = None
            self._locked_callback = None
            self._pending.clear()
            self._heard = False
            self._silence_frames = 0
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
        if chunk and not gap and self.on_audio:
            self.on_audio(chunk)
        if self._locked_callback is not None and self._vad is not None:
            self._pending.extend(chunk)
            while len(self._pending) >= FRAME_BYTES:
                frame = bytes(self._pending[:FRAME_BYTES])
                del self._pending[:FRAME_BYTES]
                try:
                    speech = self._vad(frame)
                except Exception:
                    self._error = "Speech detection failed. Check dex voice setup."
                    failed, self._locked_callback = self._locked_callback, None
                    failed("stop")
                    break
                if speech:
                    if not self._heard:
                        self._heard = True
                        self._locked_callback("speech")
                    self._silence_frames = 0
                elif self._heard:
                    self._silence_frames += 1
                    if self._silence_frames >= 40:
                        callback, self._locked_callback = self._locked_callback, None
                        callback("stop")
                        break

    def lock_recording(self, callback: Callable[[str], None]) -> None:
        with self._lock:
            if not self._active:
                return
            try:
                self._vad = make_vad(self.root)
            except Exception as exc:
                self._error = f"Speech detection failed: {exc}"
                callback("stop")
                return
            self._locked_callback = callback
            # Include any short words spoken while the tap was still held.
            self._pending.extend(self._audio)
            self._append(b"", False)

    def feed(self, chunk: bytes, gap: bool) -> None:
        with self._lock:
            if self._active and self._thread is None:
                self._append(chunk, gap)

    def _finish(self) -> tuple[bytes, str | None, int]:
        with self._lock:
            if not self._active:
                return b"", None, self._generation
            generation = self._generation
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
            audio, error = bytes(self._audio), self._error
            self._audio.clear()
            self._pending.clear()
            self._locked_callback = None
            self._vad = None
            self._event = None
            self._thread = None
            self._finishing = False
            if generation != self._generation:
                return b"", None, generation
            return audio, error, generation

    def stop(self) -> str | None:
        audio, error, generation = self._finish()
        if error:
            raise HexError(error)
        if not audio:
            return None
        try:
            if not self._heard:
                vad = make_vad(self.root)
                frames = range(0, len(audio) - FRAME_BYTES + 1, FRAME_BYTES)
                if not any(vad(audio[pos : pos + FRAME_BYTES]) for pos in frames):
                    return None
            if self.transcribe is None:
                from dex.offline_voice import Whisper

                text = Whisper(self.root).transcribe(audio)
            else:
                text = self.transcribe(audio)
        except Exception as exc:
            raise HexError(f"Voice transcription failed: {exc}") from exc
        with self._lock:
            return text if generation == self._generation else None

    def cancel(self) -> None:
        with self._lock:
            self._generation += 1
        self._finish()
