from __future__ import annotations

import json
import zipfile
from pathlib import Path

from dex.adapters.browser import load_or_create_token
from dex.config import Config

PACKAGE_FILES = [
    "manifest.json",
    "handler.js",
    "connect.js",
    "background.js",
    "recorder.js",
    "content.js",
    "rec_content.js",
    "config.json",
]


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def build(config: Config, root: Path | None = None) -> Path:
    root = root or project_root()
    ext = root / "extension"
    if not (ext / "manifest.json").is_file():
        raise FileNotFoundError(f"extension sources not found at {ext}")
    token = load_or_create_token(config.token_path)
    (ext / "config.json").write_text(
        json.dumps({"port": config.browser.port, "token": token}, indent=2), encoding="utf-8"
    )
    out = root / "dist" / "dex.xpi"
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in PACKAGE_FILES:
            zf.write(ext / name, arcname=name)
    return out
