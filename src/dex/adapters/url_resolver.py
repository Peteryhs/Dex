from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import quote_plus, urlsplit

from rapidfuzz import fuzz, process
from rapidfuzz.distance import DamerauLevenshtein

from dex.config import Config
from dex.nlp.ax_ranker import tokens
from dex.storage.db import Database, HistoryRow, OriginRow, url_words
from dex.types import UrlCandidate

if TYPE_CHECKING:
    from dex.nlp.embeddings import Embedder

STOPWORDS = {
    "the", "a", "an", "of", "to", "for", "and", "in", "on", "at", "my", "page", "site",
    "website", "web", "please", "me", "up", "from",
}  # fmt: skip
PIN_THRESHOLD = 85.0
COVERAGE_MIN = 0.6
FUZZY_MIN = 70.0
STRONG_SITE = 95.0
STRONG_SOURCES = {"alias", "pin", "bookmark"}
HYBRID_POOL = 40
HYBRID_COSINE_MIN = 0.75
HYBRID_COVERAGE_MIN = 0.5
HYBRID_LEXICAL_WEIGHT = 0.5
HYBRID_COSINE_WEIGHT = 50.0
EMBED_TEXT_CHARS = 200
FALLBACK_POOL = 5000
TYPO_MIN_LEN = 4
TYPO_MIN_SIMILARITY = 0.8
SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu"}
MAX_CONSTRAINT_HOSTS = 200
STAGE_ORDER = {"alias": 0, "pin": 1, "bookmark": 1, "origin": 2, "history": 3}


class UrlResolver:
    def __init__(self, config: Config, db: Database, embedder: Embedder | None = None) -> None:
        self.config = config
        self.db = db
        self.embedder = embedder
        self._idx: _Indexes | None = None
        self.last_embedded = False
        self.last_tentative = False

    def resolve(
        self,
        query: str,
        host_hint: str | None = None,
        allow_history: bool = True,
        preview: bool = False,
    ) -> list[UrlCandidate]:
        q = " ".join(tokens(query))
        if not q:
            return []
        found: dict[str, UrlCandidate] = {}

        def add(c: UrlCandidate) -> None:
            prev = found.get(c.url)
            if prev is None or c.score > prev.score:
                found[c.url] = c

        alias = self._alias(q)
        if alias is not None:
            add(alias)
        elif allow_history:
            constrained = self._site_constrained(q)
            if constrained:
                return constrained
        for c in self._pins(q):
            add(c)
        for c in self._origins(q):
            add(c)
        strong = any(c.score >= STRONG_SITE and c.source in STRONG_SOURCES for c in found.values())
        if allow_history and not strong:
            for c in self._history(q, host_hint, preview):
                add(c)

        ranked = sorted(
            found.values(),
            key=lambda c: (
                STAGE_ORDER.get(c.source, 1),
                -round(c.score, 1),
                -c.title_coverage,
                len(c.url),
            ),
        )
        if host_hint:
            ranked.sort(key=lambda c: _host_of(c.url) != host_hint)
        if ranked:
            return ranked
        return [self.novel(query)]

    def novel(self, query: str) -> UrlCandidate:
        words = "+".join(quote_plus(w) for w in query.split())
        url = self.config.urls.novel_template.replace("{query}", words)
        return UrlCandidate(
            url=url,
            title=query,
            score=0.0,
            source="novel",
            novel=True,
            needs_confirm=self.config.urls.confirm_novel,
        )

    def search_url(self, query: str) -> str:
        words = "+".join(quote_plus(w) for w in query.split())
        return self.config.urls.search_template.replace("{query}", words)

    def container_for(self, context: str | None) -> str | None:
        if not context:
            return None
        key = context.casefold()
        for name, ctx in self.config.contexts.items():
            if name.casefold() == key and ctx.container is not None:
                return ctx.container
        rows = self.db.contexts_all()
        for kind in ("workspace", "container"):
            for row in rows:
                if row.kind == kind and row.name.casefold() == key:
                    return row.container_id
        return None

    def context_exists(self, context: str) -> bool:
        key = context.casefold()
        return any(r.name.casefold() == key for r in self.db.contexts_all())

    # stages
    def _alias(self, q: str) -> UrlCandidate | None:
        for site in self.config.sites.values():
            names = [site.name, *site.aliases]
            if any(" ".join(tokens(n)) == q for n in names):
                return UrlCandidate(site.url, site.name, 100.0, "alias", site.context)
        return None

    def _pin_context(self, url: str) -> str | None:
        for pin in self.db.pins_all():
            if pin.url != url:
                continue
            if not pin.container_id:
                return None
            rows = self.db.contexts_all()
            for kind in ("workspace", "container"):
                for row in rows:
                    if row.kind == kind and row.container_id == pin.container_id:
                        return row.name
        return None

    def _indexes(self) -> _Indexes:
        if self._idx is None or self._idx.generation != self.db.generation:
            self._idx = _Indexes.build(self.db)
        return self._idx

    def _pins(self, q: str) -> list[UrlCandidate]:
        qtokens = tokens(q)
        content = [t for t in qtokens if t not in STOPWORDS]
        out: list[UrlCandidate] = []
        for entry in self._indexes().pins:
            row = entry.row
            if not _digit_ok(qtokens, entry.haystack):
                continue
            score = float(fuzz.WRatio(q, entry.title)) if entry.title else 0.0
            if q in entry.labels:
                score = 100.0
            else:
                covered = sum(1 for t in content if t in entry.haystack)
                if not content or covered / len(content) < COVERAGE_MIN:
                    continue
            if score >= PIN_THRESHOLD:
                out.append(
                    UrlCandidate(row.url, row.title, score, row.kind, self._pin_context(row.url))
                )
        return out

    def known_origins(self, label: str) -> list[UrlCandidate]:
        """Exact indexed origins without a fuzzy search or a model load."""
        return self._origins(label)

    def _origins(self, q: str) -> list[UrlCandidate]:
        qtokens = q.split()
        if not 1 <= len(qtokens) <= 2:
            return []
        index = self._indexes().origins
        out: list[UrlCandidate] = []
        top = self._indexes().top_origin_frecency
        for o in index.get(qtokens[0], []):
            if all(t in o.host.split(".") for t in qtokens):
                prefix = o.prefix or "https://"
                bonus = 4.0 * o.frecency / top
                if prefix.startswith("https"):
                    bonus += 1.0
                out.append(UrlCandidate(f"{prefix}{o.host}/", o.host, 90.0 + bonus, "origin"))
        return out

    def _score_row(
        self, q: str, qtokens: list[str], row: HistoryRow, log_max: float
    ) -> tuple[float, float, float, float, bool]:
        """(score, fuzzy, coverage, title_coverage, digit_lock_ok) for one history row."""
        toks = tokens(f"{row.title} {url_words(row.url)}")
        ttokens = set(toks)
        fuzzy = float(fuzz.token_set_ratio(q, " ".join(toks)))
        coverage = sum(1 for t in qtokens if t in ttokens) / len(qtokens)
        title_set = set(tokens(row.title)) if row.title else set()
        title_cov = sum(1 for t in qtokens if t in title_set) / len(qtokens)
        frec = math.log1p(max(row.frecency, 0)) / log_max if log_max else 0.0
        score = 0.55 * fuzzy + 25.0 * coverage + 20.0 * frec
        digits_ok = _digit_ok(qtokens, ttokens)
        if not digits_ok:
            score *= 0.3
        return score, fuzzy, coverage, title_cov, digits_ok

    def _repair(self, qtokens: list[str]) -> tuple[list[str], list[str]]:
        """Replace tokens with no index hits by their closest indexed term (typo repair)."""
        fixed: list[str] = []
        notes: list[str] = []
        for t in qtokens:
            if len(t) < TYPO_MIN_LEN or t.isdigit() or self.db.fts_has(t):
                fixed.append(t)
                continue
            vocab = self.db.vocab_near(t)
            best: tuple[float, int, str] | None = None
            for term, doc in vocab:
                if len(term) < 3:
                    continue
                sim = DamerauLevenshtein.normalized_similarity(t, term)
                if sim >= TYPO_MIN_SIMILARITY and (
                    best is None or (round(sim, 3), doc) > (round(best[0], 3), best[1])
                ):
                    best = (sim, doc, term)
            if best is None:
                fixed.append(t)
            else:
                fixed.append(best[2])
                notes.append(f"read '{t}' as '{best[2]}'")
        return fixed, notes

    def _site_constrained(self, q: str) -> list[UrlCandidate]:
        qtokens = [t for t in tokens(q) if t not in STOPWORDS]
        if len(qtokens) < 2:
            return []
        labels = self._indexes().labels
        for site in qtokens:
            hosts = labels.get(site)
            if not hosts:
                continue
            rest = list(qtokens)
            rest.remove(site)
            result = self._constrained_search(rest, hosts[:MAX_CONSTRAINT_HOSTS])
            if result:
                return result
        return []

    def _constrained_search(self, rest: list[str], hosts: list[str]) -> list[UrlCandidate]:
        fixed, notes = self._repair(rest)
        rows = _dedupe(self.db.history_fts_search(fixed, 200, len(fixed), hosts))
        if not rows:
            return []
        q = " ".join(fixed)
        maxf = self.db.max_frecency()
        log_max = math.log1p(maxf) if maxf > 0 else 0.0
        scored: list[tuple[UrlCandidate, int]] = []
        for row in rows:
            score, _fuzzy, coverage, title_cov, digits_ok = self._score_row(q, fixed, row, log_max)
            if coverage < 1.0 or not digits_ok:
                continue
            cand = UrlCandidate(
                row.url, row.title, score, "history", coverage=coverage,
                title_coverage=title_cov, note="; ".join(notes),
            )  # fmt: skip
            scored.append((cand, row.frecency))
        scored.sort(key=lambda cf: (-round(cf[0].score, 1), -cf[1], len(cf[0].url)))
        return [c for c, _ in scored]

    def _history(self, q: str, host_hint: str | None, preview: bool = False) -> list[UrlCandidate]:
        qtokens = [t for t in tokens(q) if t not in STOPWORDS]
        if not qtokens:
            return []
        qtokens, notes = self._repair(qtokens)
        if notes:
            q = " ".join(qtokens)
        out = self._history_ranked(q, qtokens, preview)
        if notes:
            for c in out:
                c.note = "; ".join(notes)
        return out

    def _history_ranked(
        self, q: str, qtokens: list[str], preview: bool = False
    ) -> list[UrlCandidate]:
        log_max = math.log1p(self.db.max_frecency()) if self.db.max_frecency() > 0 else 0.0
        lexical = self._history_lexical(q, qtokens, log_max)
        best_cov = max((c.coverage for c in lexical), default=0.0)
        if best_cov >= 1.0 or self.embedder is None:
            return lexical
        if preview:
            self.last_tentative = True  # a real run would consult the embedder here
            return lexical
        return self._history_hybrid(q, qtokens, log_max) or lexical

    def _history_lexical(self, q: str, qtokens: list[str], log_max: float) -> list[UrlCandidate]:
        rows = self.db.history_fts_search(
            qtokens, 200, math.ceil(COVERAGE_MIN * len(qtokens) - 1e-9)
        )
        if not rows:
            rows = self._fuzzy_pool(q)
        out: list[UrlCandidate] = []
        for row in _dedupe(rows):
            score, fuzzy, coverage, title_cov, digits_ok = self._score_row(q, qtokens, row, log_max)
            if digits_ok and coverage >= COVERAGE_MIN and fuzzy >= FUZZY_MIN:
                out.append(
                    UrlCandidate(
                        row.url, row.title, score, "history",
                        coverage=coverage, title_coverage=title_cov,
                    )
                )  # fmt: skip
        return out

    def _history_hybrid(self, q: str, qtokens: list[str], log_max: float) -> list[UrlCandidate]:
        assert self.embedder is not None
        pool = [
            row
            for row in _dedupe(self.db.history_fts_search(qtokens, HYBRID_POOL))
            if _digit_ok(qtokens, set(tokens(f"{row.title} {url_words(row.url)}")))
        ]
        if not pool:
            return []
        texts = [q] + [f"{r.title} {url_words(r.url)}"[:EMBED_TEXT_CHARS] for r in pool]
        self.last_embedded = True
        vecs = self.embedder.embed(texts)
        out: list[UrlCandidate] = []
        for i, row in enumerate(pool, start=1):
            cosine = float(sum(float(a) * float(b) for a, b in zip(vecs[0], vecs[i], strict=True)))
            score, _fuzzy, coverage, title_cov, digits_ok = self._score_row(
                q, qtokens, row, log_max
            )
            if cosine >= HYBRID_COSINE_MIN and coverage >= HYBRID_COVERAGE_MIN and digits_ok:
                final = HYBRID_LEXICAL_WEIGHT * score + HYBRID_COSINE_WEIGHT * cosine
                out.append(
                    UrlCandidate(
                        row.url, row.title, final, "history",
                        coverage=coverage, title_coverage=title_cov,
                    )
                )  # fmt: skip
        return out

    def _fuzzy_pool(self, q: str) -> list[HistoryRow]:
        generation = self.db.generation
        labels = self.db.history_labels(FALLBACK_POOL)
        hits = process.extract(q, labels, scorer=fuzz.WRatio, limit=50, score_cutoff=60)
        return self.db.history_matches([row_id for _, _, row_id in hits], generation)


def registrable_label(host: str) -> str:
    """Label immediately left of the public suffix (naive: 2-label suffix for co.uk-style)."""
    parts = host.lower().split(".")
    if len(parts) < 2:
        return ""
    if len(parts[-1]) == 2 and parts[-2] in SECOND_LEVEL and len(parts) >= 3:
        return parts[-3]
    return parts[-2]


def _dedupe(rows: list[HistoryRow]) -> list[HistoryRow]:
    """One row per URL-without-fragment (fragment-less preferred, else most frecent), then one
    per identical (host, title) keeping the most frecent."""
    by_url: dict[str, HistoryRow] = {}
    for row in rows:
        key = row.url.split("#", 1)[0]
        prev = by_url.get(key)
        if prev is None:
            by_url[key] = row
        elif "#" in prev.url and "#" not in row.url:
            by_url[key] = row
        elif ("#" in prev.url) == ("#" in row.url) and row.frecency > prev.frecency:
            by_url[key] = row
    by_title: dict[tuple[str, str], HistoryRow] = {}
    order: list[tuple[str, str] | str] = []
    for row in by_url.values():
        if not row.title:
            order.append(row.url)
            by_title[(row.url, "")] = row
            continue
        key2 = (row.host, row.title)
        prev = by_title.get(key2)
        if prev is None:
            order.append(key2)
            by_title[key2] = row
        elif row.frecency > prev.frecency:
            by_title[key2] = row
    return [by_title[(k, "") if isinstance(k, str) else k] for k in order]


@dataclass
class _PinEntry:
    row: HistoryRow
    haystack: set[str]
    title: str
    labels: list[str]


@dataclass
class _Indexes:
    generation: int
    pins: list[_PinEntry]
    origins: dict[str, list[OriginRow]]
    top_origin_frecency: int
    labels: dict[str, list[str]]

    @classmethod
    def build(cls, db: Database) -> _Indexes:
        pins = [
            _PinEntry(
                row,
                set(tokens(f"{row.title} {url_words(row.url)}")),
                " ".join(tokens(row.title)) if row.title else "",
                row.host.split("."),
            )
            for row in db.history_by_kind(("pin", "bookmark"))
        ]
        origins: dict[str, list[OriginRow]] = {}
        all_origins = db.origins_all()
        for o in all_origins:
            for label in set(o.host.split(".")):
                origins.setdefault(label, []).append(o)
        top = max((o.frecency for o in all_origins), default=0) or 1
        labels: dict[str, list[str]] = {}
        for o in all_origins:
            label = registrable_label(o.host)
            if label:
                labels.setdefault(label, []).append(o.host)
        return cls(db.generation, pins, origins, top, labels)


def _digit_ok(qtokens: list[str], haystack: set[str]) -> bool:
    return all(t in haystack for t in qtokens if t.isdigit())


def _host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()
