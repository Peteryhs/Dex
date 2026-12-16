from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest

from dex.config import Config
from dex.engine import DexEngine
from dex.storage.db import Database
from dex.types import AxNode, Plan, Step, StepKind
from tests.fakes import (
    FakeAgent,
    FakeAppAdapter,
    FakeBrowser,
    FakeProcessAdapter,
    StubEmbedder,
)
from tests.fixtures.build import GARDEN_CONSOLE, GEMINI, LEARN_117

LEARN = "https://learn.uwaterloo.ca/"
NOVEL = "https://duckduckgo.com/?q=!ducky+quarterly+llama+benchmarks"


@dataclass
class Rig:
    engine: DexEngine
    apps: FakeAppAdapter
    procs: FakeProcessAdapter
    browser: FakeBrowser
    agent: FakeAgent


def learn_browser(connected: bool = True) -> FakeBrowser:
    return FakeBrowser(
        pages={
            LEARN: [
                AxNode("n115", "MATH 115", "link"),
                AxNode("nset", "Settings", "button"),
                AxNode("n117t", "MATH 117 Tutorial Notes", "link"),
            ]
        },
        late_pages={LEARN: [AxNode("n117", "MATH 117", "link")]},
        connected=connected,
    )


@pytest.fixture
def make_rig(config: Config, synced_db: Database) -> Any:
    def make(browser: FakeBrowser | None = None, embedder: StubEmbedder | None = None) -> Rig:
        apps = FakeAppAdapter()
        procs = FakeProcessAdapter(["spotify", "discord"])
        browser = browser or learn_browser()
        agent = FakeAgent()
        engine = DexEngine(config, synced_db, apps, procs, browser, {"hermes": agent}, embedder)
        engine.poll_interval_s = 0.005
        return Rig(engine, apps, procs, browser, agent)

    return make


def steps(plan: Plan) -> list[dict[str, Any]]:
    assert plan.errors == []
    return [s.to_dict() for s in plan.steps]


GOTO_117 = [
    "Open Zen, and open learn, then go to math 117",
    "open zen and open learn then go to math one seventeen",
    "um hey dex can you open zen and uh open learn and then go to math one seventeen please",
    "Open Zen, and open Learn, then go to Math 117.",
]


@pytest.mark.parametrize("utterance", GOTO_117)
async def test_golden1_open_learn_go_to_math_117(make_rig: Any, utterance: str) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan(utterance)
    assert [s.kind for s in plan.steps] == [StepKind.URL_OPEN, StepKind.PAGE_GOTO]
    url, goto = plan.steps
    assert (url.url, url.context, url.container_id, url.warnings) == (LEARN, "School", "2", [])
    assert (goto.query, goto.fallback_host) == ("math 117", "learn.uwaterloo.ca")

    result = await rig.engine.run(utterance)
    assert result.ok and [r.ok for r in result.results] == [True, True]
    assert rig.apps.calls == []
    assert rig.browser.non_snapshot_calls() == [
        ("open_url", LEARN, "School", "2"),
        ("click", 1, "n117"),
    ]
    assert rig.browser.snapshots_taken == 3


def test_golden1_plans_identical_across_noise(make_rig: Any) -> None:
    rig: Rig = make_rig()
    plans = [steps(rig.engine.plan(u)) for u in GOTO_117]
    assert all(p == plans[0] for p in plans)


async def test_golden1_disconnected_falls_back_to_history(make_rig: Any) -> None:
    rig: Rig = make_rig(learn_browser(connected=False))
    result = await rig.engine.run("Open Zen, and open learn, then go to math 117")
    assert result.ok
    assert rig.browser.calls == [
        ("open_url", LEARN, "School", "2"),
        ("open_url", LEARN_117, "School", "2"),
    ]
    assert result.results[1].warning
    assert "extension" in result.results[1].warning


async def test_golden1_connected_but_node_never_appears_falls_back(
    make_rig: Any, config: Config
) -> None:
    config.browser.page_wait_s = 0.05
    rig: Rig = make_rig(FakeBrowser({LEARN: [AxNode("n115", "MATH 115", "link")]}))
    result = await rig.engine.run("open learn then go to math 117")
    assert result.ok
    assert rig.browser.non_snapshot_calls() == [
        ("open_url", LEARN, "School", "2"),
        ("open_url", LEARN_117, "School", "2"),
    ]
    assert "no link matching" in result.results[1].warning


async def test_session_carries_page_context_between_runs(make_rig: Any) -> None:
    rig: Rig = make_rig()
    await rig.engine.run("open learn")
    plan = rig.engine.plan("go to math 117")
    assert [s.kind for s in plan.steps] == [StepKind.URL_OPEN]
    result = await rig.engine.run("click math 117")
    assert result.ok and rig.browser.non_snapshot_calls()[-1] == ("click", 1, "n117")


async def test_click_without_page_is_an_error(make_rig: Any) -> None:
    rig: Rig = make_rig()
    result = await rig.engine.run("click math 117")
    assert not result.ok and result.plan.errors


MODEL_GARDEN = [
    "open google's vertex ai model garden page",
    "Open Google's Vertex AI model garden page.",
    "please open the google vertex ai model garden",
]


@pytest.mark.parametrize("utterance", MODEL_GARDEN)
async def test_golden2_history_match(make_rig: Any, utterance: str) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan(utterance)
    assert [(s.kind, s.url, s.needs_confirm, s.novel) for s in plan.steps] == [
        (StepKind.URL_OPEN, GARDEN_CONSOLE, False, False)
    ]
    result = await rig.engine.run(utterance)
    assert result.ok and not result.needs_confirm
    assert rig.browser.calls == [("open_url", GARDEN_CONSOLE, None, None)]


async def test_golden2_novel_needs_confirm(make_rig: Any) -> None:
    rig: Rig = make_rig()
    utterance = "open the quarterly llama benchmarks page"
    plan = rig.engine.plan(utterance)
    assert [(s.kind, s.url, s.needs_confirm, s.novel) for s in plan.steps] == [
        (StepKind.URL_OPEN, NOVEL, True, True)
    ]
    first = await rig.engine.run(utterance)
    assert first.needs_confirm and not first.ok
    assert rig.browser.calls == []
    second = await rig.engine.run(utterance, confirm=True)
    assert second.ok and not second.needs_confirm
    assert rig.browser.calls == [("open_url", NOVEL, None, None)]


@pytest.mark.parametrize(
    "utterance", ["open gemini", "Open Gemini.", "um open the gemini page please"]
)
async def test_golden3_open_gemini(make_rig: Any, utterance: str) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan(utterance)
    assert [(s.kind, s.url, s.context, s.container_id) for s in plan.steps] == [
        (StepKind.URL_OPEN, GEMINI, None, None)
    ]
    assert (await rig.engine.run(utterance)).ok
    assert rig.browser.calls == [("open_url", GEMINI, None, None)]


@pytest.mark.parametrize(
    ("utterance", "payload"),
    [
        ("switch to hermes agent, tell it to push the code to github", "push the code to github"),
        (
            "Switch to Hermes agent and tell it to push the code to GitHub.",
            "push the code to GitHub",
        ),
        (
            "switch to hermes agent and then tell it to push the code to github",
            "push the code to github",
        ),
    ],
)
async def test_golden4_switch_then_tell(make_rig: Any, utterance: str, payload: str) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan(utterance)
    assert [(s.kind, s.agent, s.payload) for s in plan.steps] == [
        (StepKind.AGENT_FOCUS, "hermes", ""),
        (StepKind.AGENT_SEND, "hermes", payload),
    ]
    assert (await rig.engine.run(utterance)).ok
    assert rig.agent.calls == [("focus",), ("send", payload)]
    assert rig.apps.calls == [] and rig.browser.calls == []


@pytest.mark.parametrize(
    "utterance", ["tell hermes to pull and push the code", "Tell Hermes to pull and push the code."]
)
async def test_golden4_tell_with_and_in_payload(make_rig: Any, utterance: str) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan(utterance)
    assert [(s.kind, s.payload) for s in plan.steps] == [
        (StepKind.AGENT_SEND, "pull and push the code")
    ]
    assert (await rig.engine.run(utterance)).ok
    assert rig.agent.calls == [("send", "pull and push the code")]


async def test_tell_greedy_sink_swallows_later_verbs(make_rig: Any) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan("tell hermes to pull and push, then open spotify")
    assert [(s.kind, s.payload) for s in plan.steps] == [
        (StepKind.AGENT_SEND, "pull and push, then open spotify")
    ]


@pytest.mark.parametrize(
    ("utterance", "force"),
    [
        ("force kill spotify", True),
        ("force kill Spotify.", True),
        ("Force quit spotify", True),
        ("kill spotify", False),
    ],
)
async def test_golden5_kill_and_close(make_rig: Any, utterance: str, force: bool) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan(utterance)
    assert [(s.kind, s.name, s.force) for s in plan.steps] == [
        (StepKind.PROC_KILL, "spotify", force)
    ]
    assert (await rig.engine.run(utterance)).ok
    assert rig.procs.calls == [("kill", "spotify", force)]
    assert rig.apps.calls == [] and rig.browser.calls == []


@pytest.mark.parametrize("utterance", ["close spotify", "please close Spotify", "Quit spotify."])
async def test_golden5_close_is_graceful(make_rig: Any, utterance: str) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan(utterance)
    assert [(s.kind, s.name) for s in plan.steps] == [(StepKind.PROC_CLOSE, "spotify")]
    assert (await rig.engine.run(utterance)).ok
    assert rig.procs.calls == [("close", "spotify")]


@pytest.mark.parametrize(
    "utterance", ["restart discord", "please restart discord", "Restart Discord."]
)
async def test_golden6_restart(make_rig: Any, utterance: str) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan(utterance)
    assert [(s.kind, s.name) for s in plan.steps] == [(StepKind.PROC_RESTART, "discord")]
    assert (await rig.engine.run(utterance)).ok
    assert rig.procs.calls == [("restart", "discord")]


async def test_destructive_intents_never_come_from_embedding_fallback(make_rig: Any) -> None:
    emb = StubEmbedder(synonyms={"obliterate": "kill", "nuke": "close", "reset": "restart"})
    rig: Rig = make_rig(embedder=emb)
    for utterance in ("obliterate spotify", "nuke spotify", "reset discord"):
        plan = rig.engine.plan(utterance)
        assert not any(s.kind in (StepKind.PROC_KILL, StepKind.PROC_RESTART) for s in plan.steps), (
            utterance
        )
        await rig.engine.run(utterance)
    assert rig.procs.calls == []


async def test_search_intent_opens_search_url_without_confirm(make_rig: Any) -> None:
    rig: Rig = make_rig()
    result = await rig.engine.run("search for llama weights")
    assert result.ok and not result.needs_confirm
    assert rig.browser.calls == [
        ("open_url", "https://duckduckgo.com/?q=llama+weights", None, None)
    ]


async def test_open_app_launches_or_focuses(make_rig: Any) -> None:
    rig: Rig = make_rig()
    rig.apps.running = ["Discord"]
    await rig.engine.run("open spotify")
    await rig.engine.run("open discord")
    assert rig.apps.calls == [("launch", "Spotify"), ("focus", "Discord")]


async def test_stop_at_first_failed_step(make_rig: Any) -> None:
    rig: Rig = make_rig()
    result = await rig.engine.run("switch to notepad and restart discord")
    assert not result.ok and len(result.results) == 1
    assert rig.procs.calls == []


async def test_unknown_is_error_and_logged(make_rig: Any, synced_db: Database) -> None:
    rig: Rig = make_rig()
    result = await rig.engine.run("flibbertigibbet", dry_run=True)
    assert result.ok is False and result.plan.errors
    rows = synced_db.log_rows()
    assert rows[0]["utterance"] == "flibbertigibbet" and rows[0]["ok"] == 0


async def test_dry_run_has_no_side_effects_and_logs(make_rig: Any, synced_db: Database) -> None:
    rig: Rig = make_rig()
    result = await rig.engine.run("open zen, open learn, go to math 117", dry_run=True)
    assert result.ok
    assert rig.browser.calls == [] and rig.apps.calls == [] and rig.procs.calls == []
    assert rig.engine.session.active_target is None
    assert synced_db.log_rows()[0]["ok"] == 1


async def test_open_browser_alone_launches_app(make_rig: Any) -> None:
    rig: Rig = make_rig()
    plan = rig.engine.plan("open zen")
    assert [(s.kind, s.app) for s in plan.steps] == [(StepKind.APP_OPEN, "zen")]
    await rig.engine.run("open zen")
    assert rig.apps.calls == [("launch", "zen")]


def test_context_without_container_warns(make_rig: Any, config: Config) -> None:
    from dex.config import SiteConfig

    config.sites["space"] = SiteConfig("space", "https://space.test/", ["space"], context="Space")
    rig: Rig = make_rig()
    step = rig.engine.plan("open space").steps[0]
    assert step.context == "Space" and step.container_id is None and step.warnings


async def test_open_code_reaches_visual_studio_code(make_rig: Any) -> None:
    rig: Rig = make_rig()
    rig.apps.apps.append("Visual Studio Code")
    plan = rig.engine.plan("open code")
    assert [(s.kind, s.app) for s in plan.steps] == [(StepKind.APP_OPEN, "Visual Studio Code")]


GOLDEN_COMMANDS = [
    "Open Zen, and open learn, then go to math 117",
    "open google's vertex ai model garden page",
    "open the quarterly llama benchmarks page",
    "open gemini",
    "switch to hermes agent, tell it to push the code to github",
    "tell hermes to pull and push the code",
    "force kill spotify",
    "restart discord",
]


def test_planning_golden_commands_never_embeds(make_rig: Any) -> None:
    emb = StubEmbedder()
    rig: Rig = make_rig(embedder=emb)
    for cmd in GOLDEN_COMMANDS:
        assert rig.engine.plan(cmd).errors == [], cmd
    assert emb.calls == 0


def test_pinned_site_beats_installed_app_that_is_not_running(make_rig: Any) -> None:
    rig: Rig = make_rig()
    rig.apps.apps.append("Gemini")
    step = rig.engine.plan("open gemini").steps[0]
    assert (step.kind, step.url) == (StepKind.URL_OPEN, GEMINI)
    assert ("app", "Gemini") in [(a.kind, a.value) for a in step.alternatives]
    assert step.alternatives[0].chosen and step.alternatives[0].value == GEMINI


def test_running_app_beats_pinned_site(make_rig: Any) -> None:
    rig: Rig = make_rig()
    rig.apps.apps.append("Gemini")
    rig.apps.running = ["Gemini"]
    step = rig.engine.plan("open gemini").steps[0]
    assert (step.kind, step.app) == (StepKind.APP_OPEN, "Gemini")
    assert ("url", GEMINI) in [(a.kind, a.value) for a in step.alternatives]
    assert step.alternatives[0].kind == "app" and step.alternatives[0].chosen


def test_config_app_alias_beats_pinned_site(make_rig: Any, config: Config) -> None:
    from dex.config import AppConfig

    config.apps["gem"] = AppConfig("gem", ["gemini"], process="gemini")
    rig: Rig = make_rig()
    step = rig.engine.plan("open gemini").steps[0]
    assert (step.kind, step.app) == (StepKind.APP_OPEN, "gem")


async def test_site_from_previous_utterance_does_not_bias_open(make_rig: Any) -> None:
    rig: Rig = make_rig()
    await rig.engine.run("open learn")
    assert rig.engine.session.last_host == "learn.uwaterloo.ca"
    step = rig.engine.plan("open spotify").steps[0]
    assert (step.kind, step.app) == (StepKind.APP_OPEN, "Spotify")


async def test_contextual_page_target_does_not_fall_back_to_history(
    make_rig: Any, config: Config
) -> None:
    config.browser.page_wait_s = 0.01
    browser = FakeBrowser({"": [
        AxNode("a", "Edit", "button", context="Budget"),
        AxNode("b", "Edit", "button", context="Budget"),
    ]})
    rig: Rig = make_rig(browser)
    result = await rig.engine._page_goto(Step(StepKind.PAGE_GOTO, query="Edit next to Budget"))
    assert not result.ok
    assert browser.non_snapshot_calls() == []


async def test_contextual_page_target_clicks_unique_control(make_rig: Any, config: Config) -> None:
    config.browser.page_wait_s = 0.02
    browser = FakeBrowser({"": [AxNode("a", "Edit", "button", context="Budget")]})
    rig: Rig = make_rig(browser)
    result = await rig.engine._page_goto(Step(StepKind.PAGE_GOTO, query="Edit next to Budget"))
    assert result.ok
    assert browser.non_snapshot_calls() == [("click", None, "a")]
