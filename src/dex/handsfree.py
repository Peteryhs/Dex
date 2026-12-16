"""Opt-in Hey Dex listener. One microphone, one bounded queue, one serial consumer."""

from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from dex.config import VoiceConfig
from dex.nlp.grammar import parse_whole_clause, starts_with_verb
from dex.nlp.itn import normalize, number_fold
from dex.nlp.splitter import split
from dex.offline_voice import RATE, OfflineVoice
from dex.types import RunResult, Step, StepKind
from dex.workflows.words import workflow_words

log = logging.getLogger("dex.handsfree")
FRAME_MS = 30
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2
BLOCK = 4  # 120 ms per audio callback
_END = {"stop listening", "go to sleep", "cancel", "that's all", "that is all", "never mind"}
_LEVEL = re.compile(r"(make that|set it to|actually|another|up|down) (\d{1,3})\s*%?")


def follow_up(text: str, last: Step | None) -> str:
    """Only repeat reversible level adjustments, never arbitrary prior commands."""
    if not last or last.kind != StepKind.SYSTEM:
        return text
    level, _, operation = last.action.partition("_")
    if level not in ("volume", "brightness") or operation not in ("step", "set", "get"):
        return text
    if text.startswith(("turn it up", "turn it down")):
        return text.replace("turn it", level, 1)
    if text in ("again", "a little more", "a bit more") and operation == "step":
        amount = abs(last.value) if text == "again" else 5
        return f"{level} {'up' if last.value > 0 else 'down'} {amount}"
    if match := _LEVEL.fullmatch(re.sub(r" per\s*cent$", "%", number_fold(text))):
        mode, n = match.groups()
        if mode == "another":
            if operation != "step":
                return text
            mode = "up" if last.value > 0 else "down"
        if mode in ("up", "down"):
            return f"{level} {mode} {n}"
        return f"set {level} to {n}"
    return text


class Conversation:
    def __init__(
        self,
        config: VoiceConfig,
        run: Callable[[str], RunResult | None],
        state: Callable[[str], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config, self.run, self.state, self.clock = config, run, state, clock
        self.deadline = 0.0
        self.last: Step | None = None

    @property
    def awake(self) -> bool:
        return bool(self.deadline)

    def sleep(self) -> None:
        if self.awake:
            self.last = None
            self.deadline = 0
            self.state("armed")

    def expire(self) -> None:
        if self.awake and self.clock() >= self.deadline:
            self.sleep()

    def accept(self, transcript: str) -> None:
        """Called only for verified speech, including an empty standalone wake."""
        text = normalize(transcript).casefold()
        if text in _END:
            self.sleep()
            return
        if not self.awake:
            self.deadline = self.clock() + self.config.follow_up_s
            self.state("listening")
        if not text:
            return
        text = re.sub(r"^opened (?=\w)", "open ", text)
        text = re.sub(
            r"^turned (?=(?:the |my )?(?:volume|brightness|screen|up|down))", "turn ", text
        )
        text = re.sub(r"^what is my battery a level$", "what is my battery level", text)
        command = follow_up(text, self.last)
        # Ambient conversation must not become an implicit app launch or web search.
        clauses = split(command, lambda t: parse_whole_clause(t) is not None)
        if not clauses or not all(
            starts_with_verb(c) or parse_whole_clause(c) or workflow_words(c) for c in clauses
        ):
            self.state("unrecognized")
            return
        result = self.run(command)
        if (
            result is None
            or not result.ok
            or result.needs_confirm
            or result.needs_choice
            or not self.config.continuous
            or not result.plan.steps
        ):
            self.sleep()
            return
        self.last = result.plan.steps[-1]
        self.deadline = self.clock() + self.config.follow_up_s


class Segmenter:
    """Keep a short pre-roll. Drop, never execute, overlong or interrupted speech."""

    def __init__(self, max_s: float) -> None:
        self.limit = int(max_s * 1000 / FRAME_MS)
        self.preroll: deque[bytes] = deque(maxlen=8)
        self.frames: list[bytes] = []
        self.quiet = self.voiced = 0
        self.dropping = False

    def feed(self, frame: bytes, speech: bool) -> bytes | None:
        self.quiet = 0 if speech else self.quiet + 1
        if self.dropping:
            self.dropping = self.quiet < 16
            return None
        if not speech and not self.frames:
            self.preroll.append(frame)
            return None
        if not self.frames:
            self.frames.extend(self.preroll)
            self.preroll.clear()
        self.frames.append(frame)
        self.voiced += int(speech)
        if len(self.frames) > self.limit:
            self.frames.clear()
            self.voiced = 0
            self.dropping = True
        elif self.quiet >= 16:
            pcm = b"".join(self.frames) if self.voiced >= 6 else None
            self.frames.clear()
            self.voiced = 0
            return pcm
        return None


def microphone(stop: threading.Event) -> Iterator[tuple[bytes, bool]]:
    import sounddevice as sd

    blocks: queue.Queue[tuple[int, bytes]] = queue.Queue(maxsize=24)
    serial = 0

    def capture(data: Any, count: int, timing: Any, status: Any) -> None:
        nonlocal serial
        serial += 2 if status else 1
        try:
            blocks.put_nowait((serial, bytes(data)))
        except queue.Full:
            pass  # a serial gap discards the incomplete utterance on the consumer

    expected = 1
    with sd.RawInputStream(
        samplerate=RATE,
        channels=1,
        dtype="int16",
        blocksize=BLOCK * FRAME_BYTES // 2,
        callback=capture,
    ) as stream:
        while not stop.is_set():
            try:
                index, chunk = blocks.get(timeout=1)
            except queue.Empty:
                if not stream.active:
                    raise RuntimeError("Microphone disconnected") from None
                continue
            # Never drain stale commands after a slow action or a queue overflow.
            if serial - index >= blocks.maxsize:
                continue
            yield chunk, index != expected
            expected = index + 1


class HandsFree:
    def __init__(
        self,
        root: Path,
        config: VoiceConfig,
        run: Callable[[str], RunResult | None],
        state: Callable[[str], None],
        busy: Callable[[], bool],
    ) -> None:
        self.root, self.config, self.run, self.notify, self.busy = root, config, run, state, busy
        self.status = "off"
        self.error = ""
        self.stop_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.epoch = 0

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.stop_event.clear()
        self.error = ""
        self._state("starting")
        self.thread = threading.Thread(target=self._listen, name="dex-wake", daemon=True)
        self.thread.start()

    def interrupt(self) -> None:
        self.epoch += 1

    def stop(self) -> None:
        self.stop_event.set()
        self.interrupt()

    def _state(self, status: str) -> None:
        if status != "unrecognized":
            self.status = status
        self.notify(status)

    def _listen(self) -> None:
        try:
            import webrtcvad

            model = OfflineVoice(self.root, self.config.speaker_only, self.config.speaker_threshold)
            vad = webrtcvad.Vad(2)
            self.consume(model, lambda data: vad.is_speech(data, RATE), microphone(self.stop_event))
        except Exception as exc:
            log.exception("Hey Dex unavailable")
            self.error = str(exc)
            self._state("error")
        else:
            self._state("paused")

    def consume(
        self,
        model: OfflineVoice,
        is_speech: Callable[[bytes], bool],
        blocks: Iterator[tuple[bytes, bool]],
    ) -> None:
        session = Conversation(self.config, self.run, self._state)
        segments = Segmenter(self.config.max_s)
        epoch = self.epoch
        ready = False
        for chunk, gap in blocks:
            if self.stop_event.is_set():
                break
            if not ready:
                self._state("armed")
                ready = True
            if gap or epoch != self.epoch or self.busy():
                epoch = self.epoch
                session.sleep()
                if not segments.dropping:
                    segments = Segmenter(self.config.max_s)
                    segments.dropping = True
                model.release()
                continue
            if not segments.frames:
                session.expire()
                if not session.awake:
                    model.release()
            for offset in range(0, len(chunk), FRAME_BYTES):
                frame = chunk[offset : offset + FRAME_BYTES]
                pcm = segments.feed(frame, is_speech(frame))
                if pcm is None:
                    continue
                command = model.recognize(pcm, session.awake)
                if self.stop_event.is_set() or self.busy() or epoch != self.epoch:
                    break
                if command is not None:
                    session.accept(command)
