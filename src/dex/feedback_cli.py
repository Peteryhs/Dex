from __future__ import annotations

import json
import re
import sqlite3
import time
from typing import Any

_SINCE = re.compile(r"^(\d+)\s*([dhm])$")
_UNITS = {"d": 86400, "h": 3600, "m": 60}


def parse_since(text: str, now: float | None = None) -> float:
    m = _SINCE.match(text.strip().lower())
    if m is None:
        raise ValueError(f"--since expects something like 7d, 12h or 30m, not {text!r}")
    return (now if now is not None else time.time()) - int(m.group(1)) * _UNITS[m.group(2)]


def _stamp(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def _load(text: str | None, default: Any) -> Any:
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "log_id": row["log_id"],
        "ts": row["ts"],
        "time": _stamp(row["ts"]),
        "rating": row["rating"],
        "note": row["note"],
        "utterance": row["utterance"],
        "normalized": row["normalized"],
        "version": row["version"],
        "plan": _load(row["plan_json"], {}),
        "results": _load(row["results_json"], []),
        "trace": _load(row["trace_json"], []),
    }


def format_list(rows: list[sqlite3.Row]) -> str:
    if not rows:
        return "no feedback saved"
    lines = []
    for r in rows:
        note = f"  -- {r['note']}" if r["note"] else ""
        lines.append(f"#{r['id']:<4} {r['rating']:<4} {_stamp(r['ts'])}  {r['utterance']}{note}")
    return "\n".join(lines)


def _step_label(step: dict[str, Any]) -> str:
    target = (
        step.get("url") or step.get("path") or step.get("app") or step.get("name")
        or step.get("agent") or step.get("query") or ""
    )  # fmt: skip
    extra = ""
    if step.get("kind") == "agent_send":
        extra = f" payload={step.get('payload', '')!r}"
    if step.get("kind") == "system":
        extra = f" {step.get('action', '')} {step.get('value', '')}".rstrip()
    return f"`{step.get('kind')}({target})`{extra}"


def export_markdown(
    rows: list[sqlite3.Row], signals: dict[int, list[dict[str, Any]]] | None = None
) -> str:
    out = ["# Dex feedback export", "", f"{len(rows)} entr{'y' if len(rows) == 1 else 'ies'}", ""]
    for r in rows:
        d = row_to_dict(r)
        out += [
            f"## #{d['id']} - {d['rating']} - {d['time']}",
            "",
            f"- utterance: `{d['utterance']}`",
            f"- normalized: `{d['normalized']}`",
            f"- note: {d['note'] or '(none)'}",
            f"- version: {d['version']}",
            f"- run id: {d['log_id']}",
            "",
            "### Plan",
            "",
        ]
        plan = d["plan"] if isinstance(d["plan"], dict) else {}
        steps = plan.get("steps", [])
        for i, step in enumerate(steps, start=1):
            out.append(f"{i}. {_step_label(step)}")
            for w in step.get("warnings", []):
                out.append(f"   - warning: {w}")
        for err in plan.get("errors", []):
            out.append(f"- error: {err}")
        if not steps and not plan.get("errors"):
            out.append("(no steps)")
        out += ["", "### Results", ""]
        results = d["results"] if isinstance(d["results"], list) else []
        for i, res in enumerate(results, start=1):
            state = "ok" if res.get("ok") else "FAILED"
            line = f"{i}. {state}: {res.get('detail', '')}"
            if res.get("warning"):
                line += f" (warning: {res['warning']})"
            out.append(line)
        if not results:
            out.append("(nothing executed)")
        attached = (signals or {}).get(d["log_id"], [])
        if attached:
            out += ["", "### Signals", ""]
            for sig in attached:
                out.append(f"- {sig['kind']}: `{json.dumps(sig['data'], sort_keys=True)}`")
        out += ["", "### Trace", "", "```json", json.dumps(d["trace"], indent=2), "```", ""]
    return "\n".join(out)
