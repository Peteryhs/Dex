from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from dex import discovery
from dex.adapters.base import (
    AgentAdapter,
    AppAdapter,
    BrowserAdapter,
    FileAdapter,
    ProcessAdapter,
    SystemAdapter,
    UiAdapter,
    WindowAction,
)
from dex.adapters.github_nav import resolve_github, resolve_project
from dex.adapters.null import NullFiles, NullSystem, NullUi
from dex.adapters.url_resolver import UrlResolver
from dex.config import Config
from dex.learning import Learner
from dex.nlp import ax_ranker
from dex.nlp.router import NOTHING_FOCUSED, Router, Session, active_from_step
from dex.nlp.web_navigation import github_url
from dex.storage.db import Database
from dex.types import (
    AxNode,
    Choice,
    Plan,
    Preview,
    RunResult,
    Step,
    StepKind,
    StepResult,
    TabInfo,
    WindowRef,
)
from dex.ui.format import preview_step
from dex.version import version_string
from dex.workflows.compile import WorkflowDraft, clean_name, compile_events
from dex.workflows.events import Recorder, RecorderError

if TYPE_CHECKING:
    from dex.nlp.embeddings import Embedder

POLL_INTERVAL_S = 0.25
FOCUS_RETRY_S = 0.5
RESUME_TTL_S = 300.0
MAX_CHOICE_OPTIONS = 5
WORKFLOW_MIN_COVERAGE = 0.8  # a replayed click must match most of the recorded name
MAX_PREVIEW_ALTERNATIVES = 5
UI_KINDS = {
    StepKind.UI_TYPE,
    StepKind.UI_KEYS,
    StepKind.UI_CLICK,
    StepKind.PAGE_CLICK,
    StepKind.WINDOW,
}


class _AmbiguousClick(Exception):
    """The user needs to specify which visible control to click."""


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


@dataclass
class _PendingRun:
    token: str
    plan: Plan
    index: int
    results: list[StepResult]
    options: list[str]
    expires: float
    before: TabInfo | None = None


@dataclass
class _Surface:
    """Where in-app input goes during one run: starts as the origin window."""

    win: WindowRef | None = None
    browser: bool = False
    changed: bool = False
    launched: bool = False
    app: str = ""


class DexEngine:
    def __init__(
        self,
        config: Config,
        db: Database,
        apps: AppAdapter,
        procs: ProcessAdapter,
        browser: BrowserAdapter,
        agents: Mapping[str, AgentAdapter],
        embedder: Embedder | None = None,
        system: SystemAdapter | None = None,
        files: FileAdapter | None = None,
        ui: UiAdapter | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.apps = apps
        self.procs = procs
        self.browser = browser
        self.agents = agents
        self.embedder = embedder
        self.system: SystemAdapter = system or NullSystem()
        self.files: FileAdapter = files or NullFiles()
        self.ui: UiAdapter = ui or NullUi()
        self.learner = Learner(db, config.learning)
        self.recorder = Recorder([])
        self.on_recording: Callable[[str, str], None] | None = None
        self.review_hook: Callable[[WorkflowDraft], bool] | None = None
        self._pending_run: _PendingRun | None = None
        self.on_input_start: Callable[[], None] | None = None
        self._surface = _Surface()
        self._origin: WindowRef | None = None
        self._ui_ahead = False
        self._input_started = False
        self._runtime_trace: list[dict[str, Any]] = []
        self._choice_context: tuple[TabInfo | None, list[str]] = (None, [])
        self.resolver = UrlResolver(config, db, embedder)
        self.router = Router(config, db, apps, self.resolver, embedder, self.files)
        self.router.clock = lambda: self.learner.clock()
        # Previews run on a worker. Router stores per-plan picks, origin and trace state.
        self._plan_lock = threading.Lock()
        self.session = Session()
        self.poll_interval_s = POLL_INTERVAL_S
        self._last_context: tuple[str | None, str | None] = (None, None)

    def plan(
        self,
        utterance: str,
        origin: WindowRef | None = None,
        picks: dict[str, str] | None = None,
    ) -> Plan:
        with self._plan_lock:
            self.db.validate_cache()
            return self.router.plan(utterance, self.session, origin, picks)

    def preview(self, utterance: str, origin: WindowRef | None = None) -> Preview:
        """Cheap, side-effect-free plan for the palette: no embedder, no DB writes, no log row,
        no app-index refresh. Weak-history queries return the best lexical candidate marked
        tentative."""
        with self._plan_lock:
            self.db.validate_cache()
            plan = self.router.plan(utterance, self.session, origin, None, preview=True)
        out = Preview(
            steps=[preview_step(s) for s in plan.steps],
            errors=list(plan.errors),
            needs_confirm=any(s.needs_confirm for s in plan.steps),
        )
        for index, step in enumerate(plan.steps):
            if len(step.alternatives) > 1:
                out.alternatives = (
                    step.alternatives if step.action == "discover"
                    else step.alternatives[:MAX_PREVIEW_ALTERNATIVES]
                )
                out.alt_clause = index
                out.alt_key = step.alt_key
                break
        return out

    async def run(
        self,
        utterance: str,
        dry_run: bool = False,
        confirm: bool = False,
        origin: WindowRef | None = None,
        picks: dict[str, str] | None = None,
        *,
        handsfree: bool = False,
    ) -> RunResult:
        start = time.perf_counter()
        started = self.learner.clock()
        plan = self.plan(utterance, origin, picks)
        self._origin = origin
        self._runtime_trace = []
        result = RunResult(plan=plan)
        if (
            plan.steps
            and not dry_run
            and self.recorder.active
            and any(s.kind not in (StepKind.REC_STOP, StepKind.REC_CANCEL) for s in plan.steps)
        ):
            plan.errors.append("finish or cancel the recording first")
        if plan.errors or not plan.steps:
            if not plan.errors:
                plan.errors.append("empty command")
            result.ok = False
        elif not dry_run and not confirm and any(s.github_project for s in plan.steps):
            # Confirm public repository name searches before running any earlier clause.
            result.needs_confirm = True
        elif handsfree and any(
            s.needs_confirm
            or s.kind in {
                StepKind.PROC_KILL,
                StepKind.PROC_CLOSE,
                StepKind.PROC_RESTART,
                StepKind.AGENT_SEND,
                StepKind.REC_START,
            }
            or (
                s.kind in (StepKind.UI_CLICK, StepKind.PAGE_CLICK)
                and re.search(
                    r"\b(delete|remove|send|submit|buy|pay|publish|confirm)\b", s.query, re.I
                )
            )
            or s.action in {"close", "lock"}
            or s.workflow_id
            or s.combo in {"enter", "ctrl+enter", "alt+f4", "ctrl+w", "delete", "shift+delete"}
            for s in plan.steps
        ):
            # Ask before *any* step. Confirming a chain must not replay its prefix.
            result.ok = False
            result.needs_confirm = True
        elif dry_run:
            result.results = [
                StepResult(True, "dry-run", "; ".join(s.warnings)) for s in plan.steps
            ]
            result.ok = True
            result.needs_confirm = any(s.needs_confirm for s in plan.steps)
        else:
            await self._execute(plan, result, confirm)
        result.ms = (time.perf_counter() - start) * 1000
        finished = self.learner.clock()
        plan.trace.extend(self._runtime_trace)
        plan_dict = plan.to_dict()
        trace = plan_dict.pop("trace", [])
        result.log_id = self.db.add_log(
            utterance,
            json.dumps(plan_dict),
            result.ok,
            result.ms,
            json.dumps([r.to_dict() for r in result.results]),
            json.dumps(trace, default=str),
        )
        if result.ok and not dry_run:
            self._touch_workflows(plan)
        if not dry_run and not result.needs_confirm and result.needs_choice is None:
            self.learner.after_run(
                result.log_id,
                plan.normalized,
                plan_dict.get("steps", []),
                [r.ok for r in result.results],
                result.ok,
                started,
                finished,
            )
            self.learner.attach_log(result.log_id)
        return result

    def handle_event(self, name: str, data: dict[str, Any]) -> None:
        """Events pushed by the browser extension (currently `tab.closed`)."""
        if name == "tab.closed":
            try:
                self.learner.on_tab_closed(int(data["tabId"]), float(data["aliveMs"]))
            except (KeyError, TypeError, ValueError):
                return

    def feedback(self, log_id: int | None, rating: str, note: str = "") -> int:
        """Rate a run (default: the most recent). Re-rating the same run replaces the row."""
        target = log_id or self.db.latest_log_id()
        if not target:
            raise ValueError("nothing to rate yet")
        row_id = self.db.save_feedback(target, rating, note, version_string())
        self.learner.on_rating(target, rating)
        return row_id

    async def _execute(self, plan: Plan, result: RunResult, confirm: bool, start: int = 0) -> None:
        ok = True
        if start == 0:
            self._input_started = False
            self._surface = self._initial_surface()
        for index in range(start, len(plan.steps)):
            step = plan.steps[index]
            self._ui_ahead = any(s.kind in UI_KINDS for s in plan.steps[index + 1 :])
            if step.kind is StepKind.URL_OPEN and step.needs_confirm and not confirm:
                result.needs_confirm = True
                ok = False
                break
            res = await self._step(step)
            result.results.append(res)
            if res.choice is not None:
                self._hold_for_choice(plan, result, index, res.choice)
                ok = False
                break
            if not res.ok:
                ok = False
                break
            self.session.active_target = active_from_step(step, self.session.active_target)
        result.ok = ok

    async def _step(self, step: Step) -> StepResult:
        warn = "; ".join(step.warnings)
        try:
            handler = {
                StepKind.APP_OPEN: self._app_open,
                StepKind.APP_FOCUS: self._app_focus,
                StepKind.URL_OPEN: self._url_open,
                StepKind.PAGE_GOTO: self._page_goto,
                StepKind.PAGE_CLICK: self._page_click,
                StepKind.PROC_KILL: self._proc_kill,
                StepKind.PROC_CLOSE: self._proc_close,
                StepKind.PROC_RESTART: self._proc_restart,
                StepKind.AGENT_OPEN: self._agent_open,
                StepKind.AGENT_FOCUS: self._agent_focus,
                StepKind.AGENT_SEND: self._agent_send,
                StepKind.SYSTEM: self._system,
                StepKind.UI_TYPE: self._ui_type,
                StepKind.UI_KEYS: self._ui_keys,
                StepKind.UI_CLICK: self._click,
                StepKind.WINDOW: self._window,
                StepKind.FILE_OPEN: self._file_open,
                StepKind.FILE_REVEAL: self._file_reveal,
                StepKind.FOLDER_OPEN: self._file_open,
                StepKind.REC_START: self._rec_start,
                StepKind.REC_STOP: self._rec_stop,
                StepKind.REC_CANCEL: self._rec_cancel,
            }[step.kind]
            res = await handler(step)
        except _AmbiguousClick:
            return StepResult(
                False, "Several matches. Specify a position or nearby text.", ambiguous_click=True
            )
        except Exception as exc:  # adapters are external; never crash the run loop
            return StepResult(False, f"{step.label()} failed: {exc}", warn)
        if warn:
            res.warning = "; ".join(w for w in (warn, res.warning) if w)
        return res

    # handlers
    async def _app_open(self, step: Step) -> StepResult:
        running = {n.casefold() for n in await asyncio.to_thread(self.apps.running_names)}
        process = self._app_process(step.app).removesuffix(".exe")
        if step.app.casefold() in running or process in running:
            if await asyncio.to_thread(self.apps.focus, step.app):
                await self._track_app(step.app, launched=False)
                return StepResult(True, f"{step.app} already running; focused")
        res = await asyncio.to_thread(self.apps.launch, step.app)
        if res.ok:
            await self._track_app(step.app, launched=True)
        return StepResult(res.ok, res.detail or f"launched {step.app}")

    async def _app_focus(self, step: Step) -> StepResult:
        if await asyncio.to_thread(self.apps.focus, step.app):
            await self._track_app(step.app, launched=False)
            return StepResult(True, f"focused {step.app}")
        return StepResult(False, f"{step.app} is not running")

    async def _url_open(self, step: Step) -> StepResult:
        if step.wf_error:
            return StepResult(False, step.wf_error)
        try:
            if step.github_project:
                slug = "-".join(step.github_project.split())
                step.github_repo = await asyncio.to_thread(resolve_project, slug)
                step.url = github_url(step.github_repo, step.github_target)
            if step.github_repo and not step.url:
                step.url = await asyncio.to_thread(
                    resolve_github, step.github_repo, step.github_target
                )
            if step.web_links and not self.browser.connected:
                return StepResult(False, "Connect the updated Dex extension to follow web links.")
            res = await self.browser.open_url(step.url, step.context, step.container_id)
            if res.ok and step.web_links:
                if res.tab_id is None:
                    return StepResult(False, "The browser didn't return a tab for this route.")
                for label in step.web_links:
                    step.url = await self.browser.follow_link(res.tab_id, step.url, label)
                res.detail = f"opened {step.url}"
        except ValueError as exc:
            return StepResult(False, str(exc))
        if res.ok:
            step.tentative = False
            if step.action == "discover":
                discovery.remember(self.db, step.url)
            self.session.last_tab_id = res.tab_id
            self.session.last_host = res.host or _host(step.url)
            self._last_context = (step.context, step.container_id)
            self.learner.register_tab(res.tab_id, step.to_dict())
            await self._track_browser()
        return StepResult(res.ok, res.detail or f"opened {step.url}", res.warning)

    async def _wait_for_node(
        self, query: str, timeout: float | None = None, *, direct_click: bool = False
    ) -> ax_ranker.Ranked | None:
        context = ax_ranker.is_contextual(query)

        async def snap() -> list[AxNode]:
            return await self.browser.snapshot(self.session.last_tab_id, context=context)

        return await self._settled(
            snap, query, timeout or self.config.browser.page_wait_s, direct_click=direct_click
        )

    async def _settled(
        self,
        snapshot: Callable[[], Awaitable[list[AxNode]]],
        query: str,
        timeout: float,
        min_coverage: float = 0.0,
        *,
        direct_click: bool = False,
    ) -> ax_ranker.Ranked | None:
        deadline = time.monotonic() + timeout
        last: ax_ranker.Ranked | None = None
        previous: list[AxNode] | None = None
        while True:
            nodes = await snapshot()
            # A stable snapshot also has a stable ranking. Do not repeat neural inference
            # on the same controls every 250 ms while waiting for a new one to appear.
            if previous == nodes:
                if last is not None or time.monotonic() >= deadline:
                    return last
                await asyncio.sleep(self.poll_interval_s)
                continue
            previous = list(nodes)
            if direct_click and ax_ranker.ambiguous_click(query, nodes):
                raise _AmbiguousClick
            hit = next(
                (
                    r
                    for r in ax_ranker.rank(query, nodes, self.embedder)
                    if r.accepted and r.coverage >= min_coverage
                ),
                None,
            )
            # A fuzzy match may also point at a label repeated in several rows.
            if (
                direct_click and hit is not None and not ax_ranker.is_contextual(query)
                and not ax_ranker.is_reference(query)
                and any(
                    n is not hit.node and n.in_viewport
                    and n.name.casefold() == hit.node.name.casefold()
                    for n in nodes
                )
            ):
                raise _AmbiguousClick
            if hit is not None and last is not None and hit.node == last.node:
                return hit
            last = hit
            if time.monotonic() >= deadline:
                return hit
            await asyncio.sleep(self.poll_interval_s)

    async def _page_goto(self, step: Step) -> StepResult:
        warning = ""
        if self.browser.connected:
            hit = await self._wait_for_node(step.query)
            if hit is not None:
                clicked = await self.browser.click(self.session.last_tab_id, hit.node.id)
                if clicked:
                    return StepResult(True, f"clicked '{hit.node.name}'")
                warning = "click failed; "
            else:
                warning = f"no link matching '{step.query}' on the page; "
        else:
            warning = "browser extension not connected; "
        if ax_ranker.is_contextual(step.query):
            return StepResult(
                False, f"couldn't find a unique match for '{step.query}'", warning.rstrip("; ")
            )
        cands = [c for c in self.resolver.resolve(step.query, step.fallback_host) if not c.novel]
        if not cands:
            return StepResult(False, f"couldn't find '{step.query}'", warning.rstrip("; "))
        url = cands[0].url
        context, container = self._last_context
        res = await self.browser.open_url(url, context, container)
        if res.ok:
            self.session.last_tab_id = res.tab_id
            self.session.last_host = res.host or _host(url)
        return StepResult(
            res.ok,
            f"opened {url} from history",
            warning + (res.warning or "falling back to history"),
        )

    async def _proc_kill(self, step: Step) -> StepResult:
        if step.pid:
            res = await asyncio.to_thread(self.procs.kill_pid, step.pid, step.force)
        else:
            res = await asyncio.to_thread(self.procs.kill, step.name, step.force)
        return StepResult(res.ok, res.detail or f"killed {step.name}")

    async def _proc_close(self, step: Step) -> StepResult:
        res = await asyncio.to_thread(self.procs.close, step.name)
        return StepResult(res.ok, res.detail or f"closed {step.name}")

    async def _proc_restart(self, step: Step) -> StepResult:
        if step.pid:
            res = await asyncio.to_thread(self.procs.restart_pid, step.pid)
        else:
            res = await asyncio.to_thread(self.procs.restart, step.name)
        return StepResult(res.ok, res.detail or f"restarted {step.name}")

    def _agent(self, name: str) -> AgentAdapter | None:
        return self.agents.get(name)

    async def _agent_open(self, step: Step) -> StepResult:
        agent = self._agent(step.agent)
        if agent is not None and await asyncio.to_thread(agent.focus):
            await self._track_agent(step.agent, launched=False)
            return StepResult(True, f"focused {step.agent}")
        cfg = self.config.agents.get(step.agent)
        if cfg is None or not cfg.app:
            return StepResult(False, f"{step.agent} has no window and no app configured")
        res = await asyncio.to_thread(self.apps.launch, cfg.app)
        if res.ok:
            await self._track_agent(step.agent, launched=True)
        return StepResult(res.ok, res.detail or f"launched {cfg.app}")

    async def _agent_focus(self, step: Step) -> StepResult:
        agent = self._agent(step.agent)
        if agent is None:
            return StepResult(False, f"agent '{step.agent}' is not available")
        if await asyncio.to_thread(agent.focus):
            await self._track_agent(step.agent, launched=False)
            return StepResult(True, f"focused {step.agent}")
        return StepResult(True, f"{step.agent} has no window to focus", "agent window not found")

    async def _agent_send(self, step: Step) -> StepResult:
        agent = self._agent(step.agent)
        if agent is None:
            return StepResult(False, f"agent '{step.agent}' is not available")
        res = await asyncio.to_thread(agent.send, step.payload)
        return StepResult(res.ok, res.detail or f"sent to {step.agent}")

    async def _system(self, step: Step) -> StepResult:
        sysa = self.system
        if step.action in ("time", "date"):
            fmt = "%H:%M" if step.action == "time" else "%A, %B %d, %Y"
            return StepResult(True, time.strftime(fmt))
        if step.action in (
            "lock", "mute_toggle", "volume_get", "brightness_get", "battery",
            "memory", "cpu", "uptime", "system_status",
        ):
            res = await asyncio.to_thread(getattr(sysa, step.action))
        elif step.action in ("volume_set", "volume_step", "brightness_set", "brightness_step"):
            res = await asyncio.to_thread(getattr(sysa, step.action), step.value)
        elif step.action in ("mute", "unmute"):
            res = await asyncio.to_thread(sysa.mute_set, step.action == "mute")
        elif step.action == "storage":
            res = await asyncio.to_thread(sysa.storage, step.name or None)
        elif step.action == "media" and step.name in ("play_pause", "next", "previous"):
            key: Literal["play_pause", "next", "previous"] = step.name  # type: ignore[assignment]
            res = await asyncio.to_thread(sysa.media, key)
        else:
            return StepResult(False, f"unknown system action {step.action}")
        return StepResult(res.ok, res.detail or step.label(), previous_level=res.previous_level)

    async def _file_open(self, step: Step) -> StepResult:
        res = await asyncio.to_thread(self.files.open, step.path)
        return StepResult(res.ok, res.detail or f"opened {step.path}")

    async def _file_reveal(self, step: Step) -> StepResult:
        res = await asyncio.to_thread(self.files.reveal, step.path)
        return StepResult(res.ok, res.detail or f"revealed {step.path}")

    # ---- in-app input
    def _initial_surface(self) -> _Surface:
        if self._origin is not None:
            browser = self._is_browser_window(self._origin)
            if browser:
                # The user may have switched tabs since the previous command.
                self.session.last_tab_id = None
            return _Surface(win=self._origin, browser=browser)
        if self.session.last_host:
            return _Surface(browser=True)
        return _Surface()

    def _browser_process(self) -> str:
        app = self.config.browser_app()
        return (app.process if app and app.process else self.config.browser.name).lower()

    def _is_browser_window(self, win: WindowRef) -> bool:
        return win.process.lower().removesuffix(".exe") == self._browser_process()

    def _app_process(self, app: str) -> str:
        key = " ".join(app.lower().split())
        for name, cfg in self.config.apps.items():
            if key in {" ".join(a.lower().split()) for a in (name, *cfg.aliases)} and cfg.process:
                return cfg.process.lower()
        return key

    async def _track_app(self, app: str, launched: bool) -> None:
        if not self._ui_ahead or not self.config.input.enabled:
            self._surface = _Surface(changed=True, launched=launched, app=app)
            return
        wait = self.config.input.window_wait_s if launched else 2.0
        process = self._app_process(app)
        win = await asyncio.to_thread(self.ui.wait_window, process, app, wait)
        is_browser = process == self._browser_process()
        self._surface = _Surface(win, is_browser, True, launched, app)

    async def _track_agent(self, agent: str, launched: bool) -> None:
        cfg = self.config.agents.get(agent)
        title = (cfg.window if cfg and cfg.window else agent) or agent
        if not self._ui_ahead or not self.config.input.enabled:
            self._surface = _Surface(changed=True, launched=launched, app=agent)
            return
        wait = self.config.input.window_wait_s if launched else 2.0
        win = await asyncio.to_thread(self.ui.wait_window, "", title, wait)
        self._surface = _Surface(win, False, True, launched, agent)

    async def _track_browser(self) -> None:
        if not self._ui_ahead or not self.config.input.enabled:
            self._surface = _Surface(browser=True, changed=True)
            return
        win = await asyncio.to_thread(
            self.ui.wait_window, self._browser_process(), "", self.config.input.window_wait_s
        )
        self._surface = _Surface(win, True, True, False, self.config.browser.name)

    async def _ready_surface(self, step: Step) -> tuple[WindowRef | None, str]:
        """The window input should go to, verified to be in the foreground."""
        if not self.config.input.enabled:
            return None, "in-app input is disabled in dex.toml"
        surface = self._surface
        win = surface.win
        if win is None and surface.browser:
            win = await asyncio.to_thread(self.ui.wait_window, self._browser_process(), "", 1.0)
            surface.win = win
        if win is None:
            return None, NOTHING_FOCUSED
        if await asyncio.to_thread(self.ui.is_elevated, win):
            return None, f"{win.title} is running as administrator; Dex can't send input to it"
        if not self._input_started:
            self._input_started = True
            if self.on_input_start is not None:
                self.on_input_start()
        if not await self._foreground(win):
            return None, f"couldn't bring {win.title} to the front"
        self._runtime_trace.append(
            {"runtime": "input", "step": step.label(), "surface": win.process, "title": win.title}
        )
        return win, ""

    async def _foreground(self, win: WindowRef) -> bool:
        deadline = time.monotonic() + FOCUS_RETRY_S
        while True:
            focused = await asyncio.to_thread(self.ui.focus, win)
            current = await asyncio.to_thread(self.ui.foreground)
            if focused and (current is None or current.hwnd == win.hwnd):
                return True
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(self.poll_interval_s)

    async def _ui_type(self, step: Step) -> StepResult:
        win, err = await self._ready_surface(step)
        if win is None:
            return StepResult(False, err)
        warning = ""
        surface = self._surface
        if surface.changed:
            wait = self.config.input.type_ready_s if surface.launched else 1.0
            if not await asyncio.to_thread(self.ui.ready_for_text, win, wait):
                who = surface.app or win.title
                warning = f"typed before {who} reported a focused text field"
        res = await asyncio.to_thread(self.ui.type_text, step.payload)
        return StepResult(res.ok, res.detail or f"typed into {win.title}", warning)

    async def _ui_keys(self, step: Step) -> StepResult:
        win, err = await self._ready_surface(step)
        if win is None:
            return StepResult(False, err)
        res = await asyncio.to_thread(self.ui.send_keys, step.combo)
        return StepResult(res.ok, res.detail or f"pressed {step.combo}")

    async def _click(self, step: Step) -> StepResult:
        surface = self._surface
        page_first = self.browser.connected and (
            step.kind is StepKind.PAGE_CLICK or surface.browser
        )
        if page_first:
            if not self.config.input.enabled:
                return StepResult(False, "in-app input is disabled in dex.toml")
            hit = await self._wait_for_node(step.query, direct_click=True)
            if hit is not None:
                clicked = await self.browser.click(self.session.last_tab_id, hit.node.id)
                if clicked:
                    return StepResult(True, f"clicked '{hit.node.name}'")
                return StepResult(False, f"couldn't click '{hit.node.name}' (it changed)")
            if ax_ranker.is_reference(step.query) or ax_ranker.is_contextual(step.query):
                return StepResult(False, f"no unique page element matching '{step.query}'")
        win, err = await self._ready_surface(step)
        if win is None:
            if page_first or step.kind is StepKind.PAGE_CLICK:
                return StepResult(False, f"no element matching '{step.query}'")
            return StepResult(False, err)

        async def snap() -> list[AxNode]:
            return await asyncio.to_thread(self.ui.snapshot, win)

        ui_hit = await self._settled(
            snap, step.query, self.config.input.click_wait_s, direct_click=True
        )
        if ui_hit is None:
            return StepResult(False, f"no element matching '{step.query}' in {win.title}")
        ok = await asyncio.to_thread(self.ui.click, win, ui_hit.node.id)
        if not ok:
            return StepResult(False, f"couldn't click '{ui_hit.node.name}' (it changed)")
        return StepResult(True, f"clicked '{ui_hit.node.name}'")

    async def _window(self, step: Step) -> StepResult:
        if not self.config.input.enabled:
            return StepResult(False, "in-app input is disabled in dex.toml")
        win: WindowRef | None
        if step.name:
            win = await asyncio.to_thread(
                self.ui.wait_window, self._app_process(step.name), step.name, 2.0
            )
            if win is None:
                return StepResult(False, f"no window found for {step.name}")
        else:
            win = self._surface.win
            if win is None and self._surface.browser:
                win = await asyncio.to_thread(self.ui.wait_window, self._browser_process(), "", 1.0)
            if win is None:
                return StepResult(False, NOTHING_FOCUSED)
        if await asyncio.to_thread(self.ui.is_elevated, win):
            return StepResult(
                False, f"{win.title} is running as administrator; Dex can't control it"
            )
        action: WindowAction = step.action  # type: ignore[assignment]
        res = await asyncio.to_thread(self.ui.window_op, win, action)
        self._runtime_trace.append(
            {"runtime": "window", "step": step.label(), "surface": win.process, "title": win.title}
        )
        return StepResult(res.ok, res.detail or f"{step.action} {win.title}")

    # ---- workflows: recording
    def _notify_recording(self, state: str, name: str) -> None:
        if self.on_recording is not None:
            self.on_recording(state, name)

    async def _rec_start(self, step: Step) -> StepResult:
        try:
            await self.recorder.start(step.name)
        except RecorderError as exc:
            return StepResult(False, str(exc))
        self._notify_recording("start", step.name)
        return StepResult(
            True, f"recording '{step.name}': do it once in the browser, then say 'stop recording'"
        )

    async def finish_recording(self) -> WorkflowDraft | None:
        """Stop the recorder and compile what it saw (None when nothing was recording)."""
        if not self.recorder.active:
            return None
        name = self.recorder.name
        events = await self.recorder.stop()
        self._notify_recording("stop", name)
        return compile_events(" ".join(clean_name(name)) or name, events)

    def save_workflow(self, draft: WorkflowDraft) -> int:
        record = draft.to_record()
        return self.db.workflow_save(
            draft.name, draft.template, record["slots"], record["steps"], self.learner.clock()
        )

    async def _rec_stop(self, step: Step) -> StepResult:
        if not self.recorder.active:
            return StepResult(False, "nothing is being recorded")
        draft = await self.finish_recording()
        assert draft is not None
        if not draft.steps:
            return StepResult(False, "Nothing was recorded")
        if self.review_hook is not None and self.review_hook(draft):
            return StepResult(True, f"review workflow '{draft.name}' in the palette")
        self.save_workflow(draft)
        return StepResult(
            True,
            f"saved workflow '{draft.name}' ({len(draft.steps)} steps)",
            "; ".join(draft.warnings),
        )

    async def _rec_cancel(self, step: Step) -> StepResult:
        if not self.recorder.active:
            return StepResult(False, "nothing is being recorded")
        name = self.recorder.name
        await self.recorder.stop()
        self._notify_recording("stop", name)
        return StepResult(True, f"discarded the recording '{name}'")

    # ---- workflows: replay
    def _touch_workflows(self, plan: Plan) -> None:
        for wid in {s.workflow_id for s in plan.steps if s.workflow_id}:
            self.db.workflow_touch(wid, self.learner.clock())

    async def _page_click(self, step: Step) -> StepResult:
        if step.workflow_id:
            return await self._wf_click(step)
        return await self._click(step)

    @staticmethod
    def _same_page(a: TabInfo | None, b: TabInfo | None) -> bool:
        if a is None or b is None:
            return True
        return a.id == b.id and a.url.split("#")[0] == b.url.split("#")[0]

    async def _await_nav(self, before: TabInfo | None, name: str) -> str:
        """After a click that should navigate: wait for the URL to change or a new tab to take
        over. Returns a warning when nothing happened."""
        if before is None:
            return ""
        deadline = time.monotonic() + self.config.browser.page_wait_s
        while True:
            now = await self.browser.tab_info(None)
            if now is not None and not self._same_page(before, now):
                self.session.last_tab_id = now.id
                self.session.last_host = _host(now.url) or self.session.last_host
                return ""
            if time.monotonic() >= deadline:
                return f"page did not change after clicking '{name}'"
            await asyncio.sleep(self.poll_interval_s)

    def _click_options(self, query: str, nodes: list[AxNode]) -> list[str]:
        ranked = ax_ranker.rank(query, nodes, None)
        names: list[str] = []
        for pool in ([r for r in ranked if r.digit_ok], ranked):
            for r in sorted(pool, key=lambda r: (-r.lexical, -r.coverage)):
                if r.node.name and r.node.name not in names:
                    names.append(r.node.name)
            if names:
                break
        return names[:MAX_CHOICE_OPTIONS]

    async def _wf_click(self, step: Step) -> StepResult:
        if step.wf_error:
            return StepResult(False, step.wf_error)
        if not self.browser.connected:
            return StepResult(False, "browser extension not connected")
        before = await self.browser.tab_info(self.session.last_tab_id) if step.expect_nav else None
        seen: list[AxNode] = []

        async def snap() -> list[AxNode]:
            nodes = await self.browser.snapshot(self.session.last_tab_id)
            seen[:] = nodes
            return nodes

        hit = await self._settled(
            snap, step.query, self.config.browser.page_wait_s, WORKFLOW_MIN_COVERAGE
        )
        if hit is None:
            options = self._click_options(step.query, seen)
            prompt = f"Which one is '{step.query}'?"
            choice = Choice(step.workflow_id, step.wf_step, step.slot_key, prompt, options)
            if not options:
                return StepResult(False, f"no element matching '{step.query}'")
            self._choice_context = (before, options)
            return StepResult(False, prompt, choice=choice)
        if not await self.browser.click(self.session.last_tab_id, hit.node.id):
            return StepResult(False, f"couldn't click '{hit.node.name}'")
        warning = await self._await_nav(before, hit.node.name) if step.expect_nav else ""
        return StepResult(True, f"clicked '{hit.node.name}'", warning)

    def _hold_for_choice(self, plan: Plan, result: RunResult, index: int, choice: Choice) -> None:
        before, options = self._choice_context
        token = uuid.uuid4().hex
        choice.resume_token = token
        result.needs_choice = choice
        self._pending_run = _PendingRun(
            token, plan, index, list(result.results), options,
            self.learner.clock() + RESUME_TTL_S, before,
        )  # fmt: skip

    async def resume(self, token: str, option_index: int) -> RunResult:
        """Continue a workflow that stopped to ask which element to click."""
        pending = self._pending_run
        if pending is None or pending.token != token:
            return self._resume_error("that question is no longer pending")
        self._pending_run = None
        if self.learner.clock() > pending.expires:
            return self._resume_error("that question expired; run the workflow again")
        plan = pending.plan
        if not 0 <= option_index < len(pending.options):
            return RunResult(plan=plan, results=pending.results, ok=False)
        name = pending.options[option_index]
        step = plan.steps[pending.index]
        nodes = await self.browser.snapshot(self.session.last_tab_id)
        node = next((n for n in nodes if n.name == name), None)
        results = pending.results[:-1]
        if node is None or not await self.browser.click(self.session.last_tab_id, node.id):
            results.append(StepResult(False, f"couldn't click '{name}' (the page changed)"))
            return RunResult(plan=plan, results=results, ok=False)
        warning = await self._await_nav(pending.before, name) if step.expect_nav else ""
        results.append(StepResult(True, f"clicked '{name}'", warning))
        self.db.override_set(step.workflow_id, step.wf_step, step.slot_key, name)
        where = f"workflow {step.workflow_id} step {step.wf_step + 1} [{step.slot_key}]"
        self.db.log_learn(
            "override", where, "workflow", name, 0.0, 1.0,
            "chosen when the workflow asked", None, self.learner.clock(),
        )  # fmt: skip
        result = RunResult(plan=plan, results=results)
        await self._execute(plan, result, True, start=pending.index + 1)
        if result.needs_choice is None:
            result.ok = result.ok and all(r.ok for r in result.results)
        if result.ok:
            self._touch_workflows(plan)
        plan_dict = plan.to_dict()
        trace = plan_dict.pop("trace", [])
        result.log_id = self.db.add_log(
            plan.utterance, json.dumps(plan_dict), result.ok, 0.0,
            json.dumps([r.to_dict() for r in result.results]), json.dumps(trace, default=str),
        )  # fmt: skip
        return result

    @staticmethod
    def _resume_error(message: str) -> RunResult:
        return RunResult(plan=Plan("", "", errors=[message]), ok=False)
