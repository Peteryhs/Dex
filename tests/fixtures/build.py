from __future__ import annotations

import json
import random
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

PROFILE_REL = "Profiles/g3jf3snu.Default (release)"
OTHER_PROFILE_REL = "Profiles/k9x2m1qp.Default (alpha)"

LEARN_HOME = "https://learn.uwaterloo.ca/d2l/home"
LEARN_117 = "https://learn.uwaterloo.ca/d2l/home/1288774"
LEARN_115 = "https://learn.uwaterloo.ca/d2l/home/1288843"
GEMINI = "https://gemini.google.com/app"
GARDEN_DOCS = "https://cloud.google.com/model-garden"
GARDEN_CONSOLE = "https://console.cloud.google.com/vertex-ai/model-garden"

# (url, title, frecency)
REQUIRED_PAGES = [
    (LEARN_HOME, "Homepage", 9000),
    (LEARN_117, "Homepage - MATH 117 - Fall 2026", 4000),
    (LEARN_115, "Homepage - MATH 115 - Fall 2026", 3500),
    (GEMINI, "Google Gemini", 8000),
    (GARDEN_DOCS, "Model Garden in Gemini platform | Google Cloud", 2000),
    (GARDEN_CONSOLE, "Model Garden - Vertex AI - Google Cloud console", 1500),
    ("https://gemini-resets.com/", "Gemini Resets tracker", 300),
    ("https://gemini-resets.com/history", "Gemini Resets history", 120),
]

# (prefix, host, frecency)
ORIGINS = [
    ("https://", "gemini.google.com", 9000),
    ("https://", "gemini-resets.com", 300),
    ("https://", "learn.uwaterloo.ca", 12000),
    ("https://", "learn.example.org", 200),
    ("https://", "cloud.google.com", 2500),
    ("https://", "console.cloud.google.com", 2000),
    ("http://", "learn.uwaterloo.ca", 50),
]

WORDS = [
    "docs", "blog", "pricing", "guide", "changelog", "forum", "support", "status", "release",
    "notes", "tutorial", "reference", "issues", "wiki", "download", "account", "settings",
    "dashboard", "inbox", "calendar", "photos", "recipes", "travel", "weather", "news",
    "sports", "movies", "music", "podcast", "shop", "cart", "orders", "profile", "search",
]  # fmt: skip

SCHEMA = """
CREATE TABLE moz_origins(
    id INTEGER PRIMARY KEY, prefix TEXT NOT NULL, host TEXT NOT NULL,
    frecency INTEGER NOT NULL, UNIQUE(prefix, host));
CREATE TABLE moz_places(
    id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR, rev_host LONGVARCHAR,
    visit_count INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0 NOT NULL,
    typed INTEGER DEFAULT 0 NOT NULL, frecency INTEGER DEFAULT -1 NOT NULL,
    last_visit_date INTEGER, guid TEXT, origin_id INTEGER);
CREATE TABLE moz_bookmarks(
    id INTEGER PRIMARY KEY, type INTEGER, fk INTEGER DEFAULT NULL, parent INTEGER,
    position INTEGER, title LONGVARCHAR, dateAdded INTEGER);
"""
ZEN_SCHEMA = """
CREATE TABLE zen_workspaces(
    id INTEGER PRIMARY KEY, uuid TEXT UNIQUE NOT NULL, name TEXT NOT NULL, icon TEXT,
    container_id INTEGER, position INTEGER NOT NULL DEFAULT 0);
CREATE TABLE zen_pins(
    id INTEGER PRIMARY KEY, title TEXT NOT NULL, url TEXT, container_id INTEGER,
    workspace_uuid TEXT, is_essential INTEGER NOT NULL DEFAULT 0);
"""
WS_SCHOOL = "{11111111-aaaa-4bbb-8ccc-000000000001}"
WS_SPACE = "{22222222-aaaa-4bbb-8ccc-000000000002}"

CONTAINERS = {
    "version": 5,
    "lastUserContextId": 6,
    "identities": [
        {"userContextId": 1, "public": True, "icon": "fingerprint", "color": "blue",
         "l10nID": "userContextPersonal.label", "accessKey": "userContextPersonal.accesskey"},
        {"userContextId": 2, "public": True, "icon": "briefcase", "color": "orange",
         "l10nID": "userContextWork.label", "accessKey": "userContextWork.accesskey"},
        {"userContextId": 3, "public": True, "icon": "dollar", "color": "green",
         "l10nID": "userContextBanking.label", "accessKey": "userContextBanking.accesskey"},
        {"userContextId": 4, "public": True, "icon": "cart", "color": "pink",
         "l10nID": "userContextShopping.label", "accessKey": "userContextShopping.accesskey"},
        {"userContextId": 5, "public": False, "icon": "", "color": "",
         "name": "userContextIdInternal.thumbnail"},
        {"userContextId": 6, "public": True, "icon": "tree", "color": "turquoise",
         "name": "Research"},
    ],
}  # fmt: skip


def _filler(rng: random.Random, n: int) -> list[tuple[str, str, int]]:
    rows = []
    for i in range(n):
        host = f"site{i % 60}.example.com"
        a, b = rng.choice(WORDS), rng.choice(WORDS)
        rows.append(
            (f"https://{host}/{a}/{b}-{i}", f"{a.title()} {b} page {i}", rng.randint(5, 900))
        )
    return rows


def _host(url: str) -> str:
    return urlsplit(url).hostname or ""


def build_places(path: Path, zen_tables: bool = True, filler: int = 520) -> None:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    for i, (prefix, host, frec) in enumerate(ORIGINS, start=1):
        conn.execute("INSERT INTO moz_origins VALUES(?,?,?,?)", (i, prefix, host, frec))
    origin_ids = {(p, h): i for i, (p, h, _) in enumerate(ORIGINS, start=1)}
    pages = REQUIRED_PAGES + _filler(random.Random(7), filler)
    for pid, (url, title, frec) in enumerate(pages, start=1):
        origin = origin_ids.get(("https://", _host(url)))
        conn.execute(
            "INSERT INTO moz_places(id,url,title,rev_host,visit_count,hidden,typed,frecency,"
            "last_visit_date,guid,origin_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                pid,
                url,
                title,
                _host(url)[::-1] + ".",
                3,
                0,
                0,
                frec,
                1_700_000_000,
                f"g{pid:011d}",
                origin,
            ),
        )
    extra = [
        ("https://hidden.example.com/redirect", "Redirect hop", 1, 5000),
        ("about:preferences", "Settings", 0, 7000),
        ("place:type=6&sort=14", "Recent Tags", 0, 100),
    ]
    for k, (url, title, hidden, frec) in enumerate(extra, start=len(pages) + 1):
        conn.execute(
            "INSERT INTO moz_places(id,url,title,hidden,frecency,guid) VALUES(?,?,?,?,?,?)",
            (k, url, title, hidden, frec, f"g{k:011d}"),
        )
    learn_id = next(i for i, p in enumerate(pages, start=1) if p[0] == LEARN_HOME)
    conn.execute(
        "INSERT INTO moz_bookmarks(id,type,fk,parent,title) VALUES(1,1,?,2,'Waterloo LEARN')",
        (learn_id,),
    )
    conn.execute("INSERT INTO moz_bookmarks(id,type,fk,parent,title) VALUES(2,2,NULL,1,'Folder')")
    if zen_tables:
        conn.executescript(ZEN_SCHEMA)
        conn.execute(
            "INSERT INTO zen_workspaces(uuid,name,container_id,position) VALUES(?,?,?,?)",
            (WS_SCHOOL, "School", 2, 0),
        )
        conn.execute(
            "INSERT INTO zen_workspaces(uuid,name,container_id,position) VALUES(?,?,NULL,?)",
            (WS_SPACE, "Space", 1),
        )
        conn.execute(
            "INSERT INTO zen_pins(title,url,container_id,workspace_uuid,is_essential) "
            "VALUES('Google Gemini',?,NULL,?,1)",
            (GEMINI, WS_SPACE),
        )
        conn.execute(
            "INSERT INTO zen_pins(title,url,container_id,workspace_uuid,is_essential) "
            "VALUES('Course Notes','https://notes.example.net/course',2,?,0)",
            (WS_SCHOOL,),
        )
        conn.execute(
            "INSERT INTO zen_pins(title,url,container_id,workspace_uuid,is_essential) "
            "VALUES('Folder',NULL,NULL,?,0)",
            (WS_SPACE,),
        )
    conn.commit()
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()


def build_profile_root(root: Path, zen_tables: bool = True, containers: bool = True) -> Path:
    """Create a fake Zen data root; returns the root (which holds profiles.ini)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "profiles.ini").write_text(
        "[Install2A3C9B6D1E4F7A08]\n"
        f"Default={OTHER_PROFILE_REL}\nLocked=1\n\n"
        "[Profile1]\nName=alpha\nIsRelative=1\n"
        f"Path={OTHER_PROFILE_REL}\nDefault=1\n\n"
        "[Profile0]\nName=default-release\nIsRelative=1\n"
        f"Path={PROFILE_REL}\n\n"
        "[General]\nStartWithLastProfile=1\nVersion=2\n",
        encoding="utf-8",
    )
    (root / "installs.ini").write_text(
        f"[2A3C9B6D1E4F7A08]\nDefault={PROFILE_REL}\nLocked=1\n", encoding="utf-8"
    )
    profile = root / PROFILE_REL
    profile.mkdir(parents=True)
    (root / OTHER_PROFILE_REL).mkdir(parents=True)
    build_places(profile / "places.sqlite", zen_tables=zen_tables)
    if containers:
        (profile / "containers.json").write_text(json.dumps(CONTAINERS), encoding="utf-8")
    return root
