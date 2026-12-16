from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import pytest

from dex.config import Config
from dex.storage import zen_discovery
from dex.storage.db import ContextRow, Database, HistoryRow, OriginRow, PinRow
from tests.conftest import make_config
from tests.fixtures.build import (
    GEMINI,
    LEARN_115,
    LEARN_117,
    OTHER_PROFILE_REL,
    PROFILE_REL,
    build_profile_root,
)


def test_db_schema_and_meta(tmp_path: Path) -> None:
    db = Database(tmp_path / "x" / "dex.db")
    assert db.get_meta("k") is None
    db.set_meta("k", "v")
    assert db.get_meta("k") == "v"
    names = {r["name"] for r in db._all("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"meta", "history", "origins", "contexts", "pins", "apps", "choices", "log"} <= names
    assert "history_fts" in names
    assert db._one("PRAGMA journal_mode")[0] == "wal"  # type: ignore[index]


def test_db_replace_and_fts(db: Database) -> None:
    db.replace_synced(
        [
            HistoryRow(
                "https://a.example.com/vertex-ai/model-garden", "Model Garden", "a.example.com", 10
            ),
            HistoryRow("https://b.example.com/x", "Other", "b.example.com", 5, "bookmark"),
        ],
        [OriginRow("a.example.com", "https://", 10)],
        [ContextRow("School", "workspace", "2")],
        [PinRow("https://p.example.com", "Pin", "2", "School")],
    )
    assert db.history_count() == 2
    assert [r.title for r in db.history_fts_search(["garden"])] == ["Model Garden"]
    assert [r.title for r in db.history_fts_search(["vert"])] == ["Model Garden"]
    assert db.history_fts_search(["!!"]) == []
    assert [r.title for r in db.history_by_kind(("bookmark",))] == ["Other"]
    assert db.max_frecency() == 10
    db.replace_synced([], [], [], [])
    assert db.history_count() == 0 and db.history_fts_search(["garden"]) == []


def test_db_choices_log_apps(db: Database) -> None:
    db.set_choice("q", "target", "app:x")
    db.set_choice("q", "target", "app:x")
    row = db.get_choice("q", "target")
    assert row is not None and row.count == 2
    db.set_choice("q", "target", "app:y")
    row = db.get_choice("q", "target")
    assert row is not None and row.picks == 2 and row.value == "app:x"  # strongest value wins
    assert {c.value for c in db.get_choices("q", "target")} == {"app:x", "app:y"}
    db.replace_apps([("Spotify", "id", "startapps")])
    assert db.apps_all() == [("Spotify", "id", "startapps")]


def test_db_log_is_capped(db: Database) -> None:
    for i in range(2010):
        db.add_log(f"u{i}", "{}", True, 1.0)
    rows = db._all("SELECT COUNT(*) FROM log")
    assert rows[0][0] == 2000


def test_profile_discovery_prefers_installs_ini(zen_root: Path, config: Config) -> None:
    assert zen_discovery.find_profile_dir(config) == zen_root / PROFILE_REL


def test_profile_discovery_falls_back_to_profiles_ini(tmp_path: Path) -> None:
    root = build_profile_root(tmp_path / "z")
    (root / "installs.ini").unlink()
    cfg = make_config(root, tmp_path / "d")
    assert zen_discovery.find_profile_dir(cfg) == root / OTHER_PROFILE_REL


def test_profile_override_and_missing(zen_root: Path, tmp_path: Path) -> None:
    cfg = make_config(zen_root, tmp_path)
    cfg.browser.profile = OTHER_PROFILE_REL
    assert zen_discovery.find_profile_dir(cfg) == zen_root / OTHER_PROFILE_REL
    cfg.browser.profile = "nope"
    assert zen_discovery.find_profile_dir(cfg) is None
    cfg.browser.data_root = str(tmp_path / "missing")
    cfg.browser.profile = ""
    assert zen_discovery.find_profile_dir(cfg) is None


def test_container_names(profile_dir: Path, tmp_path: Path) -> None:
    containers = dict((cid, name) for name, cid in zen_discovery.read_containers(profile_dir))
    assert containers == {
        "1": "Personal",
        "2": "Work",
        "3": "Banking",
        "4": "Shopping",
        "6": "Research",
    }
    assert zen_discovery.read_containers(tmp_path) == []
    (tmp_path / "containers.json").write_text("{not json", encoding="utf-8")
    assert zen_discovery.read_containers(tmp_path) == []


def test_sync_full_fixture(synced_db: Database) -> None:
    db = synced_db
    assert db.history_count() >= 500
    urls = {r.url for r in db.history_top(100000)}
    assert LEARN_117 in urls and LEARN_115 in urls and GEMINI in urls
    assert not any(u.startswith(("about:", "place:")) or "hidden.example" in u for u in urls)
    kinds = {r.url: r.kind for r in db.history_top(100000)}
    assert kinds[GEMINI] == "pin"
    assert kinds["https://learn.uwaterloo.ca/d2l/home"] == "bookmark"
    assert "https://notes.example.net/course" in urls
    ctx = {(c.name, c.kind): c.container_id for c in db.contexts_all()}
    assert ctx[("School", "workspace")] == "2"
    assert ctx[("Space", "workspace")] is None
    assert ctx[("Work", "container")] == "2"
    assert ("userContextIdInternal.thumbnail", "container") not in ctx
    assert any(o.host == "gemini-resets.com" for o in db.origins_all())
    assert len(db.pins_all()) == 2
    assert db.get_meta("last_sync") is not None


def test_sync_without_zen_tables_and_containers(plain_firefox_root: Path, tmp_path: Path) -> None:
    cfg = make_config(plain_firefox_root, tmp_path)
    db = Database()
    assert zen_discovery.sync(db, cfg)
    assert db.history_count() >= 500
    assert db.contexts_all() == [] and db.pins_all() == []


def test_sync_respects_max_rows(zen_root: Path, tmp_path: Path) -> None:
    cfg = make_config(zen_root, tmp_path)
    cfg.history.max_rows = 50
    db = Database()
    zen_discovery.sync(db, cfg)
    pages = [r for r in db.history_top(1000) if r.kind == "page"]
    assert len(pages) <= 50
    assert any(r.url == GEMINI for r in db.history_top(1000))


def test_sync_missing_profile_returns_false(tmp_path: Path) -> None:
    cfg = make_config(tmp_path / "nothing", tmp_path)
    assert zen_discovery.sync(Database(), cfg) is False


def test_snapshot_is_cleaned_up_and_wal_copied(profile_dir: Path) -> None:
    with zen_discovery.snapshot_places(profile_dir) as snap:
        assert snap.is_file()
        folder = snap.parent
    assert not folder.exists()


def test_sync_while_source_has_open_write_transaction(tmp_path: Path) -> None:
    root = build_profile_root(tmp_path / "z")
    cfg = make_config(root, tmp_path / "d")
    places = root / PROFILE_REL / "places.sqlite"
    writer = sqlite3.connect(places, isolation_level=None)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute(
        "INSERT INTO moz_places(url,title,frecency,guid) VALUES('https://committed.test/','Committed',1,'c1')"
    )
    writer.execute("BEGIN IMMEDIATE")
    writer.execute(
        "INSERT INTO moz_places(url,title,frecency,guid) VALUES('https://pending.test/','Pending',1,'p1')"
    )
    try:
        assert (root / PROFILE_REL / "places.sqlite-wal").exists()
        db = Database()
        assert zen_discovery.sync(db, cfg)
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    urls = {r.url for r in db.history_top(100000)}
    assert "https://committed.test/" in urls
    assert "https://pending.test/" not in urls


def test_staleness(zen_root: Path, tmp_path: Path) -> None:
    root = build_profile_root(tmp_path / "z")
    cfg = make_config(root, tmp_path)
    db = Database()
    assert zen_discovery.is_stale(db, cfg) is True
    zen_discovery.sync(db, cfg)
    assert zen_discovery.is_stale(db, cfg) is False
    db.set_meta("last_sync", "0")
    assert zen_discovery.is_stale(db, cfg) is False
    db.set_meta("source_mtime", "1")
    assert zen_discovery.is_stale(db, cfg) is True
    cfg.history.min_sync_interval_s = 10**9
    db.set_meta("last_sync", str(time.time()))
    assert zen_discovery.is_stale(db, cfg) is False


def test_containers_json_roundtrip_ignores_unnamed_non_builtin(tmp_path: Path) -> None:
    (tmp_path / "containers.json").write_text(
        json.dumps({"identities": [{"userContextId": 9, "public": True}]}), encoding="utf-8"
    )
    assert zen_discovery.read_containers(tmp_path) == []


def test_recent_sync_skips_profile_discovery(
    config: Config, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    db.set_meta("last_sync", str(time.time()))
    monkeypatch.setattr(zen_discovery, "find_profile_dir", lambda _: pytest.fail("read profile"))
    assert not zen_discovery.is_stale(db, config)
