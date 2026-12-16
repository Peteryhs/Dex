"""Resolve public GitHub files using bounded, anonymous REST requests."""

from __future__ import annotations

import json
import re
import time
from collections import OrderedDict
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

_MAX_BYTES = 8 * 1024 * 1024
_TTL = 120.0
_CACHE_SIZE = 8
_cache: OrderedDict[str, tuple[float, list[str], bool]] = OrderedDict()
_REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}\Z")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


def _fetch(url: str) -> object:
    request = Request(
        url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "Dex"},
    )
    try:
        with build_opener(_NoRedirect()).open(request, timeout=5) as response:
            data = response.read(_MAX_BYTES + 1)
        if len(data) > _MAX_BYTES:
            raise ValueError("GitHub repository tree is too large to search safely.")
        parsed = json.loads(data)
    except HTTPError as exc:
        if exc.code == 404:
            raise ValueError("GitHub could not find that public repository or file.") from exc
        if exc.code in (403, 429):
            raise ValueError("GitHub API limit reached. Try again later.") from exc
        raise ValueError(f"GitHub returned HTTP {exc.code}. Try again later.") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ValueError("Could not reach GitHub. Check your connection and try again.") from exc
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("GitHub returned invalid repository metadata. Try again.") from exc
    return parsed


def _tree(repo: str, recursive: bool = True) -> tuple[list[str], bool]:
    key = repo + ("?recursive=1" if recursive else "")
    now = time.monotonic()
    cached = _cache.get(key)
    if cached and now - cached[0] < _TTL:
        _cache.move_to_end(key)
        return cached[1], cached[2]
    parsed = _fetch(
        f"https://api.github.com/repos/{repo}/git/trees/HEAD"
        + ("?recursive=1" if recursive else "")
    )
    if not isinstance(parsed, dict) or not isinstance(parsed.get("tree"), list):
        raise ValueError("GitHub returned invalid repository metadata. Try again.")
    if not isinstance(parsed.get("truncated"), bool):
        raise ValueError("GitHub returned incomplete repository metadata. Try again.")
    paths = [
        item["path"]
        for item in parsed["tree"]
        if isinstance(item, dict)
        and item.get("type") == "blob"
        and isinstance(item.get("path"), str)
    ]
    truncated = parsed["truncated"]
    _cache[key] = (now, paths, truncated)
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_SIZE:
        _cache.popitem(last=False)
    return paths, truncated


def resolve_github(repo: str, target: str) -> str:
    """Return a verified public repository file URL or an actionable error."""
    if not _REPO.fullmatch(repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError("Use an exact GitHub repository in owner/repo form.")
    if target.startswith("file:"):
        wanted = target[5:]
        if (
            not wanted
            or wanted.startswith("/")
            or "\\" in wanted
            or any(part in ("", ".", "..") for part in wanted.split("/"))
            or any(ord(c) < 32 or ord(c) == 127 for c in wanted)
        ):
            raise ValueError("Use a relative repository file path or filename.")
    elif target in ("license", "readme"):
        wanted = target
    else:
        raise ValueError("Choose license, readme, or file:<relative path>.")
    if target.startswith("file:") and "/" in wanted:
        data = _fetch(
            f"https://api.github.com/repos/{repo}/contents/{quote(wanted, safe='/')}?ref=HEAD"
        )
        if not isinstance(data, dict) or data.get("type") != "file" or data.get("path") != wanted:
            raise ValueError("File not found. Check the exact case and relative path.")
        return f"https://github.com/{repo}/blob/HEAD/{quote(wanted, safe='/')}"
    paths, truncated = _tree(repo, recursive=target.startswith("file:"))
    if target.startswith("file:"):
        matches = [p for p in paths if p.rsplit("/", 1)[-1] == wanted]
        # An exact root path is an exact path, even if other basenames match.
        if wanted in paths:
            matches = [wanted]
        needs_complete = wanted not in paths
    else:
        matches = [
            p
            for p in paths
            if "/" not in p and (p.lower() == wanted or p.lower().startswith(wanted + "."))
        ]
        needs_complete = True
    if truncated and needs_complete:
        raise ValueError(
            "GitHub returned a truncated tree. Specify an exact file path or browse the repository."
        )
    if not matches:
        raise ValueError(f"File not found in {repo}. Check its path or filename.")
    if len(matches) > 1:
        raise ValueError("Multiple files match. Specify the exact relative path.")
    path = matches[0]
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise ValueError("GitHub returned an unsafe file path.")
    return f"https://github.com/{repo}/blob/HEAD/{quote(path, safe='/')}"


def resolve_project(name: str) -> str:
    """Resolve an exact project slug only after an explicit user confirmation."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name) or name in (".", ".."):
        raise ValueError("Use an exact GitHub project name or owner/repo.")
    data = _fetch(
        "https://api.github.com/search/repositories?q=" + quote(name + " in:name") + "&per_page=100"
    )
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("items"), list)
        or not isinstance(data.get("total_count"), int)
        or data.get("incomplete_results") is not False
    ):
        raise ValueError("GitHub search was incomplete. Specify owner/repo.")
    if data["total_count"] > 100:
        raise ValueError("Too many GitHub search results. Specify owner/repo.")
    if data["total_count"] != len(data["items"]):
        raise ValueError("Incomplete GitHub search results. Specify owner/repo.")
    matches = [
        item["full_name"]
        for item in data["items"]
        if isinstance(item, dict)
        and isinstance(item.get("name"), str)
        and item["name"].lower() == name.lower()
        and isinstance(item.get("full_name"), str)
        and _REPO.fullmatch(item["full_name"])
    ]
    if len(matches) > 1:
        raise ValueError(
            "Multiple projects match. Specify owner/repo, for example "
            + ", ".join(matches[:3])
            + "."
        )
    if not matches:
        raise ValueError("No exact public GitHub project found. Specify owner/repo.")
    return matches[0]
