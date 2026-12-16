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
    strength REAL NOT NULL DEFAULT 1.0, picks INTEGER NOT NULL DEFAULT 1,
    ts REAL NOT NULL, origin TEXT NOT NULL DEFAULT 'pick',
    PRIMARY KEY (query, kind, value)
);
CREATE TABLE IF NOT EXISTS workflows(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, template TEXT NOT NULL, slots_json TEXT NOT NULL,
    steps_json TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL,
    uses INTEGER NOT NULL DEFAULT 0, last_used REAL
);
CREATE TABLE IF NOT EXISTS overrides(
    workflow_id INTEGER NOT NULL, step_index INTEGER NOT NULL, slot_key TEXT NOT NULL,
    value TEXT NOT NULL, ts REAL NOT NULL,
    PRIMARY KEY (workflow_id, step_index, slot_key)
);
CREATE TABLE IF NOT EXISTS signals(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL, log_id INTEGER, kind TEXT NOT NULL, data_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS signals_log ON signals(log_id);
CREATE TABLE IF NOT EXISTS learn_log(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL, action TEXT NOT NULL, query TEXT NOT NULL, kind TEXT NOT NULL,
    value TEXT NOT NULL, before REAL NOT NULL, after REAL NOT NULL,
    reason TEXT NOT NULL, signal_id INTEGER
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


DECAY_PER_DAY = 0.975
MIN_STRENGTH = 0.1
REINFORCE_KEEP = 0.9
WEAKEN_FACTOR = 0.5


def effective_strength(strength: float, ts: float, now: float) -> float:
    days = max(0.0, now - ts) / 86400.0
    return strength * DECAY_PER_DAY**days


@dataclass
class ChoiceRow:
    """A remembered pick; `strength` is the effective (decayed) strength at read time."""

    query: str
    kind: str
    value: str
    strength: float
    picks: int
    ts: float
    origin: str = "pick"

    @property
    def count(self) -> int:
        return self.picks


@dataclass
class WorkflowRecord:
    id: int
    name: str
    template: str
    slots: list[dict[str, Any]]
    steps: list[dict[str, Any]]
    created: float
    updated: float
    uses: int = 0
    last_used: float | None = None


@dataclass
class LearnEntry:
    id: int
    ts: float
    action: str
    query: str
    kind: str
    value: str
    before: float
    after: float
    reason: str
    signal_id: int | None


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
        choice_cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(choices)")}
        if "strength" not in choice_cols:
            self.conn.execute("ALTER TABLE choices RENAME TO choices_old")
            self.conn.executescript(SCHEMA)
            self.conn.execute(
                "INSERT OR REPLACE INTO choices(query,kind,value,strength,picks,ts,origin)"
                " SELECT query,kind,value,1.0,count,ts,'pick' FROM choices_old"
            )
            self.conn.execute("DROP TABLE choices_old")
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
        with self._lock:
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

    def history_labels(self, limit: int) -> dict[int, str]:
        """Cache only searchable text and IDs, not thousands of complete history rows."""
        with self._lock:
            def load() -> dict[int, str]:
                rows = self.conn.execute(
                    "SELECT id,title,CASE WHEN title='' THEN url END FROM history "
                    "ORDER BY frecency DESC LIMIT ?", (limit,)
                )
                return {row[0]: row[1] or url_words(row[2]) for row in rows}

            labels: dict[int, str] = self._cached(f"labels:{limit}", load)
            return labels

    def history_matches(self, ids: list[int], generation: int) -> list[HistoryRow]:
        """Never resolve IDs against a different sync than the one we scored."""
        with self._lock:
            if not ids or self.generation != generation:
                return []
            marks = ",".join("?" * len(ids))
            rows = self._all(f"SELECT * FROM history WHERE id IN ({marks})", ids)
            found = {r["id"]: self._hist(r) for r in rows}
            return [found[i] for i in ids if i in found]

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

    # choices: one row per (query, kind, value); strength decays lazily, on read
    @staticmethod
    def _choice(r: sqlite3.Row, now: float) -> ChoiceRow:
        return ChoiceRow(
            r["query"], r["kind"], r["value"],
            effective_strength(r["strength"], r["ts"], now), r["picks"], r["ts"], r["origin"],
        )  # fmt: skip

    def get_choices(
        self, query: str, kind: str, now: float | None = None, prune: bool = True
    ) -> list[ChoiceRow]:
        """Live values for a query, strongest first; faded rows are dropped (and, with `prune`,
        deleted)."""
        stamp = time.time() if now is None else now
        rows = self._all("SELECT * FROM choices WHERE query=? AND kind=?", (query, kind))
        live: list[ChoiceRow] = []
        for r in rows:
            row = self._choice(r, stamp)
            if row.strength >= MIN_STRENGTH:
                live.append(row)
            elif prune:
                self.delete_choice(query, kind, row.value)
        live.sort(key=lambda c: -c.strength)
        return live

    def get_choice(
        self, query: str, kind: str, now: float | None = None, prune: bool = True
    ) -> ChoiceRow | None:
        rows = self.get_choices(query, kind, now, prune)
        return rows[0] if rows else None

    def choice_row(
        self, query: str, kind: str, value: str, now: float | None = None
    ) -> ChoiceRow | None:
        r = self._one(
            "SELECT * FROM choices WHERE query=? AND kind=? AND value=?", (query, kind, value)
        )
        return None if r is None else self._choice(r, time.time() if now is None else now)

    def reinforce_choice(
        self,
        query: str,
        kind: str,
        value: str,
        now: float | None = None,
        origin: str = "pick",
    ) -> tuple[float, float]:
        """strength = effective * 0.9 + 1 (asymptote 10). Returns (before, after) effective."""
        stamp = time.time() if now is None else now
        prev = self.choice_row(query, kind, value, stamp)
        before = prev.strength if prev is not None else 0.0
        after = before * REINFORCE_KEEP + 1.0
        picks = (prev.picks if prev is not None else 0) + 1
        self._exec(
            "INSERT OR REPLACE INTO choices(query,kind,value,strength,picks,ts,origin)"
            " VALUES(?,?,?,?,?,?,?)",
            (query, kind, value, after, picks, stamp, prev.origin if prev else origin),
        )
        return before, after

    def weaken_choice(
        self, query: str, kind: str, value: str, now: float | None = None
    ) -> tuple[float, float]:
        stamp = time.time() if now is None else now
        prev = self.choice_row(query, kind, value, stamp)
        if prev is None:
            return 0.0, 0.0
        after = prev.strength * WEAKEN_FACTOR
        self._exec(
            "UPDATE choices SET strength=?, ts=? WHERE query=? AND kind=? AND value=?",
            (after, stamp, query, kind, value),
        )
        return prev.strength, after

    def restore_choice(
        self, query: str, kind: str, value: str, strength: float, now: float | None = None
    ) -> None:
        stamp = time.time() if now is None else now
        if strength < MIN_STRENGTH:
            self.delete_choice(query, kind, value)
            return
        self._exec(
            "INSERT INTO choices(query,kind,value,strength,picks,ts,origin)"
            " VALUES(?,?,?,?,1,?,'undo') ON CONFLICT(query,kind,value)"
            " DO UPDATE SET strength=excluded.strength, ts=excluded.ts",
            (query, kind, value, strength, stamp),
        )

    def set_choice(
        self, query: str, kind: str, value: str, now: float | None = None, origin: str = "pick"
    ) -> None:
        self.reinforce_choice(query, kind, value, now, origin)

    def delete_choice(self, query: str, kind: str | None = None, value: str | None = None) -> int:
        sql = "DELETE FROM choices WHERE query=?"
        args: list[Any] = [query]
        if kind is not None:
            sql += " AND kind=?"
            args.append(kind)
        if value is not None:
            sql += " AND value=?"
            args.append(value)
        with self._lock:
            return int(self.conn.execute(sql, args).rowcount)

    def choices_list(self, now: float | None = None) -> list[ChoiceRow]:
        stamp = time.time() if now is None else now
        rows = self._all("SELECT * FROM choices ORDER BY ts DESC")
        return [self._choice(r, stamp) for r in rows]

    def choices_clear(self) -> int:
        with self._lock:
            return int(self.conn.execute("DELETE FROM choices").rowcount)

    def sweep_choices(self, now: float | None = None) -> int:
        stamp = time.time() if now is None else now
        gone = [c for c in self.choices_list(stamp) if c.strength < MIN_STRENGTH]
        for c in gone:
            self.delete_choice(c.query, c.kind, c.value)
        return len(gone)

    # workflows
    @staticmethod
    def _workflow(r: sqlite3.Row) -> WorkflowRecord:
        return WorkflowRecord(
            r["id"], r["name"], r["template"], json.loads(r["slots_json"]),
            json.loads(r["steps_json"]), r["created"], r["updated"], r["uses"], r["last_used"],
        )  # fmt: skip

    def workflows_all(self) -> list[WorkflowRecord]:
        return [self._workflow(r) for r in self._all("SELECT * FROM workflows ORDER BY id")]

    def workflow_get(self, workflow_id: int) -> WorkflowRecord | None:
        r = self._one("SELECT * FROM workflows WHERE id=?", (workflow_id,))
        return None if r is None else self._workflow(r)

    def workflow_find(self, name_or_template: str) -> WorkflowRecord | None:
        from dex.workflows.compile import clean_name

        needle = " ".join(name_or_template.lower().split())
        cleaned = " ".join(clean_name(name_or_template))
        for wf in self.workflows_all():
            names = {" ".join(wf.name.lower().split()), " ".join(clean_name(wf.name)), wf.template}
            if needle in names or cleaned in names:
                return wf
        return None

    def workflow_save(
        self,
        name: str,
        template: str,
        slots: list[dict[str, Any]],
        steps: list[dict[str, Any]],
        now: float | None = None,
    ) -> int:
        """Insert, or replace the workflow with the same template (dropping its overrides)."""
        stamp = time.time() if now is None else now
        existing = self._one("SELECT id FROM workflows WHERE template=?", (template,))
        with self._lock:
            if existing is not None:
                wid = int(existing["id"])
                self.conn.execute(
                    "UPDATE workflows SET name=?, slots_json=?, steps_json=?, updated=? WHERE id=?",
                    (name, json.dumps(slots), json.dumps(steps), stamp, wid),
                )
                self.conn.execute("DELETE FROM overrides WHERE workflow_id=?", (wid,))
                return wid
            cur = self.conn.execute(
                "INSERT INTO workflows(name,template,slots_json,steps_json,created,updated)"
                " VALUES(?,?,?,?,?,?)",
                (name, template, json.dumps(slots), json.dumps(steps), stamp, stamp),
            )
            return int(cur.lastrowid or 0)

    def workflow_delete(self, workflow_id: int) -> bool:
        with self._lock:
            self.conn.execute("DELETE FROM overrides WHERE workflow_id=?", (workflow_id,))
            return bool(
                self.conn.execute("DELETE FROM workflows WHERE id=?", (workflow_id,)).rowcount
            )

    def workflow_touch(self, workflow_id: int, now: float | None = None) -> None:
        stamp = time.time() if now is None else now
        self._exec("UPDATE workflows SET uses=uses+1, last_used=? WHERE id=?", (stamp, workflow_id))

    def override_get(self, workflow_id: int, step_index: int, slot_key: str) -> str | None:
        r = self._one(
            "SELECT value FROM overrides WHERE workflow_id=? AND step_index=? AND slot_key=?",
            (workflow_id, step_index, slot_key),
        )
        return None if r is None else str(r["value"])

    def override_set(
        self, workflow_id: int, step_index: int, slot_key: str, value: str, now: float | None = None
    ) -> None:
        stamp = time.time() if now is None else now
        self._exec(
            "INSERT OR REPLACE INTO overrides(workflow_id,step_index,slot_key,value,ts)"
            " VALUES(?,?,?,?,?)",
            (workflow_id, step_index, slot_key, value, stamp),
        )

    # signals and the learning log
    def add_signal(
        self, kind: str, data: dict[str, Any], log_id: int | None = None, now: float | None = None
    ) -> int:
        stamp = time.time() if now is None else now
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO signals(ts,log_id,kind,data_json) VALUES(?,?,?,?)",
                (stamp, log_id, kind, json.dumps(data, default=str)),
            )
            return int(cur.lastrowid or 0)

    def signals(
        self, kind: str | None = None, log_id: int | None = None, limit: int = 1000
    ) -> list[sqlite3.Row]:
        sql = "SELECT * FROM signals WHERE 1=1"
        args: list[Any] = []
        if kind is not None:
            sql += " AND kind=?"
            args.append(kind)
        if log_id is not None:
            sql += " AND log_id=?"
            args.append(log_id)
        return self._all(sql + " ORDER BY id DESC LIMIT ?", (*args, limit))

    def signal_counts_since(self, since_ts: float) -> dict[str, int]:
        rows = self._all(
            "SELECT kind, COUNT(*) AS n FROM signals WHERE ts>=? GROUP BY kind", (since_ts,)
        )
        return {r["kind"]: int(r["n"]) for r in rows}

    def log_learn(
        self,
        action: str,
        query: str,
        kind: str,
        value: str,
        before: float,
        after: float,
        reason: str,
        signal_id: int | None = None,
        now: float | None = None,
    ) -> int:
        stamp = time.time() if now is None else now
        with self._lock:
            cur = self.conn.execute(
                "INSERT INTO learn_log(ts,action,query,kind,value,before,after,reason,signal_id)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (stamp, action, query, kind, value, before, after, reason, signal_id),
            )
            return int(cur.lastrowid or 0)

    @staticmethod
    def _learn_entry(r: sqlite3.Row) -> LearnEntry:
        return LearnEntry(
            r["id"], r["ts"], r["action"], r["query"], r["kind"], r["value"],
            r["before"], r["after"], r["reason"], r["signal_id"],
        )  # fmt: skip

    def learn_entries(self, limit: int = 50) -> list[LearnEntry]:
        rows = self._all("SELECT * FROM learn_log ORDER BY id DESC LIMIT ?", (limit,))
        return [self._learn_entry(r) for r in rows]

    def learn_entry(self, entry_id: int) -> LearnEntry | None:
        r = self._one("SELECT * FROM learn_log WHERE id=?", (entry_id,))
        return None if r is None else self._learn_entry(r)

    def learn_later_touch(self, entry: LearnEntry) -> LearnEntry | None:
        r = self._one(
            "SELECT * FROM learn_log WHERE id>? AND query=? AND kind=? AND value=?"
            " ORDER BY id LIMIT 1",
            (entry.id, entry.query, entry.kind, entry.value),
        )
        return None if r is None else self._learn_entry(r)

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
