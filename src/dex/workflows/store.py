"""Workflow import / export / inspection helpers shared by the CLI and the daemon RPC."""

from __future__ import annotations

import re
from typing import Any

from dex.storage.db import Database, WorkflowRecord

FORMAT = "dex-workflow/1"
KINDS = {"open_page", "page_click", "keys", "app_focus", "ui_click"}
_PLACEHOLDER = re.compile(r"\{[nw]\d+\}")


def to_dict(wf: WorkflowRecord) -> dict[str, Any]:
    return {
        "id": wf.id, "name": wf.name, "template": wf.template, "slots": wf.slots,
        "steps": wf.steps, "created": wf.created, "updated": wf.updated, "uses": wf.uses,
        "last_used": wf.last_used,
    }  # fmt: skip


def export_workflow(wf: WorkflowRecord) -> dict[str, Any]:
    return {
        "format": FORMAT, "name": wf.name, "template": wf.template, "slots": wf.slots,
        "steps": wf.steps,
    }  # fmt: skip


def import_workflow(db: Database, data: Any, now: float | None = None) -> int:
    """Validate an exported workflow and store it (replacing one with the same template)."""
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError(f"not a Dex workflow export (expected format {FORMAT!r})")
    name, template = data.get("name"), data.get("template")
    slots, steps = data.get("slots"), data.get("steps")
    if not isinstance(name, str) or not name.strip() or not isinstance(template, str):
        raise ValueError("workflow needs a name and a template")
    if not isinstance(slots, list) or not isinstance(steps, list) or not steps:
        raise ValueError("workflow needs slots and at least one step")
    declared = {str(s.get("name")) for s in slots if isinstance(s, dict)}
    for i, step in enumerate(steps, start=1):
        if not isinstance(step, dict) or step.get("kind") not in KINDS:
            raise ValueError(f"step {i}: unknown kind")
        if not isinstance(step.get("descriptor"), dict):
            raise ValueError(f"step {i}: missing descriptor")
    used = set(re.findall(r"\{([nw]\d+)\}", template))
    if used - declared:
        raise ValueError(f"template uses undeclared slots: {', '.join(sorted(used - declared))}")
    return db.workflow_save(name.strip(), template, slots, steps, now)


def describe_slots(wf: WorkflowRecord) -> str:
    if not wf.slots:
        return "(no slots)"
    return ", ".join(f"{{{s['name']}}} {s['kind']} (e.g. {s['example']})" for s in wf.slots)
