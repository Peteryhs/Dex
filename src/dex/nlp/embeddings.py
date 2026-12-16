from __future__ import annotations

import importlib.util
import json
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from dex.config import Config

MODEL_FILE = "model_quantized.onnx"
TOKENIZER_FILE = "tokenizer.json"
POOLING_FILE = "pooling.json"
BATCH_SIZE = 16
MAX_TOKENS = 64


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> Any:
        """Return an (n, d) array-like of L2-normalized float vectors."""
        ...


def cosine(a: Any, b: Any) -> float:
    return float(sum(float(x) * float(y) for x, y in zip(a, b, strict=True)))


class OnnxEmbedder:
    def __init__(self, model_dir: str | Path, idle_unload_s: float = 120) -> None:
        self.model_dir = Path(model_dir)
        self.idle_unload_s = idle_unload_s
        self._lock = threading.RLock()
        self._session: Any = None
        self._tokenizer: Any = None
        self._input_names: set[str] = set()
        self._pooling = "mean"
        self._timer: threading.Timer | None = None

    @property
    def loaded(self) -> bool:
        return self._session is not None

    def _read_pooling(self) -> str:
        path = self.model_dir / POOLING_FILE
        if path.is_file():
            try:
                cfg = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return "mean"
            if cfg.get("pooling_mode_cls_token"):
                return "cls"
            if cfg.get("pooling_mode_max_tokens"):
                return "max"
        return "mean"

    def _ensure_loaded(self) -> None:
        if self._session is not None:
            return
        import onnxruntime as ort
        from tokenizers import Tokenizer

        opts = ort.SessionOptions()
        opts.enable_cpu_mem_arena = False
        opts.enable_mem_pattern = False
        # Small intermittent batches don't justify spinning worker threads between runs.
        opts.add_session_config_entry("session.intra_op.allow_spinning", "0")
        opts.add_session_config_entry("session.inter_op.allow_spinning", "0")
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        session = ort.InferenceSession(
            str(self.model_dir / MODEL_FILE), opts, providers=["CPUExecutionProvider"]
        )
        tok = Tokenizer.from_file(str(self.model_dir / TOKENIZER_FILE))
        tok.enable_truncation(max_length=MAX_TOKENS)
        tok.enable_padding()
        self._input_names = {i.name for i in session.get_inputs()}
        self._pooling = self._read_pooling()
        self._tokenizer = tok
        self._session = session

    def _embed_batch(self, batch: list[str]) -> Any:
        import numpy as np

        enc = self._tokenizer.encode_batch(batch)
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feeds: dict[str, Any] = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self._input_names:
            feeds["token_type_ids"] = np.zeros_like(ids)
        feeds = {k: v for k, v in feeds.items() if k in self._input_names}
        hidden = self._session.run(None, feeds)[0]
        if self._pooling == "cls":
            pooled = hidden[:, 0, :]
        elif self._pooling == "max":
            masked = np.where(mask[:, :, None] == 1, hidden, -1e9)
            pooled = masked.max(axis=1)
        else:
            m = mask[:, :, None].astype(hidden.dtype)
            pooled = (hidden * m).sum(axis=1) / np.maximum(m.sum(axis=1), 1e-9)
        norm = np.linalg.norm(pooled, axis=1, keepdims=True)
        return (pooled / np.maximum(norm, 1e-12)).astype(np.float32)

    def embed(self, texts: list[str]) -> Any:
        import numpy as np

        with self._lock:
            self._ensure_loaded()
            parts = [
                self._embed_batch(texts[i : i + BATCH_SIZE])
                for i in range(0, len(texts), BATCH_SIZE)
            ]
            self._arm_timer()
        if not parts:
            return np.zeros((0, 0), dtype=np.float32)
        return np.concatenate(parts, axis=0)

    def _arm_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        if self.idle_unload_s <= 0:
            return
        self._timer = threading.Timer(self.idle_unload_s, self.unload)
        self._timer.daemon = True
        self._timer.start()

    def unload(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            self._session = None
            self._tokenizer = None


def _packages_present() -> bool:
    return all(
        importlib.util.find_spec(m) is not None for m in ("onnxruntime", "tokenizers", "numpy")
    )


def load_embedder(config: Config) -> OnnxEmbedder | None:
    if not config.embeddings.enabled or config.model_dir is None:
        return None
    model_dir = Path(config.model_dir)
    if not (model_dir / MODEL_FILE).is_file() or not (model_dir / TOKENIZER_FILE).is_file():
        return None
    if not _packages_present():
        return None
    return OnnxEmbedder(model_dir, config.embeddings.idle_unload_s)
