from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest

from dex.config import Config, SiteConfig, parse_config
from dex.handsfree import Conversation
from dex.storage.db import Database, HistoryRow, OriginRow
from dex.types import StepKind
from dex.ui.format import confirm_prompt, format_result, preview_segments
from tests.test_round3 import make_engine

ZEN = "https://github.com/zen-browser/desktop"
LICENSE = ZEN + "/blob/dev/LICENSE"


@pytest.mark.parametrize(
    ("text", "destination"),
    [
        ("Zam browser on GitHub", ZEN),
        ("I want to see github.com/zen-browser/desktop", ZEN),
        ("go to the license at zen browser's github", LICENSE),
        ("show me Zen browser GitHub, like, license file", LICENSE),
        ("go to github, zen browser, license file", LICENSE),
        ("Zen Browser on GitHub then show me its license file", LICENSE),
        ("github.com/zen-browser/desktop > Issues > 123", ZEN + "/issues/123"),
        ("github.com > issues", "https://github.com/issues"),
        ("I want to see Zam browser's GitHub's like license file", LICENSE),
        ("Show me Zen Browser’s GitHub’s license file", LICENSE),
        ("Open the license file of Zen Browser on GitHub", LICENSE),
        ("Zen Browser GitHub license", LICENSE),
        ("Open the license file on github.com/zen-browser/desktop", LICENSE),
        ("See the license of Zen Browser's GitHub", LICENSE),
        ("GitHub Zen Browser read me", ZEN + "/blob/dev/README.md"),
        ("git hub zen-browser/desktop issue number thirty two", ZEN + "/issues/32"),
        ("open zen browser on GitHub latest release", ZEN + "/releases/latest"),
        ("github.com/zen-browser/desktop > releases", ZEN + "/releases"),
        ("Open GitHub Peteryhs/Dex PR #123", "https://github.com/Peteryhs/Dex/pull/123"),
        ("pull requests for Peteryhs/Dex on github", "https://github.com/Peteryhs/Dex/pulls"),
        ("open my GitHub notifications", "https://github.com/notifications"),
        ("watch later on YouTube", "https://www.youtube.com/playlist?list=WL"),
        ("recent files on Google Drive", "https://drive.google.com/drive/recent"),
    ],
)
async def test_direct_routes_need_no_history_or_extension(
    config: Config, db: Database, text: str, destination: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, _, apps, browser, _ = make_engine(config, db)
    browser._connected = False
    monkeypatch.setattr("dex.adapters.github_nav._fetch", lambda _: pytest.fail("HTTP request"))
    preview = engine.preview(text)
    assert len(preview.steps) == 1 and not preview.errors and not preview.needs_confirm
    result = await engine.run(text)
    assert result.ok and browser.calls == [("open_url", destination, None, None)]
    assert not apps.calls
    assert result.plan.steps[0].url == destination
    assert not result.plan.steps[0].novel


def test_spoken_repo_then_follow_up(config: Config, db: Database) -> None:
    engine, _, _, browser, _ = make_engine(config, db)
    with asyncio.Runner() as loop:
        turn = Conversation(
            config.voice, lambda text: loop.run(engine.run(text, handsfree=True)), lambda _: None
        )
        turn.accept("I want to see Zam browser on GitHub")
        turn.accept("now show me its license file")
        turn.accept("go to its issues")
    assert [call[1] for call in browser.calls] == [ZEN, LICENSE, ZEN + "/issues"]


async def test_resolves_file_only_on_execution(
    config: Config, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, _, _, browser, _ = make_engine(config, db)
    request = "open GitHub user/Project file Docs/Manual.md"
    lookup = Mock(return_value="https://github.com/user/Project/blob/HEAD/Docs/Manual.md")
    monkeypatch.setattr("dex.engine.resolve_github", lookup)
    preview = engine.preview(request)
    assert preview.steps[0].tentative and "Docs/Manual.md" in preview.steps[0].text
    assert (await engine.run(request, dry_run=True)).ok
    lookup.assert_not_called()
    assert not browser.calls
    outcome = await engine.run(request)
    assert outcome.ok
    lookup.assert_called_once_with("user/Project", "file:Docs/Manual.md")
    assert browser.calls == [("open_url", lookup.return_value, None, None)]
    assert "Manual.md" in format_result(outcome)[0][0]
    lookup.side_effect = ValueError("Multiple files match")
    failed = await engine.run("open GitHub user/Project file Manual.md")
    assert not failed.ok and "Multiple" in failed.results[0].detail
    assert len(browser.calls) == 1


async def test_unknown_project_preflights_before_any_action(
    config: Config, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, _, apps, browser, _ = make_engine(config, db)
    request = "open Spotify then open Fancy Widget on GitHub releases"
    lookup = Mock(return_value="sample/fancy-widget")
    monkeypatch.setattr("dex.engine.resolve_project", lookup)
    preview = engine.preview(request)
    assert preview.needs_confirm and "GitHub" in preview_segments(preview)[-1][0]
    answer = await engine.run(request)
    assert answer.needs_confirm and "Fancy Widget" in confirm_prompt(answer)
    lookup.assert_not_called()
    assert not apps.calls and not browser.calls
    confirmed = await engine.run(request, confirm=True)
    lookup.assert_called_once_with("Fancy-Widget")
    assert confirmed.ok and apps.calls
    assert browser.calls[0][1] == "https://github.com/sample/fancy-widget/releases"


def test_scoped_history_preserves_repository_identity(config: Config, db: Database) -> None:
    engine, *_ = make_engine(config, db)
    rows = [
        HistoryRow("https://github.com/", "GitHub", "github.com", 1000),
        HistoryRow("https://github.com/finch/editor/issues/5", "bug", "github.com", 5),
        HistoryRow("https://wrong.test/editor", "Editor GitHub", "wrong.test", 10000),
    ]
    db.replace_synced(rows, [], [], [])
    step = engine.plan("editor on GitHub releases").steps[0]
    assert step.url == "https://github.com/finch/editor/releases"
    rows.append(HistoryRow("https://github.com/other/editor", "editor", "github.com"))
    db.replace_synced(rows, [], [], [])
    plan = engine.plan("editor on GitHub releases")
    assert plan.errors and not plan.steps and "owner/repo" in plan.errors[0]
    config.sites["editor"] = SiteConfig("editor", "https://github.com/other/editor")
    assert engine.plan("editor on GitHub releases").steps[0].url.endswith("/other/editor/releases")


async def test_direct_history_is_unique_and_site_scoped(config: Config, db: Database) -> None:
    engine, _, _, browser, _ = make_engine(config, db)
    browser._connected = False
    rows = [
        HistoryRow("https://guide.test/", "Guide", "guide.test", 5000),
        HistoryRow("https://guide.test/a/manual", "Manual — Guide", "guide.test", 1),
        HistoryRow("https://wrong.test/manual", "Manual", "wrong.test", 5000),
    ]
    db.replace_synced(rows, [OriginRow("guide.test", "https://", 10)], [], [])
    assert (await engine.run("open manual on guide")).ok
    assert browser.calls[0][1] == "https://guide.test/a/manual"
    rows.append(HistoryRow("https://guide.test/b/manual", "Manual", "guide.test"))
    db.replace_synced(rows, [], [], [])
    result = await engine.run("manual on guide.test")
    assert not result.ok and "extension" in result.results[0].detail
    assert len(browser.calls) == 1


async def test_explicit_links_use_one_tab_and_stop_at_first_failure(
    config: Config, db: Database
) -> None:
    engine, _, _, browser, _ = make_engine(config, db)
    home = "https://guide.test/"
    docs, api = home + "docs", home + "docs/api"
    browser.nav = {home: {"Docs": docs}, docs: {"API": api}}
    result = await engine.run("guide.test > Docs > API")
    assert result.ok and result.plan.steps[0].url == api
    assert browser.calls == [
        ("open_url", home, None, None),
        ("follow", 1, home, "Docs"),
        ("follow", 1, docs, "API"),
    ]
    assert engine.session.active_target and engine.session.active_target.name == api
    browser.calls.clear()
    result = await engine.run("open guide.test > Docs > Missing > API")
    assert not result.ok and browser.calls[-1] == ("follow", 2, docs, "Missing")
    assert len(browser.calls) == 3


async def test_saved_links_keep_container_and_override_defaults(db: Database) -> None:
    config = parse_config(
        {
            "contexts": {"School": {"container": "2"}},
            "sites": {
                "learn": {
                    "url": "https://campus.test/",
                    "aliases": ["class portal"],
                    "context": "School",
                    "links": {"grades": "/courses/202/grades"},
                }
            },
        }
    )
    engine, _, _, browser, _ = make_engine(config, db)
    for request in ("class portal > Grades", "show me grades on Learn", "learn's grades"):
        assert (await engine.run(request)).ok
        assert browser.calls[-1] == (
            "open_url",
            "https://campus.test/courses/202/grades",
            "School",
            "2",
        )


@pytest.mark.parametrize(
    "text",
    [
        "guide.test > Logout",
        "guide.test > One > Two > Three > Four > Five",
        "guide.test > > Help",
        "open GitHub org/repo file ../README.md",
    ],
)
def test_malformed_routes_are_refused(config: Config, db: Database, text: str) -> None:
    engine, *_ = make_engine(config, db)
    assert engine.plan(text).errors


def test_literals_and_non_web_commands_stay_literal(config: Config, db: Database) -> None:
    engine, *_ = make_engine(config, db)
    payload = "Zen Browser github license"
    typed = engine.plan("open Notepad then type " + payload).steps[-1]
    assert typed.kind == StepKind.UI_TYPE and typed.payload == payload
    search = engine.plan("search for " + payload).steps[0]
    assert search.query == payload and not search.github_repo
    url = "https://github.com/real/repo/blob/main/other.md"
    assert engine.plan(url).steps[0].url == url


def test_local_github_folder_does_not_request_project_search(config: Config, db: Database) -> None:
    from dex.nlp.web_navigation import navigation

    engine, *_ = make_engine(config, db)
    assert navigation("open .github/workflows/ci.yml", engine.router.resolver) is None
    step = engine.plan("github Peteryhs/Dex file .github/workflows/ci.yml").steps[0]
    assert step.github_target == "file:.github/workflows/ci.yml"
