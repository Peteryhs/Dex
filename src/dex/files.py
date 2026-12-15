"""On-demand file search: bounded breadth-first walk, no index, no background work."""

from __future__ import annotations

import os
import re
import time
from collections import deque
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

from rapidfuzz import fuzz

from dex.config import FilesConfig
from dex.types import FileHit

DIR_KIND = "<dir>"
FUZZY_MIN = 85.0
PREFIX_MIN = 3
EXTRA_TOKEN_PENALTY = 5.0
MAX_EXTRA_TOKENS = 4
MAX_HITS = 50
HIDDEN_ATTRIBUTE = 0x2
MAX_CACHED_DIRS = 5000

_NAME_TOKENS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_QUERY_TOKENS = re.compile(r"[a-z0-9]+")
QUERY_STOPWORDS = {"the", "a", "an", "my", "of"}

EXTENSIONS: dict[str, set[str]] = {
    "pdf": {"pdf"},
    "doc": {"pdf", "doc", "docx", "odt", "txt", "md", "rtf"},
    "spreadsheet": {"xlsx", "xls", "csv", "ods"},
    "presentation": {"pptx", "ppt", "key", "odp"},
    "image": {"png", "jpg", "jpeg", "webp", "gif", "heic", "bmp"},
    "video": {"mp4", "mkv", "mov", "webm", "avi"},
}
ALL_EXTENSIONS: set[str] = set().union(*EXTENSIONS.values()) | {
    "py", "js", "ts", "json", "toml", "yaml", "yml", "html", "zip", "exe", "log",
}  # fmt: skip


def name_tokens(name: str) -> list[str]:
    stem = os.path.splitext(name)[0] if "." in name else name
    return [t.lower() for t in _NAME_TOKENS.findall(stem)]


def query_tokens(query: str) -> list[str]:
    return [t for t in _QUERY_TOKENS.findall(query.lower()) if t not in QUERY_STOPWORDS]


def _match(qtokens: list[str], ntokens: list[str]) -> float | None:
    """Score when every query token is accounted for by a name token, else None."""
    nset = set(ntokens)
    for qt in qtokens:
        if qt.isdigit():
            if qt not in nset:
                return None
            continue
        if qt in nset:
            continue
        if len(qt) >= PREFIX_MIN and any(nt.startswith(qt) for nt in ntokens):
            continue
        if any(fuzz.ratio(qt, nt) >= FUZZY_MIN for nt in ntokens):
            continue
        return None
    extra = min(MAX_EXTRA_TOKENS, max(0, len(ntokens) - len(qtokens)))
    return 100.0 - EXTRA_TOKEN_PENALTY * extra


def _hidden(entry: os.DirEntry[str]) -> bool:
    if entry.name.startswith("."):
        return True
    try:
        attrs = getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & HIDDEN_ATTRIBUTE)


class Entry(NamedTuple):
    name: str
    path: str
    is_dir: bool
    mtime: float
    hidden: bool


def scan_dir(path: str) -> list[Entry]:
    try:
        with os.scandir(path) as it:
            raw = list(it)
    except OSError:
        return []
    out: list[Entry] = []
    for e in raw:
        try:
            st = e.stat(follow_symlinks=False)
            is_dir = e.is_dir(follow_symlinks=False)
        except OSError:
            continue
        hidden = e.name.startswith(".") or bool(
            getattr(st, "st_file_attributes", 0) & HIDDEN_ATTRIBUTE
        )
        out.append(Entry(e.name, e.path, is_dir, st.st_mtime, hidden))
    return out


class CachedScan:
    """Directory listings cached for `ttl` seconds; expiry is checked on the next call."""

    def __init__(self, ttl: float = 10.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.ttl = ttl
        self.clock = clock
        self._cache: dict[str, tuple[float, list[Entry]]] = {}

    def __call__(self, path: str) -> list[Entry]:
        now = self.clock()
        hit = self._cache.get(path)
        if hit is not None and now - hit[0] < self.ttl:
            return hit[1]
        if len(self._cache) > MAX_CACHED_DIRS:
            self._cache = {k: v for k, v in self._cache.items() if now - v[0] < self.ttl}
        entries = scan_dir(path)
        self._cache[path] = (now, entries)
        return entries


def search_tree(
    roots: Iterable[Path],
    query: str,
    kinds: set[str] | None,
    recent: bool,
    cfg: FilesConfig,
    scan: Callable[[str], list[Entry]] = scan_dir,
) -> list[FileHit]:
    qtokens = query_tokens(query)
    skip = {s.casefold() for s in cfg.skip}
    dirs_only = kinds == {DIR_KIND}
    seen = 0
    hits: list[FileHit] = []
    queue: deque[tuple[str, int]] = deque((str(r), 0) for r in roots if r.is_dir())
    while queue and seen < cfg.max_entries:
        current, depth = queue.popleft()
        for entry in scan(current):
            seen += 1
            if seen > cfg.max_entries:
                break
            if entry.name.casefold() in skip or entry.hidden:
                continue
            if entry.is_dir and depth < cfg.max_depth:
                queue.append((entry.path, depth + 1))
            if entry.is_dir != dirs_only:
                continue
            if not entry.is_dir and kinds is not None:
                ext = entry.name.rsplit(".", 1)[-1].lower() if "." in entry.name else ""
                if ext not in kinds:
                    continue
            score = _match(qtokens, name_tokens(entry.name)) if qtokens else 100.0
            if score is None:
                continue
            hits.append(FileHit(entry.path, entry.name, score, entry.mtime))
    if recent:
        hits.sort(key=lambda h: -h.mtime)
    else:
        hits.sort(key=lambda h: (-h.score, -h.mtime))
    return hits[:MAX_HITS]
