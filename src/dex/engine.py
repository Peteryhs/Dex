from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

from dex.adapters.base import (
    AgentAdapter,
    AppAdapter,
    BrowserAdapter,
    FileAdapter,
    ProcessAdapter,
    SystemAdapter,
)
from dex.adapters.null import NullFiles, NullSystem
from dex.adapters.url_resolver import UrlResolver
from dex.config import Config
from dex.nlp import ax_ranker
from dex.nlp.router import Router, Session, active_from_step
from dex.storage.db import Database
from dex.types import Plan, RunResult, Step, StepKind, StepResult
from dex.version import version_string

if TYPE_CHECKING:
    from dex.nlp.embeddings import Embedder

POLL_INTERVAL_S = 0.25


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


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
        self.resolver = UrlResolver(config, db, embedder)
        self.router = Router(config, db, apps, self.resolver, embedder, self.files)
        self.session = Session()
        self.poll_interval_s = POLL_INTERVAL_S
        self._last_context: tuple[str | None, str | None] = (None, None)

    def plan(self, utterance: str) -> Plan:
        self.db.validate_cache()
        return self.router.plan(utterance, self.session)

    async def run(self, utterance: str, dry_run: bool = False, confirm: bool = False) -> RunResult:
        start = time.perf_counter()
        plan = self.plan(utterance)
        result = RunResult(plan=plan)
        if plan.errors or not plan.steps:
            if not plan.errors:
                plan.errors.append("empty command")
            result.ok = False
        elif dry_run:
            result.results = [
                StepResult(True, "dry-run", "; ".join(s.warnings)) for s in plan.steps
            ]
            result.ok = True
            result.needs_confirm = any(s.needs_confirm for s in plan.steps)
        else:
            await self._execute(plan, result, confirm)
        result.ms = (time.perf_counter() - start) * 1000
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
        return result

    def feedback(self, log_id: int | None, rating: str, note: str = "") -> int:
        """Rate a run (default: the most recent). Re-rating the same run replaces the row."""
        target = log_id or self.db.latest_log_id()
        if not target:
            raise ValueError("nothing to rate yet")
        return self.db.save_feedback(target, rating, note, version_string())

    async def _execute(self, plan: Plan, result: RunResult, confirm: bool) -> None:
        ok = True
        for step in plan.steps:
            if step.kind is StepKind.URL_OPEN and step.needs_confirm and not confirm:
                result.needs_confirm = True
                ok = False
                break
            res = await self._step(step)
            result.results.append(res)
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
                StepKind.FILE_OPEN: self._file_open,
                StepKind.FILE_REVEAL: self._file_reveal,
                StepKind.FOLDER_OPEN: self._file_open,
            }[step.kind]
            res = await handler(step)
        except Exception as exc:  # adapters are external; never crash the run loop
            return StepResult(False, f"{step.label()} failed: {exc}", warn)
        if warn:
            res.warning = "; ".join(w for w in (warn, res.warning) if w)
        return res

    # handlers
    async def _app_open(self, step: Step) -> StepResult:
        running = {n.casefold() for n in await asyncio.to_thread(self.apps.running_names)}
        if step.app.casefold() in running:
            if await asyncio.to_thread(self.apps.focus, step.app):
                return StepResult(True, f"{step.app} already running; focused")
        res = await asyncio.to_thread(self.apps.launch, step.app)
        return StepResult(res.ok, res.detail or f"launched {step.app}")

    async def _app_focus(self, step: Step) -> StepResult:
        if await asyncio.to_thread(self.apps.focus, step.app):
            return StepResult(True, f"focused {step.app}")
        return StepResult(False, f"{step.app} is not running")

    async def _url_open(self, step: Step) -> StepResult:
        res = await self.browser.open_url(step.url, step.context, step.container_id)
        if res.ok:
            self.session.last_tab_id = res.tab_id
            self.session.last_host = res.host or _host(step.url)
            self._last_context = (step.context, step.container_id)
        return StepResult(res.ok, res.detail or f"opened {step.url}", res.warning)

    async def _wait_for_node(self, query: str) -> ax_ranker.Ranked | None:
        deadline = time.monotonic() + self.config.browser.page_wait_s
        last: ax_ranker.Ranked | None = None
        while True:
            nodes = await self.browser.snapshot(self.session.last_tab_id)
            hit = ax_ranker.best(query, nodes, self.embedder)
            if hit is not None and last is not None and hit.node.name == last.node.name:
                return hit
            if hit is not None:
                last = hit
            if time.monotonic() >= deadline:
                return hit or last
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

    async def _page_click(self, step: Step) -> StepResult:
        if not self.browser.connected:
            return StepResult(False, "browser extension not connected")
        hit = await self._wait_for_node(step.query)
        if hit is None:
            return StepResult(False, f"no element matching '{step.query}'")
        ok = await self.browser.click(self.session.last_tab_id, hit.node.id)
        return StepResult(ok, f"clicked '{hit.node.name}'")

    async def _proc_kill(self, step: Step) -> StepResult:
        res = await asyncio.to_thread(self.procs.kill, step.name, step.force)
        return StepResult(res.ok, res.detail or f"killed {step.name}")

    async def _proc_close(self, step: Step) -> StepResult:
        res = await asyncio.to_thread(self.procs.close, step.name)
        return StepResult(res.ok, res.detail or f"closed {step.name}")

    async def _proc_restart(self, step: Step) -> StepResult:
        res = await asyncio.to_thread(self.procs.restart, step.name)
        return StepResult(res.ok, res.detail or f"restarted {step.name}")

    def _agent(self, name: str) -> AgentAdapter | None:
        return self.agents.get(name)

    async def _agent_open(self, step: Step) -> StepResult:
        agent = self._agent(step.agent)
        if agent is not None and await asyncio.to_thread(agent.focus):
            return StepResult(True, f"focused {step.agent}")
        cfg = self.config.agents.get(step.agent)
        if cfg is None or not cfg.app:
            return StepResult(False, f"{step.agent} has no window and no app configured")
        res = await asyncio.to_thread(self.apps.launch, cfg.app)
        return StepResult(res.ok, res.detail or f"launched {cfg.app}")

    async def _agent_focus(self, step: Step) -> StepResult:
        agent = self._agent(step.agent)
        if agent is None:
            return StepResult(False, f"agent '{step.agent}' is not available")
        if await asyncio.to_thread(agent.focus):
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
        if step.action == "lock":
            res = await asyncio.to_thread(sysa.lock)
        elif step.action == "volume_set":
            res = await asyncio.to_thread(sysa.volume_set, step.value)
        elif step.action == "volume_step":
            res = await asyncio.to_thread(sysa.volume_step, step.value)
        elif step.action == "mute_toggle":
            res = await asyncio.to_thread(sysa.mute_toggle)
        elif step.action == "media" and step.name in ("play_pause", "next", "previous"):
            key: Literal["play_pause", "next", "previous"] = step.name  # type: ignore[assignment]
            res = await asyncio.to_thread(sysa.media, key)
        else:
            return StepResult(False, f"unknown system action {step.action}")
        return StepResult(res.ok, res.detail or step.label())

    async def _file_open(self, step: Step) -> StepResult:
        res = await asyncio.to_thread(self.files.open, step.path)
        return StepResult(res.ok, res.detail or f"opened {step.path}")

    async def _file_reveal(self, step: Step) -> StepResult:
        res = await asyncio.to_thread(self.files.reveal, step.path)
        return StepResult(res.ok, res.detail or f"revealed {step.path}")
