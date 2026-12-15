from __future__ import annotations

from urllib.parse import urlsplit

from dex.types import RunResult, Step, StepKind

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"


def _describe(step: Step, detail: str) -> str:
    k = step.kind
    if k is StepKind.URL_OPEN:
        host = urlsplit(step.url).hostname or step.url
        ctx = f" [{step.context}]" if step.context else ""
        return f"opened {host}{ctx}"
    if k in (StepKind.PAGE_GOTO, StepKind.PAGE_CLICK):
        return detail if detail.startswith("clicked") else f"{detail or step.query}"
    if k is StepKind.PROC_KILL:
        return f"{'force-killed' if step.force else 'closed'} {step.name}"
    if k is StepKind.PROC_RESTART:
        return f"restarted {step.name}"
    if k is StepKind.AGENT_SEND:
        return f"sent to {step.agent}"
    if k is StepKind.AGENT_FOCUS:
        return f"focused {step.agent}"
    if k is StepKind.APP_OPEN:
        return f"opened {step.app}"
    return f"focused {step.app or step.name}"


def confirm_prompt(result: RunResult) -> str:
    for step in result.plan.steps:
        if step.kind is StepKind.URL_OPEN and step.needs_confirm:
            return f"Open web search for '{step.query or step.url}'? Enter = yes, Esc = cancel"
    return "Confirm? Enter = yes, Esc = cancel"


def format_result(result: RunResult) -> list[tuple[str, str]]:
    """Segments of (text, level) for the palette status line."""
    if result.needs_confirm and not result.ok:
        return [(confirm_prompt(result), WARN)]
    segs: list[tuple[str, str]] = []
    for err in result.plan.errors:
        segs.append((f"\u2717 {err}", FAIL))
    for step, res in zip(result.plan.steps, result.results, strict=False):
        if res.ok:
            segs.append((f"\u2713 {_describe(step, res.detail)}", OK))
        else:
            segs.append((f"\u2717 {res.detail or step.label()}", FAIL))
        if res.warning:
            segs.append((f"! {res.warning}", WARN))
    if not segs and result.ok:
        segs.append(("\u2713 done", OK))
    return segs
