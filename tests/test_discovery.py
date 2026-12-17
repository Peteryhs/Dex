from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from dex.config import Config
from dex.discovery import PICK_KEY, PLACES, TOPICS, topic_for
from dex.handsfree import Conversation
from dex.nlp.itn import normalize
from dex.storage.db import Database
from dex.types import OpenResult, StepKind
from dex.ui.format import format_result
from dex.ui.palette_model import PaletteModel, RunRequest
from tests.test_round3 import make_engine


@pytest.mark.parametrize(
    ("query", "topic"),
    [
        ("I’m feeling lucky!", "all"),
        ("I'm feeling lucky", "all"),
        ("Hey Dex, surprise me.", "all"),
        ("Surprise me with a coding tool", "code"),
        ("Please surprise me with something useful", "tools"),
        ("I am feeling lucky about space", "space"),
        ("lucky music", "music"),
        ("Surprise me with something about astronomy", "space"),
        ("type surprise me", None),
        ("don't surprise me", None),
        ("open lucky charms", None),
        ("lucky charms", None),
        ("search for I'm feeling lucky", None),
    ],
)
def test_whole_request(query: str, topic: str | None) -> None:
    assert topic_for(normalize(query)) == topic


async def test_preview_and_shuffle_pin_exact_card(config: Config, db: Database) -> None:
    engine, _, apps, browser, _ = make_engine(config, db)
    model = PaletteModel()
    query = "I'm feeling lucky"
    for offset in (0, 8, -1):
        seq = model.on_text(query)
        preview = engine.preview(query)
        assert model.on_preview(seq, preview)
        assert len(preview.alternatives) == len(PLACES)
        assert not model.view().alts and not preview.needs_confirm
        model.move_alt(offset)
        card = model.view().discovery
        assert card and card.url == preview.alternatives[offset].value
        request = model.submit()
        assert isinstance(request, RunRequest)
        assert request.picks == {PICK_KEY: "url:" + card.url}
        assert not model.view().discovery
        assert not browser.calls
        result = await engine.run(request.utterance, picks=request.picks)
        assert result.ok and result.plan.steps[0].kind == StepKind.URL_OPEN
        assert browser.calls == [("open_url", card.url, None, None)]
        assert card.name in str(format_result(result))
        assert not apps.calls
        model.on_result(result)
        browser.calls.clear()


@pytest.mark.parametrize("topic", TOPICS)
async def test_each_topic_exhausts_fresh_choices_across_restarts(
    config: Config, db: Database, topic: str
) -> None:
    options = {p.url for p in PLACES.values() if p.topic == topic}
    assert len(options) >= 5
    seen = []
    for _ in range(len(options) + 1):
        engine, _, _, browser, _ = make_engine(config, db)
        result = await engine.run("surprise me " + topic)
        assert result.ok
        seen.append(browser.current_url)
    assert set(seen[:-1]) == options
    assert seen[-1] == seen[0]


async def test_no_visits_during_preview_dry_run_or_failure(
    config: Config, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, _, _, browser, _ = make_engine(config, db)
    request = "surprise me"
    preview = engine.preview(request)
    assert not browser.calls and db.get_meta("discovery.recent") is None
    assert (await engine.run(request, dry_run=True)).ok
    assert not browser.calls and db.get_meta("discovery.recent") is None
    monkeypatch.setattr(browser, "open_url", AsyncMock(return_value=OpenResult(False)))
    result = await engine.run(request, picks={PICK_KEY: preview.alternatives[0].pick})
    assert not result.ok and db.get_meta("discovery.recent") is None


async def test_only_catalog_destinations_from_the_right_topic(
    config: Config,
    db: Database,
) -> None:
    engine, _, _, browser, _ = make_engine(config, db)
    assert all(p.url.startswith("https://") and p.host and p.idea for p in PLACES.values())
    tool = next(p for p in PLACES.values() if p.topic == "tools")
    for pick in ("url:https://example.com", "app:Calculator", "url:" + tool.url):
        assert not (await engine.run("lucky code", picks={PICK_KEY: pick})).ok
    for query in ("surprise me with https://example.com", "surprise me then close browser"):
        assert not (await engine.run(query)).ok
    assert not browser.calls


def test_continuous_voice_keeps_topic_then_forgets_it(config: Config, db: Database) -> None:
    engine, _, _, browser, _ = make_engine(config, db)
    with asyncio.Runner() as loop:
        turn = Conversation(
            config.voice, lambda text: loop.run(engine.run(text, handsfree=True)), lambda _: None
        )
        turn.accept("another one")
        turn.accept("lucky")
        turn.accept("surprise me with the news")
        assert not browser.calls
        turn.accept("Hey Dex, surprise me with a design tool.")
        turn.accept("Another one.")
        turn.accept("More like this")
        turn.accept("stop listening")
        turn.accept("another one")
    urls = [call[1] for call in browser.calls]
    assert len(urls) == len(set(urls)) == 3
    assert all(PLACES[url].topic == "design" for url in urls)
