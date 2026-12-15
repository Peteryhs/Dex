"""Download the pinned bge-micro-v2 files into the Dex model dir (stdlib only)."""

from __future__ import annotations

import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dex.config import load_config  # noqa: E402
from dex.model_files import BASE_URL, FILES, file_ok, sha256_file  # noqa: E402


def fetch(model_dir: Path) -> int:
    model_dir.mkdir(parents=True, exist_ok=True)
    for name, (remote, sha, size) in FILES.items():
        if file_ok(model_dir, name):
            print(f"ok      {name} (already valid)")
            continue
        url = f"{BASE_URL}/{remote}"
        tmp = model_dir / f".{name}.part"
        print(f"fetch   {name} ({size} bytes)")
        req = urllib.request.Request(url, headers={"User-Agent": "dex-fetch-model"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(tmp, "wb") as out:
            while chunk := resp.read(1 << 20):
                out.write(chunk)
        got = sha256_file(tmp)
        if got != sha:
            tmp.unlink(missing_ok=True)
            print(f"FAIL    {name}: sha256 {got} != expected {sha}", file=sys.stderr)
            return 1
        os.replace(tmp, model_dir / name)
        print(f"saved   {model_dir / name}")
    return 0


def main() -> int:
    config = load_config()
    assert config.model_dir is not None
    print(f"model dir: {config.model_dir}")
    return fetch(Path(config.model_dir))


if __name__ == "__main__":
    raise SystemExit(main())
