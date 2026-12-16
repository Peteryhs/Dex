from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from rapidfuzz import fuzz

from dex.nlp.itn import number_fold
from dex.types import AxNode

if TYPE_CHECKING:
    from dex.nlp.embeddings import Embedder

RRF_K = 60
LEXICAL_ACCEPT = 80.0
COSINE_ACCEPT = 0.6
CONFIDENT_LEXICAL = 90.0
CONFIDENT_MARGIN = 8.0
DIGIT_PENALTY = 0.3
_TOKEN = re.compile(r"[^\W_]+")
_REFERENCE = re.compile(
    r"^(?:the )?(?:(first|second|third|fourth|fifth|last) )?"
    r"(?:(.+?) )?(button|link|checkbox|tab|menu item|text box)$",
    re.I,
)
_CONTEXT = re.compile(r"^(.+?)\s+(?:next to|beside|in|for)\s+(.+)$", re.I)
_ORDINAL = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "last": -1}
_ROLES = {"menu item": "menuitem", "text box": "textbox"}
_ROLE_PRIORITY = {"link": 0, "button": 0}


@dataclass
class Ranked:
    node: AxNode
    score: float
    lexical: float
    coverage: float
    digit_ok: bool
    cosine: float | None = None
    accepted: bool = False


def is_reference(query: str) -> bool:
    return _REFERENCE.fullmatch(query.strip()) is not None


def is_contextual(query: str) -> bool:
    return _CONTEXT.fullmatch(query.strip()) is not None


def fold(text: str) -> str:
    return number_fold(text).casefold()


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(fold(text))


def ambiguous_click(query: str, nodes: list[AxNode]) -> bool:
    """A plain click needs a unique visible target. Ordinals supply their own choice."""
    if is_contextual(query):
        return False
    label, role = query, ""
    if match := _REFERENCE.fullmatch(query.strip()):
        ordinal, name, role = match.groups()
        if ordinal:
            return False
        role = _ROLES.get(role.casefold(), role.casefold())
        label = name or ""
    wanted = tokens(label)
    found = False
    for node in nodes:
        if not node.in_viewport or (role and node.role.casefold() != role):
            continue
        if wanted and tokens(node.name) != wanted:
            continue
        if found:
            return True
        found = True
    return False


def _competition_ranks(values: list[float]) -> list[int]:
    order = sorted(values, reverse=True)
    ranks: dict[float, int] = {}
    for i, value in enumerate(order):
        ranks.setdefault(value, i + 1)
    return [ranks[v] for v in values]


def _selection(nodes: list[AxNode], chosen: AxNode | None) -> list[Ranked]:
    rows = [Ranked(n, 0.0, 0.0, 0.0, True) for n in nodes if n is not chosen]
    if chosen is not None:
        rows.insert(0, Ranked(chosen, 1.0, 100.0, 1.0, True, accepted=True))
    return rows


def rank(query: str, nodes: list[AxNode], embedder: Embedder | None = None) -> list[Ranked]:
    if not nodes:
        return []
    # Prefer a literal label over interpreting its words as instructions.
    contextual = _CONTEXT.fullmatch(query.strip())
    reference = _REFERENCE.fullmatch(query.strip())
    exact_count = 0
    if reference or contextual:
        normalized_query = fold(query).strip()
        exact_count = sum(fold(n.name).strip() == normalized_query for n in nodes)
        if exact_count > 1:
            return [Ranked(n, 0.0, 0.0, 0.0, True) for n in nodes]
    if contextual and not exact_count:
        label, context = contextual.groups()
        label = label.casefold().removeprefix("the ")
        role = ""
        if ref := _REFERENCE.fullmatch(label):
            ordinal, name, role = ref.groups()
            if ordinal:
                return []
            role = _ROLES.get(role, role)
            label = name or ""
        label_tokens = tokens(label)
        phrase = " ".join(tokens(context.casefold().removeprefix("the ")))
        candidates = [
            n
            for n in nodes
            if n.in_viewport
            and (not role or n.role.casefold() == role)
            and (not label_tokens or tokens(n.name) == label_tokens)
            and phrase
            and f" {phrase} " in " " + " ".join(tokens(n.context)) + " "
        ]
        return _selection(nodes, candidates[0] if len(candidates) == 1 else None)
    if reference and not exact_count:
        ordinal, label, role = reference.groups()
        role = _ROLES.get(role.casefold(), role.casefold())
        candidates = [n for n in nodes if n.in_viewport and n.role.casefold() == role]
        if label:
            # Only exact labels are safe when selecting among repeated controls.
            label_tokens = tokens(label)
            candidates = [n for n in candidates if tokens(n.name) == label_tokens]
        chosen = None
        if ordinal:
            index = _ORDINAL[ordinal.casefold()]
            if candidates and -len(candidates) <= index < len(candidates):
                chosen = candidates[index]
        elif len(candidates) == 1:
            chosen = candidates[0]
        return _selection(nodes, chosen)
    qtokens = tokens(query)
    q = " ".join(qtokens)
    qnums = [t for t in qtokens if t.isdigit()]
    rows: list[Ranked] = []
    names = [" ".join(tokens(n.name)) for n in nodes]
    for node, name in zip(nodes, names, strict=True):
        ntokens = set(name.split())
        digit_ok = all(n in ntokens for n in qnums)
        lexical = float(fuzz.WRatio(q, name)) if name else 0.0
        if not digit_ok:
            lexical *= DIGIT_PENALTY
        coverage = sum(1 for t in qtokens if t in ntokens) / len(qtokens) if qtokens else 0.0
        rows.append(Ranked(node, 0.0, round(lexical, 3), coverage, digit_ok))

    lex_ranks = _competition_ranks([r.lexical for r in rows])
    cov_ranks = _competition_ranks([r.coverage for r in rows])
    cos_ranks: list[int] | None = None

    if embedder is not None and _ambiguous(rows, names):
        # A table can repeat the same five actions in hundreds of rows.
        # Embed each label once, preserving every original control and its rank.
        unique = list(dict.fromkeys(names))
        vecs = embedder.embed([q, *unique])
        similarity = {
            name: sum(float(a) * float(b) for a, b in zip(vecs[0], vecs[k], strict=True))
            for k, name in enumerate(unique, start=1)
        }
        for row, name in zip(rows, names, strict=True):
            row.cosine = similarity[name]
        cos_ranks = _competition_ranks([r.cosine or 0.0 for r in rows])

    for i, r in enumerate(rows):
        r.score = 1.0 / (RRF_K + lex_ranks[i]) + 1.0 / (RRF_K + cov_ranks[i])
        if cos_ranks is not None:
            r.score += 1.0 / (RRF_K + cos_ranks[i])
        r.accepted = r.digit_ok and (
            r.lexical >= LEXICAL_ACCEPT or (r.cosine is not None and r.cosine >= COSINE_ACCEPT)
        )

    order = sorted(
        range(len(rows)),
        key=lambda i: (
            -round(rows[i].score, 9),
            _ROLE_PRIORITY.get(rows[i].node.role, 1),
            not rows[i].node.in_viewport,
            i,
        ),
    )
    return [rows[i] for i in order]


def _ambiguous(rows: list[Ranked], names: list[str]) -> bool:
    lex = sorted({(r.lexical, name) for r, name in zip(rows, names, strict=True)}, reverse=True)
    if not lex:
        return False
    top = lex[0][0]
    if top < CONFIDENT_LEXICAL:
        return True
    second = next((s for s, name in lex[1:] if name != lex[0][1]), None)
    return second is not None and top - second < CONFIDENT_MARGIN


def best(query: str, nodes: list[AxNode], embedder: Embedder | None = None) -> Ranked | None:
    for r in rank(query, nodes, embedder):
        if r.accepted:
            return r
    return None
