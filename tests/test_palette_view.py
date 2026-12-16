from __future__ import annotations

from typing import Any

import pytest

from dex.types import Alternative, Plan, Preview, PreviewStep, RunResult, Step, StepKind, StepResult
from dex.ui.palette_model import RunRequest

ALTS = [
    Alternative("app", "Gemini", "Gemini", "app", chosen=True, remembered=True),
    Alternative("url", "https://gemini.google.com/app", "Google Gemini", "gemini.google.com/app"),
    Alternative("url", "https://gemini.google.com/", "gemini.google.com", "gemini.google.com"),
    Alternative("file", "C:/Users/me/Downloads/gemini notes.txt", "gemini notes.txt", "Downloads"),
    Alternative(
        "url", "https://share.gemini.google/", "share.gemini.google", "share.gemini.google"
    ),
]


@pytest.fixture
def palette(tk_root: Any, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    from dex.ui.palette import Palette

    def fake_present(self: Any) -> None:
        self.shown = True  # never deiconify: tests must not put a window on the real desktop

    monkeypatch.setattr(Palette, "_present", fake_present)
    calls: dict[str, list[Any]] = {
        "run": [], "feedback": [], "preview": [], "cancel": [], "paste": [],
    }  # fmt: skip
    pal = Palette(
        calls["run"].append,
        lambda *a: calls["feedback"].append(a),
        lambda text, seq: calls["preview"].append((text, seq)),
        lambda: calls["cancel"].append(True),
        root=tk_root,
        on_paste=calls["paste"].append,
    )
    pal.calls = calls  # type: ignore[attr-defined]
    yield pal
    pal.destroy()


def pump(root: Any, total_s: float = 0.2) -> None:
    import time

    end = time.monotonic() + total_s
    while time.monotonic() < end:
        root.update()
        time.sleep(0.005)


def with_preview(palette: Any, text: str, alts: list[Alternative]) -> None:
    seq = palette.model.on_text(text)
    palette._set_entry(text)
    palette.model.on_preview(
        seq, Preview([PreviewStep("open Gemini", "app_open")], alternatives=alts, alt_key="gemini")
    )
    palette.render()


def test_idle_palette_is_compact_with_hint_and_context(palette: Any) -> None:
    palette.show("Zen \u00b7 Page", "browser extension offline", [])
    assert palette.ctx_left.cget("text") == "Zen \u00b7 Page"
    assert palette.ctx_right.cget("text") == "browser extension offline"
    assert palette.home.winfo_manager()
    assert len(palette.home.items) == 5
    assert palette.rendered_alts() == [] and palette.rendered_status() == ""
    assert not palette.fb_row.winfo_manager()
    assert palette.shown
    palette.hide()
    assert not palette.shown


def test_renders_five_alternative_rows(palette: Any) -> None:
    palette.show("Zen", "", [])
    with_preview(palette, "open gemini", ALTS)
    rows = palette.rendered_alts()
    assert [r[0] for r in rows] == ["app", "site", "site", "file", "site"]
    assert rows[0][1:3] == ("Gemini", "app   remembered")
    assert [r[3] for r in rows] == [True, False, False, False, False]
    assert palette.alt_rows[0]["dot"].cget("text") == "\u2022"
    assert palette.alt_rows[1]["dot"].cget("text") == ""
    assert palette.rendered_preview() == "open Gemini"
    height_with_rows = palette.root.winfo_reqheight()
    palette.model.move_alt(1)
    palette.render()
    assert [r[3] for r in palette.rendered_alts()][:2] == [False, True]
    with_preview(palette, "open gemini", ALTS[:1])
    assert palette.rendered_alts() == []
    assert palette.root.winfo_reqheight() < height_with_rows


def test_zero_alternatives_collapse_all_optional_rows(palette: Any) -> None:
    palette.show("Zen", "", [])
    idle_height = palette.root.winfo_reqheight()
    with_preview(palette, "lock", [])
    assert palette.rendered_alts() == []
    assert not palette.alt_frame.winfo_manager()
    palette.model.on_result(
        RunResult(
            Plan("x", "x", [Step(StepKind.SYSTEM, action="lock")]),
            [StepResult(True)],
            True,
            log_id=3,
        )
    )
    palette.render()
    assert palette.rendered_status().startswith("\u2713")
    assert palette.fb_row.winfo_manager()
    assert palette.root.winfo_reqheight() < idle_height


def test_debounce_coalesces_quick_typing_into_one_preview_request(palette: Any) -> None:
    palette.show("Zen", "", [])
    for ch in "open learn":
        palette.entry.insert("end", ch)
        palette.root.update()
    assert palette.calls["preview"] == []
    pump(palette.root, 0.2)
    assert palette.calls["preview"] == [("open learn", palette.model.seq)]
    palette.entry.insert("end", "x")
    pump(palette.root, 0.2)
    assert len(palette.calls["preview"]) == 2


def test_stale_preview_results_do_not_render(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.entry.insert("end", "o")
    seq_old = palette.model.seq
    palette.entry.insert("end", "p")
    palette.on_preview_result(seq_old, Preview([PreviewStep("OLD", "x")]))
    assert palette.rendered_preview() != "OLD"
    palette.on_preview_result(palette.model.seq, Preview([PreviewStep("NEW", "x")]))
    assert palette.rendered_preview() == "NEW"


def test_keyboard_flow_enter_tab_alt_and_history(palette: Any) -> None:
    palette.show("Zen", "", ["old", "older"])
    palette._history(-1)
    assert palette.var.get() == "old"
    palette._history(1)
    assert palette.var.get() == ""
    with_preview(palette, "open gemini", ALTS)
    palette._move_alt(1)
    palette._pick(3)
    assert palette.model.selected_alt == 3
    palette._on_enter()
    req = palette.calls["run"][0]
    assert isinstance(req, RunRequest)
    assert req.picks == {"gemini": f"file:{ALTS[3].value}"} and req.utterance == "open gemini"
    assert palette.model.mode == "running" and palette.rendered_status() == "\u2026"
    palette._on_enter()
    assert len(palette.calls["run"]) == 1


def test_feedback_buttons_and_note_flow(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.show_result(
        RunResult(
            Plan("x", "x", [Step(StepKind.APP_OPEN, app="Zen")]),
            [StepResult(True)],
            True,
            log_id=11,
        )
    )
    assert palette.btn_good.winfo_manager() and palette.btn_bad.winfo_manager()
    palette.rate("bad")
    assert palette.calls["feedback"] == [(11, "bad", "")]
    assert palette.fb_saved.cget("text") == "Saved: bad"
    assert "What did you expect?" in palette.rendered_status()
    palette.var.set("wanted the repo")
    palette._on_enter()
    assert palette.calls["feedback"][-1] == (11, "bad", "wanted the repo")
    assert palette.calls["run"] == []
    assert not palette.shown


def test_escape_while_listening_cancels_dictation(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.set_listening(True)
    assert palette.ctx_right.cget("text") == "listening\u2026"
    palette._on_escape()
    assert palette.calls["cancel"] == [True] and not palette.shown


def test_autohide_is_armed_after_success_and_cancelled_by_activity(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.show_result(RunResult(Plan("x", "x"), [], True, log_id=0))
    assert palette._hide_job is not None
    palette._activity()
    assert palette._hide_job is None


def test_hidden_for_input_stays_hidden_on_success_and_returns_on_failure(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.hide_for_input()
    palette.show_result(RunResult(Plan("x", "x"), [StepResult(True)], True, log_id=0))
    assert not palette.shown and palette._hide_job is None
    palette.hide_for_input()
    palette.show_result(RunResult(Plan("x", "x"), [StepResult(False, "nope")], False, log_id=0))
    assert palette.shown
    palette.hide()


def test_set_text_runs_the_voice_path(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.set_text("open learn")
    assert palette.var.get() == "open learn" and palette.get_text() == "open learn"
    palette.submit()
    assert palette.calls["run"][0].utterance == "open learn"


def test_only_a_paste_like_change_into_an_empty_entry_reports_a_paste(palette: Any) -> None:
    palette.show("Zen", "", [])
    for ch in "open learn":  # typing, one character at a time
        palette.entry.insert("end", ch)
    assert palette.calls["paste"] == []
    palette.var.set("")
    palette.var.set("open learn now")  # a paste into an empty entry
    assert palette.calls["paste"] == ["open learn now"]
    palette.var.set("open learn now please")  # appended to existing text: not a fresh paste
    assert palette.calls["paste"] == ["open learn now"]
    palette.set_text("")  # programmatic fills (the voice path) never count
    palette.set_text("open spotify")
    assert palette.calls["paste"] == ["open learn now"]
    palette.var.set("")
    palette.var.set("ab")  # too short to be a dictation
    assert palette.calls["paste"] == ["open learn now"]
    palette.model.mode = "running"
    palette.var.set("")
    palette.var.set("anything long")
    assert palette.calls["paste"] == ["open learn now"]  # only while idle
    palette.model.mode = "idle"


def test_post_reaches_withdrawn_palette(palette: Any) -> None:
    import threading

    root = palette.root
    assert root.state() == "withdrawn"
    calls: list[int] = []

    def wake() -> None:
        calls.append(threading.get_ident())
        palette.show()
        root.quit()

    worker = threading.Thread(target=lambda: palette.post(wake), daemon=True)
    timeout = root.after(1500, root.quit)
    root.after(0, worker.start)
    root.mainloop()
    root.after_cancel(timeout)
    worker.join(2)
    assert calls == [threading.get_ident()] and palette.shown


def test_quick_checks_and_editing_last_result(palette: Any) -> None:
    palette.show("Editor", "", [])
    palette._pick(1)
    assert palette.calls["run"] == [RunRequest("check storage")]
    palette.show_result(RunResult(Plan("x", "x"), [], True, log_id=4))
    assert palette.entry.selection_present()
    assert palette.copy_btn.winfo_manager()
    palette.var.set("next command")
    assert not palette.rendered_status()
    assert not palette.copy_btn.winfo_manager() and not palette.fb_row.winfo_manager()


def test_recent_pages_require_enter_and_never_trigger_paste(palette: Any) -> None:
    palette.show("Editor", "", ["lock"] + [f"open app {i}" for i in range(6)])
    palette._navigate(1)
    palette._navigate(1, page=True)
    palette._pick(0)
    assert palette.get_text() == "open app 4"
    assert palette.calls["run"] == palette.calls["paste"] == []
    palette._clear()
    assert palette.home.winfo_manager()
    palette._navigate(-1, page=True)
    palette._pick(0)
    assert palette.calls["run"] == []
    palette.submit()
    assert palette.calls["run"] == [RunRequest("lock")]


def test_workflow_tab_prefills_first_variable_without_running(palette: Any) -> None:
    from dex.storage.db import WorkflowRecord

    wf = WorkflowRecord(
        1,
        "exam 115",
        "exam {n1}",
        [{"name": "n1", "example": "115", "kind": "number"}],
        [{}],
        1.0,
        2.0,
    )
    palette.home.workflows = lambda: [wf]
    palette.show()
    palette._navigate(-1)
    palette._pick(0)
    assert palette.get_text() == "learn workflow "
    palette.submit()
    assert "Add a name" in palette.rendered_preview()
    assert not palette.action.winfo_manager()
    assert not palette.calls["run"]
    palette._clear()
    palette._pick(1)
    assert palette.get_text() == "run workflow exam 115"
    assert palette.entry.index("sel.first") == len("run workflow exam ")
    assert palette.entry.index("sel.last") == len(palette.get_text())
    assert palette.calls["run"] == palette.calls["paste"] == []


def test_appearance_change_preserves_visible_draft(palette: Any, monkeypatch: Any) -> None:
    from dex.ui import appearance

    monkeypatch.setattr(appearance, "detect_appearance", lambda root: "light")
    palette.show()
    palette.set_text("check battery")
    light = palette.colors["bg"]
    monkeypatch.setattr(appearance, "detect_appearance", lambda root: "dark")
    palette.show()
    assert palette.colors["bg"] != light
    assert palette.entry.get() == "check battery"
    palette.submit()
    assert palette.calls["run"] == [RunRequest("check battery")]
