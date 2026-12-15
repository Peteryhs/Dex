from __future__ import annotations

import hashlib
from pathlib import Path

REPO = "TaylorAI/bge-micro-v2"
REVISION = "3edf6d7de0faa426b09780416fe61009f26ae589"
BASE_URL = f"https://huggingface.co/{REPO}/resolve/{REVISION}"

# local name -> (path in the repo, sha256, size)
FILES: dict[str, tuple[str, str, int]] = {
    "model_quantized.onnx": (
        "onnx/model_quantized.onnx",
        "ed65e36025aa94cb74207dab863c85452919ec0ab7df3512092932aa22c9a33a",
        17409774,
    ),
    "tokenizer.json": (
        "tokenizer.json",
        "cb374d6bc042c22455946f4e09a89d29882a199fdaf8fb25be00dc8b8857a448",
        711661,
    ),
    "pooling.json": (
        "1_Pooling/config.json",
        "4fff808dd5634889dc20e89268de2b842b8ff4345519ecc5d71985cdaf124c5b",
        270,
    ),
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def file_ok(model_dir: Path, name: str) -> bool:
    path = model_dir / name
    return path.is_file() and sha256_file(path) == FILES[name][1]


def verify(model_dir: Path) -> dict[str, bool]:
    return {name: file_ok(model_dir, name) for name in FILES}
