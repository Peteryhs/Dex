# ruff: noqa: F811
from __future__ import annotations

import time
from typing import Any

from dex.client import call_daemon
from dex.workflows.compile import WorkflowDraft, compile_events
from tests.test_ui_daemon import running_daemon  # noqa: F401  (pytest fixture)
from tests.test_workflows_compile import canonical


class Source:
    name = "fake"
    sink: Any = None

    def available(self) -> tuple[bool, str]:
        return True, ""

    async def start(self, sink: Any) -> None:
        Source.sink = sink

    async def stop(self) -> None:
        return None


class Pal:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def post(self, fn: Any) -> None:
        fn()

    def hide(self) -> None:
        self.calls.append(("hide",))

    def quit(self) -> None:
        return None

    def show(self, *a: Any) -> None:
        self.calls.append(("show",))

    def notice_text(self, text: str, level: str = "info") -> None:
        self.calls.append(("notice", text))

    def show_review(self, draft: WorkflowDraft, templates: set[str]) -> None:
        self.calls.append(("review", draft.template, len(draft.steps), sorted(templates)))


class Ind:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def update(self, name: str, steps: int) -> None:
        self.calls.append(("update", name, steps))

    def show(self) -> None:
        self.calls.append(("show",))

    def hide(self) -> None:
        self.calls.append(("hide",))


def wait_for(predicate: Any, seconds: float = 5.0) -> None:
    deadline = time.time() + seconds
    while not predicate() and time.time() < deadline:
        time.sleep(0.01)


def test_recording_hooks_drive_the_palette_and_the_indicator(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    config, daemon, _thread = running_daemon
    pal, ind = Pal(), Ind()
    daemon.palette, daemon.badge = pal, ind
    daemon.recorder.sources = [Source()]
    started = call_daemon(config, "dex.run", {"utterance": "learn workflow exam 115"})
    assert started["ok"] and ("hide",) in pal.calls and ("show",) in ind.calls
    refused = call_daemon(config, "dex.run", {"utterance": "open learn"})
    assert refused["ok"] is False
    assert refused["plan"]["errors"] == ["finish or cancel the recording first"]
    for event in canonical():
        Source.sink(event)
    wait_for(lambda: ind.calls[-1] == ("update", "exam 115", 4))
    assert ind.calls[-1] == ("update", "exam 115", 4)
    daemon._show_palette()  # summoning the palette while recording finishes it
    wait_for(lambda: any(c[0] == "review" for c in pal.calls))
    assert ("review", "exam {n1}", 4, []) in pal.calls
    wait_for(lambda: ind.calls[-1] == ("hide",))
    assert ind.calls[-1] == ("hide",) and not daemon.recorder.active
    assert daemon.db.workflows_all() == []  # saved only when the review is confirmed
    daemon._palette_save_workflow(compile_events("open exam 115", canonical()))
    assert [w.template for w in daemon.db.workflows_all()] == ["exam {n1}"]


def test_limits_and_stop_recording_go_to_review_when_a_palette_exists(running_daemon) -> None:  # type: ignore[no-untyped-def]  # noqa: F811
    config, daemon, _thread = running_daemon
    pal, ind = Pal(), Ind()
    daemon.palette, daemon.badge = pal, ind
    daemon.recorder.sources = [Source()]
    daemon.recorder.max_events = 2
    call_daemon(config, "dex.run", {"utterance": "learn workflow exam 115"})
    for event in canonical()[:5]:
        Source.sink(event)
    wait_for(lambda: any(c[0] == "review" for c in pal.calls))
    assert any(c[0] == "review" for c in pal.calls)  # the 300-event cap, here 2
    assert daemon.recorder.event_count == 0 and not daemon.recorder.active

    pal.calls.clear()
    daemon.recorder.max_events = 300
    call_daemon(config, "dex.run", {"utterance": "learn workflow exam 115"})
    for event in canonical():
        Source.sink(event)
    stopped = call_daemon(config, "dex.run", {"utterance": "stop recording"})
    assert stopped["ok"] and "review workflow 'exam 115'" in stopped["results"][0]["detail"]
    wait_for(lambda: any(c[0] == "review" for c in pal.calls))
    assert ("review", "exam {n1}", 4, []) in pal.calls
    assert daemon.db.workflows_all() == []
    call_daemon(config, "dex.run", {"utterance": "learn workflow empty one"})
    nothing = call_daemon(config, "dex.run", {"utterance": "stop recording"})
    assert nothing["ok"] is False and nothing["results"][0]["detail"] == "Nothing was recorded"
