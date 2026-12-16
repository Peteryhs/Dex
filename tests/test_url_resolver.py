from __future__ import annotations

from dex.adapters.url_resolver import UrlResolver
from dex.config import Config
from dex.storage.db import Database, HistoryRow
from tests.fakes import StubEmbedder
from tests.fixtures.build import (
    GARDEN_CONSOLE,
    GARDEN_DOCS,
    GEMINI,
    LEARN_115,
    LEARN_117,
)


def resolver(config: Config, db: Database, emb: StubEmbedder | None = None) -> UrlResolver:
    return UrlResolver(config, db, emb)


def test_alias_beats_everything(config: Config, synced_db: Database) -> None:
    top = resolver(config, synced_db).resolve("learn")[0]
    assert top.url == "https://learn.uwaterloo.ca/" and top.score == 100
    assert top.source == "alias" and top.context == "School"


def test_pin_by_host_label(config: Config, synced_db: Database) -> None:
    cands = resolver(config, synced_db).resolve("gemini")
    assert cands[0].url == GEMINI and cands[0].source == "pin"
    assert cands[0].context is None
    assert all("gemini-resets" not in c.url for c in cands[:2])


def test_bookmark_by_host_label(config: Config, synced_db: Database) -> None:
    config.sites.clear()
    top = resolver(config, synced_db).resolve("learn")[0]
    assert top.url == "https://learn.uwaterloo.ca/d2l/home" and top.source == "bookmark"


def test_origin_stage_prefers_frecent_https(config: Config, synced_db: Database) -> None:
    synced_db._exec("DELETE FROM history WHERE kind != 'page'")
    config.sites.clear()
    cands = [c for c in resolver(config, synced_db).resolve("learn") if c.source == "origin"]
    assert cands[0].url == "https://learn.uwaterloo.ca/"
    assert cands[0].score > cands[-1].score


def test_pin_with_container_gets_workspace_context(config: Config, synced_db: Database) -> None:
    top = resolver(config, synced_db).resolve("course notes")[0]
    assert top.url == "https://notes.example.net/course" and top.context == "School"


def test_history_vertex_model_garden(config: Config, synced_db: Database) -> None:
    cands = resolver(config, synced_db).resolve("google vertex ai model garden")
    assert cands[0].url == GARDEN_CONSOLE
    urls = [c.url for c in cands]
    assert GARDEN_DOCS not in urls or urls.index(GARDEN_DOCS) > 0


def test_digit_lock_in_history(config: Config, synced_db: Database) -> None:
    cands = resolver(config, synced_db).resolve("math 117")
    assert cands[0].url == LEARN_117
    assert LEARN_115 not in [c.url for c in cands]


def test_host_hint_ranks_same_host_first(config: Config, synced_db: Database) -> None:
    cands = resolver(config, synced_db).resolve("model garden", host_hint="cloud.google.com")
    assert cands[0].url == GARDEN_DOCS


def test_novel_url(config: Config, synced_db: Database) -> None:
    cands = resolver(config, synced_db).resolve("quarterly llama benchmarks")
    assert len(cands) == 1 and cands[0].novel and cands[0].needs_confirm
    assert cands[0].url == "https://duckduckgo.com/?q=!ducky+quarterly+llama+benchmarks"
    config.urls.confirm_novel = False
    assert not resolver(config, synced_db).resolve("quarterly llama benchmarks")[0].needs_confirm


def test_novel_url_encodes_query(config: Config, synced_db: Database) -> None:
    cand = resolver(config, synced_db).novel("c++ & rust")
    assert cand.url == "https://duckduckgo.com/?q=!ducky+c%2B%2B+%26+rust"


def test_search_url(config: Config, synced_db: Database) -> None:
    assert (
        resolver(config, synced_db).search_url("llama weights")
        == "https://duckduckgo.com/?q=llama+weights"
    )


def test_empty_db_gives_novel(config: Config, db: Database) -> None:
    cands = resolver(config, db).resolve("anything at all")
    assert cands[0].novel


def test_container_for_context(config: Config, synced_db: Database) -> None:
    r = resolver(config, synced_db)
    assert r.container_for("School") == "2"
    assert r.container_for("school") == "2"
    assert r.container_for("Work") == "2"
    assert r.container_for("Space") is None
    assert r.container_for("Nonexistent") is None
    assert r.container_for(None) is None


def test_config_container_override(config: Config, synced_db: Database) -> None:
    from dex.config import ContextConfig

    config.contexts["Space"] = ContextConfig("Space", "7")
    assert resolver(config, synced_db).container_for("space") == "7"


def test_embedder_not_used_when_top_is_clear(config: Config, synced_db: Database) -> None:
    emb = StubEmbedder()
    resolver(config, synced_db, emb).resolve("math 117")
    assert emb.calls == 0


def hist(url: str, title: str, frec: int = 100, host: str | None = None) -> HistoryRow:
    return HistoryRow(url, title, host or url.split("/")[2], frec)


def load(db: Database, rows: list[HistoryRow]) -> Database:
    db.replace_synced(rows, [], [], [])
    return db


def test_decisive_regime_never_embeds(config: Config, synced_db: Database) -> None:
    emb = StubEmbedder()
    r = resolver(config, synced_db, emb)
    assert r.resolve("google vertex ai model garden")[0].url == GARDEN_CONSOLE
    assert r.resolve("math 117")[0].url == LEARN_117
    assert r.resolve("gemini")[0].url == GEMINI
    assert emb.calls == 0


class FixedEmbedder:
    """Returns hand-picked vectors: texts starting with a known key get that vector, else [0, 1]."""

    def __init__(self, vectors: dict[str, list[float]]) -> None:
        self.vectors = vectors
        self.calls = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        out = []
        for t in texts:
            vec = next((v for k, v in self.vectors.items() if t.startswith(k)), [0.0, 1.0])
            norm = sum(x * x for x in vec) ** 0.5
            out.append([x / norm for x in vec])
        return out


SEMANTIC_ROWS = [
    hist(
        "https://x.test/wrong", "Quarterly revenue calendar holidays office parking visitors", 5000
    ),
    hist("https://x.test/right", "Revenue totals", 10),
]


def test_weak_regime_promotes_semantic_match(config: Config, db: Database) -> None:
    load(db, SEMANTIC_ROWS)
    lexical = resolver(config, db, None).resolve("quarterly revenue totals")
    assert lexical[0].url == "https://x.test/wrong"
    emb = FixedEmbedder({"quarterly revenue totals": [1.0, 0.0], "Revenue totals": [0.9, 0.436]})
    hybrid = resolver(config, db, emb).resolve("quarterly revenue totals")
    assert hybrid[0].url == "https://x.test/right" and emb.calls == 1
    assert all(c.url != "https://x.test/wrong" for c in hybrid)


def test_weak_regime_low_cosine_falls_to_novel(config: Config, db: Database) -> None:
    load(
        db, [hist("https://x.test/q", "Quarterly report"), hist("https://x.test/l", "Llama notes")]
    )
    emb = StubEmbedder()
    cands = resolver(config, db, emb).resolve("quarterly llama benchmarks")
    assert cands[0].novel and emb.calls == 1


def test_weak_regime_low_cosine_keeps_lexical_acceptance(config: Config, db: Database) -> None:
    load(db, SEMANTIC_ROWS[:1])
    emb = StubEmbedder(synonyms={"quarterly": "zzz", "revenue": "yyy", "totals": "xxx"})
    cands = resolver(config, db, emb).resolve("quarterly revenue totals")
    assert cands[0].url == "https://x.test/wrong" and emb.calls == 1


def test_weak_regime_digit_lock_is_mandatory(config: Config, db: Database) -> None:
    load(
        db,
        [hist("https://x.test/c115", "Course homepage 115"), hist("https://x.test/c999", "Notes")],
    )
    emb = StubEmbedder(synonyms={"homepage": "course"})
    cands = resolver(config, db, emb).resolve("course homepage 117")
    assert all("c115" not in c.url for c in cands)


def test_weak_regime_without_embedder_uses_lexical(config: Config, db: Database) -> None:
    load(db, SEMANTIC_ROWS)
    assert resolver(config, db, None).resolve("quarterly revenue totals")[0].url.endswith("wrong")


def test_dedupe_fragments_and_identical_titles(config: Config, db: Database) -> None:
    load(
        db,
        [
            hist("https://docs.test/page#intro", "Pricing docs", 50),
            hist("https://docs.test/page", "Pricing docs", 10),
            hist("https://docs.test/other#a", "Other thing", 5),
            hist("https://docs.test/other#b", "Other thing", 9),
            hist("https://chat.test/c/1", "Pricing chat", 10),
            hist("https://chat.test/c/2", "Pricing chat", 90),
        ],
    )
    urls = [c.url for c in resolver(config, db).resolve("pricing")]
    assert "https://docs.test/page" in urls and "https://docs.test/page#intro" not in urls
    assert urls.count("https://chat.test/c/2") == 1 and "https://chat.test/c/1" not in urls
    from dex.adapters.url_resolver import _dedupe

    kept = _dedupe(
        [
            hist("https://docs.test/other#a", "Other thing", 5),
            hist("https://docs.test/other#b", "Other thing", 9),
        ]
    )
    assert [r.url for r in kept] == ["https://docs.test/other#b"]


def test_lexical_ties_prefer_title_coverage_then_short_url(config: Config, db: Database) -> None:
    load(
        db,
        [
            hist("https://a.test/model-garden/very/long/path", "Overview", 100, host="a.test"),
            hist("https://b.test/mg", "Model garden", 100, host="b.test"),
            hist("https://c.test/model-garden", "Overview", 100, host="c.test"),
        ],
    )
    urls = [c.url for c in resolver(config, db).resolve("model garden")]
    assert urls[0] == "https://b.test/mg"
    assert urls.index("https://c.test/model-garden") < urls.index(
        "https://a.test/model-garden/very/long/path"
    )


def test_fuzzy_pool_refreshes_after_sync(config: Config, db: Database) -> None:
    r = resolver(config, db)
    first = HistoryRow("https://example.com/first", "Example first", "example.com", 10)
    second = HistoryRow("https://example.com/second", "Example second", "example.com", 20)
    db.replace_synced([first], [], [], [])
    assert [row.url for row in r._fuzzy_pool("example")] == [first.url]
    db.replace_synced([second], [], [], [])
    assert [row.url for row in r._fuzzy_pool("example")] == [second.url]
