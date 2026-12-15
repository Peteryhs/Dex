from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any

LOG_CAP = 2000
MAX_SUBSET_TOKENS = 8
SHORT_TOKEN = 3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS history(
    id INTEGER PRIMARY KEY,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    host TEXT NOT NULL DEFAULT '',
    frecency INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'page' CHECK (kind IN ('page','bookmark','pin'))
);
CREATE INDEX IF NOT EXISTS history_host ON history(host);
CREATE INDEX IF NOT EXISTS history_frecency ON history(frecency DESC);
CREATE VIRTUAL TABLE IF NOT EXISTS history_fts USING fts5(
    title, words, tokenize='unicode61', prefix='2 3'
);
CREATE VIRTUAL TABLE IF NOT EXISTS history_vocab USING fts5vocab(history_fts, 'row');
CREATE TABLE IF NOT EXISTS origins(host TEXT PRIMARY KEY, prefix TEXT, frecency INTEGER);
CREATE TABLE IF NOT EXISTS contexts(
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('workspace','container')),
    container_id TEXT
);
CREATE TABLE IF NOT EXISTS pins(url TEXT, title TEXT, container_id TEXT, workspace TEXT);
CREATE TABLE IF NOT EXISTS apps(name TEXT NOT NULL, app_id TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS choices(
    query TEXT NOT NULL, kind TEXT NOT NULL, value TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 1, ts REAL NOT NULL,
    PRIMARY KEY (query, kind)
);
CREATE TABLE IF NOT EXISTS log(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL, utterance TEXT, plan_json TEXT, ok INTEGER, ms REAL,
    results_json TEXT, trace_json TEXT
);
CREATE TABLE IF NOT EXISTS feedback(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    log_id INTEGER NOT NULL,
    rating TEXT NOT NULL CHECK (rating IN ('good','bad')),
    note TEXT NOT NULL DEFAULT '',
    utterance TEXT, normalized TEXT, plan_json TEXT, results_json TEXT, trace_json TEXT,
    version TEXT
);
"""

_WORDS = re.compile(r"[^0-9A-Za-z]+")


def url_words(url: str) -> str:
    return _WORDS.sub(" ", re.sub(r"^[a-z][a-z0-9+.-]*://", "", url, flags=re.I)).strip()


@dataclass
class HistoryRow:
    url: str
    title: str = ""
    host: str = ""
    frecency: int = 0
    kind: str = "page"
    id: int = 0


@dataclass
class OriginRow:
    host: str
    prefix: str
    frecency: int


@dataclass
class ContextRow:
    name: str
    kind: str
    container_id: str | None


@dataclass
class PinRow:
    url: str
    title: str
    container_id: str | None
    workspace: str | None


@dataclass
class ChoiceRow:
    query: str
    kind: str
    value: str
    count: int
    ts: float


class Database:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._cache: dict[str, Any] = {}
        self._stamp: tuple[str | None, str | None] | None = None
        self.generation = 0
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        if self.path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(log)")}
        for col in ("results_json", "trace_json"):
            if col not in cols:
                self.conn.execute(f"ALTER TABLE log ADD COLUMN {col} TEXT")

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    def _all(self, sql: str, args: Iterable[object] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, tuple(args)).fetchall()

    def _one(self, sql: str, args: Iterable[object] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, tuple(args)).fetchone()

    def _exec(self, sql: str, args: Iterable[object] = ()) -> None:
        with self._lock:
            self.conn.execute(sql, tuple(args))

    # small-table cache
    def _invalidate(self) -> None:
        self._cache.clear()
        self.generation += 1

    def _stamp_now(self) -> tuple[str | None, str | None]:
        return (self.get_meta("last_sync"), self.get_meta("apps_refreshed"))

    def validate_cache(self) -> None:
        """Drop cached small tables if another process synced since we last looked."""
        stamp = self._stamp_now()
        if stamp != self._stamp:
            self._stamp = stamp
            self._invalidate()

    def _cached(self, key: str, load: Any) -> Any:
        if key not in self._cache:
            self._cache[key] = load()
        return self._cache[key]

    # meta
    def get_meta(self, key: str) -> str | None:
        row = self._one("SELECT value FROM meta WHERE key=?", (key,))
        return None if row is None else str(row["value"])

    def set_meta(self, key: str, value: str) -> None:
        self._exec("INSERT OR REPLACE INTO meta(key,value) VALUES(?,?)", (key, value))

    # sync target
    def replace_synced(
        self,
        history: list[HistoryRow],
        origins: list[OriginRow],
        contexts: list[ContextRow],
        pins: list[PinRow],
    ) -> None:
        with self._lock:
            c = self.conn
            c.execute("BEGIN IMMEDIATE")
            try:
                for table in ("history", "history_fts", "origins", "contexts", "pins"):
                    c.execute(f"DELETE FROM {table}")
                for i, h in enumerate(history, start=1):
                    c.execute(
                        "INSERT INTO history(id,url,title,host,frecency,kind) VALUES(?,?,?,?,?,?)",
                        (i, h.url, h.title, h.host, h.frecency, h.kind),
                    )
                    c.execute(
                        "INSERT INTO history_fts(rowid,title,words) VALUES(?,?,?)",
                        (i, h.title, url_words(h.url)),
                    )
                c.executemany(
                    "INSERT OR REPLACE INTO origins(host,prefix,frecency) VALUES(?,?,?)",
                    [(o.host, o.prefix, o.frecency) for o in origins],
                )
                c.executemany(
                    "INSERT INTO contexts(name,kind,container_id) VALUES(?,?,?)",
                    [(x.name, x.kind, x.container_id) for x in contexts],
                )
                c.executemany(
                    "INSERT INTO pins(url,title,container_id,workspace) VALUES(?,?,?,?)",
                    [(p.url, p.title, p.container_id, p.workspace) for p in pins],
                )
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            finally:
                self._invalidate()

    # history
    @staticmethod
    def _hist(row: sqlite3.Row) -> HistoryRow:
        return HistoryRow(
            id=row["id"],
            url=row["url"],
            title=row["title"],
            host=row["host"],
            frecency=row["frecency"],
            kind=row["kind"],
        )

    def history_count(self) -> int:
        row = self._one("SELECT COUNT(*) AS n FROM history")
        return int(row["n"]) if row else 0

    def fts_has(self, token: str) -> bool:
        clean = re.sub(r"[^0-9A-Za-z]", "", token)
        if not clean:
            return True
        row = self._one(
            "SELECT 1 FROM history_fts WHERE history_fts MATCH ? LIMIT 1", (f'"{clean}"*',)
        )
        return row is not None

    def vocab_near(self, token: str) -> list[tuple[str, int]]:
        """(term, doc count) of indexed terms sharing the first character of `token`."""
        if not token:
            return []
        rows = self._all(
            "SELECT term, doc FROM history_vocab WHERE term >= ? AND term < ?",
            (token[0], chr(ord(token[0]) + 1)),
        )
        return [(r["term"], int(r["doc"])) for r in rows]

    def history_fts_search(
        self,
        tokens: list[str],
        limit: int = 200,
        min_match: int = 1,
        hosts: list[str] | None = None,
    ) -> list[HistoryRow]:
        """OR of prefix tokens; with min_match > 1 only rows containing at least that many."""
        clean = [t for t in (re.sub(r"[^0-9A-Za-z]", "", t) for t in tokens) if t]
        if not clean:
            return []
        terms = [f'"{t}"*' if len(t) > SHORT_TOKEN else f'"{t}"' for t in clean]
        if 1 < min_match <= len(terms) <= MAX_SUBSET_TOKENS:
            groups = combinations(terms, min_match)
            match = " OR ".join("(" + " AND ".join(g) + ")" for g in groups)
        else:
            match = " OR ".join(terms)
        base = (
            "SELECT h.* FROM history_fts f JOIN history h ON h.id=f.rowid WHERE history_fts MATCH ?"
        )
        args: list[object] = [match]
        if hosts is not None:
            base += f" AND h.host IN ({','.join('?' * len(hosts))})"
            args.extend(hosts)
        rows = self._all(f"{base} LIMIT ?", (*args, limit + 1))
        if len(rows) > limit:
            rows = self._all(f"{base} ORDER BY bm25(history_fts) LIMIT ?", (*args, limit))
        return [self._hist(r) for r in rows]

    def history_top(self, limit: int = 5000) -> list[HistoryRow]:
        rows = self._all("SELECT * FROM history ORDER BY frecency DESC LIMIT ?", (limit,))
        return [self._hist(r) for r in rows]

    def history_by_kind(self, kinds: tuple[str, ...]) -> list[HistoryRow]:
        def load() -> list[HistoryRow]:
            marks = ",".join("?" * len(kinds))
            rows = self._all(f"SELECT * FROM history WHERE kind IN ({marks})", kinds)
            return [self._hist(r) for r in rows]

        result: list[HistoryRow] = self._cached("kind:" + ",".join(kinds), load)
        return result

    def max_frecency(self) -> int:
        def load() -> int:
            row = self._one("SELECT MAX(frecency) AS m FROM history")
            return int(row["m"] or 0) if row else 0

        result: int = self._cached("maxf", load)
        return result

    # origins
    def origins_all(self) -> list[OriginRow]:
        def load() -> list[OriginRow]:
            rows = self._all("SELECT * FROM origins ORDER BY frecency DESC")
            return [OriginRow(r["host"], r["prefix"] or "", r["frecency"] or 0) for r in rows]

        result: list[OriginRow] = self._cached("origins", load)
        return result

    # contexts / pins
    def contexts_all(self) -> list[ContextRow]:
        def load() -> list[ContextRow]:
            rows = self._all("SELECT * FROM contexts")
            return [ContextRow(r["name"], r["kind"], r["container_id"]) for r in rows]

        result: list[ContextRow] = self._cached("contexts", load)
        return result

    def pins_all(self) -> list[PinRow]:
        def load() -> list[PinRow]:
            rows = self._all("SELECT * FROM pins")
            return [PinRow(r["url"], r["title"], r["container_id"], r["workspace"]) for r in rows]

        result: list[PinRow] = self._cached("pins", load)
        return result

    # apps
    def replace_apps(self, apps: list[tuple[str, str, str]]) -> None:
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            self.conn.execute("DELETE FROM apps")
            self.conn.executemany("INSERT INTO apps(name,app_id,source) VALUES(?,?,?)", apps)
            self.conn.execute("COMMIT")
            self._invalidate()

    def apps_all(self) -> list[tuple[str, str, str]]:
        def load() -> list[tuple[str, str, str]]:
            return [(r["name"], r["app_id"], r["source"]) for r in self._all("SELECT * FROM apps")]

        result: list[tuple[str, str, str]] = self._cached("apps", load)
        return result

    # choices
    def get_choice(self, query: str, kind: str) -> ChoiceRow | None:
        r = self._one("SELECT * FROM choices WHERE query=? AND kind=?", (query, kind))
        return (
            None if r is None else ChoiceRow(r["query"], r["kind"], r["value"], r["count"], r["ts"])
        )

    def set_choice(self, query: str, kind: str, value: str) -> None:
        prev = self.get_choice(query, kind)
        count = 1 if prev is None or prev.value != value else prev.count + 1
        self._exec(
            "INSERT OR REPLACE INTO choices(query,kind,value,count,ts) VALUES(?,?,?,?,?)",
            (query, kind, value, count, time.time()),
        )

    def delete_choice(self, query: str, kind: str | None = None) -> int:
        with self._lock:
            if kind is None:
                cur = self.conn.execute("DELETE FROM choices WHERE query=?", (query,))
            else:
                cur = self.conn.execute(
                    "DELETE FROM choices WHERE query=? AND kind=?", (query, kind)
                )
            return int(cur.rowcount)

    def choices_list(self) -> list[ChoiceRow]:
        rows = self._all("SELECT * FROM choices ORDER BY ts DESC")
        return [ChoiceRow(r["query"], r["kind"], r["value"], r["count"], r["ts"]) for r in rows]

    def choices_clear(self) -> int:
        with self._lock:
            return int(self.conn.execute("DELETE FROM choices").rowcount)

    def recent_utterances(self, limit: int = 50) -> list[str]:
        rows = self._all(
            "SELECT utterance FROM log WHERE utterance != '' GROUP BY utterance"
            " ORDER BY MAX(id) DESC LIMIT ?",
            (limit,),
        )
        return [r["utterance"] for r in rows]

    # log
    def add_log(
        self,
        utterance: str,
        plan_json: str,
        ok: bool,
        ms: float,
        results_json: str = "[]",
        trace_json: str = "[]",
    ) -> int:
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO log(ts,utterance,plan_json,ok,ms,results_json,trace_json)"
                " VALUES(?,?,?,?,?,?,?)",
                (time.time(), utterance, plan_json, int(ok), ms, results_json, trace_json),
            )
            row_id = int(cur.lastrowid or 0)
            self.conn.execute(
                "DELETE FROM log WHERE id <= (SELECT MAX(id) FROM log) - ?", (LOG_CAP,)
            )
        return row_id

    def latest_log_id(self) -> int | None:
        row = self._one("SELECT MAX(id) AS m FROM log")
        return int(row["m"]) if row and row["m"] is not None else None

    # feedback
    def save_feedback(self, log_id: int, rating: str, note: str, version: str) -> int:
        """Copy the log row into `feedback` (replacing any earlier rating of the same run)."""
        if rating not in ("good", "bad"):
            raise ValueError(f"rating must be 'good' or 'bad', not {rating!r}")
        row = self._one("SELECT * FROM log WHERE id=?", (log_id,))
        if row is None:
            raise ValueError(f"no run with id {log_id}")
        try:
            normalized = json.loads(row["plan_json"] or "{}").get("normalized", "")
        except ValueError:
            normalized = ""
        with self._lock:
            self.conn.execute("DELETE FROM feedback WHERE log_id=?", (log_id,))
            cur = self.conn.execute(
                "INSERT INTO feedback(ts,log_id,rating,note,utterance,normalized,plan_json,"
                "results_json,trace_json,version) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    time.time(), log_id, rating, note, row["utterance"], normalized,
                    row["plan_json"], row["results_json"], row["trace_json"], version,
                ),
            )  # fmt: skip
            return int(cur.lastrowid or 0)

    def feedback_list(
        self, rating: str | None = None, since_ts: float | None = None, limit: int = 50
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM feedback WHERE 1=1"
        args: list[object] = []
        if rating:
            sql += " AND rating=?"
            args.append(rating)
        if since_ts is not None:
            sql += " AND ts>=?"
            args.append(since_ts)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        return self._all(sql, args)

    def feedback_clear(self) -> int:
        with self._lock:
            cur = self.conn.execute("DELETE FROM feedback")
            return int(cur.rowcount)

    def log_rows(self, limit: int = 50) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM log ORDER BY id DESC LIMIT ?", (limit,))
