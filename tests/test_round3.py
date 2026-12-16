from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from dex.adapters import os_apps
from dex.adapters.url_resolver import UrlResolver, registrable_label
from dex.config import Config
from dex.engine import DexEngine
from dex.env import clean_env, scrub_environ
from dex.nlp.grammar import literal_url, parse_system
from dex.nlp.itn import normalize
from dex.nlp.splitter import split
from dex.storage.db import Database, HistoryRow, OriginRow
from dex.types import AppInfo, StepKind
from tests.fakes import (
    FakeAgent,
    FakeAppAdapter,
    FakeBrowser,
    FakeProcessAdapter,
    FakeSystem,
    StubEmbedder,
)
from tests.fixtures.build import GEMINI


def make_engine(
    config: Config,
    db: Database,
    apps: FakeAppAdapter | None = None,
    agent: FakeAgent | None = None,
    embedder: StubEmbedder | None = None,
) -> tuple[DexEngine, FakeSystem, FakeAppAdapter, FakeBrowser, FakeAgent]:
    system, browser = FakeSystem(), FakeBrowser()
    apps = apps or FakeAppAdapter()
    agent = agent or FakeAgent()
    engine = DexEngine(
        config, db, apps, FakeProcessAdapter(), browser, {"hermes": agent}, embedder, system
    )
    return engine, system, apps, browser, agent


# ---- system commands
SYSTEM_CASES = [
    ("lock", ("lock",)),
    ("Lock.", ("lock",)),
    ("lock the screen", ("lock",)),
    ("lock my computer", ("lock",)),
    ("lock it", ("lock",)),
    ("volume to 50%", ("volume_set", 50)),
    ("volume to fifty percent", ("volume_set", 50)),
    ("Set the volume to 50%.", ("volume_set", 50)),
    ("set volume at 30 percent", ("volume_set", 30)),
    ("volume 20", ("volume_set", 20)),
    ("volume to 250", ("volume_set", 100)),
    ("volume up", ("volume_step", 10)),
    ("volume down", ("volume_step", -10)),
    ("turn it up", ("volume_step", 10)),
    ("turn the volume down", ("volume_step", -10)),
    ("louder", ("volume_step", 10)),
    ("quieter", ("volume_step", -10)),
    ("volume up by 5", ("volume_step", 5)),
    ("volume down 15%", ("volume_step", -15)),
    ("mute", ("mute_set", True)),
    ("um mute please", ("mute_set", True)),
    ("unmute", ("mute_set", False)),
    ("mute the sound", ("mute_set", True)),
    ("pause", ("media", "play_pause")),
    ("play", ("media", "play_pause")),
    ("resume", ("media", "play_pause")),
    ("play pause", ("media", "play_pause")),
    ("next", ("media", "next")),
    ("next track", ("media", "next")),
    ("skip song", ("media", "next")),
    ("previous", ("media", "previous")),
    ("last track", ("media", "previous")),
    ("go back a song", ("media", "previous")),
]


@pytest.mark.parametrize(("utterance", "call"), SYSTEM_CASES)
async def test_system_commands(
    config: Config, synced_db: Database, utterance: str, call: tuple[Any, ...]
) -> None:
    emb = StubEmbedder()
    engine, system, apps, browser, _ = make_engine(config, synced_db, embedder=emb)
    plan = engine.plan(utterance)
    assert [s.kind for s in plan.steps] == [StepKind.SYSTEM], plan.errors
    result = await engine.run(utterance)
    assert result.ok and system.calls == [call]
    assert emb.calls == 0 and apps.calls == [] and browser.calls == []


def test_system_never_reaches_resolver(
    config: Config, synced_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise AssertionError("resolver used")

    monkeypatch.setattr(UrlResolver, "resolve", boom)
    engine = make_engine(config, synced_db)[0]
    for text in ("lock", "volume to 50%", "mute", "pause", "louder"):
        assert engine.plan(text).steps[0].kind is StepKind.SYSTEM


def test_lockheed_is_not_system(config: Config, synced_db: Database) -> None:
    engine = make_engine(config, synced_db)[0]
    plan = engine.plan("open lockheed martin")
    assert [s.kind for s in plan.steps] == [StepKind.URL_OPEN] and plan.steps[0].novel
    assert parse_system("lockheed martin") is None
    assert parse_system("play something nice") is None
    assert parse_system("volume knob") is None


def test_system_words_split_clauses(config: Config, synced_db: Database) -> None:
    assert split("open spotify and pause") == ["open spotify", "pause"]
    assert split("mute, then lock") == ["mute", "lock"]
    assert split("open spotify then volume to 30%") == ["open spotify", "volume to 30%"]
    engine = make_engine(config, synced_db)[0]
    kinds = [s.kind for s in engine.plan("open spotify and pause").steps]
    assert kinds == [StepKind.APP_OPEN, StepKind.SYSTEM]


def test_percent_itn() -> None:
    assert normalize("volume to 50 percent") == "volume to 50%"
    assert normalize("set volume to 50 percent.") == "set volume to 50%"


def test_system_step_labels() -> None:
    engine = None
    del engine
    from dex.types import Step

    assert Step(StepKind.SYSTEM, action="lock").label() == "system(lock)"
    assert Step(StepKind.SYSTEM, action="volume_set", value=50).label() == "system(volume_set, 50)"
    assert Step(StepKind.SYSTEM, action="media", name="next").label() == "system(media, next)"


# ---- strict implicit open
async def test_implicit_open_is_strict(config: Config, db: Database) -> None:
    db.replace_synced(
        [
            HistoryRow("https://x.test/a", "Blorp lock thing", "x.test", 500),
            HistoryRow("https://x.test/b", "Blorp lock thing notes", "x.test", 400),
        ],
        [],
        [],
        [],
    )
    emb = StubEmbedder()
    engine = make_engine(config, db, embedder=emb)[0]
    plan = engine.plan("blorp lock thing")
    assert plan.errors and not plan.steps
    plan = engine.plan("quarterly nonsense")
    assert plan.errors
    # history is never embedded; only the (safe-verb-only) fallback may touch the embedder
    assert not [t for t in emb.texts if "x test" in t or "Blorp" in t]


def test_implicit_open_accepts_strong_matches(config: Config, synced_db: Database) -> None:
    engine = make_engine(config, synced_db)[0]
    assert engine.plan("gemini").steps[0].url == GEMINI
    assert engine.plan("spotify").steps[0].kind is StepKind.APP_OPEN
    assert engine.plan("learn").steps[0].url == "https://learn.uwaterloo.ca/"
    assert engine.plan("hermes").steps[0].kind is StepKind.AGENT_OPEN


# ---- literal domains
@pytest.mark.parametrize(
    ("text", "url"),
    [
        ("google.com", "https://google.com"),
        ("https://example.org/a/b?x=1", "https://example.org/a/b?x=1"),
        ("http://foo.io:8080/x", "http://foo.io:8080/x"),
        ("docs.python.org/3/", "https://docs.python.org/3/"),
        ("my-site.co.uk", "https://my-site.co.uk"),
    ],
)
def test_literal_url(text: str, url: str) -> None:
    assert literal_url(text) == url


@pytest.mark.parametrize("text", ["notes.txt", "gemini", "v1.2", "a.b", "hello world.com", "x.1"])
def test_not_literal_url(text: str) -> None:
    assert literal_url(text) is None


def test_literal_domains_beat_apps_and_history(config: Config, synced_db: Database) -> None:
    engine = make_engine(config, synced_db)[0]
    for text in (
        "go to google.com",
        "open google.com",
        "google.com",
        "open google dot com",
        "go to google dot com",
    ):
        steps = engine.plan(text).steps
        assert [(s.kind, s.url, s.needs_confirm, s.novel) for s in steps] == [
            (StepKind.URL_OPEN, "https://google.com", False, False)
        ], text
    steps = engine.plan("open zen and go to google.com").steps
    assert [(s.kind, s.url) for s in steps] == [(StepKind.URL_OPEN, "https://google.com")]
    steps = engine.plan("open learn and go to google.com").steps
    assert [s.kind for s in steps] == [StepKind.URL_OPEN, StepKind.URL_OPEN]
    assert normalize("go to google dot com slash maps") == "go to google.com slash maps"
    assert normalize("open example dot io") == "open example.io"


# ---- agents
async def test_open_agent_focuses_then_launches(config: Config, synced_db: Database) -> None:
    engine, _, apps, _, agent = make_engine(config, synced_db, agent=FakeAgent(focus_ok=False))
    plan = engine.plan("open hermes agent")
    assert [(s.kind, s.agent) for s in plan.steps] == [(StepKind.AGENT_OPEN, "hermes")]
    assert (await engine.run("open hermes agent")).ok
    assert agent.calls == [("focus",)] and apps.calls == [("launch", "Hermes")]

    engine, _, apps, _, agent = make_engine(config, synced_db, agent=FakeAgent(focus_ok=True))
    assert (await engine.run("open hermes")).ok
    assert apps.calls == []


async def test_open_agent_without_window_or_app_fails(config: Config, synced_db: Database) -> None:
    config.agents["hermes"].app = ""
    engine = make_engine(config, synced_db, agent=FakeAgent(focus_ok=False))[0]
    result = await engine.run("open hermes agent")
    assert not result.ok and "no window and no app configured" in result.results[0].detail


def test_switch_to_agent_is_still_focus(config: Config, synced_db: Database) -> None:
    engine = make_engine(config, synced_db)[0]
    assert engine.plan("switch to hermes agent").steps[0].kind is StepKind.AGENT_FOCUS
    assert config.agents["hermes"].app == "Hermes" and config.agents["hermes"].window == "Hermes"


# ---- app launch
async def test_running_app_that_cannot_be_focused_is_launched(
    config: Config, synced_db: Database
) -> None:
    apps = FakeAppAdapter(running=["Spotify"], focus_ok=False)
    engine = make_engine(config, synced_db, apps=apps)[0]
    assert (await engine.run("open spotify")).ok
    assert apps.calls == [("focus", "Spotify"), ("launch", "Spotify")]


def test_clean_env_and_scrub(monkeypatch: pytest.MonkeyPatch) -> None:
    base = {
        "PATH": "x",
        "ELECTRON_RUN_AS_NODE": "1",
        "ELECTRON_NO_ATTACH_CONSOLE": "1",
        "CHROME_CRASHPAD_PIPE_NAME": "p",
        "VSCODE_PID": "1",
        "VSCODE_IPC_HOOK": "h",
        "KEEP": "y",
    }
    assert clean_env(base) == {"PATH": "x", "KEEP": "y"}
    monkeypatch.setenv("ELECTRON_RUN_AS_NODE", "1")
    monkeypatch.setenv("VSCODE_GIT_ASKPASS_MAIN", "z")
    scrub_environ()
    assert "ELECTRON_RUN_AS_NODE" not in os.environ and "VSCODE_GIT_ASKPASS_MAIN" not in os.environ


def test_windows_apps_launch_uses_shellexecute(
    config: Config, db: Database, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    started: list[str] = []
    popen: list[list[str]] = []
    monkeypatch.setattr(os, "startfile", started.append, raising=False)
    monkeypatch.setattr(os_apps, "_popen_detached", lambda args, cwd=None: popen.append(args))
    exe = tmp_path / "thing.exe"
    exe.write_text("x")
    db.replace_apps(
        [("Legcord", "app.legcord.Legcord", "startapps"), ("Thing", str(exe), "startapps")]
    )
    db.set_meta("apps_refreshed", str(__import__("time").time()))
    apps = os_apps.WindowsApps(config, db)
    assert apps.launch("Legcord").ok
    assert started == ["shell:AppsFolder\\app.legcord.Legcord"] and popen == []
    assert apps.launch("Thing").ok
    assert popen == [[str(exe)]] and len(started) == 1
    assert not apps.launch("Nope").ok
    assert AppInfo("Legcord", "app.legcord.Legcord", "startapps") in apps.list_apps()


# ---- resolver: typo repair + site constraint
def github_db(db: Database) -> Database:
    db.replace_synced(
        [
            HistoryRow("https://github.com/", "GitHub", "github.com", 900),
            HistoryRow("https://github.com/Peteryhs/zephyr", "Peteryhs/zephyr", "github.com", 300),
            HistoryRow(
                "https://github.com/Peteryhs/zephyr/pulls", "Pull requests", "github.com", 200
            ),
            HistoryRow("https://github.com/other/repo", "other/repo", "github.com", 800),
            HistoryRow(
                "https://blog.example.com/zephyr-rtos", "Zephyr RTOS blog", "example.com", 700
            ),
            HistoryRow("https://cloud.other.ca/post", "Cloud github mirror post", "other.ca", 600),
        ],
        [
            OriginRow("github.com", "https://", 900),
            OriginRow("example.com", "https://", 700),
            OriginRow("other.ca", "https://", 600),
        ],
        [],
        [],
    )
    return db


def test_registrable_label() -> None:
    assert registrable_label("github.com") == "github"
    assert registrable_label("www.youtube.com") == "youtube"
    assert registrable_label("peteryhs.github.io") == "github"
    assert registrable_label("foo.co.uk") == "foo"
    assert registrable_label("a.b.uwaterloo.ca") == "uwaterloo"
    assert registrable_label("localhost") == ""


def test_site_constraint_with_typo_repair(config: Config, db: Database) -> None:
    emb = StubEmbedder()
    r = UrlResolver(config, github_db(db), emb)
    cands = r.resolve("github to zepyhr")
    assert cands[0].url == "https://github.com/Peteryhs/zephyr"
    assert cands[0].note == "read 'zepyhr' as 'zephyr'"
    assert all("github.com" in c.url for c in cands)
    plain = r.resolve("github zephyr")
    assert plain[0].url == "https://github.com/Peteryhs/zephyr" and plain[0].note == ""
    assert emb.calls == 0


def test_site_constraint_falls_through_when_remaining_tokens_unmatched(
    config: Config, db: Database
) -> None:
    r = UrlResolver(config, github_db(db), None)
    cands = r.resolve("github unicornpony")
    assert cands[0].novel
    cands = r.resolve("zephyr rtos blog")
    assert cands[0].url == "https://blog.example.com/zephyr-rtos"


def test_typo_repair_in_unconstrained_history(config: Config, db: Database) -> None:
    r = UrlResolver(config, github_db(db), None)
    cands = r.resolve("zepyhr rtos")
    assert cands[0].url == "https://blog.example.com/zephyr-rtos"
    assert cands[0].note == "read 'zepyhr' as 'zephyr'"


def test_typo_repair_skips_short_tokens_and_unrepairable(config: Config, db: Database) -> None:
    r = UrlResolver(config, github_db(db), None)
    assert r._repair(["zzq", "qqqqqqqq"]) == (["zzq", "qqqqqqqq"], [])
    assert r._repair(["zepyhr"])[0] == ["zephyr"]


def test_router_adds_repair_warning(config: Config, db: Database) -> None:
    engine = make_engine(config, github_db(db))[0]
    step = engine.plan("open github to zepyhr").steps[0]
    assert step.url == "https://github.com/Peteryhs/zephyr"
    assert step.warnings == ["read 'zepyhr' as 'zephyr'"]


def test_vocab_table_is_migrated_into_existing_db(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db = Database(path)
    db.replace_synced([HistoryRow("https://a.test/zephyr", "Zephyr", "a.test", 1)], [], [], [])
    db.close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE history_vocab")
    conn.commit()
    conn.close()
    db2 = Database(path)
    assert ("zephyr", 1) in db2.vocab_near("zepyhr")
