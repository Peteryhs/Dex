from __future__ import annotations

from typing import Any

import pytest

from dex.types import Choice, Plan, RunResult, StepResult
from dex.ui.palette_model import (
    CHOOSE_HINT,
    DISCARD_PROMPT,
    REPLACE_PROMPT,
    REVIEW_HINT,
    PaletteModel,
    ResumeRequest,
    SaveWorkflowRequest,
)
from dex.workflows.compile import compile_events
from tests.test_workflows_compile import canonical, ev, page


def reviewing(templates: set[str] | None = None, name: str = "open exam 115") -> PaletteModel:
    m = PaletteModel()
    m.on_show("Zen", "", [])
    m.start_review(compile_events(name, canonical()), templates or set())
    return m


def many_steps(count: int) -> Any:
    """A draft with `count` steps: a synthesized open_page plus count-1 clicks."""
    events = [
        ev(float(i * 3), "click", page(), name=f"Item {i}", role="link", href="", nav=False)
        for i in range(count - 1)
    ]
    return compile_events("items", events)


# ---- review mode
def test_review_view_shows_name_rows_warnings_and_hint() -> None:
    m = reviewing()
    v = m.view()
    assert v.mode == "review" and v.context == "Review workflow"
    assert v.entry_text == "open exam 115" and m.view().entry_text is None
    assert v.hint == REVIEW_HINT
    assert (
        "Enter save" in REVIEW_HINT
        and "Del remove step" in REVIEW_HINT
        and "Esc discard" in REVIEW_HINT
    )
    assert [(r.kind, r.label) for r in v.alts] == [
        ("open", "open learn.uwaterloo.ca/d2l/home [School]"),
        ("click", 'click "MATH {n1}"'),
        ("click", 'click "Content"'),
        ("click", 'click "MATH {n1} Final Exam Information"'),
    ]
    assert [r.level for r in v.alts] == ["", "warn", "", "fail"]
    assert v.alts[3].detail == "downloads exam-info.pdf"
    assert [r.selected for r in v.alts] == [True, False, False, False]
    assert v.preview[0] == ("template: exam {n1}", "info")
    assert v.feedback == "hidden"


def test_review_warnings_line_and_unnamed_flag() -> None:
    m = PaletteModel()
    m.on_show("Zen", "", [])
    m.start_review(compile_events("exam 999", canonical()), set())
    texts = [t for t, _ in m.view().preview]
    assert any("999 does not appear in any recorded step" in t for t in texts)
    assert [lvl for t, lvl in m.view().preview if "does not appear" in t] == ["warn"]
    events = [ev(0, "click", page(), name="", role="button", href="", nav=False)]
    m.start_review(compile_events("x", events), set())
    row = m.view().alts[1]  # row 0 is the synthesized open_page
    assert row.level == "fail" and "unnamed element" in row.detail


def test_review_navigation_wraps_and_delete_removes_the_selected_step() -> None:
    m = reviewing()
    m.move_alt(-1)
    assert m.review is not None and m.review.selected == 3
    m.move_alt(1)
    assert m.review.selected == 0
    m.pick_alt(2)
    assert m.review_delete() is True
    labels = [r.label for r in m.view().alts]
    assert labels == [
        "open learn.uwaterloo.ca/d2l/home [School]",
        'click "MATH {n1}"',
        'click "MATH {n1} Final Exam Information"',
    ]
    assert m.review.selected == 2
    m.review_delete()
    assert m.review.selected == 1 and len(m.view().alts) == 2
    m.review_delete()
    m.review_delete()
    assert m.view().alts == [] and m.review_delete() is False
    assert m.submit() is None and "Nothing to save" in m.view().status[0][0]


def test_review_rename_reruns_slot_detection_lazily() -> None:
    m = reviewing()
    seq = m.on_text("final exam 115 review")
    assert seq == m.seq and m.wants_preview() is False
    assert m.review is not None and m.review.draft.template == "exam {n1}"  # not yet
    assert m.view().preview[0][0] == "template: final exam {n1} review"
    assert m.review.draft.name == "final exam 115 review"
    m.on_text("exam 116")  # 116 occurs nowhere
    v = m.view()
    assert v.preview[0][0] == "template: exam 116"
    assert any("116 does not appear" in t for t, _ in v.preview)
    m.on_text("exam 115")
    m.toggle_slot("115")
    assert m.view().preview[0][0] == "template: exam 115"
    m.toggle_slot("exam")
    assert m.view().preview[0][0] == "template: {w1} 115"


def test_review_save_and_replace_confirmation() -> None:
    m = reviewing()
    req = m.submit()
    assert isinstance(req, SaveWorkflowRequest) and req.draft.template == "exam {n1}"
    m = reviewing({"exam {n1}"})
    assert m.submit() is None
    assert m.view().status == [(REPLACE_PROMPT, "warn")]
    req = m.submit()
    assert isinstance(req, SaveWorkflowRequest)
    m = reviewing({"exam {n1}"})
    m.submit()
    m.on_text("quiz 115")  # editing resets the confirmation, and a new template needs none
    assert isinstance(m.submit(), SaveWorkflowRequest)
    m = reviewing({"exam {n1}"})
    m.submit()
    m.move_alt(1)
    assert m.view().status == []
    assert m.submit() is None  # must be confirmed again


def test_review_escape_asks_once_then_discards() -> None:
    m = reviewing()
    assert m.on_escape() == "stay"
    assert m.view().status == [(DISCARD_PROMPT, "warn")]
    assert m.mode == "review"
    assert m.on_escape() == "discard_review"
    assert m.mode == "idle" and m.review is None
    m = reviewing()
    m.on_escape()
    m.review_delete()  # any other action clears the prompt
    assert m.view().status == [] and m.on_escape() == "stay"


def test_review_saved_state_hides_soon() -> None:
    m = reviewing()
    m.on_saved("exam 115")
    assert m.mode == "idle" and m.view().status[0][0] == "\u2713 Saved workflow 'exam 115'"
    assert m.should_autohide_ms() == 600 and m.view().alts == []


def test_more_than_twelve_steps_are_summarised() -> None:
    m = PaletteModel()
    m.on_show("Zen", "", [])
    draft = many_steps(15)
    m.start_review(draft, set())
    rows = m.view().alts
    assert len(rows) == 12
    assert rows[0].kind == "open" and rows[1].label == 'click "Item 0"'
    assert rows[11].label == 'click "Item 10"'
    m.move_alt(-1)
    assert m.review is not None and m.review.selected == 14  # navigation still reaches them


def test_show_does_not_clobber_a_review_in_progress() -> None:
    m = reviewing()
    m.on_show("Other", "", ["x"])
    assert m.mode == "review" and m.review is not None
    assert m.on_text("exam 115 x") == m.seq


# ---- choose mode
def choice_result(options: list[str] | None = None) -> RunResult:
    choice = Choice(
        3, 3, "n1=117", "Which one is 'MATH 117 Final Exam Information'?",
        options or ["MATH 117 Lecture Notes", "MATH 117 Syllabus", "Course Schedule"], "tok123",
    )  # fmt: skip
    return RunResult(Plan("x", "x"), [StepResult(False, choice.prompt)], False, needs_choice=choice)


def test_choose_mode_lists_options_and_resumes() -> None:
    m = PaletteModel()
    m.on_show("Zen", "", [])
    m.on_result(choice_result(), 1.0)
    assert m.mode == "choose"
    v = m.view()
    assert v.mode == "choose" and v.hint == CHOOSE_HINT
    assert v.preview == [("Which one is 'MATH 117 Final Exam Information'?", "warn")]
    assert [r.label for r in v.alts] == [
        "MATH 117 Lecture Notes", "MATH 117 Syllabus", "Course Schedule",
    ]  # fmt: skip
    assert [r.selected for r in v.alts] == [True, False, False]
    assert m.should_autohide_ms() is None and m.wants_preview() is False
    m.move_alt(-1)
    assert m.choose is not None and m.choose.selected == 2
    m.move_alt(1)
    m.pick_alt(1)
    m.pick_alt(7)
    assert m.choose.selected == 1
    req = m.submit()
    assert req == ResumeRequest("tok123", 1)
    assert m.mode == "running" and m.submit() is None


def test_choose_escape_abandons() -> None:
    m = PaletteModel()
    m.on_show("Zen", "", [])
    m.on_result(choice_result(), 1.0)
    assert m.on_escape() == "abandon_choice" and m.mode == "idle" and m.choose is None


def test_choose_survives_a_summon_and_typing() -> None:
    m = PaletteModel()
    m.on_result(choice_result(), 1.0)
    m.on_show("Zen", "", [])
    assert m.mode == "choose"
    m.on_text("whatever")
    assert m.mode == "choose" and m.view().mode == "choose"


# ---- Tk view (withdrawn shared root; _present is stubbed so nothing is shown)
@pytest.fixture
def palette(tk_root: Any, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    from dex.ui.palette import Palette

    def fake_present(self: Any) -> None:
        self.shown = True

    monkeypatch.setattr(Palette, "_present", fake_present)
    saved: list[Any] = []
    resumed: list[tuple[str, int]] = []
    pal = Palette(
        lambda req: None,
        on_save_workflow=saved.append,
        on_resume=lambda t, i: resumed.append((t, i)),
        root=tk_root,
    )
    pal.saved, pal.resumed = saved, resumed  # type: ignore[attr-defined]
    yield pal
    pal.destroy()


def test_view_renders_review_rows_and_saves_on_enter(palette: Any) -> None:
    draft = compile_events("open exam 115", canonical())
    palette.show_review(draft, set())
    assert palette.ctx_left.cget("text") == "Review workflow"
    assert palette.var.get() == "open exam 115"
    rows = palette.rendered_alts()
    assert [r[0] for r in rows] == ["open", "click", "click", "click"]
    assert rows[1][1] == 'click "MATH {n1}"' and rows[3][2] == "downloads exam-info.pdf"
    assert [r[3] for r in rows] == [True, False, False, False]
    assert palette.alt_rows[1]["label"].cget("fg") == palette.colors["warn"]
    assert palette.alt_rows[3]["label"].cget("fg") == palette.colors["fail"]
    assert "template: exam {n1}" in palette.rendered_preview()
    palette._move_alt(1)
    assert palette.rendered_alts()[1][3] is True
    palette._on_delete()
    assert len(palette.rendered_alts()) == 3
    palette._on_enter()
    assert palette.saved == [draft] and palette.rendered_status().startswith("\u2713 Saved")
    assert palette._hide_job is not None
    palette.hide()


def test_view_review_rename_is_debounced_and_escape_needs_two_presses(palette: Any) -> None:
    draft = compile_events("exam 115", canonical())
    palette.show_review(draft, set())
    palette.entry.insert("end", " review")
    assert "template: exam {n1}" in palette.rendered_preview()  # not recompiled yet
    deadline = __import__("time").monotonic() + 0.3
    while palette._debounce_job is not None and __import__("time").monotonic() < deadline:
        palette.root.update()
    assert "template: exam {n1} review" in palette.rendered_preview()
    palette._on_escape()
    assert palette.shown and "Discard recording?" in palette.rendered_status()
    palette._on_escape()
    assert not palette.shown and palette.model.mode == "idle"
    assert palette.saved == []


def test_view_shows_twelve_rows_and_tracks_the_selection(palette: Any) -> None:
    palette.show_review(many_steps(15), set())
    rows = palette.rendered_alts()
    assert len(rows) == 12
    palette.model.start_review(many_steps(2), set())
    palette.render()
    assert len(palette.rendered_alts()) == 2


def test_view_choice_flow(palette: Any) -> None:
    palette.show_result(choice_result())
    assert palette.ctx_left.cget("text") == "Workflow needs a choice"
    assert "Which one is" in palette.rendered_preview()
    assert [r[1] for r in palette.rendered_alts()][:2] == [
        "MATH 117 Lecture Notes",
        "MATH 117 Syllabus",
    ]
    palette._pick(1)
    palette._on_enter()
    assert palette.resumed == [("tok123", 1)]
    palette.show_result(choice_result())
    palette._on_escape()
    assert palette.resumed[-1] == ("tok123", -1) and not palette.shown


def test_review_move_undo_and_rename_preserve_edits() -> None:
    m = reviewing()
    original = [row.label for row in m.view().alts]
    m.pick_alt(1)
    assert m.review_move(1)
    assert m.review.selected == 2
    assert [row.label for row in m.view().alts][2] == original[1]
    assert m.review_delete()
    m.on_text("open exam 116")
    assert m.review_undo()
    assert m.review.selected == 2
    assert m.review_undo()
    assert m.review.selected == 1
    assert m.review.draft.name == "open exam 116"
    assert [step.kind for step in m.review.draft.steps] == [
        "open_page",
        "page_click",
        "page_click",
        "page_click",
    ]
    assert not m.review_undo()


def test_review_window_tracks_selection_and_click_indices() -> None:
    m = PaletteModel()
    m.start_review(many_steps(15), set())
    m.move_alt(-1)
    rows = m.view().alts
    assert len(rows) == 12 and rows[-1].selected
    assert rows[-1].label == 'click "Item 13"'
    m.pick_alt(0)
    assert m.review.selected == 3
    assert m.view().alts[0].selected


def test_view_replace_confirmation_is_visible_and_edit_cancels_it(palette: Any) -> None:
    draft = compile_events("open exam 115", canonical())
    palette.show_review(draft, {draft.template})
    palette.submit()
    assert palette.rendered_status() == REPLACE_PROMPT
    assert palette.action.cget("text") == "Replace" and not palette.saved
    palette._move_step(1)
    assert not palette.rendered_status()
    palette._undo_step()
    palette.submit()
    assert not palette.saved
    palette.submit()
    assert palette.saved == [draft]
