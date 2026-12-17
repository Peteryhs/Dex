from __future__ import annotations

import pytest

from dex.config import Config, SiteConfig
from dex.storage.db import Database
from dex.types import StepKind
from tests.fakes import FakeAppAdapter
from tests.test_round3 import make_engine


@pytest.mark.parametrize(
    "text",
    [
        "open the Spotify app",
        "open app Spotify",
        "open the Spotify desktop app",
        "Spotify app",
        "please open the Spotify app",
        "go to the Spotify app",
        "Open my Spotify application.",
        "open the app called Spotify",
    ],
)
def test_app_qualifier_beats_site(config: Config, db: Database, text: str) -> None:
    config.sites["spotify"] = SiteConfig("spotify", "https://spotify.com", ["spotify"])
    engine, *_ = make_engine(config, db)
    plan = engine.plan(text)
    assert not plan.errors
    assert plan.steps[0].kind is StepKind.APP_OPEN
    assert plan.steps[0].app == "Spotify"
    assert engine.preview(text).steps[0].kind == "app_open"


def test_no_implicit_fuzzy_app(config: Config, db: Database) -> None:
    engine, *_ = make_engine(config, db, apps=FakeAppAdapter(apps=["Spotify"]))
    assert engine.plan("Spotif app").errors


def test_web_app_does_not_force_desktop(config: Config, db: Database) -> None:
    config.sites["spotify"] = SiteConfig("spotify", "https://spotify.com", ["spotify"])
    engine, *_ = make_engine(config, db)
    assert engine.plan("open Spotify web app").steps[0].url == "https://spotify.com"
    assert engine.plan("open Spotify website").steps[0].url == "https://spotify.com"


def test_app_qualifier_handles_long_names_focus_and_multi_open(
    config: Config, db: Database
) -> None:
    apps = FakeAppAdapter(["GitHub Desktop", "Spotify Music", "Cash App"], running=["Discord"])
    engine, *_ = make_engine(config, db, apps=apps)
    assert engine.plan("open GitHub app").steps[0].app == "GitHub Desktop"
    assert engine.plan("open the Spotify app").steps[0].app == "Spotify Music"
    assert engine.plan("open Cash App").steps[0].app == "Cash App"
    assert engine.plan("switch to the Discord app").steps[0].kind == StepKind.APP_FOCUS
    plan = engine.plan("open the GitHub app and the Discord app")
    assert [s.app for s in plan.steps] == ["GitHub Desktop", "Discord"]


def test_missing_app_falls_back_to_site(config: Config, db: Database) -> None:
    config.sites["notion"] = SiteConfig("notion", "https://notion.so", ["notion"])
    engine, *_ = make_engine(config, db)
    for command in ("open the Notion desktop app", "open app Notion", "open Notion app"):
        assert engine.plan(command).steps[0].url == "https://notion.so"


def test_short_app_name_after_verified_wake_has_no_implicit_web_fallback(
    config: Config, db: Database
) -> None:
    from dex.handsfree import Conversation

    config.sites["notion"] = SiteConfig("notion", "https://notion.so", ["notion"])
    engine, *_ = make_engine(config, db)
    commands: list[str] = []

    def record(command: str) -> None:
        commands.append(command)

    turn = Conversation(config.voice, record, lambda _: None)
    turn.accept("")
    turn.accept("Spotify")
    turn.accept("Spotify app.")
    assert commands == ["spotify app"]
    assert engine.plan(commands[0]).steps[0].app == "Spotify"
    assert engine.plan("Notion app").errors
