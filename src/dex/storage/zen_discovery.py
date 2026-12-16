from __future__ import annotations

import configparser
import contextlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from dex.config import Config
from dex.storage.db import ContextRow, Database, HistoryRow, OriginRow, PinRow

BUILTIN_CONTAINERS = {1: "Personal", 2: "Work", 3: "Banking", 4: "Shopping"}


def locate_data_root(config: Config, env: Mapping[str, str] | None = None) -> Path | None:
    env = dict(os.environ) if env is None else env
    if config.browser.data_root:
        return Path(os.path.expandvars(os.path.expanduser(config.browser.data_root)))
    if sys.platform == "win32":
        base = env.get("APPDATA")
        cand = Path(base) / "zen" if base else None
    elif sys.platform == "darwin":
        cand = Path.home() / "Library" / "Application Support" / "zen"
    else:
        cand = Path.home() / ".zen"
    return cand if cand is not None and cand.is_dir() else None


def _read_ini(path: Path) -> configparser.RawConfigParser:
    parser = configparser.RawConfigParser(strict=False)
    parser.optionxform = str  # type: ignore[assignment,method-assign]
    if path.is_file():
        parser.read(path, encoding="utf-8")
    return parser


def _resolve_profile(root: Path, rel: str, is_relative: bool = True) -> Path:
    p = Path(rel)
    return root / p if is_relative and not p.is_absolute() else p


def find_profile_dir(config: Config, root: Path | None = None) -> Path | None:
    root = root or locate_data_root(config)
    if root is None:
        return None
    if config.browser.profile:
        p = _resolve_profile(root, config.browser.profile)
        return p if p.is_dir() else None
    installs = _read_ini(root / "installs.ini")
    for section in installs.sections():
        default = installs.get(section, "Default", fallback="")
        if default:
            p = _resolve_profile(root, default)
            if p.is_dir():
                return p
    profiles = _read_ini(root / "profiles.ini")
    for section in profiles.sections():
        if not section.startswith("Profile"):
            continue
        if profiles.get(section, "Default", fallback="0") == "1":
            path = profiles.get(section, "Path", fallback="")
            rel = profiles.get(section, "IsRelative", fallback="1") == "1"
            if path:
                p = _resolve_profile(root, path, rel)
                if p.is_dir():
                    return p
    return None


def places_path(profile_dir: Path) -> Path:
    return profile_dir / "places.sqlite"


def source_mtime(profile_dir: Path) -> float:
    latest = 0.0
    for name in ("places.sqlite", "places.sqlite-wal"):
        with contextlib.suppress(OSError):
            latest = max(latest, (profile_dir / name).stat().st_mtime)
    return latest


@contextlib.contextmanager
def snapshot_places(profile_dir: Path, retries: int = 3) -> Iterator[Path]:
    tmp = Path(tempfile.mkdtemp(prefix="dex-places-"))
    try:
        last: Exception | None = None
        for attempt in range(retries):
            try:
                shutil.copyfile(places_path(profile_dir), tmp / "places.sqlite")
                wal = profile_dir / "places.sqlite-wal"
                if wal.is_file():
                    shutil.copyfile(wal, tmp / "places.sqlite-wal")
                last = None
                break
            except OSError as exc:
                last = exc
                time.sleep(0.05 * (attempt + 1))
        if last is not None:
            raise last
        yield tmp / "places.sqlite"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read_containers(profile_dir: Path) -> list[tuple[str, str]]:
    path = profile_dir / "containers.json"
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out: list[tuple[str, str]] = []
    for ident in data.get("identities", []):
        if not ident.get("public", True):
            continue
        uid = ident.get("userContextId")
        if not isinstance(uid, int):
            continue
        name = ident.get("name") or BUILTIN_CONTAINERS.get(uid)
        if name:
            out.append((str(name), str(uid)))
    return out


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
    return {r[0] for r in rows}


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _cid(value: object) -> str | None:
    if value is None:
        return None
    text = str(value)
    return None if text in ("", "0") else text


def read_places(
    places: Path, max_rows: int
) -> tuple[list[HistoryRow], list[OriginRow], list[ContextRow], list[PinRow]]:
    conn = sqlite3.connect(str(places))
    try:
        tables = _tables(conn)
        pins: list[PinRow] = []
        contexts: list[ContextRow] = []
        ws_names: dict[str, str] = {}
        if "zen_workspaces" in tables:
            for uuid, name, cid in conn.execute(
                "SELECT uuid, name, container_id FROM zen_workspaces ORDER BY position"
            ):
                ws_names[str(uuid)] = str(name)
                contexts.append(ContextRow(str(name), "workspace", _cid(cid)))
        if "zen_pins" in tables:
            for title, url, cid, ws in conn.execute(
                "SELECT title, url, container_id, workspace_uuid FROM zen_pins"
            ):
                if url:
                    pins.append(
                        PinRow(str(url), str(title or ""), _cid(cid), ws_names.get(str(ws)))
                    )

        bookmark_urls: set[str] = set()
        if "moz_bookmarks" in tables and "moz_places" in tables:
            for (url,) in conn.execute(
                "SELECT DISTINCT p.url FROM moz_bookmarks b JOIN moz_places p ON p.id=b.fk "
                "WHERE b.type=1"
            ):
                bookmark_urls.add(url)
        pin_urls = {p.url for p in pins}

        rows: dict[str, HistoryRow] = {}
        if "moz_places" in tables:
            for url, title, frec in conn.execute(
                "SELECT url, title, frecency FROM moz_places "
                "WHERE hidden=0 AND (url LIKE 'http://%' OR url LIKE 'https://%') "
                "ORDER BY frecency DESC LIMIT ?",
                (max_rows,),
            ):
                kind = "pin" if url in pin_urls else "bookmark" if url in bookmark_urls else "page"
                rows[url] = HistoryRow(url, title or "", _host(url), int(frec or 0), kind)
            extra = (bookmark_urls | pin_urls) - set(rows)
            for url in extra:
                r = conn.execute(
                    "SELECT title, frecency FROM moz_places WHERE url=?", (url,)
                ).fetchone()
                title, frec = (r[0], r[1]) if r else ("", 0)
                kind = "pin" if url in pin_urls else "bookmark"
                rows[url] = HistoryRow(url, title or "", _host(url), int(frec or 0), kind)
        for p in pins:
            if p.url not in rows:
                rows[p.url] = HistoryRow(p.url, p.title, _host(p.url), 0, "pin")
            elif not rows[p.url].title and p.title:
                rows[p.url].title = p.title

        best_origin: dict[str, OriginRow] = {}
        if "moz_origins" in tables:
            for prefix, host, frec in conn.execute(
                "SELECT prefix, host, frecency FROM moz_origins ORDER BY frecency DESC"
            ):
                key = str(host).lower()
                if key not in best_origin:
                    best_origin[key] = OriginRow(key, str(prefix or ""), int(frec or 0))
        return list(rows.values()), list(best_origin.values()), contexts, pins
    finally:
        conn.close()


def sync(db: Database, config: Config, profile_dir: Path | None = None) -> bool:
    profile = profile_dir or find_profile_dir(config)
    if profile is None or not places_path(profile).is_file():
        return False
    mtime = source_mtime(profile)
    with snapshot_places(profile) as snap:
        history, origins, contexts, pins = read_places(snap, config.history.max_rows)
    seen = {c.container_id for c in contexts if c.kind == "container"}
    for name, cid in read_containers(profile):
        if cid not in seen:
            contexts.append(ContextRow(name, "container", cid))
    db.replace_synced(history, origins, contexts, pins)
    db.set_meta("last_sync", str(time.time()))
    db.set_meta("source_mtime", str(mtime))
    db.set_meta("profile_dir", str(profile))
    return True


def is_stale(db: Database, config: Config, profile_dir: Path | None = None) -> bool:
    # Skip profile discovery (INI reads and file stats) during the normal cooldown.
    last = db.get_meta("last_sync")
    if last is not None and time.time() - float(last) < config.history.min_sync_interval_s:
        return False
    profile = profile_dir or find_profile_dir(config)
    if profile is None or not places_path(profile).is_file():
        return False
    if last is None:
        return True
    return source_mtime(profile) != float(db.get_meta("source_mtime") or 0)
