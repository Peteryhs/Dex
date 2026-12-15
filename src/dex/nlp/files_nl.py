"""Natural-language side of file requests: folder words, kind words, extensions, recency."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from dex.files import ALL_EXTENSIONS, DIR_KIND, EXTENSIONS, QUERY_STOPWORDS

DEFAULT_FOLDER_WORDS: dict[str, list[str]] = {
    "downloads": ["downloads", "download"],
    "documents": ["documents", "docs", "my documents"],
    "desktop": ["desktop"],
    "pictures": ["pictures", "photos"],
    "videos": ["videos", "movies"],
    "music": ["music"],
    "home": ["home"],
}

KIND_WORDS: dict[str, set[str] | None] = {
    "file": None,
    "files": None,
    "pdf": EXTENSIONS["pdf"],
    "doc": EXTENSIONS["doc"],
    "document": EXTENSIONS["doc"],
    "spreadsheet": EXTENSIONS["spreadsheet"],
    "presentation": EXTENSIONS["presentation"],
    "slides": EXTENSIONS["presentation"],
    "image": EXTENSIONS["image"],
    "photo": EXTENSIONS["image"],
    "picture": EXTENSIONS["image"],
    "screenshot": EXTENSIONS["image"],
    "video": EXTENSIONS["video"],
    "folder": {DIR_KIND},
}
RECENT_WORDS = {"latest", "newest", "recent", "last"}
_EXT_TOKEN = re.compile(r"^(?P<stem>.+)\.(?P<ext>[a-z0-9]{2,5})$")
_LEAD = re.compile(r"^(?:(?:my|the)\s+)+")
_TRAIL_FOLDER = re.compile(r"\s+(?:folder|directory)$")


@dataclass
class FileRequest:
    query: str = ""
    folder: str | None = None
    kinds: set[str] | None = None
    recent: bool = False
    open_folder: bool = False
    detected: bool = False
    removed: list[str] = field(default_factory=list)


def folder_lookup(extra: dict[str, list[str]] | None = None) -> dict[str, str]:
    """word/phrase -> canonical folder name (config folders override the defaults)."""
    words: dict[str, str] = {}
    for canon, syns in DEFAULT_FOLDER_WORDS.items():
        for s in syns:
            words[s] = canon
    for canon, syns in (extra or {}).items():
        words[canon.lower()] = canon
        for s in syns:
            words[s.lower()] = canon
    return words


def is_file_extension(ext: str) -> bool:
    return ext.lower() in ALL_EXTENSIONS


def parse_file_request(target: str, folders: dict[str, str]) -> FileRequest | None:
    """None when the target is not a file/folder request."""
    text = " ".join(target.lower().split())
    bare = _TRAIL_FOLDER.sub("", _LEAD.sub("", text))
    if bare in folders:
        return FileRequest(folder=folders[bare], open_folder=True, detected=True)

    req = FileRequest()
    names = "|".join(re.escape(w) for w in sorted(folders, key=len, reverse=True))
    m = re.search(
        rf"(?:^|\s)(?:from|in|inside|under)\s+(?:(?:my|the)\s+)?(?P<f>{names})"
        r"(?:\s+(?:folder|directory))?$",
        text,
    )
    if m:
        req.folder = folders[m.group("f")]
        req.detected = True
        text = text[: m.start()].strip()

    kinds: set[str] | None = set()
    any_kind = False
    words: list[str] = []
    tokens = text.split()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "most" and i + 1 < len(tokens) and tokens[i + 1] == "recent":
            req.recent = True
            i += 2
            continue
        if tok in RECENT_WORDS:
            req.recent = True
        elif tok in KIND_WORDS:
            kind = KIND_WORDS[tok]
            req.detected = True
            if kind is None:
                any_kind = True
            elif kinds is not None:
                kinds |= kind
        else:
            em = _EXT_TOKEN.match(tok)
            if em and is_file_extension(em.group("ext")):
                req.detected = True
                if kinds is not None:
                    kinds.add(em.group("ext"))
                words.append(em.group("stem"))
            elif tok not in QUERY_STOPWORDS:
                words.append(tok)
        i += 1
    if any_kind and not kinds:
        kinds = None
    if kinds is not None and DIR_KIND in kinds:
        kinds = {DIR_KIND}
    req.kinds = kinds if kinds else None
    req.query = " ".join(words)
    return req if req.detected else None
