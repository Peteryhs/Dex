from __future__ import annotations

import re

from dex.nlp.grammar import match_verb
from dex.types import Intent


def open_targets(clause: str) -> tuple[str, list[str]] | None:
    """Recognize an explicit open followed by a list, without resolving names."""
    hit = match_verb(clause)
    if hit is None or hit[1] is not Intent.OPEN:
        return None
    verb, _, rest = hit
    rest = re.sub(r"^both\s+", "", rest, flags=re.I)
    if not re.search(r"\s+and\s+", rest, re.I):
        return None
    parts = re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", rest, flags=re.I)
    if len(parts) < 2 or any(not part.strip() for part in parts):
        return None
    return verb, [part.strip() for part in parts]
