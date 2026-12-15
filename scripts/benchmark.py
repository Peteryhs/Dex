"""Budget gate: peak RSS < 300 MB and plan latency p50 < 50 ms, measured in a fresh subprocess.

    uv run python scripts/benchmark.py

Uses the real Dex DB (run `dex sync` first) and the real model (scripts/fetch_model.py).
Plans only - nothing is executed.
"""

from __future__ import annotations

import json
import statistics
import subprocess
import sys
import time

RSS_LIMIT_MB = 300.0
P50_LIMIT_MS = 50.0
ROUNDS = 30
COMMANDS = [
    "Open Zen, and open learn, then go to math 117",
    "open gemini",
    "switch to hermes agent, tell it to push the code to github",
    "force kill spotify",
    "restart discord",
    "um hey dex can you open zen and uh open learn and then go to math one seventeen please",
]


def peak_rss_mb() -> float:
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset / 2**20
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / 2**20 if sys.platform == "darwin" else peak / 1024


def child() -> None:
    import psutil

    from dex.config import load_config
    from dex.main import build_engine
    from dex.nlp import ax_ranker
    from dex.storage.db import Database
    from dex.types import AxNode

    def rss() -> float:
        return psutil.Process().memory_info().rss / 2**20

    out: dict[str, object] = {}
    config = load_config()
    db = Database(config.db_path)
    engine = build_engine(config, db)
    out["history_rows"] = db.history_count()
    out["rss_after_init_mb"] = rss()

    t0 = time.perf_counter()
    engine.plan(COMMANDS[0])
    out["first_plan_ms"] = (time.perf_counter() - t0) * 1000  # includes app-index load

    per_cmd: dict[str, float] = {}
    all_ms: list[float] = []
    for cmd in COMMANDS:
        times = []
        for _ in range(ROUNDS):
            t0 = time.perf_counter()
            plan = engine.plan(cmd)
            times.append((time.perf_counter() - t0) * 1000)
            assert plan.steps and not plan.errors, (cmd, plan.errors)
        per_cmd[cmd] = statistics.median(times)
        all_ms.extend(times)
    out["plan_p50_ms"] = statistics.median(all_ms)
    out["plan_p95_ms"] = sorted(all_ms)[int(len(all_ms) * 0.95)]
    out["plan_p50_by_command_ms"] = per_cmd

    preview_ms: list[float] = []
    for cmd in COMMANDS:
        for _ in range(ROUNDS):
            t0 = time.perf_counter()
            engine.preview(cmd)
            preview_ms.append((time.perf_counter() - t0) * 1000)
    out["preview_p50_ms"] = statistics.median(preview_ms)
    out["rss_after_plans_mb"] = rss()
    out["heavy_loaded_before_embed"] = [m for m in ("numpy", "onnxruntime") if m in sys.modules]

    t0 = time.perf_counter()
    hybrid_plan = engine.plan("open google's vertex ai model garden page")
    out["hybrid_plan_ms"] = (time.perf_counter() - t0) * 1000  # cold: loads the embedder
    assert hybrid_plan.steps and not hybrid_plan.errors, hybrid_plan.errors

    emb = engine.embedder
    out["embedder"] = type(emb).__name__ if emb else None
    if emb is not None:
        nodes = [
            AxNode(
                id=f"n{i}",
                name=f"Course tile {i} MATH {100 + i} section",
                role="link",
                in_viewport=True,
                index=i,
            )
            for i in range(200)
        ]
        t0 = time.perf_counter()
        vecs = emb.embed([n.name for n in nodes])
        out["embed_200_cold_ms"] = (time.perf_counter() - t0) * 1000
        out["embed_shape"] = [len(vecs), len(vecs[0])]
        t0 = time.perf_counter()
        emb.embed([n.name for n in nodes])
        out["embed_200_warm_ms"] = (time.perf_counter() - t0) * 1000
        t0 = time.perf_counter()
        ax_ranker.rank("the calculus course", nodes, emb)  # ambiguous -> embedding stage
        out["rank_200_with_embed_ms"] = (time.perf_counter() - t0) * 1000
        out["rss_embedder_loaded_mb"] = rss()
        emb.unload()
        import gc

        gc.collect()
        out["rss_after_unload_mb"] = rss()
    out["peak_rss_mb"] = peak_rss_mb()
    print(json.dumps(out))


def main() -> int:
    if "--child" in sys.argv:
        child()
        return 0
    proc = subprocess.run([sys.executable, __file__, "--child"], capture_output=True, text=True)
    if proc.returncode != 0:
        print(proc.stdout, proc.stderr, sep="\n", file=sys.stderr)
        return 2
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    print(json.dumps(data, indent=2))
    failures = []
    if data["peak_rss_mb"] >= RSS_LIMIT_MB:
        failures.append(f"peak RSS {data['peak_rss_mb']:.0f} MB >= {RSS_LIMIT_MB:.0f} MB")
    if data["plan_p50_ms"] >= P50_LIMIT_MS:
        failures.append(f"plan p50 {data['plan_p50_ms']:.1f} ms >= {P50_LIMIT_MS:.0f} ms")
    if data["embedder"] is None:
        print("NOTE: no model installed; RSS gate measured without the embedder")
    print("FAIL: " + "; ".join(failures) if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
