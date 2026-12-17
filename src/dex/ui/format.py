from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dex.labels import friendly_path, short, url_text
from dex.types import Preview, PreviewStep, RunResult, Step, StepKind

OK, WARN, FAIL, INFO = "ok", "warn", "fail", "info"


_KEY_NAMES = {
    "pagedown": "Page Down", "pageup": "Page Up", "esc": "Esc", "enter": "Enter",
    "backspace": "Backspace", "delete": "Delete", "tab": "Tab", "space": "Space",
    "home": "Home", "end": "End", "insert": "Insert", "left": "Left", "right": "Right",
    "up": "Up", "down": "Down", "ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Win",
}  # fmt: skip
_MEDIA = {"play_pause": "play/pause", "next": "next track", "previous": "previous track"}


def format_combo(combo: str) -> str:
    out = []
    for part in combo.split("+"):
        if part in _KEY_NAMES:
            out.append(_KEY_NAMES[part])
        elif part.startswith("f") and part[1:].isdigit():
            out.append(part.upper())
        else:
            out.append(part.upper() if len(part) == 1 else part.capitalize())
    return "+".join(out)


def describe(step: Step) -> str:
    """Short human text for a planned step (preview, status line, `dex run`)."""
    k = step.kind
    if step.wf_error:
        return step.wf_error
    if k is StepKind.REC_START:
        return f'record workflow "{step.name}"'
    if k is StepKind.REC_STOP:
        return "finish recording"
    if k is StepKind.REC_CANCEL:
        return "cancel recording"
    if k is StepKind.URL_OPEN:
        if step.action == "discover":
            return f"open {step.name} · {urlsplit(step.url).hostname}"
        if step.github_repo or step.github_project:
            project = step.github_repo or step.github_project
            target = step.github_target.removeprefix("file:")
            suffix = f" › {target}" if target else ""
            return f"open GitHub › {project}{suffix}"
        if step.web_links:
            return "open " + " › ".join([url_text(step.url), *step.web_links])
        if step.query:
            return f'search the web for "{step.query}"'
        ctx = f" [{step.context}]" if step.context else ""
        return f"open {url_text(step.url)}{ctx}"
    if k is StepKind.APP_OPEN:
        return f"open {step.app or step.name}"
    if k is StepKind.APP_FOCUS:
        return f"focus {step.app or step.name}"
    if k is StepKind.PAGE_GOTO:
        return f'go to "{step.query}"'
    if k in (StepKind.PAGE_CLICK, StepKind.UI_CLICK):
        return f'click "{step.query}"'
    if k is StepKind.PROC_KILL:
        return f"{'force kill' if step.force else 'kill'} {step.name}"
    if k is StepKind.PROC_CLOSE:
        return f"close {step.name}"
    if k is StepKind.PROC_RESTART:
        return f"restart {step.name}"
    if k is StepKind.AGENT_OPEN:
        return f"open {step.agent}"
    if k is StepKind.AGENT_FOCUS:
        return f"focus {step.agent}"
    if k is StepKind.AGENT_SEND:
        return f'tell {step.agent}: "{short(step.payload, 60)}"'
    if k is StepKind.FILE_OPEN:
        return f"open {Path(step.path).name} ({friendly_path(str(Path(step.path).parent))})"
    if k is StepKind.FILE_REVEAL:
        name = Path(step.path).name
        return f"show {name} in its folder ({friendly_path(str(Path(step.path).parent))})"
    if k is StepKind.FOLDER_OPEN:
        return f"open folder {Path(step.path).name or step.path}"
    if k is StepKind.UI_TYPE:
        return f'type "{short(step.payload, 40)}"'
    if k is StepKind.UI_KEYS:
        return f"press {format_combo(step.combo)}"
    if k is StepKind.WINDOW:
        target = step.name or "this window"
        if step.action.startswith("snap_"):
            return f"snap {target} {step.action[5:]}"
        return f"{step.action} {target}"
    if k is StepKind.SYSTEM:
        if step.action == "lock":
            return "lock the screen"
        if step.action == "storage":
            return "check storage" + (f" on {step.name}:" if step.name else "")
        if step.action in ("battery", "memory", "cpu", "uptime", "system_status", "time", "date"):
            label = "CPU" if step.action == "cpu" else step.action.replace("_", " ")
            return f"check {label}"
        if step.action in ("mute", "unmute"):
            return step.action
        if step.action.startswith(("volume_", "brightness_")):
            level, _, op = step.action.partition("_")
            if op == "get":
                return f"check {level}"
            if op == "set":
                return f"{level} {step.value}%"
            if op == "step":
                direction = "up" if step.value >= 0 else "down"
                return f"{level} {direction} {abs(step.value)}%"
        if step.action == "mute_toggle":
            return "toggle mute"
        if step.action == "media":
            return _MEDIA.get(step.name, step.name)
    return step.label()


def step_from_dict(raw: dict[str, Any]) -> Step:
    """Rebuild a Step from `Step.to_dict()` (used to describe results from the daemon)."""
    names = {f for f in Step.__dataclass_fields__ if f not in ("kind", "alternatives")}
    kwargs = {k: v for k, v in raw.items() if k in names}
    return Step(StepKind(raw["kind"]), **kwargs)


def preview_step(step: Step) -> PreviewStep:
    return PreviewStep(describe(step), step.kind.value, step.tentative, "; ".join(step.warnings))


def preview_segments(preview: Preview) -> list[tuple[str, str]]:
    """Preview row: steps joined with ' > ', tentative steps marked with '?'."""
    segs: list[tuple[str, str]] = []
    for i, st in enumerate(preview.steps):
        text = st.text + ("?" if st.tentative else "")
        segs.append(((" \u203a " if i else "") + text, "text"))
    for err in preview.errors:
        segs.append((("  " if segs else "") + err, FAIL))
    if preview.needs_confirm and not preview.errors:
        verb = "look up on GitHub" if any(
            s.text.startswith("open GitHub ›") and s.tentative for s in preview.steps
        ) else "search the web"
        segs.append((f"  · Enter twice to {verb}", INFO))
    return segs


def _describe(step: Step, detail: str) -> str:
    k = step.kind
    if k is StepKind.URL_OPEN:
        if step.action == "discover":
            return f"opened {step.name}"
        if step.action == "navigate":
            return "opened " + url_text(step.url, 100)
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
    if k is StepKind.APP_FOCUS:
        return f"focused {step.app or step.name}"
    return detail or describe(step)


def confirm_prompt(result: RunResult) -> str:
    for step in result.plan.steps:
        if step.github_project and step.needs_confirm:
            return f"Look up ‘{step.github_project}’ on public GitHub? Enter = yes, Esc = cancel"
        if step.kind is StepKind.URL_OPEN and step.needs_confirm:
            return f"Open web search for '{step.query or step.url}'? Enter = yes, Esc = cancel"
    if result.plan.steps:
        summary = short(" → ".join(describe(s) for s in result.plan.steps), 100)
        return f"{summary}? Enter = yes, Esc = cancel"
    return "Confirm? Enter = yes, Esc = cancel"


def format_result(result: RunResult) -> list[tuple[str, str]]:
    """Segments of (text, level) for the palette status line."""
    if result.needs_confirm and not result.ok:
        return [(confirm_prompt(result), WARN)]
    segs: list[tuple[str, str]] = []
    for err in result.plan.errors:
        segs.append((f"\u2717 {err}", FAIL))
    for step, res in zip(result.plan.steps, result.results, strict=False):
        if (
            res.ok
            and step.kind is StepKind.SYSTEM
            and step.action == "system_status"
            and "\n" in res.detail
        ):
            segs.append((res.detail, "metrics"))
        elif res.ok:
            segs.append((f"\u2713 {_describe(step, res.detail)}", OK))
        else:
            segs.append((f"\u2717 {res.detail or step.label()}", FAIL))
        if res.warning:
            segs.append((f"! {res.warning}", WARN))
    if not segs and result.ok:
        segs.append(("\u2713 done", OK))
    return segs
