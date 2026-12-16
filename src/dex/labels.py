"""Small text helpers shared by planning (alternative labels) and the UI (step descriptions)."""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import urlsplit

from dex.types import Alternative


def short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


def url_text(url: str, limit: int = 60) -> str:
    parts = urlsplit(url)
    if not parts.hostname:
        return url
    path = parts.path.rstrip("/")
    text = f"{parts.hostname}{path}" + (f"?{parts.query}" if parts.query else "")
    if parts.fragment:
        text += f"#{parts.fragment}"
    return short(text, limit)


def friendly_path(path: str) -> str:
    home = str(Path.home())
    if path.lower().startswith(home.lower() + os.sep):
        return path[len(home) + 1 :]
    return path


def alt_app(name: str, chosen: bool = False, remembered: bool = False) -> Alternative:
    return Alternative("app", name, name, "app", chosen, remembered)


def alt_url(
    url: str, title: str = "", chosen: bool = False, remembered: bool = False
) -> Alternative:
    host = urlsplit(url).hostname or url
    return Alternative(
        "url", url, short(title, 60) if title else host, url_text(url), chosen, remembered
    )


def alt_file(path: str, chosen: bool = False, remembered: bool = False) -> Alternative:
    p = Path(path)
    return Alternative(
        "file", path, p.name or path, friendly_path(str(p.parent)), chosen, remembered
    )
