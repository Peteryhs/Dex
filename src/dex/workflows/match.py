"""Match spoken words to a stored workflow template and extract slot values."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz
from rapidfuzz.distance import DamerauLevenshtein

from dex.nlp.itn import number_fold
from dex.storage.db import WorkflowRecord
from dex.workflows.compile import tokens
from dex.workflows.words import INVOKE_VERBS, workflow_words

FILLER = INVOKE_VERBS | {"the", "a", "my", "workflow"}
FUZZY_RATIO = 85
_PLACEHOLDER = re.compile(r"^\{([nw]\d+)\}$")


__all__ = ["WorkflowMatch", "closest_names", "find_workflow", "workflow_words"]


@dataclass
class WorkflowMatch:
    workflow: WorkflowRecord
    values: dict[str, str] = field(default_factory=dict)
    constants: int = 0


def _close(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) >= 5 or len(b) >= 5:
        return fuzz.ratio(a, b) >= FUZZY_RATIO
    return min(len(a), len(b)) >= 4 and DamerauLevenshtein.distance(a, b) <= 1


def _try(words: list[str], wf: WorkflowRecord) -> WorkflowMatch | None:
    template = wf.template.split()
    consts = [t for t in template if not _PLACEHOLDER.match(t)]
    slot_names = [m.group(1) for t in template if (m := _PLACEHOLDER.match(t))]
    rest = list(words)
    for const in consts:
        hit = next((w for w in rest if w == const), None)
        if hit is None:
            hit = next((w for w in rest if _close(w, const)), None)
        if hit is None:
            return None
        rest.remove(hit)
    numbers = [w for w in rest if w.isdigit()]
    others = [w for w in rest if not w.isdigit()]
    values: dict[str, str] = {}
    n_slots = [s for s in slot_names if s.startswith("n")]
    w_slots = [s for s in slot_names if s.startswith("w")]
    if len(numbers) != len(n_slots):
        return None
    for slot, number in zip(n_slots, numbers, strict=True):
        values[slot] = number
    if w_slots:
        if not others:
            return None
        for i, slot in enumerate(w_slots):
            values[slot] = " ".join(others[i:] if i == len(w_slots) - 1 else others[i : i + 1])
            if i == len(w_slots) - 1:
                break
        others = []
    if others:
        return None
    return WorkflowMatch(wf, values, len(consts))


def find_workflow(words: str, workflows: list[WorkflowRecord]) -> WorkflowMatch | None:
    """Order-insensitive: all constants present (fuzzily), the rest fills the slots by kind."""
    toks = [t for t in tokens(number_fold(words)) if t not in FILLER]
    best: WorkflowMatch | None = None
    for wf in workflows:
        m = _try(toks, wf)
        if m is None:
            continue
        if best is None or (m.constants, wf.last_used or wf.created) > (
            best.constants,
            best.workflow.last_used or best.workflow.created,
        ):
            best = m
    return best


def closest_names(words: str, workflows: list[WorkflowRecord], limit: int = 3) -> list[str]:
    scored = sorted(
        workflows,
        key=lambda w: -fuzz.token_set_ratio(" ".join(tokens(words)), w.name.lower()),
    )
    return [w.name for w in scored[:limit]]
