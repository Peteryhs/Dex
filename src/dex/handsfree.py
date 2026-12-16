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
_END = {
    "stop listening",
    "go to sleep",
    "cancel",
    "that's all",
    "that is all",
    "never mind",
    "nevermind",
    "i'm done",
    "i am done",
    "that's it",
    "that is it",
    "thanks dex",
    "thank you dex",
}
_RESTORE = {"undo", "undo that", "undo it", "put it back", "put that back", "restore it"}
_LEVEL = re.compile(
    r"(?:actually[ ,]+|no[ ,]+)?(make (?:that|it)|set (?:it|that) to|actually|another|up|down)"
    r" (\d{1,3}\s*%?|half|maximum|minimum)"
)
_STEP = re.compile(r"(?:(a little|a bit|\d{1,3}\s*%?) )?(higher|lower|more|less)")
_QUERY = re.compile(r"(?:what(?:'s| is) it(?: (?:at|set to))?(?: now)?|check (?:it|that))")
_SAME = re.compile(r"(?:do )?(?:the )?same (?:for|with) (?:the )?(volume|brightness)")


# Common spellings from the bundled English transducer. Only correct whole names
# in launch requests. Dictation, searches, file names and click labels stay literal.
_APP_NAMES = {
    "spottify": "spotify",
    "spot if i": "spotify",
    "note pad": "notepad",
    "noteped": "notepad",
    "note pedd": "notepad",
    "note pair": "notepad",
    "you tube": "youtube",
}


def _spoken_apps(text: str) -> str:
    launch = re.fullmatch(r"(open|launch|start) (.+)", text)
    if not launch:
        return text
    names = re.split(r" and |, ", launch[2])
    if not all(name in _APP_NAMES or name in _APP_NAMES.values() for name in names):
        return text
    return launch[1] + " " + " and ".join(_APP_NAMES.get(n, n) for n in names)


def _command_clauses(command: str) -> list[str]:
    """Clauses of `command` when every one is a command, otherwise an empty list."""
    clauses = split(command, lambda t: parse_whole_clause(t) is not None)
    if clauses and all(
        starts_with_verb(c) or parse_whole_clause(c) or workflow_words(c) for c in clauses
    ):
        return clauses
    return []


def follow_up(text: str, last: Step | None) -> str:
    """Bind short corrections to just the last volume or brightness command."""
    if not last or last.kind != StepKind.SYSTEM:
        return text
    level, _, operation = last.action.partition("_")
    if level not in ("volume", "brightness") or operation not in ("step", "set", "get"):
        return text
    if text.startswith(("turn it up", "turn it down")):
        return text.replace("turn it", level, 1)
    if _QUERY.fullmatch(text):
        return f"check {level}"
    if m := re.fullmatch(r"(?:and|what about|how about) (?:the )?(brightness|volume)", text):
        return f"check {m[1]}"
    if m := _SAME.fullmatch(text):
        if operation == "set":
            return f"set {m[1]} to {last.value}"
        level = m[1]
        if operation == "get":
            return f"check {level}"
        text = "again"
    if text == "again" and operation == "step":
        return f"{level} {'up' if last.value > 0 else 'down'} {abs(last.value)}"
    numeric = re.sub(r" per\s*cent$", "%", number_fold(text))
    if m := _STEP.fullmatch(numeric):
        amount, direction = m.groups()
        up = direction in ("higher", "more")
        if direction in ("more", "less") and operation == "step" and last.value < 0:
            up = not up
        if not amount or amount.startswith("a "):
            amount = "5"
        return f"{level} {'up' if up else 'down'} {amount}"
    if match := _LEVEL.fullmatch(numeric):
        mode, n = match.groups()
        if mode == "another":
            if operation != "step":
                return text
            mode = "up" if last.value > 0 else "down"
        if mode in ("up", "down"):
            if not n[0].isdigit():
                return text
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
        self.restore: str | None = None
        # True when the wake phrase was heard while the command was still being spoken.
        self.provisional = False

    @property
    def awake(self) -> bool:
        return bool(self.deadline)

    def wake(self) -> None:
        """The keyword spotter matched mid-sentence: show listening before the command ends."""
        if not self.awake:
            self.provisional = True
            self.deadline = self.clock() + self.config.follow_up_s
            self.state("listening")

    def sleep(self) -> None:
        if self.awake:
            self.last = None
            self.restore = None
            self.provisional = False
            self.deadline = 0
            self.state("armed")

    def expire(self) -> None:
        if self.awake and self.clock() >= self.deadline:
            self.sleep()

    def accept(self, transcript: str) -> None:
        """Called only for verified speech, including an empty standalone wake."""
        log.info("heard %r", transcript)
        text = normalize(transcript).casefold().replace("’", "'")
        if text in _END:
            self.sleep()
            return
        if not text:
            if not self.awake:
                self.deadline = self.clock() + self.config.follow_up_s
                self.state("listening")
            return
        text = re.sub(r"^opened (?=\w)", "open ", text)
        text = re.sub(
            r"^turned (?=(?:the |my )?(?:volume|brightness|screen|up|down))", "turn ", text
        )
        text = re.sub(r"^now (?=(?:open|show me|go to) )", "", text)
        text = re.sub(r"^(?:i want to see|i'd like to see|can i see) ", "show me ", text)
        text = _spoken_apps(text)
        text = re.sub(r"^what is my battery a ?level$", "what is my battery level", text)
        text = re.sub(r"^(what(?:'s| is) the date) to day$", r"\1 today", text)
        restoring = text in _RESTORE
        if restoring and not self.restore:
            # Never let an ambiguous voice undo fall through to Ctrl+Z in an unrelated app.
            if self.awake:
                self.state("nothing_to_restore")
            return
        command = self.restore if restoring and self.restore else follow_up(text, self.last)
        # Ambient conversation must not become an implicit app launch or web search.
        clauses = _command_clauses(command)
        if not clauses and self.provisional and not restoring:
            # The keyword spotter matched, so the name is in the words; the recogniser may
            # have spelled it differently. Drop leading words until a command appears.
            words = command.split()
            for count in range(1, min(len(words), 5)):
                candidate = " ".join(words[count:])
                if clauses := _command_clauses(candidate):
                    command = normalize(candidate)
                    break
        if not clauses:
            log.info("ignored %r: no command verb", text)
            if self.provisional:
                # A keyword hit that turned out not to be a command: no follow-up window.
                self.sleep()
            if self.awake:
                self.state("unrecognized")
            return
        self.provisional = False
        # An incidental “hey decks of cards” must not enable subsequent ambient commands.
        if not self.awake:
            self.deadline = self.clock() + self.config.follow_up_s
            self.state("listening")
        result = self.run(command)
        if (
            result is not None
            and self.config.continuous
            and len(result.plan.steps) == 1
            and len(result.results) == 1
            and result.results[0].ambiguous_click
        ):
            # Require a new explicit click. Never replay a prefix or hold stale element IDs.
            self.restore = self.last = None
            self.deadline = self.clock() + self.config.follow_up_s
            return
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
        step = result.plan.steps[-1]
        level, _, operation = step.action.partition("_")
        # A read-back of the same level keeps the previous change available for undo.
        reading = (
            self.last is not None
            and len(result.plan.steps) == 1
            and step.kind == StepKind.SYSTEM
            and operation == "get"
            and self.last.action.startswith(level + "_")
        )
        if not reading:
            self.last = step
            self.restore = None
            if (
                not restoring
                and len(result.plan.steps) == 1
                and len(result.results) == 1
                and step.kind == StepKind.SYSTEM
                and level in ("volume", "brightness")
                and operation in ("step", "set")
            ):
                before = result.results[0].previous_level
                if before is not None and 0 <= before <= 100:
                    self.restore = f"set {level} to {before}"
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


def _input_candidates(sd: Any) -> list[int | None]:
    """Default input first, then other input devices, useful ones first."""
    out: list[int | None] = [None]
    try:
        devices = list(sd.query_devices())
        host_apis = list(sd.query_hostapis())
    except Exception:
        return out
    inputs = [
        i
        for i, d in enumerate(devices)
        if d.get("max_input_channels", 0) > 0
        and "wdm-ks" not in str(host_apis[d.get("hostapi", 0)]["name"]).lower()
    ]
    default = getattr(getattr(sd, "default", None), "device", None)
    hostapi = None
    try:
        if default is not None and default[0] is not None and int(default[0]) >= 0:
            hostapi = devices[int(default[0])].get("hostapi")
    except (IndexError, TypeError, ValueError):
        pass

    def rank(i: int) -> tuple[int, int, int]:
        device = devices[i]
        name = str(device.get("name", "")).lower()
        built_in = any(word in name for word in ("microphone", "internal", "array"))
        return (device.get("hostapi") != hostapi, not built_in, i)

    out.extend(sorted(inputs, key=rank))
    return out


def _device_label(sd: Any, device: int | None) -> str:
    try:
        index = sd.default.device[0] if device is None else device
        info = sd.query_devices(index)
        api = sd.query_hostapis(info["hostapi"])["name"]
        return f"{info['name']} [{api}]"
    except Exception:
        return "the default input" if device is None else f"device {device}"


def _open_input(sd: Any, callback: Callable[..., None]) -> Any:
    """Open the default input, retrying briefly, then fall back to another device.

    A sleeping Bluetooth headset can be the Windows default input and refuse to open
    until its link wakes up; a disconnected one never opens. Either way the listener
    should still start on a working microphone.
    """
    errors: list[str] = []
    candidates = _input_candidates(sd)
    for device in candidates:
        for attempt in range(3 if device is None else 1):
            try:
                stream = sd.RawInputStream(
                    samplerate=RATE,
                    channels=1,
                    dtype="int16",
                    blocksize=BLOCK * FRAME_BYTES // 2,
                    callback=callback,
                    device=device,
                )
            except Exception as exc:
                if attempt == 0:
                    errors.append(f"{device}: {exc}")
                if device is None and attempt < 2:
                    time.sleep(0.4)
            else:
                log.info("microphone: %s", _device_label(sd, device))
                return stream
    raise RuntimeError(errors[0] if errors else "no input device")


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
    with _open_input(sd, capture) as stream:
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
        if status not in ("unrecognized", "nothing_to_restore"):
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
        wake_stream = model.wake_stream() if hasattr(model, "wake_stream") else None
        epoch = self.epoch
        ready = False
        holding = False
        for chunk, gap in blocks:
            if self.stop_event.is_set():
                break
            if not ready:
                self._state("armed")
                ready = True
            if gap or epoch != self.epoch or self.busy():
                if not holding:
                    holding = True
                    log.info(
                        "listener paused (gap=%s busy=%s epoch=%s)",
                        gap, self.busy(), epoch != self.epoch,
                    )  # fmt: skip
                epoch = self.epoch
                session.sleep()
                if wake_stream is not None:
                    wake_stream.reset()
                if not segments.dropping:
                    segments = Segmenter(self.config.max_s)
                    segments.dropping = True
                model.release()
                continue
            if holding:
                holding = False
                log.info("listener resumed")
            if not segments.frames:
                session.expire()
                if not session.awake:
                    model.release()
            for offset in range(0, len(chunk), FRAME_BYTES):
                frame = chunk[offset : offset + FRAME_BYTES]
                speech = is_speech(frame)
                # Feed the keyword spotter the same audio the segment keeps, including
                # pre-roll and trailing silence: gating on VAD frames alone loses the
                # soft start of "Hey Dex" and the spotter never matches.
                starting = speech and not segments.frames and not segments.dropping
                in_segment = starting or bool(segments.frames)
                if starting and wake_stream is not None and not session.awake:
                    preroll = b"".join(segments.preroll)
                    if preroll and wake_stream.feed(preroll):
                        session.wake()
                pcm = segments.feed(frame, speech)
                if (
                    wake_stream is not None
                    and in_segment
                    and not session.awake
                    and not segments.dropping
                    and wake_stream.feed(frame)
                ):
                    session.wake()
                if pcm is None:
                    continue
                if wake_stream is not None:
                    wake_stream.reset()
                command = model.recognize(pcm, session.awake)
                if command is None:
                    log.info(
                        "segment %.1fs ignored: %s",
                        len(pcm) / (RATE * 2),
                        getattr(model, "diagnostic", "") or "no wake phrase",
                    )
                if self.stop_event.is_set() or self.busy() or epoch != self.epoch:
                    break
                if command is not None:
                    session.accept(command)
