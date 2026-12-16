from __future__ import annotations

from dex.types import (
    Alternative,
    Plan,
    Preview,
    PreviewStep,
    RunResult,
    Step,
    StepKind,
    StepResult,
    WindowRef,
)
from dex.ui.palette_model import (
    AUTOHIDE_MS,
    HINT,
    NOTE_PROMPT,
    FeedbackRequest,
    NoteRequest,
    PaletteModel,
    RunRequest,
    origin_label,
)

APP = Alternative("app", "Gemini", "Gemini", "app", chosen=True)
SITE = Alternative("url", "https://gemini.google.com/app", "Google Gemini", "gemini.google.com/app")
FILE = Alternative("file", "C:/Users/me/Downloads/resume.pdf", "resume.pdf", "Downloads")


def preview(*alts: Alternative, text: str = "open Gemini", tentative: bool = False) -> Preview:
    return Preview(
        steps=[PreviewStep(text, "app_open", tentative)],
        alternatives=list(alts),
        alt_clause=0 if len(alts) > 1 else None,
        alt_key="gemini",
    )


def result(ok: bool = True, log_id: int = 7, confirm: bool = False) -> RunResult:
    plan = Plan("open gemini", "open gemini", [Step(StepKind.APP_OPEN, app="Gemini")])
    return RunResult(plan, [StepResult(ok, "opened")], ok=ok, needs_confirm=confirm, log_id=log_id)


class Clock:
    def __init__(self, now: float = 1000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def shown(history: list[str] | None = None, clock: Clock | None = None) -> PaletteModel:
    m = PaletteModel(clock or Clock())
    m.on_show("Zen \u00b7 Page", "", history or [])
    return m


def type_text(m: PaletteModel, text: str) -> int:
    return m.on_text(text)


# ---- context
def test_origin_label_truncates_in_the_middle() -> None:
    assert origin_label(None) == "no window"
    assert (
        origin_label(WindowRef(1, 2, "zen", "Homepage - MATH 117"))
        == "Zen \u00b7 Homepage - MATH 117"
    )
    long = origin_label(WindowRef(1, 2, "zen", "x" * 200))
    assert len(long) == 70 and "\u2026" in long and long.startswith("Zen \u00b7 ")


def test_context_and_notice_in_view() -> None:
    m = PaletteModel()
    m.on_show("Zen \u00b7 Page", "browser extension offline", [])
    v = m.view()
    assert (v.context, v.notice, v.notice_level) == (
        "Zen \u00b7 Page",
        "browser extension offline",
        "warn",
    )
    m.set_listening(True)
    v = m.view()
    assert (v.notice, v.notice_level, v.mode) == ("listening\u2026", "fail", "listening")
    m.set_listening(False)
    assert m.view().notice == "browser extension offline" and m.mode == "idle"


# ---- empty state
def test_empty_state_shows_hint_without_a_recent_run() -> None:
    m = shown()
    v = m.view()
    assert v.hint == HINT and v.preview == [] and v.feedback == "hidden"
    assert "open" in HINT and "lock" in HINT and "\u00b7" in HINT


def test_empty_state_shows_last_run_dimmed_with_buttons_by_age_and_rating() -> None:
    clock = Clock()
    m = shown(clock=clock)
    m.on_result(result(), clock.now)
    m.on_show("Zen", "", [])
    v = m.view()
    assert v.preview_dim and v.feedback == "buttons" and v.hint == ""
    assert v.preview and all(level == "info" for _, level in v.preview)
    clock.now += 601
    v = m.view()
    assert v.hint == HINT and v.feedback == "hidden" and not v.preview_dim
    clock.now = 1000.0
    assert m.rate("good") == FeedbackRequest(7, "good")
    m.on_show("Zen", "", [])
    assert m.view().hint == HINT and m.view().feedback == "hidden"


def test_runs_without_log_id_are_not_rated() -> None:
    m = shown()
    m.on_result(result(log_id=0))
    assert m.view().feedback == "hidden" and m.rate("good") is None


# ---- preview and stale sequence numbers
def test_stale_preview_is_ignored() -> None:
    m = shown()
    s1 = type_text(m, "o")
    s2 = type_text(m, "op")
    assert s2 == s1 + 1
    assert m.on_preview(s1, preview(APP)) is False and m.preview is None
    assert m.on_preview(s2, preview(APP)) is True
    s3 = type_text(m, "ope")
    assert m.view().preview == []  # a preview for other text is never shown
    assert m.on_preview(s2, preview(APP)) is False
    assert m.on_preview(s3, preview(APP, text="open x")) is True
    assert m.view().preview == [("open x", "text")]


def test_preview_row_marks_tentative_errors_and_confirm() -> None:
    m = shown()
    s = type_text(m, "open the thing")
    pv = Preview(
        steps=[
            PreviewStep("open learn.uwaterloo.ca", "url_open"),
            PreviewStep('click "x"', "ui_click", True),
        ],
        needs_confirm=True,
    )
    m.on_preview(s, pv)
    text = "".join(t for t, _ in m.view().preview)
    assert text == 'open learn.uwaterloo.ca \u203a click "x"?  \u00b7 Enter twice to search the web'
    s = type_text(m, "blorp")
    m.on_preview(s, Preview(errors=["didn't understand 'blorp'"]))
    v = m.view()
    assert v.preview == [("didn't understand 'blorp'", "fail")]


def test_wants_preview_only_for_idle_non_empty_text() -> None:
    m = shown()
    assert not m.wants_preview()
    type_text(m, "open")
    assert m.wants_preview()
    m.submit()
    assert m.mode == "running" and not m.wants_preview()
    type_text(m, "   ")
    assert not m.wants_preview()


# ---- alternatives
def three_options(m: PaletteModel) -> int:
    seq = type_text(m, "open gemini")
    m.on_preview(seq, preview(APP, SITE, FILE))
    return seq


def test_alternatives_navigation_wraps_and_alt_digits_pick() -> None:
    m = shown()
    three_options(m)
    rows = m.view().alts
    assert [(r.kind, r.selected, r.chosen) for r in rows] == [
        ("app", True, True), ("site", False, False), ("file", False, False)
    ]  # fmt: skip
    m.move_alt(1)
    m.move_alt(1)
    assert [r.selected for r in m.view().alts] == [False, False, True]
    m.move_alt(1)
    assert m.selected_alt == 0
    m.move_alt(-1)
    assert m.selected_alt == 2
    m.pick_alt(1)
    assert m.selected_alt == 1
    m.pick_alt(9)
    m.pick_alt(-1)
    assert m.selected_alt == 1


def test_single_alternative_shows_no_rows_and_no_navigation() -> None:
    m = shown()
    seq = type_text(m, "open gemini")
    m.on_preview(seq, preview(APP))
    assert m.view().alts == []
    m.move_alt(1)
    assert m.selected_alt == 0


def test_alternatives_are_capped_at_five_and_remembered_is_flagged() -> None:
    m = shown()
    seq = type_text(m, "open x")
    many = [Alternative("url", f"https://x/{i}", f"x{i}", "x", chosen=i == 0) for i in range(8)]
    many[0] = Alternative("url", "https://x/0", "x0", "x", chosen=True, remembered=True)
    m.on_preview(seq, preview(*many))
    rows = m.view().alts
    assert len(rows) == 5 and rows[0].remembered and not rows[1].remembered


def test_picks_only_when_a_non_default_alternative_is_selected() -> None:
    m = shown()
    three_options(m)
    req = m.submit()
    assert isinstance(req, RunRequest) and req.picks == {} and req.confirm is False
    m = shown()
    three_options(m)
    m.move_alt(1)
    req = m.submit()
    assert isinstance(req, RunRequest) and req.picks == {
        "gemini": "url:https://gemini.google.com/app"
    }
    m = shown()
    three_options(m)
    m.pick_alt(2)
    req = m.submit()
    assert isinstance(req, RunRequest) and req.picks == {"gemini": f"file:{FILE.value}"}
    m = shown()
    three_options(m)
    m.pick_alt(2)
    m.pick_alt(0)
    req = m.submit()
    assert isinstance(req, RunRequest) and req.picks == {}


def test_editing_text_resets_the_selection_and_drops_picks() -> None:
    m = shown()
    three_options(m)
    m.move_alt(1)
    type_text(m, "open gemini x")
    assert m.selected_alt == 0
    req = m.submit()
    assert isinstance(req, RunRequest) and req.picks == {}


def test_default_index_follows_the_chosen_flag() -> None:
    m = shown()
    seq = type_text(m, "open gemini")
    remembered = Alternative("url", SITE.value, "Google Gemini", "x", chosen=True, remembered=True)
    other = Alternative("app", "Gemini", "Gemini", "app")
    m.on_preview(seq, preview(remembered, other))
    assert m.selected_alt == 0
    assert m.submit() == RunRequest("open gemini", False, {})


# ---- history
def test_history_recall_and_restore() -> None:
    m = shown(["third", "second", "first"])
    type_text(m, "typing")
    s = m.history_prev()
    assert s is not None and m.text == "third" and m.view().entry_text == "third"
    assert m.view().entry_text is None  # one-shot
    m.history_prev()
    assert m.text == "second"
    m.history_prev()
    m.history_prev()
    assert m.text == "first"  # clamped at the oldest
    m.history_next()
    assert m.text == "second"
    m.history_next()
    m.history_next()
    assert m.text == "typing" and m.history_pos == -1
    assert m.history_next() is None


def test_history_is_inactive_while_running_and_typing_resets_position() -> None:
    m = shown(["a", "b"])
    assert m.history_prev() is not None and m.history_pos == 0
    type_text(m, "ab")
    assert m.history_pos == -1
    m.submit()
    assert m.history_prev() is None
    assert shown([]).history_prev() is None


def test_submit_adds_distinct_utterance_to_history_front() -> None:
    m = shown(["old", "open learn"])
    type_text(m, "open learn")
    m.submit()
    assert m.history == ["open learn", "old"]


# ---- submit / run / confirm
def test_enter_runs_once_and_is_ignored_while_running() -> None:
    m = shown()
    assert m.submit() is None
    type_text(m, " open gemini ")
    assert m.submit() == RunRequest("open gemini", False, {})
    assert m.mode == "running" and m.view().status == [("\u2026", "info")]
    assert m.submit() is None
    m.on_result(result(), 1001.0)
    assert m.mode == "idle"
    assert m.submit() == RunRequest("open gemini", False, {})


def test_confirm_flow_needs_a_second_enter() -> None:
    m = shown()
    type_text(m, "open the quarterly llama benchmarks page")
    m.submit()
    plan = Plan(
        "x",
        "x",
        [Step(StepKind.URL_OPEN, url="https://d/", novel=True, needs_confirm=True, query="q")],
    )
    m.on_result(RunResult(plan, [], ok=False, needs_confirm=True, log_id=3))
    assert m.mode == "confirm"
    assert "Enter = yes" in m.view().status[0][0]
    assert m.view().feedback == "hidden" and m.rate("good") is None
    assert m.should_autohide_ms() is None
    assert m.submit() == RunRequest("open the quarterly llama benchmarks page", True, {})
    assert m.mode == "running"


def test_confirm_keeps_the_picks_and_typing_cancels_it() -> None:
    m = shown()
    three_options(m)
    m.move_alt(2)
    m.submit()
    m.on_result(RunResult(Plan("x", "x"), [], ok=False, needs_confirm=True, log_id=4))
    req = m.submit()
    assert (
        isinstance(req, RunRequest)
        and req.confirm
        and req.picks == {"gemini": f"file:{FILE.value}"}
    )
    m.on_result(RunResult(Plan("x", "x"), [], ok=False, needs_confirm=True, log_id=5))
    type_text(m, "something else")
    assert m.mode == "idle" and m.view().status == []
    type_text(m, "")
    assert not m.view().preview and m.view().feedback == "hidden"


def test_error_returns_to_idle_with_a_failure_line() -> None:
    m = shown()
    type_text(m, "x")
    m.submit()
    m.on_error("boom")
    assert m.mode == "idle" and m.view().status == [("\u2717 boom", "fail")]


# ---- feedback
def test_good_saves_and_hides_after_600ms() -> None:
    m = shown()
    m.on_result(result(), 1000.0)
    assert m.view().feedback == "buttons"
    assert m.should_autohide_ms() == AUTOHIDE_MS
    assert m.rate("good") == FeedbackRequest(7, "good")
    assert m.view().feedback == "saved:good" and m.should_autohide_ms() == 600
    assert m.rate("good") is None and m.rate("bad") is None


def test_bad_enters_note_mode_and_enter_saves_the_note() -> None:
    m = shown()
    m.on_result(result(log_id=9))
    assert m.rate("bad") == FeedbackRequest(9, "bad")
    v = m.view()
    assert m.mode == "note" and v.entry_text == "" and v.status == [(NOTE_PROMPT, "info")]
    assert v.feedback == "saved:bad" and v.alts == [] and v.preview == []
    assert m.should_autohide_ms() is None
    type_text(m, "should have opened the repo")
    assert m.wants_preview() is False
    assert m.submit() == NoteRequest(9, "should have opened the repo")
    assert m.mode == "idle"


def test_bad_then_empty_enter_or_escape_skips_the_note() -> None:
    m = shown()
    m.on_result(result(log_id=2))
    m.rate("bad")
    assert m.submit() == NoteRequest(2, "")
    m = shown()
    m.on_result(result(log_id=2))
    m.rate("bad")
    assert m.on_escape() == "skip_note" and m.mode == "idle"


def test_rating_is_blocked_while_running_or_listening() -> None:
    m = shown()
    m.on_result(result())
    type_text(m, "open x")
    m.submit()
    assert m.rate("good") is None
    m.on_result(result(log_id=8))
    m.set_listening(True)
    assert m.rate("good") is None


# ---- autohide / escape / listening
def test_autohide_rules() -> None:
    m = shown()
    assert m.should_autohide_ms() is None
    m.on_result(result(ok=False))
    assert m.should_autohide_ms() is None  # failures stay
    m.on_result(result())
    assert m.should_autohide_ms() == AUTOHIDE_MS
    m.on_activity()  # key press or pointer over the palette
    assert m.should_autohide_ms() is None
    m.on_result(result())
    type_text(m, "n")
    assert m.should_autohide_ms() is None
    m.on_result(result())
    m.on_show("Zen", "", [])
    assert m.should_autohide_ms() is None


def test_escape_actions() -> None:
    m = shown()
    assert m.on_escape() == "hide"
    m.set_listening(True)
    assert m.on_escape() == "cancel_listen" and m.mode == "idle"
    m.mode = "confirm"
    assert m.on_escape() == "hide" and m.mode == "idle"


def test_listening_blocks_enter_and_show_keeps_it() -> None:
    m = shown()
    type_text(m, "open x")
    m.set_listening(True)
    assert m.submit() is None
    m.on_show("Zen", "", [])
    assert m.mode == "listening" and m.text == "open x"
    m.set_listening(False)
    assert m.submit() == RunRequest("open x", False, {})


def test_show_resets_text_preview_and_status() -> None:
    m = shown()
    seq = type_text(m, "open gemini")
    m.on_preview(seq, preview(APP, SITE))
    m.submit()
    m.on_result(result())
    m.on_show("Other", "", ["h"])
    v = m.view()
    assert v.entry_text == "" and v.alts == [] and v.status == [] and v.context == "Other"
    assert m.history == ["h"] and m.mode == "idle"
