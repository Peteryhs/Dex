"""Opt-in Hey Dex listener. One microphone, one bounded queue, one serial consumer."""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from pathlib import Path

from dex.adapters.hex_bridge import HexError
from dex.config import VoiceConfig
from dex.discovery import PLACES, spoken_discovery
from dex.nlp.grammar import parse_app_request, parse_whole_clause, starts_with_verb
from dex.nlp.itn import normalize, number_fold
from dex.nlp.splitter import split
from dex.offline_voice import RATE, OfflineVoice, _after_wake_name
from dex.types import RunResult, Step, StepKind
from dex.voice_capture import BLOCK, FRAME_BYTES, FRAME_MS, MicrophoneLost, _open_input, microphone
from dex.voice_vad import make_vad
from dex.workflows.words import workflow_words

__all__ = [
    "BLOCK",
    "FRAME_BYTES",
    "FRAME_MS",
    "Conversation",
    "HandsFree",
    "Segmenter",
    "_open_input",
    "follow_up",
    "microphone",
]

log = logging.getLogger("dex.handsfree")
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


# Common spellings from English speech recognition. Only correct whole names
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
    if spoken_discovery(command):
        return [command]
    clauses = split(command, lambda t: parse_whole_clause(t) is not None)
    if clauses and all(
        starts_with_verb(c) or parse_whole_clause(c) or workflow_words(c) for c in clauses
    ):
        return clauses
    return []


def follow_up(text: str, last: Step | None) -> str:
    """Resolve follow-ups only when the previous action supports them."""
    if last and last.action == "discover" and last.url in PLACES:
        if text in {"another one", "one more", "show me another", "surprise me again"}:
            return "surprise me" if last.query == "all" else f"surprise me {last.query}"
        if text in {"more like this", "another like this"}:
            return f"surprise me {PLACES[last.url].topic}"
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

    def _renew(self) -> None:
        self.deadline = self.clock() + min(self.config.follow_up_s, self.config.idle_s)

    def wake(self) -> None:
        """The keyword spotter matched mid-sentence: show listening before the command ends."""
        if not self.awake:
            self.provisional = True
            self._renew()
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
        text = normalize(transcript).casefold().replace("’", "'")
        if text in _END:
            self.sleep()
            return
        if not text and transcript.strip():
            return
        if not text:
            # The user gets the entire follow-up window *after* verification. A new
            # wake also renews an existing session, without hiding and reopening it.
            announce = not self.awake
            self.provisional = False
            self._renew()
            if announce:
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
        if not clauses and self.awake and not self.last and not self.provisional:
            # Immediately after a verified wake, "Spotify app" has an explicit
            # destination. The router accepts only exact implicit desktop matches.
            app = parse_app_request(command)
            if (
                app and app.implicit and app.action == "desktop"
                and re.fullmatch(r"[\w .'-]+", command)
                and not re.search(r"\b(?:then|next|also|after)\b", command)
            ):
                clauses = [command]
        if not clauses and self.provisional and not restoring:
            if candidate := _after_wake_name(command):
                command = normalize(candidate)
                clauses = _command_clauses(command)
        if not clauses:
            log.info("ignored speech without a command verb")
            if self.provisional:
                # A keyword hit that turned out not to be a command: no follow-up window.
                self.sleep()
            if self.awake:
                self.state("unrecognized")
            return
        self.provisional = False
        # An incidental “hey decks of cards” must not enable subsequent ambient commands.
        if not self.awake:
            self._renew()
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
            self._renew()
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
        self._renew()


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


RESUME_DELAY = 3.0  # Let the audio driver finish waking before reopening the microphone.
RETRY_DELAYS = (0.5, 2.0, 5.0, 15.0, 30.0, 60.0)
HEALTHY_S = 60.0


class _MicGate:
    """Looks like a stop event to the capture loop: set when stopping or held for sleep."""

    def __init__(self, stop: threading.Event, holds: set[str]) -> None:
        self.stop, self.holds = stop, holds

    def is_set(self) -> bool:
        return self.stop.is_set() or bool(self.holds)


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
        self.on_audio: Callable[[bytes], None] | None = None
        self.feed_manual: Callable[[bytes, bool], None] | None = None
        self.capturing = False
        self.phase = ""
        self.valid_until = 0.0
        self.transcript = ""
        self._holds: set[str] = set()
        self._hold_count = 0
        self._gate = _MicGate(self.stop_event, self._holds)
        self._changed = threading.Event()
        self._retry = False
        self.released = threading.Event()
        self.released.set()

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            if self.status == "error" and not self.stop_event.is_set():
                self.error = ""
                self._state("starting")
                self._retry = True
                self._changed.set()
            return
        self.stop_event.clear()
        self.error = ""
        self._state("starting")
        self.thread = threading.Thread(target=self._listen, name="dex-wake", daemon=True)
        self.thread.start()

    def interrupt(self) -> None:
        self.epoch += 1
        if self.status == "listening":
            self._state("armed")

    def stop(self) -> None:
        self.stop_event.set()
        self._changed.set()
        self.interrupt()

    def on_power(self, event: str) -> None:
        """Close the microphone before sleep. Called on a Windows notification thread."""
        if event in ("display_off", "suspend"):
            if event not in self._holds:
                self._holds.add(event)
                self._hold_count += 1
                self._changed.set()
                self.interrupt()
            if event == "suspend":
                self.released.wait(1.5)
        else:
            # A background wake resumes the system with the display still off.
            self._holds.discard("suspend")
            if event == "display_on":
                self._holds.discard("display_off")
            self._changed.set()

    def _wait(self, seconds: float) -> None:
        """Sleep, but return early to stop, release the microphone or retry now."""
        deadline = time.monotonic() + seconds
        while not self._gate.is_set() and not self._retry:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            self._changed.wait(remaining)
            self._changed.clear()

    def _state(self, status: str) -> None:
        if status not in ("unrecognized", "nothing_to_restore"):
            if self.status == status:
                return
            if status != "listening":
                self.transcript = ""
            self.status = status
            self.phase = ""
        self.notify(status)

    def _listen(self) -> None:
        try:
            model = OfflineVoice(
                self.root, self.config.speaker_only, self.config.speaker_threshold, self.config
            )
            failures = 0
            while not self.stop_event.is_set():
                if self._holds:
                    self._state("asleep")
                    while self._holds and not self.stop_event.is_set():
                        self._changed.wait()
                        self._changed.clear()
                    if self.stop_event.is_set():
                        break
                    self._state("starting")
                    self._wait(RESUME_DELAY)
                    continue
                self._retry = False
                count = self._hold_count
                is_speech = make_vad(self.root)
                self.released.clear()
                if self._holds:  # Sleep began while the models loaded.
                    self.released.set()
                    continue
                opened = time.monotonic()
                blocks = microphone(self._gate)
                try:
                    self.consume(model, is_speech, blocks)
                    if self._hold_count == count:
                        break
                except MicrophoneLost as exc:
                    lost: MicrophoneLost | None = exc
                else:
                    lost = None
                finally:
                    if close := getattr(blocks, "close", None):
                        close()
                    self.released.set()
                    self.capturing = False
                    model.release()
                    if self.feed_manual:
                        self.feed_manual(b"", True)
                if lost is None or self._hold_count != count:
                    continue
                failures = 1 if time.monotonic() - opened >= HEALTHY_S else failures + 1
                delay = RETRY_DELAYS[min(failures, len(RETRY_DELAYS)) - 1]
                log.warning("%s; retrying in %gs", lost, delay)
                if failures < 3:
                    self._state("starting")
                else:
                    self.error = str(lost)
                    self._state("error")
                self._wait(delay)
        except Exception as exc:
            log.exception("Hey Dex unavailable")
            self.error = str(exc)
            self._state("error")
        else:
            self._state("paused")

    def _phase(self, phase: str) -> None:
        # Status stays "listening" so cancel and the tray work throughout a turn.
        if self.phase != phase and self.status == "listening":
            self.phase = phase
            self.notify(phase or "listening")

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
        for chunk, gap in blocks:
            if self._gate.is_set():
                break
            if not ready:
                self.capturing = True
                self.error = ""
                self._state("armed")
                ready = True
            if self.feed_manual:
                self.feed_manual(chunk, gap)
            self.valid_until = time.monotonic() + 5
            if gap or epoch != self.epoch or self.busy():
                epoch = self.epoch
                session.sleep()
                if wake_stream is not None:
                    wake_stream.reset()
                if not segments.dropping:
                    segments = Segmenter(self.config.max_s)
                    segments.dropping = True
                model.release()
                continue
            if session.awake and self.on_audio:
                self.on_audio(chunk)
            for offset in range(0, len(chunk), FRAME_BYTES):
                if self.stop_event.is_set() or epoch != self.epoch:
                    break
                if not segments.frames:
                    session.expire()
                    if not session.awake and getattr(model, "asr", None) is not None:
                        model.release()
                frame = chunk[offset : offset + FRAME_BYTES]
                speech = is_speech(frame)
                starting = speech and not segments.frames and not segments.dropping
                active = starting or bool(segments.frames)
                # The keyword detector and transcriber must see the same pre-roll.
                if starting and wake_stream is not None and not session.awake:
                    preroll = b"".join(segments.preroll)
                    if preroll and wake_stream.feed(preroll):
                        session.wake()
                pcm = segments.feed(frame, speech)
                if not active:
                    continue
                if segments.dropping or (not segments.frames and pcm is None):
                    # A too-short burst or overrun previously leaked keyword history
                    # and a provisional listening cue into the next sentence.
                    if wake_stream is not None:
                        wake_stream.reset()
                    if session.provisional or segments.dropping:
                        session.sleep()
                    continue
                if wake_stream is not None and not session.awake and wake_stream.feed(frame):
                    session.wake()
                if pcm is None:
                    continue
                last_token_s = None
                if wake_stream is not None:
                    if not session.awake and hasattr(wake_stream, "finish"):
                        if wake_stream.finish():
                            session.wake()
                        else:
                            wake_stream.reset()
                            continue
                    last_token_s = getattr(wake_stream, "last_token_s", None)
                    wake_stream.reset()
                self.valid_until = time.monotonic() + 30
                if session.awake and isinstance(model, OfflineVoice):
                    if self.config.speaker_only and session.provisional:
                        self._phase("checking")
                    elif not session.provisional or len(pcm) > 4 * RATE:
                        self._phase("processing")
                try:
                    if session.awake and isinstance(model, OfflineVoice):
                        command = model.recognize(
                            pcm,
                            not session.provisional,
                            keyword=session.provisional,
                            last_token_s=last_token_s,
                        )
                    else:
                        command = model.recognize(pcm, session.awake)
                except HexError as exc:
                    # A restart or a model switch in Hex must not kill wake detection.
                    session.sleep()
                    model.release()
                    if epoch == self.epoch and not self.stop_event.is_set():
                        self.error = str(exc)
                        self.notify("transcription_error")
                    break
                self.error = ""
                if self.stop_event.is_set() or self.busy() or epoch != self.epoch:
                    session.sleep()
                    break
                if command is None:
                    reason = getattr(model, "diagnostic", "")
                    log.info("segment %.1fs ignored: %s", len(pcm) / (RATE * 2), reason)
                    rejected_wake = session.provisional
                    if rejected_wake:
                        session.sleep()
                    if reason.startswith(("Speaker match", "Too little clear")):
                        self.notify("speaker_rejected")
                    elif rejected_wake:
                        self.notify("wake_rejected")
                else:
                    # A verified address can safely outlive a misheard
                    # command. Bare words still cannot launch an app or search.
                    if session.provisional and isinstance(model, OfflineVoice):
                        session.accept("")
                    self.transcript = getattr(model, "transcript", "") or command
                    session.accept(command)
                self._phase("")
                self.valid_until = time.monotonic() + 5
