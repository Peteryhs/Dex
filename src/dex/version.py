from __future__ import annotations

from functools import lru_cache
from importlib import metadata
from pathlib import Path


def _git_sha(root: Path) -> str:
    git = root / ".git"
    try:
        if git.is_file():  # worktree/submodule pointer
            text = git.read_text(encoding="utf-8").strip()
            if text.startswith("gitdir:"):
                git = (root / text.split(":", 1)[1].strip()).resolve()
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref:"):
            ref = head.split(":", 1)[1].strip()
            ref_file = git / ref
            if ref_file.is_file():
                return ref_file.read_text(encoding="utf-8").strip()[:7]
            packed = git / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8").splitlines():
                    if line.endswith(" " + ref) and not line.startswith("#"):
                        return line.split(" ", 1)[0][:7]
            return ""
        return head[:7]
    except OSError:
        return ""


@lru_cache(maxsize=1)
def version_string() -> str:
    try:
        version = metadata.version("dex")
    except metadata.PackageNotFoundError:
        version = "0"
    sha = _git_sha(Path(__file__).resolve().parents[2])
    return f"{version}+{sha}" if sha else version
