from __future__ import annotations

import re
from collections.abc import Callable

from dex.keys import spoken_to_combo
from dex.nlp.grammar import parse_system, starts_with_sink, starts_with_type, starts_with_verb
from dex.nlp.itn import strip_leading_filler

_WORD = r"(?:and then|after that|and|then|next|also)"
_SEPARATOR = re.compile(rf"\s*(?:[,;]|\b{_WORD}\b)(?:\s*(?:[,;]|\b{_WORD}\b))*\s*", re.I)
_TRAIL = " \t.!?,;:"


def _tidy(clause: str) -> str:
    return strip_leading_filler(clause.strip()).rstrip(_TRAIL)


_TAIL = re.compile(
    r"(?:\s*[,;]\s*(?:(?:and then|and|then)\s+)?|\s+(?:and then|and|then)\s+)"
    r"(?P<body>(?:press|hit)\s+(?P<key>(?:(?!\s+(?:and|then)\b)[^,;])+?)"
    r"|(?P<send>send|submit)(?:\s+it)?)\s*$",
    re.I,
)


def _peel_key_tail(clause: str) -> list[str]:
    """Split trailing `press <key>` clauses (and a final send/submit) off a type clause."""
    tails: list[str] = []
    first = True
    while True:
        m = _TAIL.search(clause)
        if m is None:
            break
        if m.group("send"):
            if not first:
                break
        elif spoken_to_combo(m.group("key")) is None:
            break
        head = clause[: m.start()]
        if len(head.split()) < 2:
            break
        tails.insert(0, m.group("body").strip())
        clause = head
        first = False
    return [clause, *tails]


def _head_is_whole(rest: str, whole: Callable[[str], bool]) -> bool:
    nxt = _SEPARATOR.search(rest)
    head = rest[: nxt.start()] if nxt else rest
    return whole(_tidy(head))


def _default_whole(text: str) -> bool:
    return parse_system(text) is not None


def split(text: str, whole_clause: Callable[[str], bool] | None = None) -> list[str]:
    whole = whole_clause or _default_whole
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
        if m.start() >= len(text) or not (starts_with_verb(rest) or _head_is_whole(rest, whole)):
            pos = m.end() if m.end() > pos else pos + 1
            continue
        clauses.append(text[start : m.start()])
        start = m.end()
        pos = start
    last = text[start:]
    if starts_with_type(strip_leading_filler(last)):
        clauses.extend(_peel_key_tail(last))
    else:
        clauses.append(last)
    return [c for c in (_tidy(c) for c in clauses) if c]
