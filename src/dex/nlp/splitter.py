from __future__ import annotations

import re

from dex.nlp.grammar import parse_system, starts_with_sink, starts_with_verb
from dex.nlp.itn import strip_leading_filler

_WORD = r"(?:and then|after that|and|then|next|also)"
_SEPARATOR = re.compile(rf"\s*(?:[,;]|\b{_WORD}\b)(?:\s*(?:[,;]|\b{_WORD}\b))*\s*", re.I)
_TRAIL = " \t.!?,;:"


def _tidy(clause: str) -> str:
    return strip_leading_filler(clause.strip()).rstrip(_TRAIL)


def _head_is_system(rest: str) -> bool:
    nxt = _SEPARATOR.search(rest)
    head = rest[: nxt.start()] if nxt else rest
    return parse_system(_tidy(head)) is not None


def split(text: str) -> list[str]:
    clauses: list[str] = []
    start = 0
    pos = 0
    while True:
        head = strip_leading_filler(text[start:])
        if starts_with_sink(head):
            break
        m = _SEPARATOR.search(text, pos)
        if m is None:
            break
        rest = strip_leading_filler(text[m.end() :])
        if m.start() >= len(text) or not (starts_with_verb(rest) or _head_is_system(rest)):
            pos = m.end() if m.end() > pos else pos + 1
            continue
        clauses.append(text[start : m.start()])
        start = m.end()
        pos = start
    clauses.append(text[start:])
    return [c for c in (_tidy(c) for c in clauses) if c]
