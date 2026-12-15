from __future__ import annotations

import time
from typing import Any

import pytest

from dex.config import parse_config
from dex.model_files import verify
from dex.nlp.embeddings import OnnxEmbedder

MODEL_DIR = parse_config({}).model_dir
HAVE_MODEL = MODEL_DIR is not None and MODEL_DIR.is_dir() and all(verify(MODEL_DIR).values())
pytestmark = pytest.mark.skipif(
    not HAVE_MODEL, reason="bge-micro-v2 not fetched (scripts/fetch_model.py)"
)


def test_real_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    np = pytest.importorskip("numpy")
    ort = pytest.importorskip("onnxruntime")
    assert MODEL_DIR is not None
    seen: list[Any] = []
    real_session = ort.InferenceSession

    class Spy(real_session):  # type: ignore[misc, valid-type]
        def __init__(self, path: str, opts: Any = None, *a: Any, **kw: Any) -> None:
            seen.append(opts)
            super().__init__(path, opts, *a, **kw)

    monkeypatch.setattr(ort, "InferenceSession", Spy)
    emb = OnnxEmbedder(MODEL_DIR, idle_unload_s=0.4)
    batches: list[int] = []
    real_batch = emb._embed_batch

    def counting(batch: list[str]) -> Any:
        batches.append(len(batch))
        return real_batch(batch)

    monkeypatch.setattr(emb, "_embed_batch", counting)

    assert not emb.loaded
    texts = [f"sample sentence number {i} about course {i % 7}" for i in range(40)]
    vecs = emb.embed(texts)
    assert emb.loaded
    assert batches == [16, 16, 8]
    assert vecs.shape == (40, 384) and vecs.dtype == np.float32
    assert np.allclose(np.linalg.norm(vecs, axis=1), 1.0, atol=1e-4)

    opts = seen[0]
    assert opts.enable_cpu_mem_arena is False
    assert opts.enable_mem_pattern is False
    assert opts.intra_op_num_threads == 2
    assert opts.inter_op_num_threads == 1

    q, near, far = emb.embed(["math 117", "MATH 117 course homepage", "Settings"])
    assert float(q @ near) > float(q @ far)

    deadline = time.time() + 5
    while emb.loaded and time.time() < deadline:
        time.sleep(0.1)
    assert not emb.loaded and emb._tokenizer is None

    again = emb.embed(["math 117"])
    assert emb.loaded and again.shape == (1, 384)
    emb.unload()
