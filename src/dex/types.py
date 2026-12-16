from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import Enum, StrEnum
from typing import Any


class Intent(StrEnum):
    OPEN = "open"
    GOTO = "goto"
    FOCUS = "focus"
    CLOSE = "close"
    KILL = "kill"
    RESTART = "restart"
    TELL = "tell"
    CLICK = "click"
    SEARCH = "search"
    REVEAL = "reveal"
    TYPE = "type"
    KEYS = "keys"
    WINDOW = "window"
    SYSTEM = "system"
    WORKFLOW = "workflow"
    REC = "rec"


class StepKind(StrEnum):
    APP_OPEN = "app_open"
    APP_FOCUS = "app_focus"
    URL_OPEN = "url_open"
    PAGE_GOTO = "page_goto"
    PAGE_CLICK = "page_click"
    PROC_KILL = "proc_kill"
    PROC_CLOSE = "proc_close"
    PROC_RESTART = "proc_restart"
    AGENT_OPEN = "agent_open"
    AGENT_FOCUS = "agent_focus"
    AGENT_SEND = "agent_send"
    FILE_OPEN = "file_open"
    FILE_REVEAL = "file_reveal"
    FOLDER_OPEN = "folder_open"
    UI_TYPE = "ui_type"
    UI_KEYS = "ui_keys"
    UI_CLICK = "ui_click"
    WINDOW = "window"
    SYSTEM = "system"
    REC_START = "rec_start"
    REC_STOP = "rec_stop"
    REC_CANCEL = "rec_cancel"


def _plain(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


class _Dictable:
    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = _plain(self)
        return result


@dataclass
class UrlCandidate(_Dictable):
    url: str
    title: str = ""
    score: float = 0.0
    source: str = ""
    context: str | None = None
    novel: bool = False
    needs_confirm: bool = False
    coverage: float = 1.0
    title_coverage: float = 0.0
    note: str = ""


@dataclass
class WindowRef(_Dictable):
    hwnd: int
    pid: int
    process: str = ""
    title: str = ""


@dataclass
class FileHit(_Dictable):
    path: str
    name: str
    score: float = 0.0
    mtime: float = 0.0


@dataclass
class AxNode(_Dictable):
    id: str
    name: str
    role: str = ""
    in_viewport: bool = True
    index: int = 0
    context: str = ""


@dataclass
class ProcInfo(_Dictable):
    pid: int
    name: str
    exe: str = ""


@dataclass
class AppInfo(_Dictable):
    name: str
    app_id: str = ""
    source: str = ""


@dataclass
class ProcResult(_Dictable):
    ok: bool
    detail: str = ""
    killed: int = 0
    previous_level: int | None = None


@dataclass
class TabInfo(_Dictable):
    id: int
    url: str = ""
    title: str = ""


@dataclass
class OpenResult(_Dictable):
    ok: bool
    tab_id: int | None = None
    host: str = ""
    detail: str = ""
    warning: str = ""


@dataclass
class AgentResult(_Dictable):
    ok: bool
    detail: str = ""


@dataclass
class Alternative(_Dictable):
    """One option for an ambiguous target; the default pick comes first with chosen=True."""

    kind: str  # "app" | "url" | "file"
    value: str  # app name, URL or path
    label: str = ""
    detail: str = ""
    chosen: bool = False
    remembered: bool = False
    strength: float = 0.0

    @property
    def pick(self) -> str:
        return f"{self.kind}:{self.value}"


@dataclass
class Step(_Dictable):
    kind: StepKind
    app: str = ""
    name: str = ""
    url: str = ""
    context: str | None = None
    container_id: str | None = None
    novel: bool = False
    needs_confirm: bool = False
    query: str = ""
    fallback_host: str = ""
    force: bool = False
    agent: str = ""
    payload: str = ""
    action: str = ""
    value: int = 0
    path: str = ""
    combo: str = ""
    pid: int = 0
    tentative: bool = False
    alt_key: str = ""
    pick_value: str = ""
    default_value: str = ""
    expect_nav: bool = False
    workflow_id: int = 0
    wf_step: int = 0
    slot_key: str = ""
    wf_error: str = ""
    github_repo: str = ""
    github_project: str = ""
    github_target: str = ""
    web_links: list[str] = field(default_factory=list)
    alternatives: list[Alternative] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def label(self) -> str:
        target = (
            self.url
            or self.github_repo
            or self.github_project
            or self.path
            or self.app
            or self.name
            or self.agent
            or self.query
            or self.combo
            or self.payload
        )
        if self.kind is StepKind.WINDOW:
            return f"window({self.action}{', ' + self.name if self.name else ''})"
        if self.kind is StepKind.SYSTEM:
            arg = self.name or (str(self.value) if self.action.endswith(("_set", "_step")) else "")
            return f"system({self.action}{', ' + arg if arg else ''})"
        flag = ", force" if self.kind is StepKind.PROC_KILL and self.force else ""
        return f"{self.kind.value}({target}{flag})"


@dataclass
class Plan(_Dictable):
    utterance: str
    normalized: str
    steps: list[Step] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and bool(self.steps)


@dataclass
class Choice(_Dictable):
    """A workflow click found nothing it trusts: the user picks, the run resumes."""

    workflow_id: int
    wf_step: int
    slot_key: str
    prompt: str
    options: list[str] = field(default_factory=list)
    resume_token: str = ""


@dataclass
class StepResult(_Dictable):
    ok: bool
    detail: str = ""
    warning: str = ""
    choice: Choice | None = None
    previous_level: int | None = None
    ambiguous_click: bool = False


@dataclass
class RunResult(_Dictable):
    plan: Plan
    results: list[StepResult] = field(default_factory=list)
    ok: bool = False
    ms: float = 0.0
    needs_confirm: bool = False
    log_id: int = 0
    needs_choice: Choice | None = None


@dataclass
class PreviewStep(_Dictable):
    text: str
    kind: str
    tentative: bool = False
    warning: str = ""


@dataclass
class Preview(_Dictable):
    steps: list[PreviewStep] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    alternatives: list[Alternative] = field(default_factory=list)
    alt_clause: int | None = None
    needs_confirm: bool = False
    alt_key: str = ""
