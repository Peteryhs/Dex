"""Compare the original full-row fallback and the current implementation on the same data.

Run with uv run python scripts/benchmark_url_fallback.py. No real history is accessed.
"""

from __future__ import annotations

import statistics
import time
import tracemalloc
from collections.abc import Callable

from rapidfuzz import fuzz, process

from dex.adapters.url_resolver import FALLBACK_POOL, UrlResolver
from dex.config import Config
from dex.storage.db import Database, HistoryRow, url_words


def main() -> None:
    db = Database()
    rows = [
        HistoryRow(
            f"https://example{i % 100}.org/page/{i}",
            f"Example document number {i}" if i % 10 else "",
            f"example{i % 100}.org",
            10000 - i,
        )
        for i in range(FALLBACK_POOL)
    ]
    db.replace_synced(rows, [], [], [])
    resolver = UrlResolver(Config(), db)
    queries = [f"example document number {i * 151}" for i in range(30)]

    def original(query: str) -> list[HistoryRow]:
        pool = db.history_top(FALLBACK_POOL)
        titles = [row.title or url_words(row.url) for row in pool]
        hits = process.extract(query, titles, scorer=fuzz.WRatio, limit=50, score_cutoff=60)
        return [pool[index] for _, _, index in hits]

    def measure(name: str, lookup: Callable[[str], list[HistoryRow]]) -> list[list[int]]:
        tracemalloc.start()
        lookup(queries[0])
        retained, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        samples = []
        results = []
        for query in queries:
            start = time.perf_counter()
            matches = lookup(query)
            samples.append((time.perf_counter() - start) * 1000)
            results.append([row.id for row in matches])
        print(
            f"{name}: warm median {statistics.median(samples):.2f} ms, "
            f"first call Python peak {peak / 1024:.0f} KiB, retained {retained / 1024:.0f} KiB"
        )
        return results

    print(f"{FALLBACK_POOL} synthetic rows, {len(queries)} queries")
    before = measure("Original", original)
    after = measure("Current", resolver._fuzzy_pool)
    assert before == after and all(after), "Ranking changed"
    db.close()


if __name__ == "__main__":
    main()
