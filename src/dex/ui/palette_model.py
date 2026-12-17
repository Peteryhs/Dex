"""Palette state machine. Pure Python (no tkinter): the Tk view renders `PaletteView`."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from dex.discovery import PICK_KEY, PLACES, Place
from dex.types import Alternative, Choice, Preview, RunResult, StepKind, WindowRef
from dex.ui.format import FAIL, INFO, OK, WARN, format_result, preview_segments
from dex.workflows.compile import WorkflowDraft, describe_wf_step
from dex.workflows.words import parse_rec

Segment = tuple[str, str]
Mode = Literal["idle", "running", "confirm", "note", "listening", "review", "choose"]

HINT = " · ".join(
    ("open", "click", "type", "press", "find", "volume", "brightness", "system status", "lock")
)
NOTE_PROMPT = "What did you expect? Enter to add a note, Esc to skip"
RECENT_RUN_S = 600
AUTOHIDE_MS = 150  # a glimpse of the tick, then out of the way
GOOD_HIDE_MS = 600
MAX_ALT_ROWS = 5
MAX_STEP_ROWS = 12
REVIEW_HINT = "Enter save \u00b7 Del remove step \u00b7 Tab/Shift+Tab select \u00b7 Esc discard"
CHOOSE_HINT = "Enter continue \u00b7 Tab/Alt+n select \u00b7 Esc abandon"
REPLACE_PROMPT = "Replace existing workflow? Enter = yes"
DISCARD_PROMPT = "Discard recording? Esc again = discard"
STEP_TAGS = {
    "open_page": "open", "page_click": "click", "ui_click": "click", "keys": "keys",
    "app_focus": "focus",
}  # fmt: skip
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
class SaveWorkflowRequest:
    draft: WorkflowDraft


@dataclass
class ResumeRequest:
    token: str
    index: int


@dataclass
class AltRow:
    label: str
    detail: str
    kind: str
    selected: bool
    chosen: bool
    remembered: bool
    level: str = ""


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
    discovery: Place | None = None


@dataclass
class _Review:
    draft: WorkflowDraft
    existing: set[str]
    selected: int = 0
    window_start: int = 0
    confirm_replace: bool = False
    confirm_discard: bool = False


@dataclass
class _Choose:
    choice: Choice
    selected: int = 0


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
        self.review: _Review | None = None
        self.choose: _Choose | None = None
        self._rename_pending = False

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
        if self.mode in ("running", "listening", "review", "choose"):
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
        """A key press in the palette cancels the auto-hide."""
        self._armed = False
        self._hide_ms = None

    # ---- typing
    def on_text(self, text: str) -> int:
        self.text = text
        self.seq += 1
        self._armed = False
        self._hide_ms = None
        if self.mode == "note" or self.mode == "choose":
            return self.seq
        if self.mode == "review" and self.review is not None:
            self._rename_pending = True
            self.review.confirm_replace = False
            self.review.confirm_discard = False
            self.status_segments = []
            return self.seq
        if self.mode == "confirm":
            self.mode = "idle"
        if self.mode == "idle":
            self.status_segments = []
        self.history_pos = -1
        self.selected_alt = 0
        self._showing_result = False
        self._saved = None
        if not text.strip():
            self.preview = None
        return self.seq

    def needs_workflow_name(self) -> bool:
        return self.mode == "idle" and parse_rec(self.text) == ("start", "")

    def wants_preview(self) -> bool:
        return self.mode == "idle" and bool(self.text.strip()) and not self.needs_workflow_name()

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
        if self.preview.alt_key == PICK_KEY:
            return self.preview.alternatives
        alts = self.preview.alternatives[:MAX_ALT_ROWS]
        return list(alts) if len(alts) > 1 else []

    def move_alt(self, delta: int) -> None:
        if self.mode in ("review", "choose"):
            n = self._rows_count()
            if n > 1:
                self._set_selected((self._selected() + delta) % n)
            self._clear_review_prompts()
            return
        n = len(self._alts())
        if n > 1:
            self.selected_alt = (self.selected_alt + delta) % n

    def pick_alt(self, index: int) -> None:
        if self.mode in ("review", "choose"):
            if self.mode == "review":
                if not 0 <= index < min(MAX_STEP_ROWS, self._rows_count()):
                    return
                index += self._review_window_start()
            if 0 <= index < self._rows_count():
                self._set_selected(index)
            self._clear_review_prompts()
            return
        if 0 <= index < len(self._alts()):
            self.selected_alt = index

    def _rows_count(self) -> int:
        if self.mode == "review" and self.review is not None:
            return len(self.review.draft.steps)
        if self.mode == "choose" and self.choose is not None:
            return len(self.choose.choice.options)
        return 0

    def _selected(self) -> int:
        if self.mode == "review" and self.review is not None:
            return self.review.selected
        return self.choose.selected if self.choose is not None else 0

    def _set_selected(self, index: int) -> None:
        if self.mode == "review" and self.review is not None:
            self.review.selected = index
        elif self.choose is not None:
            self.choose.selected = index

    def _clear_review_prompts(self) -> None:
        if self.review is not None and (self.review.confirm_replace or self.review.confirm_discard):
            self.review.confirm_replace = self.review.confirm_discard = False
            self.status_segments = []

    # ---- workflow review (after a recording) and choices (a workflow asks which element)
    def start_review(self, draft: WorkflowDraft, existing_templates: set[str]) -> None:
        self.review = _Review(draft, set(existing_templates))
        self.choose = None
        self.mode = "review"
        self.text = draft.name
        self._entry_override = draft.name
        self.preview = None
        self.status_segments = []
        self._showing_result = False
        self._rename_pending = False
        self._armed = False
        self._hide_ms = None
        self.seq += 1

    def apply_rename(self) -> bool:
        """Re-run slot detection on the same events with the edited name (debounced by the view)."""
        if self.mode != "review" or self.review is None or not self._rename_pending:
            return False
        self._rename_pending = False
        draft = self.review.draft
        draft.rename(self.text.strip())
        self.review.selected = min(self.review.selected, max(len(draft.steps) - 1, 0))
        return True

    def review_delete(self) -> bool:
        if self.mode != "review" or self.review is None:
            return False
        self.apply_rename()
        draft = self.review.draft
        if not draft.steps:
            return False
        draft.remove_step(self.review.selected)
        self.review.selected = min(self.review.selected, max(len(draft.steps) - 1, 0))
        self._clear_review_prompts()
        return True

    def review_move(self, delta: int) -> bool:
        if self.mode != "review" or self.review is None or delta not in (-1, 1):
            return False
        self.apply_rename()
        review = self.review
        if not review.draft.move_step(review.selected, delta):
            return False
        review.selected += delta
        self._clear_review_prompts()
        return True

    def review_undo(self) -> bool:
        if self.mode != "review" or self.review is None:
            return False
        self.apply_rename()
        index = self.review.draft.undo_step()
        if index is None:
            return False
        self.review.selected = index
        self.review.confirm_replace = self.review.confirm_discard = False
        self.status_segments = []
        return True

    def toggle_slot(self, token: str) -> None:
        if self.mode == "review" and self.review is not None:
            self.apply_rename()
            self.review.draft.toggle_slot(token)

    def start_choose(self, choice: Choice) -> None:
        self.choose = _Choose(choice)
        self.review = None
        self.mode = "choose"
        self.status_segments = []
        self._showing_result = False
        self._armed = False
        self._hide_ms = None
        self.seq += 1

    def on_saved(self, name: str) -> None:
        self.review = None
        self.mode = "idle"
        self.text = ""
        self._entry_override = ""
        self.status_segments = [(f"\u2713 Saved workflow '{name}'", OK)]
        self._showing_result = True
        self._hide_ms = GOOD_HIDE_MS

    def _picks(self) -> dict[str, str]:
        alts = self._alts()
        if not alts or self.preview is None or not self.preview.alt_key:
            return {}
        default = next((i for i, a in enumerate(alts) if a.chosen), 0)
        if self.selected_alt == default and self.preview.alt_key != PICK_KEY:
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
        self.status_segments = []
        self.on_activity()
        self.seq += 1
        self.selected_alt = 0
        self.preview = None
        self._showing_result = False
        self._saved = None
        return self.seq

    # ---- actions
    def submit(self) -> RunRequest | NoteRequest | SaveWorkflowRequest | ResumeRequest | None:
        if self.mode in ("running", "listening"):
            return None
        if self.mode == "review" and self.review is not None:
            return self._submit_review()
        if self.mode == "choose" and self.choose is not None:
            choice = self.choose.choice
            index = self.choose.selected
            self.choose = None
            self.mode = "running"
            self.status_segments = [("\u2026", INFO)]
            self._showing_result = True
            return ResumeRequest(choice.resume_token, index)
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
        if not utterance or self.needs_workflow_name():
            return None
        picks = self._picks()
        if PICK_KEY in picks:
            # A second invocation should get a fresh pick, not reuse a stale card.
            self.preview = None
        self._pending = (utterance, picks)
        self.history = [utterance, *[h for h in self.history if h != utterance]]
        self.history_pos = -1
        self.mode = "running"
        self.status_segments = [("\u2026", INFO)]
        self._showing_result = True
        self._armed = False
        return RunRequest(utterance, False, picks)

    def _submit_review(self) -> SaveWorkflowRequest | None:
        assert self.review is not None
        self.apply_rename()
        review = self.review
        draft = review.draft
        if not draft.steps:
            self.status_segments = [("Nothing to save: every step was removed", FAIL)]
            self._showing_result = True
            return None
        if not draft.name.strip() or not draft.template.strip():
            self.status_segments = [("Give the workflow a name first", FAIL)]
            self._showing_result = True
            return None
        if draft.template in review.existing and not review.confirm_replace:
            review.confirm_replace = True
            review.confirm_discard = False
            self.status_segments = [(REPLACE_PROMPT, WARN)]
            self._showing_result = True
            return None
        return SaveWorkflowRequest(draft)

    def on_result(self, result: RunResult, now: float | None = None) -> None:
        stamp = self.clock() if now is None else now
        if result.needs_choice is not None:
            self.start_choose(result.needs_choice)
            self.last_run = _LastRun(result.log_id, [], stamp)
            return
        if result.needs_confirm and self.mode != "running":
            # A voice run can ask for confirmation without a preceding palette submit.
            self._pending = (result.plan.utterance, {})
        self.mode = "confirm" if result.needs_confirm and not result.ok else "idle"
        self.status_segments = format_result(result)
        self._showing_result = True
        self._saved = None
        self._armed = result.ok and self.mode == "idle"
        self._hide_ms = None
        if self._armed and any(s.kind is StepKind.SYSTEM for s in result.plan.steps):
            self._hide_ms = 5000  # allow time to read system status and chained readings
        # A pending confirmation isn't a completed run to rate or recall on the home screen.
        self.last_run = (
            _LastRun(result.log_id, list(self.status_segments), stamp)
            if self.mode == "idle"
            else None
        )

    def on_error(self, message: str) -> None:
        self.mode = "idle"
        self.status_segments = [(f"\u2717 {message}", FAIL)]
        self._showing_result = True
        self._armed = False

    def rate(self, rating: str) -> FeedbackRequest | None:
        run = self.last_run
        if run is None or run.log_id <= 0 or run.rated is not None or self.mode != "idle":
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
        """What Esc does: 'skip_note', 'cancel_listen', 'hide', 'stay' (a prompt is showing),
        'discard_review' or 'abandon_choice'."""
        if self.mode == "review" and self.review is not None:
            if self.review.confirm_discard:
                self.review = None
                self.mode = "idle"
                return "discard_review"
            self.review.confirm_discard = True
            self.review.confirm_replace = False
            self.status_segments = [(DISCARD_PROMPT, WARN)]
            self._showing_result = True
            return "stay"
        if self.mode == "choose":
            self.choose = None
            self.mode = "idle"
            return "abandon_choice"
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

    def _review_window_start(self) -> int:
        assert self.review is not None
        review = self.review
        start = min(review.window_start, max(0, len(review.draft.steps) - MAX_STEP_ROWS))
        if review.selected < start:
            start = review.selected
        elif review.selected >= start + MAX_STEP_ROWS:
            start = review.selected - MAX_STEP_ROWS + 1
        review.window_start = max(0, start)
        return review.window_start

    def _review_rows(self) -> list[AltRow]:
        assert self.review is not None
        steps = self.review.draft.steps
        rows: list[AltRow] = []
        start = self._review_window_start()
        for i, step in enumerate(steps[start : start + MAX_STEP_ROWS], start):
            text = describe_wf_step(step)
            level = "fail" if step.flags else ("warn" if "{" in text else "")
            rows.append(
                AltRow(
                    text,
                    "; ".join(step.flags),
                    STEP_TAGS.get(step.kind, step.kind),
                    i == self.review.selected,
                    False,
                    False,
                    level,
                )  # fmt: skip
            )
        return rows

    def _view_special(self) -> PaletteView | None:
        override, self._entry_override = self._entry_override, None
        if self.mode == "review" and self.review is not None:
            self.apply_rename()
            draft = self.review.draft
            warnings = [(w, WARN) for w in draft.warnings]
            tmpl = f"template: {draft.template or '(empty)'}"
            preview: list[Segment] = [(tmpl, INFO)]
            for w, level in warnings:
                preview.append((f"   {w}", level))
            return PaletteView(
                "Review workflow", INFO, "", WARN, override, preview, False,
                self._review_rows(), list(self.status_segments),
                "hidden", REVIEW_HINT, "review",
            )  # fmt: skip
        if self.mode == "choose" and self.choose is not None:
            choose = self.choose
            rows = [
                AltRow(name, "", "option", i == choose.selected, False, False)
                for i, name in enumerate(choose.choice.options[:MAX_STEP_ROWS])
            ]
            return PaletteView(
                "Workflow needs a choice", INFO, "", WARN, override,
                [(choose.choice.prompt, WARN)], False, rows, [], "hidden", CHOOSE_HINT, "choose",
            )  # fmt: skip
        self._entry_override = override
        return None

    def view(self) -> PaletteView:
        special = self._view_special()
        if special is not None:
            return special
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
        elif self.needs_workflow_name():
            preview = [("Add a name, then press Enter to start recording.", INFO)]
        elif self.preview is not None and self.preview_text == self.text:
            preview = preview_segments(self.preview)
        discovery = None
        if alts and self.preview and self.preview.alt_key == PICK_KEY:
            if not status:
                discovery = PLACES[alts[self.selected_alt].value]
            alts = []
            preview = []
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
            discovery=discovery,
        )
