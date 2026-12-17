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
    assert palette.rendered_preview() == ""  # a bare bar until there is something to show
    assert not palette.tail.winfo_manager()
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
    assert palette.root.winfo_reqheight() > idle_height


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


def test_copy_result_and_editing_last_result(palette: Any) -> None:
    palette.show("Editor", "", [])
    palette.set_text("check storage")
    palette.submit()
    palette.show_result(
        RunResult(Plan("x", "x"), [StepResult(True, "100 GB free")], True, log_id=4)
    )
    assert palette.entry.selection_present()
    assert palette.copy_btn.winfo_manager()
    palette.var.set("next command")
    assert not palette.rendered_status()
    assert not palette.copy_btn.winfo_manager() and not palette.fb_row.winfo_manager()


def test_resummon_preserves_visible_draft(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.set_text("check battery")
    palette.show("Editor", "", [])
    assert palette.entry.get() == "check battery"
    assert palette.ctx_left.cget("text") == "Editor"
    palette.submit()
    assert palette.calls["run"] == [RunRequest("check battery")]


def test_palette_hides_itself_after_opening_even_with_a_warning(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.show_result(
        RunResult(
            Plan("x", "x", [Step(StepKind.APP_OPEN, app="Zen")]),
            [StepResult(True, warning="browser extension offline")],
            True,
            log_id=0,
        )
    )
    palette.root.event_generate("<Motion>", x=5, y=5)
    pump(palette.root, 0.4)
    assert not palette.shown


def test_placeholder_shows_only_while_the_entry_is_empty(palette: Any) -> None:
    palette.show("Zen", "", [])
    assert palette.placeholder.winfo_manager() == "place"
    palette.entry.insert("end", "o")
    assert palette.placeholder.winfo_manager() == ""


def test_leaving_the_palette_closes_it(palette: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    focused = [True]
    monkeypatch.setattr(palette, "_has_focus", lambda: focused[0])
    palette.show("Zen", "", [])
    palette._on_focus_out()  # focus moved between the palette's own widgets
    pump(palette.root, 0.25)
    assert palette.shown
    focused[0] = False
    palette._on_focus_out()
    pump(palette.root, 0.25)
    assert not palette.shown


def test_leaving_during_a_run_still_brings_a_failure_back(
    palette: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(palette, "_has_focus", lambda: False)
    palette.show("Zen", "", [])
    palette.set_text("open learn")
    palette.submit()
    palette._on_focus_out()
    pump(palette.root, 0.25)
    assert not palette.shown
    palette.show_result(RunResult(Plan("x", "x"), [StepResult(False, "nope")], False, log_id=0))
    assert palette.shown
    palette.hide()


def test_dismiss_rule_closes_on_leaving_even_if_focus_was_never_given() -> None:
    from dex.ui.dismiss import DismissRule

    rule = DismissRule(ours=1, foreground=2)  # Windows kept the keyboard on window 2
    assert not rule.should_close(2, clicked_outside=False)
    assert rule.should_close(2, clicked_outside=True)  # clicking back into that window
    assert rule.should_close(3, clicked_outside=False)  # switching to another one
    focused = DismissRule(ours=1, foreground=2)
    assert not focused.should_close(1, clicked_outside=False)
    assert not focused.should_close(0, clicked_outside=False)
    assert focused.should_close(2, clicked_outside=False)


def test_material3_motion_curves_and_color_interpolation() -> None:
    from dex.ui import theme

    assert theme.emphasized_decelerate(0.0) == 0.0
    assert theme.emphasized_decelerate(1.0) == 1.0
    assert theme.emphasized_decelerate(0.25) > 0.5  # fast initial burst
    assert theme.emphasized_accelerate(0.0) == 0.0
    assert theme.emphasized_accelerate(1.0) == 1.0
    assert theme.emphasized_accelerate(0.25) < 0.25  # slow start, crisp exit
    assert theme.lerp_color("#000000", "#ffffff", 0.0) == "#000000"
    assert theme.lerp_color("#000000", "#ffffff", 1.0) == "#ffffff"
    assert theme.lerp_color("#102030", "#304050", 0.5) == "#203040"


def test_arrow_keys_navigate_alternatives_and_double_click_runs(palette: Any) -> None:
    palette.show("Zen", "", ["old"])
    with_preview(palette, "open gemini", ALTS)
    assert palette.alt_rows[0]["hint"].cget("text") == "Enter"
    assert palette.alt_rows[1]["hint"].cget("text") == "Alt+2"
    palette._history(1)
    assert palette.model.selected_alt == 1
    assert palette.alt_rows[1]["hint"].cget("text") == "Enter"
    palette._alt_double_binder(2)(None)
    req = palette.calls["run"][0]
    assert req.picks == {"gemini": f"url:{ALTS[2].value}"}
    assert "Running" in str(palette.status_box.get("1.0", "end"))


def test_action_verb_capitalization_and_keyword_highlighting(palette: Any) -> None:
    from dex.ui.palette import _query_keyword, _split_action_keyword, _split_highlight

    assert _split_action_keyword("open hermes") == ("Open", " hermes")
    assert _split_action_keyword("opened Antigravity") == ("Opened", " Antigravity")
    assert _split_action_keyword("brightness 39%") == ("Brightness", " 39%")
    assert _split_action_keyword("template: exam {n1}") == ("", "template: exam {n1}")
    assert _query_keyword("open anti") == "anti"
    assert _split_highlight("Antigravity", "anti") == ("", "Anti", "gravity")

    palette.show("Zen", "", [])
    with_preview(palette, "open gem", ALTS)
    assert palette.alt_rows[0]["label_hit"].cget("text") == "Gem"
    assert palette.alt_rows[0]["label_post"].cget("text") == "ini"
    assert palette.preview_box.get("1.0", "end-1c") == "Open Gemini"


def test_art_shares_the_command_row_and_yields_to_long_input(palette: Any) -> None:
    from dex.ui.palette import ART_WIDTH, BAR_HEIGHT

    palette.show("Zen", "", [])
    palette.root.update_idletasks()
    assert palette.search.master is palette.sky
    assert palette.sky.winfo_reqheight() == palette._px(BAR_HEIGHT)
    assert palette.root.winfo_reqheight() <= palette._px(128)
    assert palette._edge == palette._px(ART_WIDTH)
    query = "open the license file for Zen Browser on GitHub"
    palette.var.set(query)
    assert palette._edge == 0
    assert palette.entry.get() == query
    palette.var.set("")
    assert palette._edge == palette._px(ART_WIDTH)
    assert not palette.motion.jobs


def test_interrupted_art_and_selection_transitions(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.motion.enabled = True
    palette.var.set("very long query " * 5)
    assert "art" in palette.motion.jobs
    palette.var.set("")
    with_preview(palette, "open gem", ALTS)
    palette._move_alt(1)
    palette._move_alt(1)
    assert palette.model.selected_alt == 2
    assert "marker" in palette.motion.jobs
    pump(palette.root, 0.24)
    assert palette._marker_y == palette._marker_target
    assert palette._edge == palette._art.width()
    assert not palette.motion.jobs
    palette._move_alt(-1)
    palette.hide(immediate=True)
    assert not palette.motion.jobs


def test_typing_skips_relayout_but_refreshes_changed_hints(
    palette: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    palette.show("Editor", "", [])
    resize = Mock(wraps=palette._resize)
    monkeypatch.setattr(palette, "_resize", resize)
    palette.entry.insert("end", "o")
    resize.reset_mock()
    for ch in "pen zen":
        palette.entry.insert("end", ch)
    resize.assert_not_called()
    assert palette.get_text() == "open zen"
    palette.voice_shortcut = lambda: "Ctrl+D"
    palette.render()
    assert palette.ctx_right["text"].strip() == "Ctrl+D"
    palette.model.notice = "offline"
    palette.render()
    assert palette.ctx_right["text"] == "offline"


def test_rows_are_reused_and_navigation_keeps_preview(
    palette: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import Mock

    palette.show("Editor", "", [])
    assert not palette.alt_rows
    with_preview(palette, "open gem", ALTS[:2])
    assert len(palette.alt_rows) == 2
    first = palette.alt_rows[0]["row"]
    with_preview(palette, "open gem", ALTS)
    with_preview(palette, "open gem", ALTS[:3])
    assert palette.alt_rows[0]["row"] is first
    assert len(palette.rendered_alts()) == 3
    lines = Mock(wraps=palette._show_lines)
    monkeypatch.setattr(palette, "_show_lines", lines)
    palette._move_alt(1)
    palette._pick(2)
    lines.assert_not_called()
    assert [row[3] for row in palette.rendered_alts()] == [False, False, True]
    assert palette.rendered_preview() == "open Gemini"


def test_surprise_card_filters_shuffles_copies_and_opens(
    palette: Any, config: Any, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dex.discovery import PICK_KEY, PLACES
    from tests.test_round3 import make_engine

    engine, _, _, browser, _ = make_engine(config, db)
    palette.show("Zen", "", [])
    assert palette.lucky.winfo_manager()
    palette.lucky.invoke()
    text, seq = palette.calls["preview"][-1]
    palette.on_preview_result(seq, engine.preview(text))
    card = palette.discovery
    assert card.winfo_manager() and card.destination.url in PLACES
    initial = card.destination
    card.shuffle.invoke()
    assert card.destination != initial
    palette._move_alt(-1)
    assert card.destination == initial
    card.topics["tools"].invoke()
    assert not card.title["text"] and card.winfo_manager()
    palette.on_preview_result(seq, engine.preview(text))  # stale worker result
    text, seq = palette.calls["preview"][-1]
    palette.on_preview_result(seq, engine.preview(text))
    assert card.destination.topic == "tools"
    copied: list[str] = []
    monkeypatch.setattr(card, "clipboard_clear", lambda: None)
    monkeypatch.setattr(card, "clipboard_append", copied.append)
    palette._copy()
    assert copied == [card.destination.url]
    assert not browser.calls and not palette.calls["run"]
    palette.submit()
    assert palette.calls["run"] == [
        RunRequest(text, picks={PICK_KEY: "url:" + card.destination.url})
    ]
    assert not card.winfo_manager()


def test_surprise_shortcut_keeps_drafts_intact(palette: Any) -> None:
    palette.show("Zen", "", [])
    palette.set_text("open project")
    palette._surprise()
    assert palette.get_text() == "open project"
    assert not palette.lucky.winfo_manager() and not palette.calls["run"]
