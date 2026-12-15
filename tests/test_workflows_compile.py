from __future__ import annotations

from typing import Any

import pytest

from dex.storage.db import WorkflowRecord
from dex.workflows.compile import (
    UNNAMED_FLAG,
    compile_events,
    describe_wf_step,
    fill_template,
)
from dex.workflows.events import RecEvent, Recorder, RecorderError, Surface
from dex.workflows.match import closest_names, find_workflow, workflow_words
from dex.workflows.sources import UiaRecordSource

HOME = "https://learn.uwaterloo.ca/d2l/home"
H115 = "https://learn.uwaterloo.ca/d2l/home/1288843"


def page(tab: int = 7, url: str = HOME, title: str = "", ctx: str | None = "School") -> Surface:
    return Surface("page", "learn.uwaterloo.ca", url, title, "", ctx, tab)


def ev(ts: float, kind: str, surface: Surface | None = None, **data: Any) -> RecEvent:
    return RecEvent(ts, kind, surface or page(), data)


def anchored(events: list[RecEvent]) -> list[RecEvent]:
    """Start a recording the usual way (a typed navigation) so the tab is anchored."""
    first = events[0]
    nav = ev(first.ts - 1, "navigate", first.surface, url=HOME, title="Home", cause="typed")
    return [nav, *events]


def canonical(number: str = "115") -> list[RecEvent]:
    p115 = page(url=H115)
    title = f"Homepage - MATH {number} - Fall 2026"
    exam = f"MATH {number} Final Exam Information"
    pdf = "https://learn.uwaterloo.ca/files/x.pdf"
    return [
        ev(0.0, "open", page(url="about:newtab")),
        ev(
            0.5,
            "navigate",
            page(),
            url=HOME,
            title="Homepage - University of Waterloo",
            cause="typed",
        ),
        ev(1.0, "focus"),
        ev(5.0, "click", page(), name=f"MATH {number}", role="link", href=H115, nav=True),
        ev(5.4, "navigate", p115, url=H115, title=title, cause="link"),
        ev(9.0, "click", p115, name="Content", role="link", href="/d2l/le/content", nav=True),
        ev(9.5, "navigate", p115, url=H115 + "/content", title="Content", cause="link"),
        ev(14.0, "click", p115, name=exam, role="link", href=pdf, nav=False),
        ev(14.3, "download", p115, filename="exam-info.pdf", url=pdf),
    ]


def test_canonical_trace_compiles_to_four_steps_with_one_slot() -> None:
    draft = compile_events("open exam 115", canonical())
    assert draft.template == "exam {n1}"
    assert [(s.name, s.example, s.kind) for s in draft.slots] == [("n1", "115", "number")]
    kinds = [s.kind for s in draft.steps]
    assert kinds == ["open_page", "page_click", "page_click", "page_click"]
    opening = draft.steps[0]
    assert opening.descriptor == {
        "url": HOME, "title": "Homepage - University of Waterloo", "host": "learn.uwaterloo.ca",
        "context": "School", "mode": "url",
    }  # fmt: skip
    assert [(s.text, s.expect_nav) for s in draft.steps[1:]] == [
        ("MATH {n1}", True),
        ("Content", True),
        ("MATH {n1} Final Exam Information", False),
    ]
    assert draft.steps[3].flags == ["downloads exam-info.pdf"]
    assert draft.warnings == []
    assert describe_wf_step(draft.steps[1]) == 'click "MATH {n1}"'
    assert describe_wf_step(draft.steps[0]) == "open learn.uwaterloo.ca/d2l/home [School]"


def test_redirect_chain_collapses_into_the_navigation_that_started_it() -> None:
    events = [
        ev(0.0, "navigate", page(url="https://short.example/x"), url="https://short.example/x",
           title="", cause="typed"),
        ev(0.2, "navigate", page(), url="https://mid.example/", title="", cause="redirect"),
        ev(0.4, "navigate", page(), url=HOME, title="Homepage", cause="redirect"),
        ev(3.0, "navigate", page(), url=HOME, title="Homepage", cause="reload"),
    ]  # fmt: skip
    draft = compile_events("x", events)
    assert [s.kind for s in draft.steps] == ["open_page"]
    assert (
        draft.steps[0].descriptor["url"] == HOME
        and draft.steps[0].descriptor["title"] == "Homepage"
    )
    assert draft.steps[0].descriptor["host"] == "learn.uwaterloo.ca"


def test_open_with_url_merges_with_the_following_navigation() -> None:
    events = [
        ev(0.0, "open", page(url="https://a.test/")),
        ev(
            0.3,
            "navigate",
            page(url="https://a.test/"),
            url="https://a.test/",
            title="A",
            cause="typed",
        ),
    ]
    draft = compile_events("a", events)
    assert len(draft.steps) == 1 and draft.steps[0].descriptor["title"] == "A"


def test_navigation_within_1_5s_of_a_click_is_its_consequence_later_ones_are_not() -> None:
    events = [
        ev(0.0, "click", page(), name="Go", role="link", href="/x", nav=None),
        ev(1.4, "navigate", page(), url=H115, title="T", cause="link"),
        ev(10.0, "navigate", page(), url="https://typed.test/", title="Typed", cause="typed"),
        ev(10.5, "click", page(), name="Again", role="button", href="", nav=False),
        ev(12.5, "navigate", page(), url="https://late.test/", title="Late", cause="link"),
    ]  # fmt: skip
    draft = compile_events("x", anchored(events))
    assert [s.kind for s in draft.steps] == ["open_page", "page_click", "open_page", "page_click"]
    assert draft.steps[1].expect_nav is True
    assert draft.steps[3].expect_nav is False  # the late link navigation is not attributed


def test_new_tab_opened_by_a_click_is_a_consequence() -> None:
    events = [
        ev(0.0, "click", page(tab=1), name="Open in new tab", role="link", href="/n", nav=True),
        ev(0.4, "open", page(tab=2, url="https://learn.uwaterloo.ca/n")),
        ev(0.6, "navigate", page(tab=2, url="https://learn.uwaterloo.ca/n"),
           url="https://learn.uwaterloo.ca/n", title="N", cause="link"),
    ]  # fmt: skip
    draft = compile_events("x", anchored(events))
    assert [s.kind for s in draft.steps] == ["open_page", "page_click"]
    assert draft.steps[1].expect_nav


def test_unnamed_click_is_flagged() -> None:
    click = ev(0, "click", page(), name="", role="button", href="", nav=False)
    draft = compile_events("x", anchored([click]))
    assert draft.steps[1].flags == [UNNAMED_FLAG]


def test_number_not_in_any_step_stays_constant_with_a_warning() -> None:
    draft = compile_events("exam 999", canonical())
    assert draft.slots == [] and draft.template == "exam 999"
    assert draft.warnings == [
        "999 does not appear in any recorded step; this workflow will not vary with it"
    ]


def test_opaque_url_with_the_number_in_the_title_becomes_by_title() -> None:
    events = [
        ev(0.0, "navigate", page(url=H115), url=H115, title="Homepage - MATH 115 - Fall 2026",
           cause="typed"),
    ]  # fmt: skip
    draft = compile_events("math 115", events)
    d = draft.steps[0].descriptor
    assert d["mode"] == "by_title" and d["title"] == "Homepage - MATH {n1} - Fall 2026"
    assert d["host"] == "learn.uwaterloo.ca" and d["url"] == H115
    assert draft.template == "math {n1}"


def test_number_in_the_url_becomes_a_url_template() -> None:
    url = "https://courses.test/course/115/overview"
    events = [ev(0.0, "navigate", page(url=url), url=url, title="Course", cause="typed")]
    draft = compile_events("course 115", events)
    d = draft.steps[0].descriptor
    assert d["mode"] == "url" and d["url"] == "https://courses.test/course/{n1}/overview"


def test_toggle_slot_word_and_number() -> None:
    draft = compile_events("math exam 115", canonical())
    assert draft.template == "math exam {n1}"
    draft.toggle_slot("115")  # number -> constant
    assert draft.slots == [] and draft.template == "math exam 115"
    assert [s.text for s in draft.steps[1:2]] == ["MATH 115"]
    draft.toggle_slot("115")
    assert draft.template == "math exam {n1}"
    draft.toggle_slot("math")  # word -> slot
    assert draft.template == "{w1} exam {n1}"
    assert [(s.name, s.example, s.kind) for s in draft.slots] == [
        ("w1", "math", "word"),
        ("n1", "115", "number"),
    ]
    assert draft.steps[1].text == "{w1} {n1}"
    draft.toggle_slot("math")
    assert draft.template == "math exam {n1}"
    draft.toggle_slot("unknown")  # tokens that are not in the name are ignored
    assert draft.template == "math exam {n1}"


def test_rename_reruns_slot_detection_on_the_same_events() -> None:
    draft = compile_events("exam 115", canonical())
    draft.rename("final exam 115 review")
    assert draft.template == "final exam {n1} review"
    draft.rename("open the workflow exam")
    assert draft.template == "exam" and draft.slots == []


def test_remove_step() -> None:
    draft = compile_events("exam 115", canonical())
    draft.remove_step(2)
    assert [s.text for s in draft.steps][1:] == ["MATH {n1}", "MATH {n1} Final Exam Information"]
    draft.remove_step(99)
    assert len(draft.steps) == 3


def test_step_cap_is_40() -> None:
    events = [
        ev(float(i), "keys", page(), combo=f"ctrl+{chr(97 + i % 26)}{i // 26}") for i in range(60)
    ]
    events = [
        ev(float(i), "click", page(), name=f"Item {i}", role="link", href="", nav=False)
        for i in range(60)
    ]
    draft = compile_events("big", events)
    assert len(draft.steps) == 40
    assert "only the first 40 steps were kept" in draft.warnings


def test_consecutive_identical_steps_and_events_collapse() -> None:
    events = [
        ev(0.0, "keys", page(), combo="ctrl+f"),
        ev(0.1, "keys", page(), combo="ctrl+f"),
        ev(5.0, "click", page(), name="A", role="link", href="", nav=False),
        ev(9.0, "click", page(), name="A", role="link", href="", nav=False),
    ]
    draft = compile_events("x", anchored(events))
    assert [(s.kind, s.text) for s in draft.steps] == [
        ("open_page", "Home"), ("keys", "ctrl+f"), ("page_click", "A"),
    ]  # fmt: skip
    assert describe_wf_step(draft.steps[1]) == "press Ctrl+F"


def test_window_surface_events_compile_to_app_and_ui_steps() -> None:
    def win(process: str, title: str = "") -> Surface:
        return Surface("window", process=process, title=title)

    events = [
        ev(0, "focus", win("hermes", "Hermes")),
        ev(1, "focus", win("hermes", "Hermes")),
        ev(2, "click", win("hermes"), name="Chats 115", role="button"),
        ev(3, "keys", win("hermes"), combo="ctrl+k"),
        ev(4, "open", win("notepad", "Untitled")),
        ev(5, "click", win("notepad"), name="", role="button"),
    ]
    draft = compile_events("chats 115", events)
    assert [s.kind for s in draft.steps] == [
        "app_focus",
        "ui_click",
        "keys",
        "app_focus",
        "ui_click",
    ]
    assert draft.steps[0].descriptor == {"process": "hermes", "title": "Hermes"}
    assert draft.steps[1].text == "Chats {n1}" and draft.slots[0].example == "115"
    assert draft.steps[4].flags == [UNNAMED_FLAG]
    assert describe_wf_step(draft.steps[0]) == "focus Hermes"


def test_page_focus_events_are_dropped() -> None:
    assert compile_events("x", [ev(0, "focus")]).steps == []


def test_fill_template() -> None:
    assert fill_template("MATH {n1} {w1} {n2}", {"n1": "117", "w1": "x"}) == "MATH 117 x {n2}"


# ---- recorder
class FakeSource:
    name = "fake"

    def __init__(self, ok: bool = True, why: str = "") -> None:
        self.ok, self.why = ok, why
        self.sink: Any = None
        self.stopped = False

    def available(self) -> tuple[bool, str]:
        return self.ok, self.why

    async def start(self, sink: Any) -> None:
        self.sink = sink

    async def stop(self) -> None:
        self.stopped = True


async def test_recorder_lifecycle_and_limits() -> None:
    src = FakeSource()
    now = [0.0]
    rec = Recorder([src], max_events=3, max_seconds=600, clock=lambda: now[0])
    seen: list[str] = []
    limits: list[bool] = []
    rec.on_event = lambda e: seen.append(e.kind)
    rec.on_limit = lambda: limits.append(True)
    await rec.start("exam 115")
    assert rec.active and rec.name == "exam 115" and rec.event_count == 0
    src.sink(ev(0, "click", page(), name="a"))
    src.sink(ev(1, "click", page(), name="b"))
    assert rec.event_count == 2 and not rec.limit_reached()
    src.sink(ev(2, "click", page(), name="c"))
    assert rec.limit_reached() and limits == [True]
    src.sink(ev(3, "click", page(), name="d"))
    events = await rec.stop()
    assert [e.data["name"] for e in events] == ["a", "b", "c"] and not rec.active and src.stopped
    src.sink(ev(4, "click", page(), name="late"))
    assert rec.event_count == 0 and seen == ["click"] * 3

    await rec.start("again")
    now[0] = 601.0
    assert rec.limit_reached()
    src.sink(ev(5, "click", page(), name="x"))
    assert rec.event_count == 0 and limits == [True, True]
    with pytest.raises(RecorderError, match="already recording"):
        await rec.start("third")


async def test_recorder_start_reports_why_no_source_is_available() -> None:
    rec = Recorder([FakeSource(False, "browser extension not connected"), UiaRecordSource()])
    with pytest.raises(RecorderError, match="^browser extension not connected$"):
        await rec.start("x")
    assert not rec.active
    with pytest.raises(RecorderError, match="no recording source available"):
        await Recorder([UiaRecordSource()]).start("x")
    ok, why = UiaRecordSource().available()
    assert (ok, why) == (False, "not implemented")


def test_event_round_trip_and_tolerant_parsing() -> None:
    e = RecEvent(1.5, "click", Surface("page", "h", "u", "t", "", "School", 3), {"name": "x"})
    again = RecEvent.from_dict(e.to_dict())
    assert again == e
    assert RecEvent.from_dict({"kind": "bogus"}) is None and RecEvent.from_dict("x") is None
    camel = RecEvent.from_dict({"kind": "focus", "surface": {"tabId": 4, "kind": "page"}, "ts": 2})
    assert camel is not None and camel.surface.tab_id == 4 and camel.data == {}


# ---- matching
def record(
    name: str, template: str, slots: list[str] | None = None, used: float | None = None, i: int = 1
) -> WorkflowRecord:
    return WorkflowRecord(
        i, name, template, [{"name": s, "example": "1", "kind": "number"} for s in slots or []],
        [], 100.0 + i, 100.0 + i, 0, used,
    )  # fmt: skip


EXAM = record("exam 115", "exam {n1}", ["n1"])


@pytest.mark.parametrize(
    ("words", "values"),
    [
        ("117 exam", {"n1": "117"}),
        ("exam one seventeen", {"n1": "117"}),
        ("exam 117", {"n1": "117"}),
        ("the exam 117", {"n1": "117"}),
        ("exma 117", {"n1": "117"}),
        ("exams 117", {"n1": "117"}),
    ],
)
def test_matching_extracts_slot_values(words: str, values: dict[str, str]) -> None:
    m = find_workflow(words, [EXAM])
    assert m is not None and m.values == values and m.constants == 1


@pytest.mark.parametrize("words", ["117", "exam", "exam 117 extra", "quiz 117", "exam 117 118"])
def test_matching_rejects(words: str) -> None:
    assert find_workflow(words, [EXAM]) is None


def test_workflow_words_extraction() -> None:
    assert workflow_words("workflow 117 exam") == "117 exam"
    assert workflow_words("run workflow exam one seventeen") == "exam 117"
    assert workflow_words("exam 117 workflow") == "exam 117"
    assert workflow_words("run the exam 117 workflow") == "exam 117"
    assert workflow_words("do the workflow exam 117") == "exam 117"
    assert workflow_words("learn") is None and workflow_words("workflow") is None
    assert workflow_words("the workflow engine docs") == "engine docs"


def test_best_match_prefers_more_constants_then_recent_use() -> None:
    generic = record("any 115", "{n1}", ["n1"], i=1)
    exam = record("exam 115", "exam {n1}", ["n1"], i=2)
    best = find_workflow("exam 117", [generic, exam])
    assert best is not None and best.workflow.id == 2
    final = record("final exam 115", "final exam {n1}", ["n1"], i=3)
    assert find_workflow("exam 117", [exam, final]).workflow.id == 2  # type: ignore[union-attr]
    best = find_workflow("final exam 117", [exam, final])
    assert best is not None and best.workflow.id == 3
    a = record("exam 115", "exam {n1}", ["n1"], used=500.0, i=4)
    b = record("exam 115 copy", "exam {n1}", ["n1"], used=900.0, i=5)
    assert find_workflow("exam 117", [a, b]).workflow.id == 5  # type: ignore[union-attr]
    assert find_workflow("exam 117", [b, a]).workflow.id == 5  # type: ignore[union-attr]


def test_word_slot_takes_the_leftover_words() -> None:
    wf = record("math exam", "{w1} exam", ["w1"])
    wf.slots = [{"name": "w1", "example": "math", "kind": "word"}]
    m = find_workflow("physics exam", [wf])
    assert m is not None and m.values == {"w1": "physics"}
    assert find_workflow("exam", [wf]) is None


def test_closest_names() -> None:
    names = closest_names("exms", [EXAM, record("grades", "grades", i=2)])
    assert names[0] == "exam 115"


# ---- anchoring: every click/keys step acts on a known tab
def test_switching_to_an_existing_tab_inserts_an_open_page() -> None:
    home = page(url=HOME, title="Homepage - University of Waterloo")
    p115 = page(url=H115)
    title = "Homepage - MATH 115 - Fall 2026"
    events = [
        ev(0.0, "focus", home),
        ev(5.0, "click", page(), name="MATH 115", role="link", href=H115, nav=True),
        ev(5.4, "navigate", p115, url=H115, title=title, cause="link"),
        ev(9.0, "click", p115, name="Content", role="link", href="/c", nav=True),
    ]
    draft = compile_events("exam 115", events)
    assert [(s.kind, s.text) for s in draft.steps] == [
        ("open_page", "Homepage - University of Waterloo"),
        ("page_click", "MATH {n1}"),
        ("page_click", "Content"),
    ]
    first = draft.steps[0].descriptor
    assert first["url"] == HOME and first["context"] == "School" and first["mode"] == "url"
    assert first["host"] == "learn.uwaterloo.ca" and draft.steps[0].flags == []
    assert describe_wf_step(draft.steps[0]) == "open learn.uwaterloo.ca/d2l/home [School]"
    assert draft.steps[1].expect_nav and draft.template == "exam {n1}"


def test_synthesized_open_page_follows_the_normal_templating_rules() -> None:
    title = "Homepage - MATH 115 - Fall 2026"
    events = [
        ev(0.0, "focus", page(url=H115, title=title)),
        ev(3.0, "click", page(url=H115), name="Content", role="link", href="/c", nav=False),
    ]
    draft = compile_events("math 115", events)
    d = draft.steps[0].descriptor
    assert d["mode"] == "by_title" and d["title"] == "Homepage - MATH {n1} - Fall 2026"
    url = "https://courses.test/course/115/overview"
    keys = ev(0, "keys", page(url=url, title="Course"), combo="ctrl+f")
    draft = compile_events("course 115", [keys])
    assert draft.steps[0].descriptor["url"] == "https://courses.test/course/{n1}/overview"


def test_switching_tabs_mid_recording_inserts_another_open_page() -> None:
    other = page(tab=9, url="https://other.test/inbox", title="Inbox", ctx=None)
    events = [
        ev(0.0, "navigate", page(), url=HOME, title="Home", cause="typed"),
        ev(4.0, "click", page(), name="First", role="link", href="", nav=False),
        ev(8.0, "focus", other),
        ev(9.0, "click", other, name="Second", role="button", href="", nav=False),
        ev(12.0, "click", other, name="Third", role="button", href="", nav=False),
        ev(15.0, "keys", page(), combo="ctrl+f"),
    ]
    draft = compile_events("x", events)
    assert [(s.kind, s.text) for s in draft.steps] == [
        ("open_page", "Home"), ("page_click", "First"),
        ("open_page", "Inbox"), ("page_click", "Second"), ("page_click", "Third"),
        ("open_page", "Home"), ("keys", "ctrl+f"),
    ]  # fmt: skip
    assert draft.steps[2].descriptor["context"] == ""
    assert draft.steps[5].descriptor["url"] == HOME  # back on the first tab


def test_a_click_that_opens_a_new_tab_moves_the_anchor_without_an_open_page() -> None:
    new = page(tab=2, url="https://learn.uwaterloo.ca/n", title="New")
    events = [
        ev(0.0, "navigate", page(tab=1), url=HOME, title="Home", cause="typed"),
        ev(3.0, "click", page(tab=1), name="Open in new tab", role="link", href="/n", nav=True),
        ev(3.4, "open", new, url="https://learn.uwaterloo.ca/n"),
        ev(3.6, "navigate", new, url="https://learn.uwaterloo.ca/n", title="New", cause="link"),
        ev(8.0, "click", new, name="Inside", role="button", href="", nav=False),
    ]
    draft = compile_events("x", events)
    assert [s.kind for s in draft.steps] == ["open_page", "page_click", "page_click"]
    # the same without an `open` event: the first event on a new tab right after a nav click
    quiet = [e for e in events if e.kind not in ("open", "navigate") or e.surface.tab_id == 1]
    quiet[-1] = ev(3.8, "click", new, name="Inside", role="button", href="", nav=False)
    assert [s.kind for s in compile_events("x", quiet).steps] == [
        "open_page", "page_click", "page_click",
    ]  # fmt: skip
    late = [*events[:2], ev(9.0, "click", new, name="Late", role="button", href="", nav=False)]
    assert [s.kind for s in compile_events("x", late).steps] == [
        "open_page", "page_click", "open_page", "page_click",
    ]  # fmt: skip


def test_a_typed_first_navigation_is_not_duplicated() -> None:
    events = [
        ev(0.0, "open", page(url="about:newtab")),
        ev(0.5, "navigate", page(), url=HOME, title="Home", cause="typed"),
        ev(2.0, "click", page(), name="Go", role="link", href="", nav=False),
    ]
    assert [s.kind for s in compile_events("x", events).steps] == ["open_page", "page_click"]
    assert [s.kind for s in compile_events("x", events[1:]).steps] == ["open_page", "page_click"]


def test_a_first_window_click_or_keys_gets_its_app_focus() -> None:
    hermes = Surface("window", process="hermes", title="Hermes")
    notepad = Surface("window", process="notepad", title="Untitled")
    events = [
        ev(0, "click", hermes, name="Chats", role="button"),
        ev(1, "keys", hermes, combo="ctrl+k"),
        ev(2, "keys", notepad, combo="ctrl+s"),
    ]
    draft = compile_events("x", events)
    assert [(s.kind, s.text) for s in draft.steps] == [
        ("app_focus", "hermes"), ("ui_click", "Chats"), ("keys", "ctrl+k"),
        ("app_focus", "notepad"), ("keys", "ctrl+s"),
    ]  # fmt: skip
    only_keys = compile_events("x", [ev(0, "keys", hermes, combo="ctrl+k")])
    assert [s.kind for s in only_keys.steps] == ["app_focus", "keys"]
