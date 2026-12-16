from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

import pytest

from dex.adapters.files_os import OsFiles
from dex.adapters.url_resolver import UrlResolver
from dex.config import Config, FilesConfig, FolderConfig, SiteConfig, parse_config
from dex.engine import DexEngine
from dex.files import DIR_KIND, EXTENSIONS, name_tokens, search_tree
from dex.nlp.files_nl import folder_lookup, parse_file_request
from dex.storage.db import Database
from dex.types import FileHit, ProcResult, StepKind
from tests.fakes import FakeAppAdapter, FakeBrowser, FakeFiles, FakeProcessAdapter

FOLDERS = folder_lookup()


def req(text: str) -> Any:
    return parse_file_request(text, FOLDERS)


# ---- parsing
def test_folder_suffix_variants() -> None:
    for text in (
        "resume from downloads",
        "resume from the downloads folder",
        "resume in my download directory",
        "resume inside the downloads",
        "resume under downloads",
    ):
        r = req(text)
        assert (r.query, r.folder, r.kinds) == ("resume", "downloads", None), text


def test_kind_words_and_extensions() -> None:
    r = req("resume pdf")
    assert (r.query, r.kinds, r.folder) == ("resume", {"pdf"}, None)
    r = req("resume.pdf")
    assert (r.query, r.kinds) == ("resume", {"pdf"})
    r = req("budget spreadsheet in documents")
    assert (r.query, r.folder, r.kinds) == ("budget", "documents", EXTENSIONS["spreadsheet"])
    assert req("notes doc").kinds == EXTENSIONS["doc"]
    assert req("deck presentation").kinds == EXTENSIONS["presentation"]
    assert req("holiday photo").kinds == EXTENSIONS["image"]
    assert req("demo video").kinds == EXTENSIONS["video"]
    assert req("my file").kinds is None and req("my file").detected
    assert req("project folder").kinds == {DIR_KIND}


def test_recency_words() -> None:
    r = req("latest screenshot")
    assert (r.query, r.recent, r.kinds) == ("", True, EXTENSIONS["image"])
    r = req("most recent file in desktop")
    assert r.recent and r.folder == "desktop" and r.query == ""
    r = req("newest invoice pdf")
    assert (r.query, r.recent, r.kinds) == ("invoice", True, {"pdf"})


def test_whole_folder_targets() -> None:
    for text in ("downloads", "my documents folder", "the desktop", "docs", "photos"):
        r = req(text)
        assert r is not None and r.open_folder, text
    assert req("downloads").folder == "downloads"
    assert req("photos").folder == "pictures" and req("movies").folder == "videos"


def test_not_file_requests() -> None:
    for text in ("learn", "quarterly llama benchmarks", "spotify", "gemini", "math 117"):
        assert req(text) is None, text


def test_config_folders_extend_lookup() -> None:
    words = folder_lookup({"projects": ["code", "repos"]})
    r = parse_file_request("zephyr in repos", words)
    assert r.folder == "projects" and r.query == "zephyr"


def test_config_parses_files_and_folders() -> None:
    cfg = parse_config(
        {
            "folders": {"Projects": {"path": "~/code", "aliases": ["code"]}},
            "files": {"roots": ["projects"], "max_depth": 2, "max_entries": 10, "skip": ["x"]},
        },
        env={"DEX_DATA_DIR": "d"},
    )
    assert cfg.folders["projects"].aliases == ["code"] and cfg.folders["projects"].path == "~/code"
    assert (cfg.files.roots, cfg.files.max_depth, cfg.files.max_entries, cfg.files.skip) == (
        ["projects"], 2, 10, ["x"]
    )  # fmt: skip
    default = parse_config({}, env={"DEX_DATA_DIR": "d"}).files
    assert default.roots == ["desktop", "documents", "downloads"]
    assert (default.max_depth, default.max_entries) == (4, 20000)
    assert ".git" in default.skip and "AppData" in default.skip


# ---- planning with FakeFiles
def make_engine(config: Config, db: Database, files: FakeFiles, **kw: Any) -> DexEngine:
    return DexEngine(
        config, db, kw.get("apps") or FakeAppAdapter(), FakeProcessAdapter(), FakeBrowser(), {},
        None, None, files,
    )  # fmt: skip


HIT = FileHit("/home/u/Downloads/Resume_2026.pdf", "Resume_2026.pdf", 100.0, 5.0)
OLD = FileHit("/home/u/Downloads/resume old.docx", "resume old.docx", 95.0, 1.0)


def test_plans_for_file_requests(config: Config, db: Database) -> None:
    files = FakeFiles([HIT, OLD])
    engine = make_engine(config, db, files)
    for text, call in [
        ("open resume from downloads", ("search", "resume", "downloads", None, False)),
        (
            "Open my resume from the Downloads folder.",
            ("search", "resume", "downloads", None, False),
        ),
        ("open the resume pdf", ("search", "resume", None, ["pdf"], False)),
        ("open resume.pdf", ("search", "resume", None, ["pdf"], False)),
        ("show me the latest screenshot", ("search", "", None, sorted(EXTENSIONS["image"]), True)),
    ]:  # fmt: skip
        files.calls.clear()
        plan = engine.plan(text)
        assert plan.errors == [], (text, plan.errors)
        step = plan.steps[0]
        assert (step.kind, step.path) == (StepKind.FILE_OPEN, HIT.path), text
        assert [(a.value, a.chosen) for a in step.alternatives] == [
            (HIT.path, True),
            (OLD.path, False),
        ]
        assert files.calls == [call], text


def test_find_and_reveal_verbs(config: Config, db: Database) -> None:
    files = FakeFiles([HIT])
    engine = make_engine(config, db, files)
    step = engine.plan("find budget spreadsheet in documents").steps[0]
    assert (step.kind, step.path) == (StepKind.FILE_REVEAL, HIT.path)
    assert files.calls[0] == (
        "search", "budget", "documents", sorted(EXTENSIONS["spreadsheet"]), False,
    )  # fmt: skip
    assert engine.plan("reveal resume").steps[0].kind is StepKind.FILE_REVEAL
    assert engine.plan("show the resume pdf").steps[0].kind is StepKind.FILE_REVEAL
    assert files.calls[-1][2] is None
    assert engine.plan("show me the resume pdf").steps[0].kind is StepKind.FILE_OPEN


def test_open_known_folder(config: Config, db: Database) -> None:
    engine = make_engine(config, db, FakeFiles())
    for text in ("open downloads", "open my documents folder", "Open the Downloads folder."):
        step = engine.plan(text).steps[0]
        assert step.kind is StepKind.FOLDER_OPEN and step.path.startswith(("/home/u", "\\home\\u"))
    assert engine.plan("open downloads").steps[0].path.endswith("Downloads")
    assert engine.plan("reveal downloads").steps[0].kind is StepKind.FILE_REVEAL


def test_installed_app_or_alias_beats_known_folder(config: Config, db: Database) -> None:
    apps = FakeAppAdapter(apps=["Photos", "Spotify"])
    engine = make_engine(config, db, FakeFiles(), apps=apps)
    step = engine.plan("open photos").steps[0]
    assert (step.kind, step.app) == (StepKind.APP_OPEN, "Photos")
    assert engine.plan("open pictures").steps[0].kind is StepKind.FOLDER_OPEN
    config.sites["downloads"] = SiteConfig("downloads", "https://dl.example.com/", ["downloads"])
    assert engine.plan("open downloads").steps[0].kind is StepKind.URL_OPEN


def test_no_hit_is_an_error_without_url_fallback(
    config: Config, synced_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise AssertionError("resolver used")

    monkeypatch.setattr(UrlResolver, "resolve", boom)
    engine = make_engine(config, synced_db, FakeFiles([]))
    plan = engine.plan("open resume from downloads")
    assert plan.steps == [] and plan.errors == ["no file matching 'resume' in Downloads"]
    assert engine.plan("open the budget pdf").errors == [
        "no file matching 'budget' in your folders"
    ]
    assert engine.plan("open latest file").errors == [
        "no file matching 'that kind of file' in your folders"
    ]
    assert "which file" in engine.plan("open pdf").errors[0]


async def test_engine_opens_and_reveals(config: Config, db: Database) -> None:
    files = FakeFiles([HIT])
    engine = make_engine(config, db, files)
    assert (await engine.run("open resume from downloads")).ok
    assert (await engine.run("reveal resume")).ok
    assert (await engine.run("open downloads")).ok
    assert [c for c in files.calls if c[0] != "search"] == [
        ("open", HIT.path),
        ("reveal", HIT.path),
        ("open", str(Path("/home/u/Downloads"))),
    ]


def test_normal_commands_unaffected(config: Config, synced_db: Database) -> None:
    engine = make_engine(config, synced_db, FakeFiles())
    assert engine.plan("open gemini").steps[0].kind is StepKind.URL_OPEN
    assert engine.plan("open learn").steps[0].kind is StepKind.URL_OPEN
    assert engine.plan("open google.com").steps[0].url == "https://google.com"
    assert engine.plan("open spotify").steps[0].kind is StepKind.APP_OPEN


# ---- search on a real temp tree
def touch(path: Path, mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def cfg(**kw: Any) -> FilesConfig:
    return FilesConfig(roots=[], **{"max_depth": 4, "max_entries": 20000, **kw})


def names(hits: list[FileHit]) -> list[str]:
    return [h.name for h in hits]


def test_name_tokens_split_camel_case_and_separators() -> None:
    assert name_tokens("MyResumeFinal_v2.pdf") == ["my", "resume", "final", "v", "2"]
    assert name_tokens("PDFReader-notes.txt") == ["pdf", "reader", "notes"]
    assert name_tokens("budget 2026") == ["budget", "2026"]


def test_search_matching_rules(tmp_path: Path) -> None:
    for n in (
        "Resume.pdf", "MyResumeFinal.pdf", "resumes archive.zip", "cv.pdf", "notes.txt",
        "Report 12.pdf", "Report 2.pdf", "resume_template.docx",
    ):  # fmt: skip
        touch(tmp_path / n)
    hits = search_tree([tmp_path], "resume", None, False, cfg())
    assert set(names(hits)) == {
        "Resume.pdf", "MyResumeFinal.pdf", "resumes archive.zip", "resume_template.docx",
    }  # fmt: skip
    assert hits[0].name == "Resume.pdf" and hits[0].score == 100.0
    assert search_tree([tmp_path], "resum", None, False, cfg())  # prefix >= 3 chars
    assert not search_tree([tmp_path], "re", None, False, cfg())
    assert names(search_tree([tmp_path], "resme", None, False, cfg()))  # fuzzy >= 85
    assert names(search_tree([tmp_path], "report 2", None, False, cfg())) == ["Report 2.pdf"]
    assert not search_tree([tmp_path], "resume taxes", None, False, cfg())


def test_extra_tokens_penalised_and_mtime_breaks_ties(tmp_path: Path) -> None:
    touch(tmp_path / "budget.xlsx", 100)
    touch(tmp_path / "budget old.xlsx", 300)
    touch(tmp_path / "budget a b c d e f.xlsx", 400)
    touch(tmp_path / "Budget.csv", 200)
    hits = search_tree([tmp_path], "budget", None, False, cfg())
    assert names(hits) == [
        "Budget.csv",
        "budget.xlsx",
        "budget old.xlsx",
        "budget a b c d e f.xlsx",
    ]
    assert [h.score for h in hits] == [100.0, 100.0, 95.0, 80.0]
    recent = search_tree([tmp_path], "budget", None, True, cfg())
    assert names(recent)[0] == "budget a b c d e f.xlsx"


def test_recent_with_empty_query_and_kind_filter(tmp_path: Path) -> None:
    touch(tmp_path / "a.png", 10)
    touch(tmp_path / "b.jpg", 30)
    touch(tmp_path / "c.pdf", 50)
    touch(tmp_path / "d.PNG", 20)
    hits = search_tree([tmp_path], "", EXTENSIONS["image"], True, cfg())
    assert names(hits) == ["b.jpg", "d.PNG", "a.png"]
    assert names(search_tree([tmp_path], "", {"pdf"}, True, cfg())) == ["c.pdf"]


def test_directories_only_for_folder_kind(tmp_path: Path) -> None:
    (tmp_path / "Thesis notes").mkdir()
    touch(tmp_path / "thesis.pdf")
    assert names(search_tree([tmp_path], "thesis", {DIR_KIND}, False, cfg())) == ["Thesis notes"]
    assert names(search_tree([tmp_path], "thesis", None, False, cfg())) == ["thesis.pdf"]


def test_depth_entry_hidden_and_skip_rules(tmp_path: Path) -> None:
    touch(tmp_path / "a" / "b" / "c" / "deep.txt")
    touch(tmp_path / "a" / "shallow.txt")
    assert names(search_tree([tmp_path], "deep", None, False, cfg(max_depth=3))) == ["deep.txt"]
    assert not search_tree([tmp_path], "deep", None, False, cfg(max_depth=2))
    touch(tmp_path / ".git" / "secret.txt")
    touch(tmp_path / "node_modules" / "secret.txt")
    touch(tmp_path / ".hidden.txt")
    touch(tmp_path / "visible secret.txt")
    found = search_tree([tmp_path], "secret", None, False, cfg(skip=[".git", "NODE_MODULES"]))
    assert names(found) == ["visible secret.txt"]
    for i in range(30):
        touch(tmp_path / "many" / f"file{i:02d}.txt")
    capped = search_tree([tmp_path], "file", None, False, cfg(max_entries=10))
    assert len(capped) < 10


def test_search_5000_files_is_fast(tmp_path: Path) -> None:
    for d in range(50):
        folder = tmp_path / f"dir{d}"
        folder.mkdir()
        for f in range(100):
            (folder / f"Quarterly Report {d} {f} FinalDraft.txt").write_text("")
    touch(tmp_path / "dir7" / "resume 2026.pdf")
    start = time.perf_counter()
    hits = search_tree([tmp_path], "resume", None, False, cfg())
    elapsed = time.perf_counter() - start
    assert names(hits) == ["resume 2026.pdf"]
    assert elapsed < 0.5, elapsed


def test_osfiles_uses_config_folders_and_never_opens_missing(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dl = tmp_path / "dl"
    touch(dl / "resume.pdf")
    config.folders["downloads"] = FolderConfig("downloads", str(dl), ["dl"])
    config.files.roots = ["downloads"]
    files = OsFiles(config)
    assert files.folder_path("dl") == dl and files.folder_path("downloads") == dl
    assert names(files.search("resume", "downloads", {"pdf"})) == ["resume.pdf"]
    assert names(files.search("resume", None, None)) == ["resume.pdf"]
    assert files.folder_path("home") == Path.home()
    opened: list[str] = []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)

    def fake_spawn(args: list[str]) -> ProcResult:
        opened.extend(args)
        return ProcResult(True)

    monkeypatch.setattr("dex.adapters.files_os._spawn", fake_spawn)
    assert not files.open(str(dl / "missing.pdf")).ok
    assert files.open(str(dl / "resume.pdf")).ok
    assert opened and opened[-1].endswith("resume.pdf")


def test_default_folders_resolve_on_this_os(config: Config) -> None:
    files = OsFiles(config)
    for name in ("downloads", "documents", "desktop", "pictures", "videos", "music", "home"):
        assert files.folder_path(name) is not None
