"""Palette state machine. Pure Python (no tkinter): the Tk view renders `PaletteView`."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from dex.types import Alternative, Preview, RunResult, WindowRef
from dex.ui.format import FAIL, INFO, WARN, format_result, preview_segments

Segment = tuple[str, str]
Mode = Literal["idle", "running", "confirm", "note", "listening"]

HINT = " · ".join(
    ("open", "go to", "click", "type", "press", "close", "kill", "find", "volume", "lock")
)
NOTE_PROMPT = "What did you expect? Enter to add a note, Esc to skip"
RECENT_RUN_S = 600
AUTOHIDE_MS = 2500
GOOD_HIDE_MS = 600
MAX_ALT_ROWS = 5
LABEL_LIMIT = 70
KIND_TAGS = {"app": "app", "url": "site", "file": "file"}


def origin_label(win: WindowRef | None) -> str:
    if win is None:
        return "no window"
    name = win.process[:1].upper() + win.process[1:] if win.process else ""
    text = f"{name} \u00b7 {win.title}" if win.title else name
    if len(text) <= LABEL_LIMIT:
        return text
    keep = LABEL_LIMIT - 1
    head = keep // 2
    return text[:head] + "\u2026" + text[len(text) - (keep - head) :]


@dataclass
class RunRequest:
    utterance: str
    confirm: bool = False
    picks: dict[str, str] = field(default_factory=dict)


@dataclass
class NoteRequest:
    log_id: int
    note: str


@dataclass
class FeedbackRequest:
    log_id: int
    rating: str
    note: str = ""


@dataclass
class AltRow:
    label: str
    detail: str
    kind: str
    selected: bool
    chosen: bool
    remembered: bool


@dataclass
class PaletteView:
    context: str
    context_level: str
    notice: str
    notice_level: str
    entry_text: str | None
    preview: list[Segment]
    preview_dim: bool
    alts: list[AltRow]
    status: list[Segment]
    feedback: str  # "hidden" | "buttons" | "saved:good" | "saved:bad"
    hint: str
    mode: str


@dataclass
class _LastRun:
    log_id: int
    segments: list[Segment]
    ts: float
    rated: str | None = None


class PaletteModel:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.text = ""
        self.origin_label = "no window"
        self.notice = ""
        self.mode: Mode = "idle"
        self.preview: Preview | None = None
        self.preview_text = ""
        self.selected_alt = 0
        self.status_segments: list[Segment] = []
        self.last_run: _LastRun | None = None
        self.history: list[str] = []
        self.history_pos = -1
        self.seq = 0
        self._typed_backup = ""
        self._entry_override: str | None = None
        self._pending: tuple[str, dict[str, str]] = ("", {})
        self._showing_result = False
        self._saved: str | None = None
        self._armed = False
        self._hide_ms: int | None = None

    # ---- lifecycle
    def on_show(
        self,
        origin_label: str,
        notice: str,
        history: list[str],
        now: float | None = None,
    ) -> None:
        self.origin_label = origin_label
        self.notice = notice
        self.history = list(history)
        self.history_pos = -1
        self._armed = False
        self._hide_ms = None
        if self.mode in ("running", "listening"):
            return
        self.mode = "idle"
        self.text = ""
        self._entry_override = ""
        self.preview = None
        self.selected_alt = 0
        self.status_segments = []
        self._showing_result = False
        self._saved = None
        self.seq += 1

    def on_activity(self) -> None:
        """A key press or pointer movement over the palette cancels the auto-hide."""
        self._armed = False
        self._hide_ms = None

    # ---- typing
    def on_text(self, text: str) -> int:
        self.text = text
        self.seq += 1
        self._armed = False
        self._hide_ms = None
        if self.mode == "note":
            return self.seq
        if self.mode == "confirm":
            self.mode = "idle"
            self.status_segments = []
        self.history_pos = -1
        self.selected_alt = 0
        self._showing_result = False
        self._saved = None
        if not text.strip():
            self.preview = None
        return self.seq

    def wants_preview(self) -> bool:
        return self.mode == "idle" and bool(self.text.strip())

    def on_preview(self, seq: int, preview: Preview) -> bool:
        if seq != self.seq or self.mode != "idle":
            return False
        self.preview = preview
        self.preview_text = self.text
        self.selected_alt = next((i for i, a in enumerate(preview.alternatives) if a.chosen), 0)
        return True

    # ---- alternatives
    def _alts(self) -> list[Alternative]:
        if self.preview is None or self.preview_text != self.text:
            return []
        alts = self.preview.alternatives[:MAX_ALT_ROWS]
        return list(alts) if len(alts) > 1 else []

    def move_alt(self, delta: int) -> None:
        n = len(self._alts())
        if n > 1:
            self.selected_alt = (self.selected_alt + delta) % n

    def pick_alt(self, index: int) -> None:
        if 0 <= index < len(self._alts()):
            self.selected_alt = index

    def _picks(self) -> dict[str, str]:
        alts = self._alts()
        if not alts or self.preview is None or not self.preview.alt_key:
            return {}
        default = next((i for i, a in enumerate(alts) if a.chosen), 0)
        if self.selected_alt == default:
            return {}
        return {self.preview.alt_key: alts[self.selected_alt].pick}

    # ---- history
    def history_prev(self) -> int | None:
        if self.mode != "idle" or not self.history:
            return None
        if self.history_pos == -1:
            self._typed_backup = self.text
            self.history_pos = 0
        else:
            self.history_pos = min(self.history_pos + 1, len(self.history) - 1)
        return self._set_recalled(self.history[self.history_pos])

    def history_next(self) -> int | None:
        if self.mode != "idle" or self.history_pos == -1:
            return None
        self.history_pos -= 1
        text = self.history[self.history_pos] if self.history_pos >= 0 else self._typed_backup
        return self._set_recalled(text)

    def _set_recalled(self, text: str) -> int:
        self.text = text
        self._entry_override = text
        self.seq += 1
        self.selected_alt = 0
        self.preview = None
        self._showing_result = False
        self._saved = None
        return self.seq

    # ---- actions
    def submit(self) -> RunRequest | NoteRequest | None:
        if self.mode in ("running", "listening"):
            return None
        if self.mode == "note":
            run = self.last_run
            note = self.text.strip()
            self.mode = "idle"
            self.text = ""
            self._entry_override = ""
            return NoteRequest(run.log_id if run else 0, note)
        if self.mode == "confirm":
            utterance, picks = self._pending
            self.mode = "running"
            self.status_segments = [("\u2026", INFO)]
            self._showing_result = True
            return RunRequest(utterance, True, picks)
        utterance = self.text.strip()
        if not utterance:
            return None
        picks = self._picks()
        self._pending = (utterance, picks)
        self.history = [utterance, *[h for h in self.history if h != utterance]]
        self.history_pos = -1
        self.mode = "running"
        self.status_segments = [("\u2026", INFO)]
        self._showing_result = True
        self._armed = False
        return RunRequest(utterance, False, picks)

    def on_result(self, result: RunResult, now: float | None = None) -> None:
        stamp = self.clock() if now is None else now
        self.mode = "confirm" if result.needs_confirm and not result.ok else "idle"
        self.status_segments = format_result(result)
        self._showing_result = True
        self._saved = None
        self._armed = result.ok and self.mode == "idle"
        self._hide_ms = None
        self.last_run = _LastRun(result.log_id, list(self.status_segments), stamp)

    def on_error(self, message: str) -> None:
        self.mode = "idle"
        self.status_segments = [(f"\u2717 {message}", FAIL)]
        self._showing_result = True
        self._armed = False

    def rate(self, rating: str) -> FeedbackRequest | None:
        run = self.last_run
        if (
            run is None
            or run.log_id <= 0
            or run.rated is not None
            or self.mode in ("running", "note", "listening")
        ):
            return None
        run.rated = rating
        self._saved = rating
        self._armed = False
        if rating == "good":
            self._hide_ms = GOOD_HIDE_MS
        else:
            self.mode = "note"
            self.text = ""
            self._entry_override = ""
            self.preview = None
            self.status_segments = [(NOTE_PROMPT, INFO)]
            self._showing_result = True
        return FeedbackRequest(run.log_id, rating)

    def set_listening(self, on: bool) -> None:
        if on:
            self.mode = "listening"
        elif self.mode == "listening":
            self.mode = "idle"

    def on_escape(self) -> str:
        """What Esc does: 'skip_note', 'cancel_listen' or 'hide'."""
        if self.mode == "note":
            self.mode = "idle"
            return "skip_note"
        if self.mode == "listening":
            self.mode = "idle"
            return "cancel_listen"
        self.mode = "idle" if self.mode == "confirm" else self.mode
        return "hide"

    def should_autohide_ms(self) -> int | None:
        if self._hide_ms is not None:
            return self._hide_ms
        if self._armed and self.mode == "idle":
            return AUTOHIDE_MS
        return None

    # ---- rendering
    def _recent_unrated(self) -> bool:
        run = self.last_run
        return (
            run is not None
            and run.log_id > 0
            and run.rated is None
            and self.clock() - run.ts < RECENT_RUN_S
        )

    def view(self) -> PaletteView:
        text_empty = not self.text.strip()
        preview: list[Segment] = []
        dim = False
        hint = ""
        status = list(self.status_segments)
        alts = self._alts() if self.mode == "idle" else []
        if self.mode == "note" or self.mode == "listening":
            pass
        elif text_empty:
            if self._recent_unrated() and not self._showing_result and self.last_run:
                preview = [(t, INFO) for t, _ in self.last_run.segments]
                dim = True
            elif not self._showing_result:
                hint = HINT
        elif self.preview is not None and self.preview_text == self.text:
            preview = preview_segments(self.preview)
        feedback = "hidden"
        run = self.last_run
        if run is not None and run.log_id > 0:
            if self._saved is not None and run.rated is not None:
                feedback = f"saved:{run.rated}"
            elif run.rated is None and self.mode not in ("running", "note", "listening"):
                shown = self._showing_result and bool(status)
                if shown or (text_empty and self._recent_unrated()):
                    feedback = "buttons"
        rows = [
            AltRow(
                a.label,
                a.detail,
                KIND_TAGS.get(a.kind, a.kind),
                i == self.selected_alt,
                a.chosen,
                a.remembered,
            )
            for i, a in enumerate(alts)
        ]
        override, self._entry_override = self._entry_override, None
        return PaletteView(
            context=self.origin_label,
            context_level=INFO,
            notice="listening\u2026" if self.mode == "listening" else self.notice,
            notice_level=FAIL if self.mode == "listening" else WARN,
            entry_text=override,
            preview=preview,
            preview_dim=dim,
            alts=rows,
            status=status,
            feedback=feedback,
            hint=hint,
            mode=self.mode,
        )
