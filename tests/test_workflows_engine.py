from __future__ import annotations

from typing import Any

import pytest

from dex.config import Config
from dex.engine import DexEngine
from dex.storage.db import Database
from dex.types import AxNode, StepKind
from dex.workflows.compile import compile_events
from dex.workflows.events import RecEvent, Recorder, Surface
from tests.fakes import FakeAgent, FakeAppAdapter, FakeBrowser, FakeProcessAdapter
from tests.fixtures.build import LEARN_115, LEARN_117
from tests.test_workflows_compile import H115, HOME, canonical, ev, page

H117 = "https://learn.uwaterloo.ca/d2l/home/1288774"
CONTENT = H117 + "/content"


def node(i: str, name: str, role: str = "link") -> AxNode:
    return AxNode(i, name, role)


def course_browser(delay: int = 0, exam_117: list[AxNode] | None = None, **kw: Any) -> FakeBrowser:
    pages = {
        HOME: [node("n1", "MATH 115"), node("n2", "MATH 117"), node("n9", "Calendar")],
        H117: [node("n3", "Content"), node("n8", "Syllabus")],
        H115: [node("n5", "Content")],
        CONTENT: exam_117
        if exam_117 is not None
        else [node("n4", "MATH 117 Final Exam Information"), node("n7", "Course Schedule")],
        H115 + "/content": [node("n6", "MATH 115 Final Exam Information")],
    }
    nav = {
        HOME: {"n1": H115, "n2": H117},
        H117: {"n3": CONTENT},
        H115: {"n5": H115 + "/content"},
    }
    return FakeBrowser(pages, nav=nav, nav_delay=delay, **kw)


def make_engine(
    config: Config, db: Database, browser: FakeBrowser | None = None
) -> tuple[DexEngine, FakeBrowser]:
    config.browser.page_wait_s = 0.3
    browser = browser or course_browser()
    engine = DexEngine(
        config, db, FakeAppAdapter(), FakeProcessAdapter(), browser, {"hermes": FakeAgent()}
    )
    engine.poll_interval_s = 0.005
    return engine, browser


def save(db: Database, name: str, events: list[RecEvent]) -> int:
    draft = compile_events(name, events)
    record = draft.to_record()
    return db.workflow_save(draft.name, draft.template, record["slots"], record["steps"], 1000.0)


def clicks(browser: FakeBrowser) -> list[str]:
    return [c[2] for c in browser.calls if c[0] == "click"]


# ---- planning
def test_plan_expands_into_ordinary_steps(config: Config, synced_db: Database) -> None:
    wid = save(synced_db, "exam 115", canonical())
    engine, _ = make_engine(config, synced_db)
    plan = engine.plan("run workflow exam 117")
    assert plan.errors == []
    assert [s.kind for s in plan.steps] == [
        StepKind.URL_OPEN, StepKind.PAGE_CLICK, StepKind.PAGE_CLICK, StepKind.PAGE_CLICK,
    ]  # fmt: skip
    first, *rest = plan.steps
    assert first.url == HOME and first.context == "School"
    assert [(s.query, s.expect_nav) for s in rest] == [
        ("MATH 117", True),
        ("Content", True),
        ("MATH 117 Final Exam Information", False),
    ]
    assert all(s.workflow_id == wid and s.slot_key == "n1=117" for s in plan.steps)
    assert [s.wf_step for s in plan.steps] == [0, 1, 2, 3]
    entry = plan.trace[0]
    assert entry["rule"] == "workflow" and entry["workflow"] == "exam 115"
    assert entry["slots"] == {"n1": "117"} and len(entry["steps"]) == 4
    pv = engine.preview("exam one seventeen workflow")
    assert [s.text for s in pv.steps][1] == 'click "MATH 117"'
    assert pv.steps[0].text == "open learn.uwaterloo.ca/d2l/home [School]"


@pytest.mark.parametrize(
    "text", ["open workflow 117 exam", "run workflow exam one seventeen", "exam 117 workflow"]
)
def test_invocation_forms(config: Config, synced_db: Database, text: str) -> None:
    save(synced_db, "exam 115", canonical())
    engine, _ = make_engine(config, synced_db)
    plan = engine.plan(text)
    assert plan.errors == [] and plan.steps[1].query == "MATH 117", text


def test_no_match_error_lists_the_closest_names(config: Config, synced_db: Database) -> None:
    save(synced_db, "exam 115", canonical())
    engine, _ = make_engine(config, synced_db)
    assert engine.plan("run workflow quiz 117").errors == [
        "no workflow matching 'quiz 117' (closest: exam 115)"
    ]
    assert engine.plan("run workflow exam 117 118").errors[0].startswith("no workflow matching")
    empty, _ = make_engine(config, Database())
    assert empty.plan("run workflow exam 117").errors == ["no workflow matching 'exam 117'"]


def test_without_the_word_workflow_nothing_changes(config: Config, synced_db: Database) -> None:
    save(synced_db, "exam 115", canonical())
    engine, _ = make_engine(config, synced_db)
    assert engine.plan("exam 117").errors  # implicit open stays strict
    assert engine.plan("open learn").steps[0].url == "https://learn.uwaterloo.ca/"


def test_recording_commands_parse_and_do_not_combine(config: Config, synced_db: Database) -> None:
    engine, _ = make_engine(config, synced_db)
    for text, kind, name in [
        ("learn workflow exam 115", StepKind.REC_START, "exam 115"),
        ("record a new workflow exam 115", StepKind.REC_START, "exam 115"),
        ("teach workflow grades", StepKind.REC_START, "grades"),
        ("stop recording", StepKind.REC_STOP, ""),
        ("finish recording.", StepKind.REC_STOP, ""),
        ("done recording", StepKind.REC_STOP, ""),
        ("cancel recording", StepKind.REC_CANCEL, ""),
    ]:
        plan = engine.plan(text)
        assert plan.errors == [] and (plan.steps[0].kind, plan.steps[0].name) == (kind, name), text
    for text in ("stop recording and open learn", "open learn, then learn workflow x"):
        assert engine.plan(text).errors == [
            "recording commands can't be combined with other commands"
        ]
    assert engine.plan("learn workflow").errors == ["name the workflow: 'learn workflow <name>'"]
    assert engine.plan("learn").steps[0].url == "https://learn.uwaterloo.ca/"


def test_by_title_open_resolves_on_the_recorded_host(config: Config, synced_db: Database) -> None:
    events = [
        ev(0.0, "navigate", page(url=H115), url=H115, title="Homepage - MATH 115 - Fall 2026",
           cause="typed"),
    ]  # fmt: skip
    save(synced_db, "math 115", events)
    engine, _ = make_engine(config, synced_db)
    ok = engine.plan("run workflow math 117")
    assert ok.errors == [] and ok.steps[0].url == LEARN_117 and not ok.steps[0].tentative
    assert engine.plan("run workflow math 115").steps[0].url == LEARN_115  # digit-lock
    missing = engine.plan("run workflow math 999").steps[0]
    assert missing.url == "" and missing.tentative
    assert (
        missing.wf_error
        == "couldn't find the 'Homepage - MATH 999 - Fall 2026' page on learn.uwaterloo.ca"
    )
    pv = engine.preview("run workflow math 999")
    assert pv.steps[0].tentative


async def test_unresolved_by_title_fails_without_a_web_search(
    config: Config, synced_db: Database
) -> None:
    events = [
        ev(0.0, "navigate", page(url=H115), url=H115, title="Homepage - MATH 115 - Fall 2026",
           cause="typed"),
        ev(4.0, "click", page(url=H115), name="Content", role="link", href="", nav=False),
    ]  # fmt: skip
    save(synced_db, "math 115", events)
    engine, browser = make_engine(config, synced_db)
    result = await engine.run("run workflow math 999")
    assert not result.ok
    assert result.results[0].detail == (
        "couldn't find the 'Homepage - MATH 999 - Fall 2026' page on learn.uwaterloo.ca"
    )
    assert len(result.results) == 1
    assert [c for c in browser.calls if c[0] == "open_url"] == []


def test_unnamed_clicks_do_not_replay(config: Config, synced_db: Database) -> None:
    click = ev(0, "click", page(), name="", role="button", href="", nav=False)
    save(synced_db, "x y", [click])
    engine, _ = make_engine(config, synced_db)
    step = engine.plan("run workflow x y").steps[1]  # step 0 is the synthesized open_page
    assert step.wf_error == "step 2 is an unnamed element and can't be replayed"


# ---- replay
async def test_canonical_workflow_replays_with_117_and_never_clicks_115(
    config: Config, synced_db: Database
) -> None:
    save(synced_db, "exam 115", canonical())
    engine, browser = make_engine(config, synced_db, course_browser(delay=2))
    result = await engine.run("run workflow exam 117")
    assert result.ok, [r.detail for r in result.results]
    assert [r.detail for r in result.results][1:] == [
        "clicked 'MATH 117'",
        "clicked 'Content'",
        "clicked 'MATH 117 Final Exam Information'",
    ]
    assert clicks(browser) == ["n2", "n3", "n4"]  # n1 is MATH 115
    assert browser.current_url == CONTENT
    assert [c for c in browser.calls if c[0] == "open_url"][0][1] == HOME
    assert all(r.warning == "" for r in result.results)
    # the navigation was awaited: each click came after the previous page had loaded
    order = [c[0] for c in browser.calls]
    assert order.index("tab_info") < order.index("click")
    wf = synced_db.workflows_all()[0]
    assert wf.uses == 1 and wf.last_used is not None
    assert synced_db.choices_list() == []  # workflows never touch learned choices


async def test_replay_with_115_uses_115(config: Config, synced_db: Database) -> None:
    save(synced_db, "exam 115", canonical())
    engine, browser = make_engine(config, synced_db)
    result = await engine.run("exam 115 workflow")
    assert result.ok and clicks(browser) == ["n1", "n5", "n6"]


async def test_a_click_that_never_navigates_warns_and_continues(
    config: Config, synced_db: Database
) -> None:
    save(synced_db, "exam 115", canonical())
    browser = course_browser()
    browser.nav = {}  # nothing navigates
    engine, _ = make_engine(config, synced_db, browser)
    config.browser.page_wait_s = 0.1
    result = await engine.run("run workflow exam 117")
    assert result.results[1].warning == "page did not change after clicking 'MATH 117'"
    assert result.results[1].ok is True  # the warning does not fail the step


async def test_stop_and_ask_then_resume_stores_an_override(
    config: Config, synced_db: Database
) -> None:
    wid = save(synced_db, "exam 115", canonical())
    page117 = [
        node("n10", "M117 Final Exam Formula Sheet"),
        node("n11", "MATH 117 Syllabus"),
        node("n12", "MATH 117 Lecture Notes"),
        node("n13", "Calendar"),
    ]
    engine, browser = make_engine(config, synced_db, course_browser(exam_117=page117))
    result = await engine.run("run workflow exam 117")
    assert not result.ok and result.needs_choice is not None
    choice = result.needs_choice
    assert choice.prompt == "Which one is 'MATH 117 Final Exam Information'?"
    assert sorted(choice.options) == ["MATH 117 Lecture Notes", "MATH 117 Syllabus"]
    assert "M117 Final Exam Formula Sheet" not in choice.options  # digit-lock failure
    assert (choice.workflow_id, choice.wf_step, choice.slot_key) == (wid, 3, "n1=117")
    assert choice.resume_token
    assert synced_db.workflows_all()[0].uses == 0
    pick = choice.options.index("MATH 117 Syllabus")
    done = await engine.resume(choice.resume_token, pick)
    assert done.ok and done.results[-1].detail == "clicked 'MATH 117 Syllabus'"
    assert clicks(browser)[-1] == "n11"
    assert synced_db.override_get(wid, 3, "n1=117") == "MATH 117 Syllabus"
    assert synced_db.workflows_all()[0].uses == 1
    entry = synced_db.learn_entries()[0]
    assert entry.action == "override" and entry.value == "MATH 117 Syllabus"
    # the token is single use
    again = await engine.resume(choice.resume_token, pick)
    assert not again.ok and again.plan.errors == ["that question is no longer pending"]
    # a second run with 117 uses the override: no prompt
    engine2, browser2 = make_engine(config, synced_db, course_browser(exam_117=page117))
    second = await engine2.run("run workflow exam 117")
    assert second.ok and second.needs_choice is None and clicks(browser2)[-1] == "n11"
    # 115 is unaffected
    engine3, browser3 = make_engine(config, synced_db)
    third = await engine3.run("run workflow exam 115")
    assert third.ok and clicks(browser3)[-1] == "n6"
    assert engine3.plan("run workflow exam 115").steps[3].query == "MATH 115 Final Exam Information"
    assert engine2.plan("run workflow exam 117").steps[3].query == "MATH 117 Syllabus"


async def test_resume_token_expires_and_abandoning(config: Config, synced_db: Database) -> None:
    save(synced_db, "exam 115", canonical())
    page117 = [node("n11", "MATH 117 Syllabus")]
    engine, _ = make_engine(config, synced_db, course_browser(exam_117=page117))
    clock = [1000.0]
    engine.learner.clock = lambda: clock[0]
    result = await engine.run("run workflow exam 117")
    token = result.needs_choice.resume_token  # type: ignore[union-attr]
    clock[0] += 301
    late = await engine.resume(token, 0)
    assert not late.ok and "expired" in late.plan.errors[0]
    result = await engine.run("run workflow exam 117")
    token = result.needs_choice.resume_token  # type: ignore[union-attr]
    abandoned = await engine.resume(token, -1)
    assert not abandoned.ok and abandoned.needs_choice is None
    gone = await engine.resume(token, 0)
    assert not gone.ok and gone.plan.errors == ["that question is no longer pending"]
    assert synced_db.override_get(1, 3, "n1=117") is None


async def test_no_candidates_at_all_is_a_plain_failure(config: Config, synced_db: Database) -> None:
    save(synced_db, "exam 115", canonical())
    engine, _ = make_engine(config, synced_db, course_browser(exam_117=[]))
    result = await engine.run("run workflow exam 117")
    assert not result.ok and result.needs_choice is None
    assert result.results[-1].detail == "no element matching 'MATH 117 Final Exam Information'"


async def test_a_bad_rating_does_not_touch_choices(config: Config, synced_db: Database) -> None:
    save(synced_db, "exam 115", canonical())
    engine, _ = make_engine(config, synced_db)
    await engine.run("run workflow exam 117")
    engine.feedback(None, "bad")
    engine.feedback(None, "good")
    assert synced_db.choices_list() == []
    assert [e for e in synced_db.learn_entries() if e.kind == "target"] == []


# ---- recording through the engine
class FakeSource:
    name = "fake"

    def __init__(self, ok: bool = True, why: str = "") -> None:
        self.ok, self.why = ok, why
        self.sink: Any = None

    def available(self) -> tuple[bool, str]:
        return self.ok, self.why

    async def start(self, sink: Any) -> None:
        self.sink = sink

    async def stop(self) -> None:
        return None


async def test_recording_flow_through_the_engine(config: Config, synced_db: Database) -> None:
    engine, _ = make_engine(config, synced_db)
    source = FakeSource()
    engine.recorder = Recorder([source])
    states: list[tuple[str, str]] = []
    engine.on_recording = lambda state, name: states.append((state, name))
    started = await engine.run("learn workflow exam 115")
    assert started.ok and "recording 'exam 115'" in started.results[0].detail
    assert engine.recorder.active and states == [("start", "exam 115")]
    refused = await engine.run("open learn")
    assert not refused.ok and refused.plan.errors == ["finish or cancel the recording first"]
    assert (await engine.run("lock", dry_run=True)).ok  # previews and dry runs are not refused
    for e in canonical():
        source.sink(e)
    stopped = await engine.run("stop recording")
    assert stopped.ok and "saved workflow 'exam 115' (4 steps)" in stopped.results[0].detail
    assert states[-1] == ("stop", "exam 115") and not engine.recorder.active
    [wf] = synced_db.workflows_all()
    assert wf.template == "exam {n1}" and len(wf.steps) == 4
    assert (await engine.run("run workflow exam 117")).ok


async def test_stop_with_nothing_recorded_and_cancel(config: Config, synced_db: Database) -> None:
    engine, _ = make_engine(config, synced_db)
    engine.recorder = Recorder([FakeSource()])
    assert not (await engine.run("stop recording")).ok
    await engine.run("learn workflow x")
    empty = await engine.run("stop recording")
    assert not empty.ok and empty.results[0].detail == "Nothing was recorded"
    assert synced_db.workflows_all() == []
    await engine.run("learn workflow x")
    cancelled = await engine.run("cancel recording")
    assert cancelled.ok and not engine.recorder.active and synced_db.workflows_all() == []
    assert (await engine.run("open learn", dry_run=True)).ok


async def test_recording_needs_an_available_source(config: Config, synced_db: Database) -> None:
    engine, _ = make_engine(config, synced_db)
    engine.recorder = Recorder([FakeSource(False, "browser extension not connected")])
    result = await engine.run("learn workflow x")
    assert not result.ok and result.results[0].detail == "browser extension not connected"
    assert (await engine.run("open learn")).ok  # nothing is recording, so commands run


async def test_review_hook_takes_over_instead_of_saving(
    config: Config, synced_db: Database
) -> None:
    engine, _ = make_engine(config, synced_db)
    source = FakeSource()
    engine.recorder = Recorder([source])
    held: list[Any] = []
    engine.review_hook = lambda draft: (held.append(draft), True)[1]
    await engine.run("learn workflow exam 115")
    for e in canonical():
        source.sink(e)
    result = await engine.run("stop recording")
    assert result.ok and synced_db.workflows_all() == [] and held[0].template == "exam {n1}"
    again = await engine.run("learn workflow y")
    draft = await engine.finish_recording()  # the palette path
    assert again.ok and draft is not None and draft.steps == []
    assert await engine.finish_recording() is None


def test_surface_import_keeps_modules_used() -> None:
    assert Surface and H117
