"""Dev check of UrlResolver against this machine's real history (run `dex sync` first).

    uv run python scripts/eval_resolver.py

Not a pytest: the expectations depend on the user's browsing history. Exit 1 on any FAIL.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from urllib.parse import urlsplit

from dex.adapters.url_resolver import UrlResolver
from dex.config import load_config
from dex.engine import DexEngine
from dex.main import build_engine
from dex.nlp.embeddings import load_embedder
from dex.nlp.router import ActiveTarget
from dex.storage.db import Database
from dex.types import Step, StepKind, UrlCandidate

Check = Callable[[list[UrlCandidate]], bool]


def host(c: UrlCandidate) -> str:
    return (urlsplit(c.url).hostname or "").lower()


def path(c: UrlCandidate) -> str:
    return urlsplit(c.url).path


def model_garden(r: list[UrlCandidate]) -> bool:
    top = r[0]
    return (
        not top.novel
        and host(top).endswith("cloud.google.com")
        and "#" not in top.url
        and ("model-garden" in path(top) or "vertex-ai" in path(top))
    )


def is_url(url: str) -> Check:
    return lambda r: r[0].url == url


# (label, query, host_hint, check). All of these must stay lexical (no embedder).
LEXICAL_CASES: list[tuple[str, str, str | None, Check]] = [
    ("gemini", "gemini", None, is_url("https://gemini.google.com/app")),
    ("learn alias", "learn", None, is_url("https://learn.uwaterloo.ca/d2l/home")),
    ("math 117", "math 117", "learn.uwaterloo.ca", lambda r: "/d2l/home/1288774" in r[0].url),
    ("math 115", "math 115", "learn.uwaterloo.ca", lambda r: "/d2l/home/1288843" in r[0].url),
    ("github", "github", None, is_url("https://github.com/")),
    (
        "youtube",
        "youtube",
        None,
        lambda r: host(r[0]).endswith("youtube.com") and not r[0].novel,
    ),
    ("github typo", "github to zepyhr", None, is_url("https://github.com/Peteryhs/zephyr")),
    ("github zephyr", "github zephyr", None, is_url("https://github.com/Peteryhs/zephyr")),
    (
        "watcloud github",
        "watcloud github",
        None,
        lambda r: host(r[0]) == "github.com" and "/WATonomous/" in r[0].url,
    ),
    (
        "gamerboy80 youtube",
        "gamerboy80 youtube",
        None,
        lambda r: host(r[0]).endswith("youtube.com") and "gamerboy80" in r[0].url,
    ),
    (
        "opencode go console",
        "opencode go console",
        None,
        lambda r: host(r[0]) == "opencode.ai" and "console" in r[0].url,
    ),
]

# Run last: these are expected to load the embedder.
HYBRID_CASES: list[tuple[str, str, str | None, Check]] = [
    ("garden (google)", "google vertex ai model garden", None, model_garden),
    ("garden", "vertex ai model garden", None, model_garden),
    ("novel", "quarterly llama benchmarks", None, lambda r: r[0].novel),
]


def show(label: str, ok: bool, results: list[UrlCandidate], extra: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {label}{extra}")
    for c in results[:3]:
        title = c.title[:50]
        head = f"{c.score:6.1f}  cov={c.coverage:.2f}  {c.source:8}"
        note = f"  [{c.note}]" if c.note else ""
        print(f"      {head} {title!r}  {c.url[:80]}{note}")


def plan_checks(engine: DexEngine) -> list[tuple[str, bool, str]]:
    out: list[tuple[str, bool, str]] = []

    def check(label: str, utterance: str, pred: Callable[[list[Step]], bool]) -> None:
        plan = engine.plan(utterance)
        out.append((label, plan.ok and pred(plan.steps), " | ".join(s.label() for s in plan.steps)))

    check(
        "go to google.com",
        "go to google.com",
        lambda s: s[0].kind is StepKind.URL_OPEN and s[0].url == "https://google.com",
    )
    engine.session.last_host = "learn.uwaterloo.ca"
    engine.session.active_target = ActiveTarget("site", "https://learn.uwaterloo.ca/d2l/home")
    check(
        "open spotify after a site",
        "open spotify",
        lambda s: s[0].kind is StepKind.APP_OPEN and s[0].app.lower() == "spotify",
    )
    engine.session.last_host = ""
    engine.session.active_target = None
    check(
        "lock",
        "lock",
        lambda s: s[0].kind is StepKind.SYSTEM and s[0].action == "lock",
    )
    check(
        "volume to 50%",
        "volume to 50%",
        lambda s: s[0].kind is StepKind.SYSTEM and (s[0].action, s[0].value) == ("volume_set", 50),
    )
    check(
        "open hermes agent",
        "open hermes agent",
        lambda s: s[0].kind is StepKind.AGENT_OPEN and s[0].agent == "hermes",
    )
    check(
        "open legcord",
        "open legcord",
        lambda s: s[0].kind is StepKind.APP_OPEN and s[0].app.lower() == "legcord",
    )
    return out


def main() -> int:
    config = load_config()
    db = Database(config.db_path)
    embedder = load_embedder(config)
    print(f"history rows: {db.history_count()}  embedder: {type(embedder).__name__}")
    resolver = UrlResolver(config, db, embedder)
    failed = 0
    for label, query, hint, check in LEXICAL_CASES:
        results = resolver.resolve(query, host_hint=hint)
        ok = check(results)
        failed += not ok
        show(f"{label}: {query!r}", ok, results, f" (hint {hint})" if hint else "")

    engine = build_engine(config, db)
    for label, ok, steps in plan_checks(engine):
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  plan {label}: {steps}")

    lazy = "onnxruntime" not in sys.modules
    failed += not lazy
    print(f"{'PASS' if lazy else 'FAIL'}  embedder not loaded by any case above")

    for label, query, hint, check in HYBRID_CASES:
        results = resolver.resolve(query, host_hint=hint)
        ok = check(results)
        failed += not ok
        show(f"{label}: {query!r}", ok, results)
    print("PASS" if not failed else f"FAIL ({failed} case(s))")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
