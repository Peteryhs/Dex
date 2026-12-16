from __future__ import annotations

import os
import statistics
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from dex.adapters.files_os import OsFiles
from dex.adapters.hex_bridge import HexBridge, HexError
from dex.config import Config
from dex.engine import DexEngine
from dex.files import CachedScan
from dex.main import main
from dex.storage.db import Database
from dex.types import FileHit, OpenResult, Preview, Step, StepKind
from dex.ui.format import describe, format_combo
from dex.ui.preview_sched import PreviewScheduler
from tests.fakes import (
    FakeAgent,
    FakeAppAdapter,
    FakeBrowser,
    FakeFiles,
    FakeProcessAdapter,
    FakeSystem,
    FakeUi,
    StubEmbedder,
)
from tests.fixtures.build import GEMINI


def make_engine(
    config: Config,
    db: Database,
    embedder: StubEmbedder | None = None,
    apps: Any = None,
    files: FakeFiles | None = None,
    browser: FakeBrowser | None = None,
) -> DexEngine:
    engine = DexEngine(
        config,
        db,
        apps or FakeAppAdapter(),
        FakeProcessAdapter(),
        browser or FakeBrowser(),
        {"hermes": FakeAgent()},
        embedder,
        FakeSystem(),
        files or FakeFiles(),
        FakeUi(),
    )
    engine.poll_interval_s = 0.005
    return engine


# ---- describe
def test_describe_covers_every_step_kind() -> None:
    home = str(Path.home())
    parent = os.path.join("Downloads", "Documents")
    resume = os.path.join(home, parent, "resume.html")
    cases: list[tuple[Step, str]] = [
        (
            Step(StepKind.URL_OPEN, url="https://learn.uwaterloo.ca/d2l/home", context="School"),
            "open learn.uwaterloo.ca/d2l/home [School]",
        ),
        (
            Step(
                StepKind.URL_OPEN,
                url="https://d/?q=x",
                novel=True,
                query="quarterly llama benchmarks",
            ),
            'search the web for "quarterly llama benchmarks"',
        ),
        (
            Step(StepKind.URL_OPEN, url="https://d/?q=cats", query="cats"),
            'search the web for "cats"',
        ),
        (Step(StepKind.APP_OPEN, app="Spotify"), "open Spotify"),
        (Step(StepKind.APP_FOCUS, app="Hermes"), "focus Hermes"),
        (Step(StepKind.PAGE_GOTO, query="math 117"), 'go to "math 117"'),
        (Step(StepKind.PAGE_CLICK, query="math 117"), 'click "math 117"'),
        (Step(StepKind.UI_CLICK, query="send"), 'click "send"'),
        (Step(StepKind.PROC_KILL, name="spotify", force=True), "force kill spotify"),
        (Step(StepKind.PROC_KILL, name="spotify"), "kill spotify"),
        (Step(StepKind.PROC_CLOSE, name="spotify"), "close spotify"),
        (Step(StepKind.PROC_RESTART, name="discord"), "restart discord"),
        (Step(StepKind.AGENT_OPEN, agent="hermes"), "open hermes"),
        (Step(StepKind.AGENT_FOCUS, agent="hermes"), "focus hermes"),
        (
            Step(StepKind.AGENT_SEND, agent="hermes", payload="push the code to github"),
            'tell hermes: "push the code to github"',
        ),
        (Step(StepKind.FILE_OPEN, path=resume), f"open resume.html ({parent})"),
        (
            Step(StepKind.FILE_REVEAL, path=resume),
            f"show resume.html in its folder ({parent})",
        ),
        (Step(StepKind.FOLDER_OPEN, path=os.path.join(home, "Downloads")), "open folder Downloads"),
        (Step(StepKind.UI_TYPE, payload="hello"), 'type "hello"'),
        (Step(StepKind.UI_TYPE, payload="x" * 80), 'type "' + "x" * 39 + '\u2026"'),
        (Step(StepKind.UI_KEYS, combo="ctrl+enter"), "press Ctrl+Enter"),
        (Step(StepKind.UI_KEYS, combo="ctrl+shift+p"), "press Ctrl+Shift+P"),
        (Step(StepKind.UI_KEYS, combo="f5"), "press F5"),
        (Step(StepKind.WINDOW, action="close"), "close this window"),
        (Step(StepKind.WINDOW, action="minimize", name="Spotify"), "minimize Spotify"),
        (Step(StepKind.WINDOW, action="snap_left"), "snap this window left"),
        (Step(StepKind.SYSTEM, action="lock"), "lock the screen"),
        (Step(StepKind.REC_START, name="exam 115"), 'record workflow "exam 115"'),
        (Step(StepKind.REC_STOP), "finish recording"),
        (Step(StepKind.REC_CANCEL), "cancel recording"),
        (Step(StepKind.URL_OPEN, wf_error="couldn't find the page"), "couldn't find the page"),
        (Step(StepKind.SYSTEM, action="volume_set", value=50), "volume 50%"),
        (Step(StepKind.SYSTEM, action="volume_step", value=-10), "volume down 10%"),
        (Step(StepKind.SYSTEM, action="mute_toggle"), "toggle mute"),
        (Step(StepKind.SYSTEM, action="media", name="next"), "next track"),
    ]
    for step, text in cases:
        assert describe(step) == text, step.kind
    assert {s.kind for s, _ in cases} == set(StepKind)
    assert format_combo("pagedown") == "Page Down" and format_combo("alt+f4") == "Alt+F4"


# ---- preview
def test_preview_matches_plan_for_decisive_commands(config: Config, synced_db: Database) -> None:
    engine = make_engine(config, synced_db)
    pv = engine.preview("open learn, then go to math 117")
    assert [s.text for s in pv.steps] == [
        "open learn.uwaterloo.ca [School]",
        'go to "math 117"',
    ]
    assert [s.tentative for s in pv.steps] == [False, False] and pv.errors == []
    pv = engine.preview("open gemini")
    assert pv.steps[0].text == "open gemini.google.com/app" and pv.alternatives
    assert pv.alternatives[0].chosen and pv.alternatives[0].value == GEMINI
    assert pv.alt_clause == 0 and pv.alt_key == "gemini" and len(pv.alternatives) <= 5
    assert engine.preview("flibbertigibbet blorp").errors
    assert engine.preview("force kill spotify").steps[0].text == "force kill spotify"
    novel = engine.preview("open the quarterly llama benchmarks page")
    assert novel.needs_confirm and novel.steps[0].text.startswith("search the web for")


def test_preview_has_no_side_effects_and_never_embeds(config: Config, synced_db: Database) -> None:
    emb = StubEmbedder()
    engine = make_engine(config, synced_db, embedder=emb)
    before = (
        synced_db._one("SELECT COUNT(*) AS n FROM log")["n"],  # type: ignore[index]
        synced_db._one("SELECT COUNT(*) AS n FROM choices")["n"],  # type: ignore[index]
        synced_db._one("SELECT COUNT(*) AS n FROM feedback")["n"],  # type: ignore[index]
    )
    for text in (
        "open google vertex ai model garden pricing",
        "open the quarterly llama benchmarks page",
        "boot spotify now please",
        "open gemini",
        "open learn and go to math 117",
    ):
        engine.preview(text)
    assert emb.calls == 0
    after = (
        synced_db._one("SELECT COUNT(*) AS n FROM log")["n"],  # type: ignore[index]
        synced_db._one("SELECT COUNT(*) AS n FROM choices")["n"],  # type: ignore[index]
        synced_db._one("SELECT COUNT(*) AS n FROM feedback")["n"],  # type: ignore[index]
    )
    assert before == after
    assert engine.session.active_target is None


def test_weak_regime_preview_is_tentative_but_a_real_plan_would_embed(
    config: Config, synced_db: Database
) -> None:
    emb = StubEmbedder()
    engine = make_engine(config, synced_db, embedder=emb)
    pv = engine.preview("open google vertex ai model garden pricing")
    assert emb.calls == 0 and pv.steps and pv.steps[0].tentative
    assert pv.steps[0].text.startswith("open ") and "?" not in pv.steps[0].text
    engine.plan("open google vertex ai model garden pricing")
    assert emb.calls == 1
    novel = engine.preview("open quarterly zebra rocket")
    assert novel.steps[0].tentative and novel.steps[0].text.startswith("search the web")
    plain = make_engine(config, synced_db).preview("open google vertex ai model garden pricing")
    assert not plain.steps[0].tentative
    decisive = engine.preview("math 117")
    assert not any(s.tentative for s in decisive.steps)


def test_preview_skips_the_unknown_verb_embedding_fallback(
    config: Config, synced_db: Database
) -> None:
    emb = StubEmbedder(synonyms={"boot": "launch"})
    engine = make_engine(config, synced_db, embedder=emb)
    assert engine.plan("boot spotify").steps[0].kind is StepKind.APP_OPEN
    assert emb.calls > 0
    emb.calls = 0
    pv = engine.preview("boot spotify")
    assert emb.calls == 0 and pv.errors


def test_preview_never_refreshes_the_app_index(config: Config, synced_db: Database) -> None:
    class Apps(FakeAppAdapter):
        refreshed = 0
        cached = 0

        def list_apps(self) -> Any:
            Apps.refreshed += 1
            return super().list_apps()

        def cached_apps(self) -> Any:
            Apps.cached += 1
            return super().list_apps()

    engine = make_engine(config, synced_db, apps=Apps())
    engine.preview("open spotify")
    assert (Apps.refreshed, Apps.cached) == (0, 1)
    assert engine.preview("open spotify").steps[0].text == "open Spotify"
    engine.plan("open spotify")
    assert Apps.refreshed == 1


COMMANDS = [
    "Open Zen, and open learn, then go to math 117",
    "open gemini",
    "switch to hermes agent, tell it to push the code to github",
    "force kill spotify",
    "restart discord",
    "um hey dex can you open zen and uh open learn and then go to math one seventeen please",
    "open google's vertex ai model garden page",
    "open resume from downloads",
]


def test_preview_p50_is_fast(config: Config, synced_db: Database) -> None:
    engine = make_engine(config, synced_db, embedder=StubEmbedder())
    for cmd in COMMANDS:
        engine.preview(cmd)
    times = []
    for _ in range(20):
        for cmd in COMMANDS:
            t0 = time.perf_counter()
            engine.preview(cmd)
            times.append((time.perf_counter() - t0) * 1000)
    assert statistics.median(times) < 5.0, statistics.median(times)


# ---- choices
def alt_values(step: Step) -> list[tuple[str, str, bool, bool]]:
    return [(a.kind, a.value, a.chosen, a.remembered) for a in step.alternatives]


OTHER = "https://gemini.google.com/"


async def test_pick_overrides_and_is_persisted_only_on_success(
    config: Config, synced_db: Database
) -> None:
    engine = make_engine(config, synced_db)
    default = engine.plan("open gemini").steps[0]
    assert default.url == GEMINI and default.alternatives[0].chosen
    picks = {"gemini": f"url:{OTHER}"}
    plan = engine.plan("open gemini", picks=picks)
    step = plan.steps[0]
    assert step.url == OTHER and step.pick_value == f"url:{OTHER}"
    assert plan.trace[0]["rule"] == "pick"
    assert synced_db.choices_list() == []  # planning alone stores nothing

    result = await engine.run("open gemini", picks=picks)
    assert result.ok
    rows = synced_db.choices_list()
    assert [(r.query, r.kind, r.value, r.count) for r in rows] == [
        ("gemini", "target", f"url:{OTHER}", 1)
    ]
    await engine.run("open gemini", picks=picks)
    assert synced_db.choices_list()[0].count == 2


async def test_failed_pick_is_not_remembered(config: Config, synced_db: Database) -> None:
    class Failing(FakeBrowser):
        async def open_url(
            self, url: str, context: Any = None, container_id: Any = None
        ) -> OpenResult:
            return OpenResult(False, detail="boom")

    engine = make_engine(config, synced_db, browser=Failing())
    result = await engine.run("open gemini", picks={"gemini": f"url:{OTHER}"})
    assert not result.ok and synced_db.choices_list() == []


async def test_stored_choice_is_used_next_time_and_marked(
    config: Config, synced_db: Database
) -> None:
    engine = make_engine(config, synced_db)
    await engine.run("open gemini", picks={"gemini": f"url:{OTHER}"})
    plan = engine.plan("open gemini")
    step = plan.steps[0]
    assert step.url == OTHER and plan.trace[0]["rule"] == "choice"
    assert step.pick_value == ""
    first = step.alternatives[0]
    assert (first.value, first.chosen, first.remembered) == (OTHER, True, True)
    assert any(a.value == GEMINI and not a.chosen for a in step.alternatives)
    pv = engine.preview("open gemini")
    assert pv.alternatives[0].remembered and pv.alternatives[0].value == OTHER
    assert synced_db.choices_list()[0].count == 1  # reading a choice doesn't count as a use


async def test_app_pick(config: Config, synced_db: Database) -> None:
    apps = FakeAppAdapter(apps=["Gemini", "Spotify"])
    engine = make_engine(config, synced_db, apps=apps)
    default = engine.plan("open gemini").steps[0]
    assert default.kind is StepKind.URL_OPEN
    step = engine.plan("open gemini", picks={"gemini": "app:Gemini"}).steps[0]
    assert (step.kind, step.app) == (StepKind.APP_OPEN, "Gemini")
    result = await engine.run("open gemini", picks={"gemini": "app:Gemini"})
    assert result.ok and apps.calls == [("launch", "Gemini")]
    assert synced_db.get_choice("gemini", "target").value == "app:Gemini"  # type: ignore[union-attr]
    assert engine.plan("open gemini").steps[0].app == "Gemini"


def test_stale_choices_and_picks_are_ignored(config: Config, synced_db: Database) -> None:
    synced_db.set_choice("gemini", "target", "app:Nonexistent")
    engine = make_engine(config, synced_db)
    pv = engine.preview("open gemini")
    assert pv.steps[0].text == "open gemini.google.com/app"
    assert synced_db.get_choice("gemini", "target") is not None  # preview never writes
    step = engine.plan("open gemini").steps[0]
    assert step.url == GEMINI
    assert synced_db.get_choice("gemini", "target") is None  # a real plan drops it
    ghost = engine.plan("open gemini", picks={"gemini": "app:Ghost"}).steps[0]
    assert ghost.url == GEMINI and ghost.pick_value == ""


def test_config_alias_beats_picks_and_choices(config: Config, synced_db: Database) -> None:
    synced_db.set_choice("learn", "target", "url:https://other.example/")
    engine = make_engine(config, synced_db)
    plan = engine.plan("open learn", picks={"learn": "url:https://pick.example/"})
    assert plan.steps[0].url == "https://learn.uwaterloo.ca/" and plan.trace[0]["rule"] == "alias"


async def test_file_picks_and_stale_file_choices(
    config: Config, synced_db: Database, tmp_path: Path
) -> None:
    a = tmp_path / "resume final.pdf"
    b = tmp_path / "resume old.pdf"
    a.write_text("x")
    b.write_text("x")
    files = FakeFiles([FileHit(str(a), a.name, 100.0, 2.0), FileHit(str(b), b.name, 95.0, 1.0)])
    engine = make_engine(config, synced_db, files=files)
    step = engine.plan("open resume from downloads").steps[0]
    assert step.path == str(a) and step.alternatives[0].chosen and len(step.alternatives) == 2
    picks = {"resume from downloads": f"file:{b}"}
    plan = engine.plan("open resume from downloads", picks=picks)
    assert plan.steps[0].path == str(b) and plan.trace[0]["rule"] == "pick"
    assert alt_values(plan.steps[0])[0] == ("file", str(b), True, False)
    assert (await engine.run("open resume from downloads", picks=picks)).ok
    assert files.calls[-1] == ("open", str(b))
    again = engine.plan("open resume from downloads").steps[0]
    assert again.path == str(b) and again.alternatives[0].remembered
    b.unlink()
    gone = engine.plan("open resume from downloads").steps[0]
    assert gone.path == str(a)
    assert synced_db.get_choice("resume from downloads", "target") is None


def test_choices_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = tmp_path / "data"
    monkeypatch.setenv("DEX_DATA_DIR", str(data))
    monkeypatch.setenv("DEX_PORT", "1")
    monkeypatch.chdir(tmp_path)
    db = Database(data / "dex.db")
    db.set_choice("gemini", "target", "url:https://gemini.google.com/")
    db.set_choice("open resume", "target", "file:C:/x/resume.pdf")
    assert main(["choices", "list"]) == 0
    out = capsys.readouterr().out
    assert "gemini" in out and "resume.pdf" in out
    assert main(["choices", "list", "--json"]) == 0
    assert '"value": "url:https://gemini.google.com/"' in capsys.readouterr().out
    assert main(["choices", "forget", "Gemini"]) == 0
    assert Database(data / "dex.db").get_choice("gemini", "target") is None
    assert main(["choices", "forget", "nothing"]) == 1
    assert main(["choices", "clear"]) == 2
    assert main(["choices", "clear", "--yes"]) == 0
    assert Database(data / "dex.db").choices_list() == []


# ---- scheduler
def test_scheduler_runs_only_the_newest_pending_request() -> None:
    started: list[str] = []
    delivered: list[tuple[int, str]] = []
    gate = threading.Event()
    done = threading.Event()

    def slow(text: str) -> Preview:
        started.append(text)
        if text == "first":
            gate.wait(2)
        return Preview(errors=[text])

    def deliver(seq: int, preview: Preview) -> None:
        delivered.append((seq, preview.errors[0]))
        if len(delivered) == 2:
            done.set()

    sched = PreviewScheduler(slow, deliver)
    sched.request("first", 1)
    deadline = time.time() + 2
    while not started and time.time() < deadline:
        time.sleep(0.005)
    sched.request("second", 2)
    sched.request("third", 3)
    sched.request("fourth", 4)
    gate.set()
    assert done.wait(2)
    assert started == ["first", "fourth"]
    assert delivered == [(1, "first"), (4, "fourth")]
    sched.request("again", 5)
    deadline = time.time() + 2
    while len(delivered) < 3 and time.time() < deadline:
        time.sleep(0.005)
    assert delivered[-1] == (5, "again")


def test_scheduler_turns_exceptions_into_error_previews() -> None:
    out: list[Preview] = []
    event = threading.Event()

    def boom(text: str) -> Preview:
        raise RuntimeError("kaput")

    def deliver(seq: int, pv: Preview) -> None:
        out.append(pv)
        event.set()

    PreviewScheduler(boom, deliver).request("x", 1)
    assert event.wait(2) and out[0].errors == ["kaput"]


# ---- files: listing cache
def test_osfiles_caches_listings_for_ten_seconds(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dex.config import FolderConfig

    (tmp_path / "sub").mkdir()
    (tmp_path / "resume.pdf").write_text("x")
    (tmp_path / "sub" / "resume 2.pdf").write_text("x")
    config.folders["downloads"] = FolderConfig("downloads", str(tmp_path))
    now = [100.0]
    scan = CachedScan(10.0, clock=lambda: now[0])
    files = OsFiles(config, scan)
    real = os.scandir
    calls: list[str] = []

    def counting(path: Any = ".") -> Any:
        calls.append(str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", counting)
    first = files.search("resume", "downloads", None)
    assert {h.name for h in first} == {"resume.pdf", "resume 2.pdf"}
    assert len(calls) == 2
    for _ in range(5):
        files.search("resume", "downloads", None)
        files.search("resume 2", "downloads", {"pdf"})
    assert len(calls) == 2
    now[0] += 9.9
    files.search("resume", "downloads", None)
    assert len(calls) == 2
    now[0] += 0.2
    (tmp_path / "resume 3.pdf").write_text("x")
    again = files.search("resume", "downloads", None)
    assert len(calls) == 4 and "resume 3.pdf" in {h.name for h in again}


# ---- hex cancel
def test_hex_cancel_runs_dictation_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    script = tmp_path / "fakehex.py"
    script.write_text(
        "import os, sys\n"
        "open(os.environ['FAKE_LOG'], 'a').write(' '.join(sys.argv[1:]) + chr(10))\n"
        "sys.exit(int(os.environ.get('FAKE_EXIT', '0')))\n",
        encoding="utf-8",
    )
    log = tmp_path / "log.txt"
    monkeypatch.setenv("FAKE_LOG", str(log))
    bridge = HexBridge([sys.executable, str(script)])
    bridge.cancel()
    assert log.read_text().strip() == "dictation cancel"
    monkeypatch.setenv("FAKE_EXIT", "3")
    with pytest.raises(HexError, match="Hex isn't running"):
        bridge.cancel()
