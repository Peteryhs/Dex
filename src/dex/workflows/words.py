"""Words that name or start a workflow (pure; shared by the grammar and the matcher)."""

from __future__ import annotations

import re

from dex.nlp.itn import number_fold

INVOKE_VERBS = {"run", "open", "do", "start", "launch"}
_REC_START = re.compile(
    r"^(?:learn|record|teach)\s+(?:a\s+)?(?:new\s+)?workflow(?:\s+(.+))?$", re.I
)
_REC_STOP = re.compile(r"^(?:stop|finish|done|end)\s+recording$", re.I)
_REC_CANCEL = re.compile(r"^(?:cancel|abort|discard)\s+recording$", re.I)


def workflow_words(target: str) -> str | None:
    """The words naming a workflow in `target`, or None when it is not a workflow request:
    `[run|open|do|start|launch] [the] workflow <words>` or `<words> workflow`."""
    words = number_fold(target.lower().strip().rstrip(".!?,;: ")).split()
    while words and words[0] in INVOKE_VERBS:
        words.pop(0)
    while words and words[0] in ("the", "a", "my"):
        words.pop(0)
    if len(words) >= 2 and words[0] == "workflow":
        return " ".join(words[1:])
    if len(words) >= 2 and words[-1] == "workflow":
        return " ".join(words[:-1])
    return None


def parse_rec(clause: str) -> tuple[str, str] | None:
    """Recording commands -> ("start", name) | ("stop", "") | ("cancel", "")."""
    text = " ".join(clause.strip().rstrip(".!?,;: ").split())
    m = _REC_START.match(text)
    if m:
        return "start", (m.group(1) or "").strip()
    if _REC_STOP.match(text):
        return "stop", ""
    if _REC_CANCEL.match(text):
        return "cancel", ""
    return None
