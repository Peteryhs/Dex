from __future__ import annotations

import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from dex import discovery
from dex.adapters.null import NullFiles
from dex.config import Config
from dex.files import DIR_KIND, query_tokens
from dex.keys import spoken_to_combo
from dex.labels import alt_app, alt_file, alt_url
from dex.nlp.ax_ranker import tokens
from dex.nlp.ellipsis import open_targets
from dex.nlp.files_nl import FileRequest, folder_lookup, parse_file_request
from dex.nlp.grammar import (
    ORIGIN_WORDS,
    PRONOUNS,
    Parsed,
    key_aliases,
    literal_url,
    parse_app_request,
    parse_clause,
    parse_whole_clause,
)
from dex.nlp.itn import normalize
from dex.nlp.splitter import split
from dex.nlp.web_navigation import navigation
from dex.storage.db import Database
from dex.types import Alternative, Intent, Plan, Step, StepKind, UrlCandidate, WindowRef
from dex.workflows.compile import fill_template
from dex.workflows.match import closest_names, find_workflow
from dex.workflows.words import parse_rec

if TYPE_CHECKING:
    from dex.adapters.base import AppAdapter, FileAdapter
    from dex.adapters.url_resolver import UrlResolver
    from dex.nlp.embeddings import Embedder

APP_STRONG = 95.0
APP_WEAK = 88.0
APP_TOKEN_MATCH = 92.0
ALT_APP_MIN = 80.0
STRONG_SITE = 95.0
STRONG_SOURCES = {"alias", "pin", "bookmark"}
STRICT_SOURCES = {"alias", "pin", "bookmark", "origin", "literal", "choice"}
MAX_ALTERNATIVES = 3
NOTHING_FOCUSED = "nothing is focused: open or switch to an app first"
SURFACE_KINDS = {
    StepKind.APP_OPEN,
    StepKind.APP_FOCUS,
    StepKind.URL_OPEN,
    StepKind.AGENT_OPEN,
    StepKind.AGENT_FOCUS,
}


@dataclass
class ActiveTarget:
    kind: str
    name: str


@dataclass
class Session:
    active_target: ActiveTarget | None = None
    last_tab_id: int | None = None
    last_host: str = ""


@dataclass
class _Resolved:
    kind: str
    name: str
    candidate: UrlCandidate | None = None
    score: float = 100.0
    remembered: bool = False
    pick_value: str = ""
    strength: float = 0.0
    default_value: str = ""


def _value_of(res: _Resolved | None) -> str:
    if res is None:
        return ""
    if res.kind == "app":
        return f"app:{res.name}"
    if res.kind == "site" and res.candidate is not None and not res.candidate.novel:
        return f"url:{res.candidate.url}"
    return ""


def _norm(text: str) -> str:
    return " ".join(tokens(text))


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def active_from_step(step: Step, previous: ActiveTarget | None) -> ActiveTarget | None:
    k = step.kind
    if k in (StepKind.APP_OPEN, StepKind.APP_FOCUS):
        return ActiveTarget("app", step.app or step.name)
    if k is StepKind.URL_OPEN:
        url = step.url or (f"https://github.com/{step.github_repo}" if step.github_repo else "")
        return ActiveTarget("site", url)
    if k in (StepKind.AGENT_OPEN, StepKind.AGENT_FOCUS, StepKind.AGENT_SEND):
        return ActiveTarget("agent", step.agent)
    if k in (StepKind.PROC_KILL, StepKind.PROC_CLOSE, StepKind.PROC_RESTART):
        return ActiveTarget("proc", step.name)
    return previous


class Router:
    def __init__(
        self,
        config: Config,
        db: Database,
        apps: AppAdapter,
        resolver: UrlResolver,
        embedder: Embedder | None = None,
        files: FileAdapter | None = None,
    ) -> None:
        self.files: FileAdapter = files or NullFiles()
        self._detail: dict[str, Any] = {}
        self._origin: WindowRef | None = None
        self._picks: dict[str, str] = {}
        self._preview = False
        self._file_strength = 0.0
        self.clock: Callable[[], float] = time.time
        self._opts: tuple[str, float, list[str], list[UrlCandidate]] | None = None
        self._key_aliases: dict[str, str] = {}
        self.config = config
        self.db = db
        self.apps = apps
        self.resolver = resolver
        self.embedder = embedder

    # public
    def plan(
        self,
        utterance: str,
        session: Session | None = None,
        origin: WindowRef | None = None,
        picks: dict[str, str] | None = None,
        preview: bool = False,
    ) -> Plan:
        session = session or Session()
        normalized = normalize(utterance)
        plan = Plan(utterance=utterance, normalized=normalized)
        if (topic := discovery.topic_for(normalized)) is not None:
            pick = (picks or {}).get(discovery.PICK_KEY)
            discovery.plan_discovery(plan, topic, self.db, pick, preview)
            return plan
        self._origin = origin
        self._picks = picks or {}
        self._preview = preview
        self._opts = None
        self._key_aliases = key_aliases(self.config.keys)
        clauses = split(normalized, lambda t: parse_whole_clause(t, self._key_aliases) is not None)
        if not clauses:
            plan.errors.append("empty command")
            return plan
        if len(clauses) > 1 and any(parse_rec(c) for c in clauses):
            plan.errors.append("recording commands can't be combined with other commands")
            return plan
        agent_aliases = [a for ag in self.config.agents.values() for a in ag.aliases]
        active = session.active_target
        in_span, span_host = False, ""
        surface_known = origin is not None or active is not None or bool(session.last_host)
        expanded: list[tuple[str, Step | None]] = []
        for clause in clauses:
            expanded.extend(self._expand_open_list(clause))
        for clause, exact_step in expanded:
            self._detail = {}
            app_request = parse_app_request(clause) if exact_step is None else None
            if exact_step is None and app_request is None:
                active_url = active.name if active and active.kind == "site" else ""
                try:
                    exact_step = navigation(clause, self.resolver, active_url, in_span)
                except ValueError as exc:
                    plan.errors.append(str(exc))
                    break
                if exact_step is not None:
                    exact_step.action = "navigate"
                    if exact_step.context:
                        ctx = self._open_step(exact_step.url, exact_step.context)
                        exact_step.container_id = ctx.container_id
                        exact_step.warnings.extend(ctx.warnings)
                    self._detail = {
                        "rule": "github" if exact_step.github_repo or exact_step.github_project
                        else "site-link",
                        "url": exact_step.url, "links": exact_step.web_links,
                        "repository": exact_step.github_repo or exact_step.github_project,
                        "destination": exact_step.github_target,
                    }
            if app_request is not None:
                parsed = app_request
            elif exact_step is not None:
                parsed = Parsed(Intent.OPEN, target=clause, raw=clause)
            else:
                parsed = parse_clause(
                    clause, agent_aliases, None if preview else self.embedder, self._key_aliases
                )
            if exact_step is not None:
                steps, error = [exact_step], ""
            elif app_request is not None:
                steps, error = self._plan_app_request(app_request, active, in_span)
            else:
                steps, error = self._plan_clause(parsed, active, in_span, span_host, surface_known)
            plan.trace.append(self._trace_entry(clause, parsed, steps, error))
            if error:
                plan.errors.append(error)
                break
            for step in steps:
                active = active_from_step(step, active)
            plan.steps.extend(steps)
            surface_known = surface_known or any(s.kind in SURFACE_KINDS for s in steps)
            in_span, span_host = self._span_after(parsed, steps, in_span, span_host)
        plan.steps = self._collapse(plan.steps)
        return plan

    def _desktop_match(
        self, target: str, *, exact: bool, pool: dict[str, str] | None = None
    ) -> str:
        key = _norm(target)
        if alias := self._alias_hits(key).get("app"):
            return alias
        if pool is None:
            pool = self._app_pool()
        if key in pool:
            return pool[key]
        # Some products include the qualifier in their actual Start menu name.
        for suffix in (" app", " desktop"):
            if key + suffix in pool:
                return pool[key + suffix]
        if not key or exact:
            return ""
        variants = {key + " browser", key + " music", key + " for windows"}
        matches = [
            display for name, display in pool.items()
            if name in variants
            or fuzz.WRatio(key, name) >= APP_STRONG
        ]
        return matches[0] if len(matches) == 1 else ""

    def _plan_app_request(
        self, p: Parsed, active: ActiveTarget | None, in_span: bool
    ) -> tuple[list[Step], str]:
        if p.action == "web":
            candidates = self.resolver.resolve(
                p.target, allow_history=not p.implicit, preview=self._preview
            )
            if candidates:
                site = _Resolved("site", "", candidates[0])
                if not p.implicit or self._strict_ok(site):
                    self._detail["rule"] = "web-app"
                    self._opts = None
                    return [self._build_step(site, p.intent)], ""
            return [], f"didn't find a web app for '{p.target}'"
        if name := self._desktop_match(p.target, exact=p.implicit):
            self._detail["rule"] = "desktop-app"
            kind = StepKind.APP_FOCUS if p.intent is Intent.FOCUS else StepKind.APP_OPEN
            return [Step(kind, app=name, name=name, alt_key=_norm(p.target))], ""
        if p.implicit:
            return [], f"no desktop app matching '{p.target}'"
        return self._plan_target(p, active, in_span)

    def _expand_open_list(self, clause: str) -> list[tuple[str, Step | None]]:
        original: list[tuple[str, Step | None]] = [(clause, None)]
        parsed = open_targets(clause)
        if parsed is None:
            return original
        verb, targets = parsed
        pool = self._app_pool()

        def exact(target: str) -> Step | None:
            request = parse_app_request(target)
            if request and request.action == "desktop":
                if name := self._desktop_match(request.target, exact=True, pool=pool):
                    return Step(StepKind.APP_OPEN, app=name, name=name)
            key = _norm(target)
            hits = self._alias_hits(key)
            if "app" in hits:
                return Step(StepKind.APP_OPEN, app=hits["app"], name=hits["app"])
            if "site" in hits and self.config.sites[hits["site"]].url:
                site = self.config.sites[hits["site"]]
                return self._open_step(site.url, site.context or None)
            if key in pool:
                return Step(StepKind.APP_OPEN, app=pool[key], name=pool[key])
            url = literal_url(target)
            return Step(StepKind.URL_OPEN, url=url) if url else None

        # An existing full name takes precedence over interpreting it as a list.
        full = re.sub(r"^both\s+", "", clause[len(verb) :].strip(), flags=re.I)
        if exact(full) is not None:
            return original
        steps = [exact(target) for target in targets]
        if any(step is None for step in steps):
            return original
        return [(f"{verb} {target}", step) for target, step in zip(targets, steps, strict=True)]

    _DEFAULT_RULES = {
        Intent.SYSTEM: "system",
        Intent.TELL: "agent",
        Intent.CLOSE: "process",
        Intent.KILL: "process",
        Intent.RESTART: "process",
        Intent.CLICK: "page",
        Intent.SEARCH: "search",
        Intent.TYPE: "type",
        Intent.KEYS: "keys",
        Intent.WINDOW: "window",
        Intent.WORKFLOW: "workflow",
        Intent.REC: "recording",
    }

    def _trace_entry(self, clause: str, p: Parsed, steps: list[Step], error: str) -> dict[str, Any]:
        detail = dict(self._detail)
        rule = detail.pop("rule", None) or self._DEFAULT_RULES.get(p.intent, "page")
        target = p.target or p.agent
        entry: dict[str, Any] = {
            "clause": clause,
            "intent": p.intent.value,
            "verb": p.verb,
            "target": target,
            "implicit": p.implicit,
            "rule": rule,
        }
        if p.payload:
            entry["payload"] = p.payload
        entry.update(detail)
        entry["steps"] = [s.label() for s in steps]
        if error:
            entry["error"] = error
        return entry

    # span handling
    def _is_browser_app(self, name: str) -> bool:
        app = self.config.browser_app()
        return app is not None and name == app.name

    def _span_after(
        self, parsed: Parsed, steps: list[Step], in_span: bool, span_host: str
    ) -> tuple[bool, str]:
        if parsed.intent not in (Intent.OPEN, Intent.GOTO, Intent.CLICK):
            return False, ""
        for step in steps:
            if step.kind is StepKind.APP_OPEN and self._is_browser_app(step.app):
                return True, ""
            if step.kind is StepKind.URL_OPEN:
                return True, "" if step.novel else _host(step.url)
            if step.kind in (StepKind.PAGE_GOTO, StepKind.PAGE_CLICK):
                return True, span_host
        return False, ""

    def _collapse(self, steps: list[Step]) -> list[Step]:
        out: list[Step] = []
        for i, step in enumerate(steps):
            nxt = steps[i + 1] if i + 1 < len(steps) else None
            if (
                step.github_repo
                and not step.github_target
                and nxt is not None
                and nxt.github_repo == step.github_repo
                and nxt.github_target
            ):
                # A single repository request can be refined later in the sentence.
                if step.context and not nxt.context:
                    nxt.context, nxt.container_id = step.context, step.container_id
                nxt.warnings.extend(step.warnings)
                continue
            if (
                step.kind is StepKind.APP_OPEN
                and self._is_browser_app(step.app)
                and nxt is not None
                and nxt.kind is StepKind.URL_OPEN
            ):
                continue
            out.append(step)
        return out

    # clause planning
    def _plan_clause(
        self,
        p: Parsed,
        active: ActiveTarget | None,
        in_span: bool,
        span_host: str,
        surface_known: bool = False,
    ) -> tuple[list[Step], str]:
        intent = p.intent
        if intent is Intent.SYSTEM:
            return [self._system_step(p)], ""
        if intent is Intent.REC:
            kind = {
                "start": StepKind.REC_START,
                "stop": StepKind.REC_STOP,
                "cancel": StepKind.REC_CANCEL,
            }[p.action]
            if kind is StepKind.REC_START and not p.target:
                return [], "name the workflow: 'learn workflow <name>'"
            return [Step(kind, name=p.target)], ""
        if intent is Intent.WORKFLOW:
            return self._plan_workflow(p)
        if intent is Intent.TYPE:
            if not p.payload:
                return [], "nothing to type"
            if not surface_known:
                return [], NOTHING_FOCUSED
            return [Step(StepKind.UI_TYPE, payload=p.payload)], ""
        if intent is Intent.KEYS:
            if not surface_known:
                return [], NOTHING_FOCUSED
            return [Step(StepKind.UI_KEYS, combo=p.combo)], ""
        if intent is Intent.WINDOW:
            return self._plan_window(p, active, surface_known)
        if intent in (Intent.OPEN, Intent.REVEAL) and not p.implicit:
            filed = self._plan_file(p)
            if filed is not None:
                return filed
        if intent is Intent.REVEAL:
            return [], f"didn't understand '{p.raw}'"
        if intent in (Intent.OPEN, Intent.GOTO):
            literal = literal_url(p.target)
            if literal is not None:
                self._detail = {"rule": "literal", "url": literal}
                return [Step(StepKind.URL_OPEN, url=literal)], ""
        if intent is Intent.SEARCH:
            if not p.target:
                return [], f"didn't understand '{p.raw}'"
            url = self.resolver.search_url(p.target)
            return [Step(StepKind.URL_OPEN, url=url, query=p.target)], ""
        if intent is Intent.TELL:
            return self._plan_tell(p, active)
        if intent in (Intent.CLOSE, Intent.KILL, Intent.RESTART):
            return self._plan_proc(p, active)
        if intent is Intent.CLICK:
            combo = spoken_to_combo(p.target) if p.verb in ("press", "hit") else None
            if combo is not None:
                if not surface_known:
                    return [], NOTHING_FOCUSED
                return [Step(StepKind.UI_KEYS, combo=combo)], ""
            return self._plan_click(p, in_span, surface_known)
        if intent is Intent.GOTO and in_span and span_host:
            return [
                Step(StepKind.PAGE_GOTO, query=p.target.casefold(), fallback_host=span_host)
            ], ""
        return self._plan_target(p, active, in_span)

    def _plan_workflow(self, p: Parsed) -> tuple[list[Step], str]:
        workflows = self.db.workflows_all()
        match = find_workflow(p.target, workflows)
        if match is None:
            hint = ""
            if workflows:
                hint = f" (closest: {', '.join(closest_names(p.target, workflows))})"
            return [], f"no workflow matching '{p.target}'{hint}"
        wf, values = match.workflow, match.values
        slot_key = "&".join(f"{k}={v}" for k, v in sorted(values.items()))
        steps: list[Step] = []
        for index, raw in enumerate(wf.steps):
            step = self._workflow_step(raw, values, wf.id, index, slot_key)
            step.workflow_id, step.wf_step, step.slot_key = wf.id, index, slot_key
            steps.append(step)
        self._detail = {
            "rule": "workflow",
            "workflow": wf.name,
            "slots": values,
            "steps": [s.get("descriptor", {}) for s in wf.steps],
        }
        return steps, ""

    def _workflow_step(
        self, raw: dict[str, Any], values: dict[str, str], wid: int, index: int, slot_key: str
    ) -> Step:
        d = raw.get("descriptor", {})
        kind = raw.get("kind", "")
        if kind == "open_page":
            ctx = d.get("context") or None
            host = str(d.get("host", ""))
            if d.get("mode") == "by_title":
                title = fill_template(str(d.get("title", "")), values)
                found = self._page_by_title(title, host)
                if found is None:
                    step = Step(
                        StepKind.URL_OPEN,
                        wf_error=f"couldn't find the '{title}' page on {host}",
                        tentative=True,
                    )
                    return step
                return self._open_step(found, ctx)
            return self._open_step(fill_template(str(d.get("url", "")), values), ctx)
        if kind in ("page_click", "ui_click"):
            query = self.db.override_get(wid, index, slot_key) or fill_template(
                str(d.get("name", "")), values
            )
            step_kind = StepKind.PAGE_CLICK if kind == "page_click" else StepKind.UI_CLICK
            step = Step(step_kind, query=query, expect_nav=bool(raw.get("expect_nav")))
            if not query.strip():
                step.wf_error = f"step {index + 1} is an unnamed element and can't be replayed"
            return step
        if kind == "keys":
            return Step(StepKind.UI_KEYS, combo=str(d.get("combo", "")))
        if kind == "app_focus":
            name = str(d.get("process", ""))
            return Step(StepKind.APP_FOCUS, app=name, name=name)
        return Step(StepKind.URL_OPEN, wf_error=f"unknown workflow step '{kind}'")

    def _open_step(self, url: str, context: str | None) -> Step:
        step = Step(StepKind.URL_OPEN, url=url)
        if context:
            step.context = context
            step.container_id = self.resolver.container_for(context)
            if step.container_id is None:
                step.warnings.append(
                    f"context '{context}' has no container; opening in the current space"
                )
        return step

    def _page_by_title(self, title: str, host: str) -> str | None:
        """History page on the recorded host whose title matches (digits must match)."""
        cands = self.resolver.resolve(title, host_hint=host or None, preview=self._preview)
        for c in cands:
            if not c.novel and (not host or _host(c.url).endswith(host)):
                return c.url
        return None

    def _plan_click(self, p: Parsed, in_span: bool, surface_known: bool) -> tuple[list[Step], str]:
        query = p.target
        steps: list[Step] = []
        m = re.match(r"^(?P<q>.+?)\s+(?:in|on)\s+(?P<t>.+)$", query, re.I)
        if m:
            host = self._click_host_step(m.group("t"))
            if host is not None:
                steps.append(host)
                query = m.group("q")
                surface_known = True
        query = re.sub(r"\s+(?:on|in)(?:\s+the)?$", "", query, flags=re.I)
        if not surface_known and not in_span:
            return [], NOTHING_FOCUSED
        kind = StepKind.PAGE_CLICK if in_span and not steps else StepKind.UI_CLICK
        steps.append(Step(kind, query=query.casefold()))
        return steps, ""

    def _click_host_step(self, target: str) -> Step | None:
        key = _norm(target)
        hits = self._alias_hits(key)
        if "app" in hits:
            return Step(StepKind.APP_FOCUS, app=hits["app"], name=hits["app"])
        if "agent" in hits:
            return Step(StepKind.AGENT_FOCUS, agent=hits["agent"])
        for name in self._running_names():
            if _norm(name) == key:
                return Step(StepKind.APP_FOCUS, app=name, name=name)
        return None

    def _plan_window(
        self, p: Parsed, active: ActiveTarget | None, surface_known: bool
    ) -> tuple[list[Step], str]:
        name = ""
        target = p.target
        if p.action == "side_by_side":
            if not self.config.input.enabled:
                return [], "in-app input is disabled in dex.toml"
            # Resolve the entire pair before launching either app. No fuzzy replacements,
            # implicit sites or arbitrary repetition. _track_app binds each snap to its window.
            pair = self._expand_open_list(f"open {target}")
            apps = [step for _, step in pair if step and step.kind == StepKind.APP_OPEN]
            if len(pair) != 2 or len(apps) != 2 or apps[0].app.casefold() == apps[1].app.casefold():
                return [], "name two distinct apps to arrange side by side"
            return [
                apps[0], Step(StepKind.WINDOW, action="snap_left"),
                apps[1], Step(StepKind.WINDOW, action="snap_right"),
            ], ""
        if target:
            res = self._resolve(target, Intent.FOCUS, False, allow_history=False)
            if res is None or res.kind == "site":
                return [], f"I can't {p.action.replace('_', ' ')} '{target}': no such app"
            name = res.name
        elif p.verb == "it" and active is not None and active.kind in ("app", "proc"):
            name = active.name
        elif not surface_known:
            return [], NOTHING_FOCUSED
        return [Step(StepKind.WINDOW, action=p.action, name=name)], ""

    def _plan_file(self, p: Parsed) -> tuple[list[Step], str] | None:
        folders = folder_lookup({f.name: f.aliases for f in self.config.folders.values()})
        req = parse_file_request(p.target, folders)
        reveal = p.intent is Intent.REVEAL
        if req is None:
            if not reveal:
                return None
            req = FileRequest(query=" ".join(query_tokens(p.target)), detected=True)
        if req.open_folder:
            self._detail = {"rule": "folder", "folder": req.folder}
            key = _norm(p.target)
            if not reveal and (self._alias_hits(key) or key in self._app_pool()):
                return None
            assert req.folder is not None
            path = self.files.folder_path(req.folder)
            if path is None:
                return [], f"I don't know where your {req.folder} folder is"
            kind = StepKind.FILE_REVEAL if reveal else StepKind.FOLDER_OPEN
            return [Step(kind, path=str(path), name=req.folder)], ""
        self._detail = {
            "rule": "file",
            "query": req.query,
            "folder": req.folder,
            "kinds": sorted(req.kinds) if req.kinds else None,
            "recent": req.recent,
        }
        if not req.query and not req.recent:
            return [], "which file? name part of it, or say 'latest'"
        hits = self.files.search(req.query, req.folder, req.kinds, req.recent)
        self._detail["hits"] = [
            {"path": h.path, "score": round(h.score, 1), "mtime": h.mtime} for h in hits[:5]
        ]
        key = _norm(p.target)
        picked = self._picked_file(key)
        if not hits and picked is None:
            what = req.query or "that kind of file"
            where = req.folder.capitalize() if req.folder else "your folders"
            return [], f"no file matching '{what}' in {where}"
        remembered = False
        pick_value = ""
        default_value = ""
        self._file_strength = 0.0
        if picked is not None:
            best_path, remembered, via = picked
            self._detail["rule"] = via
            if via == "pick":
                pick_value = f"file:{best_path}"
                self._picks, saved_picks = {}, self._picks
                try:
                    base = self._picked_file(key)
                finally:
                    self._picks = saved_picks
                default_path = base[0] if base is not None else (hits[0].path if hits else "")
                default_value = f"file:{default_path}" if default_path else ""
                self._detail["rule"] = "pick"
        else:
            best_path = hits[0].path
        is_dir = req.kinds == {DIR_KIND} or os.path.isdir(best_path)
        if reveal:
            kind = StepKind.FILE_REVEAL
        else:
            kind = StepKind.FOLDER_OPEN if is_dir else StepKind.FILE_OPEN
        step = Step(kind, path=best_path, name=os.path.basename(best_path), query=req.query)
        step.alternatives = [alt_file(best_path, chosen=True, remembered=remembered)]
        step.alternatives[0].strength = self._file_strength if remembered else 0.0
        step.alternatives += [alt_file(h.path) for h in hits if h.path != best_path][
            : MAX_ALTERNATIVES + 1
        ]
        step.alt_key = key
        step.pick_value = pick_value
        step.default_value = default_value
        return [step], ""

    def _picked_file(self, key: str) -> tuple[str, bool, str] | None:
        pick = self._picks.get(key)
        if pick and pick.startswith("file:") and os.path.exists(pick[5:]):
            return pick[5:], False, "pick"
        for choice in self.db.get_choices(key, "target", self.clock(), prune=not self._preview):
            if not choice.value.startswith("file:"):
                continue
            if os.path.exists(choice.value[5:]):
                self._file_strength = choice.strength
                self._detail["choice"] = {
                    "value": choice.value,
                    "strength": round(choice.strength, 2),
                }
                return choice.value[5:], True, "choice"
            if not self._preview:
                self.db.delete_choice(key, "target", choice.value)
        return None

    @staticmethod
    def _system_step(p: Parsed) -> Step:
        action, _, name = p.action.partition(":")
        return Step(StepKind.SYSTEM, action=action, name=name, value=p.value)

    def _proc_name(self, target: str) -> str:
        key = _norm(target)
        for app in self.config.apps.values():
            if any(_norm(a) == key for a in [app.name, *app.aliases]):
                return (app.process or app.name).casefold()
        return target.strip().casefold()

    def _plan_proc(self, p: Parsed, active: ActiveTarget | None) -> tuple[list[Step], str]:
        target = p.target
        low = target.casefold()
        usable = active is not None and active.kind in ("app", "proc", "agent")
        if low in ORIGIN_WORDS or (low in PRONOUNS and not usable):
            return self._plan_origin_proc(p)
        if low in PRONOUNS:
            assert active is not None
            target = active.name
        if not target:
            return [], f"didn't understand '{p.raw}'"
        name = self._proc_name(target)
        if p.intent is Intent.RESTART:
            return [Step(StepKind.PROC_RESTART, name=name)], ""
        if p.intent is Intent.CLOSE:
            return [Step(StepKind.PROC_CLOSE, name=name)], ""
        return [Step(StepKind.PROC_KILL, name=name, force=p.force)], ""

    def _plan_origin_proc(self, p: Parsed) -> tuple[list[Step], str]:
        origin = self._origin
        if origin is None:
            return [], NOTHING_FOCUSED
        if p.intent is Intent.CLOSE:
            return [Step(StepKind.WINDOW, action="close")], ""
        if p.intent is Intent.RESTART:
            return [Step(StepKind.PROC_RESTART, name=origin.process, pid=origin.pid)], ""
        return [Step(StepKind.PROC_KILL, name=origin.process, pid=origin.pid, force=p.force)], ""

    def _plan_tell(self, p: Parsed, active: ActiveTarget | None) -> tuple[list[Step], str]:
        key = _norm(p.agent)
        agent = ""
        for name, ag in self.config.agents.items():
            if any(_norm(a) == key for a in [name, *ag.aliases]):
                agent = name
        if not agent and p.agent.casefold() in PRONOUNS and active and active.kind == "agent":
            agent = active.name
        if not agent:
            return [], f"unknown agent '{p.agent}'"
        if not p.payload:
            return [], f"nothing to tell {agent}"
        return [Step(StepKind.AGENT_SEND, agent=agent, payload=p.payload)], ""

    def _plan_target(
        self, p: Parsed, active: ActiveTarget | None, in_span: bool
    ) -> tuple[list[Step], str]:
        target = p.target
        low = target.casefold()
        if low in ORIGIN_WORDS or low in PRONOUNS:
            if active is not None and low not in ORIGIN_WORDS:
                return [self._step_for_active(active, p.intent)], ""
            origin = self._origin
            if origin is None:
                return [], NOTHING_FOCUSED
            return [Step(StepKind.APP_FOCUS, app=origin.process, name=origin.process)], ""
        if not target:
            return [], f"didn't understand '{p.raw}'"
        res = self._resolve(target, p.intent, in_span, allow_history=not p.implicit)
        if res is None or (p.implicit and not self._strict_ok(res)):
            return [], f"didn't understand '{p.raw}'"
        step = self._build_step(res, p.intent)
        step.alt_key = _norm(target)
        step.pick_value = res.pick_value
        step.default_value = res.default_value
        return [step], ""

    @staticmethod
    def _strict_ok(res: _Resolved) -> bool:
        """Implicit open (no verb) only accepts exact aliases, remembered choices and strong
        app / alias / pin / bookmark / origin matches; never history, fuzzy or novel."""
        if res.kind == "agent":
            return True
        if res.kind == "app":
            return res.score >= APP_STRONG
        cand = res.candidate
        if cand is None or cand.novel:
            return False
        # origin hits are exact host-label matches by construction
        return cand.source == "origin" or (
            cand.source in STRICT_SOURCES and cand.score >= STRONG_SITE
        )

    def _step_for_active(self, active: ActiveTarget, intent: Intent) -> Step:
        if active.kind == "agent":
            kind = StepKind.AGENT_FOCUS if intent is Intent.FOCUS else StepKind.AGENT_OPEN
            return Step(kind, agent=active.name)
        if active.kind == "site":
            return Step(StepKind.URL_OPEN, url=active.name)
        kind = StepKind.APP_FOCUS if intent is Intent.FOCUS else StepKind.APP_OPEN
        return Step(kind, app=active.name, name=active.name)

    def _make_alternatives(self, res: _Resolved) -> list[Alternative]:
        opts = self._opts
        if opts is None:
            return []
        app_name, app_score, app_alts, cands = opts
        if res.kind == "app":
            default = alt_app(res.name, True, res.remembered)
            default.strength = res.strength
        elif res.candidate is not None:
            default = alt_url(res.candidate.url, res.candidate.title, True, res.remembered)
            default.strength = res.strength
        else:
            return []
        alts = [default]
        others: list[Alternative] = []
        names = ([app_name] if app_score >= ALT_APP_MIN else []) + app_alts
        others += [alt_app(n) for n in names if n]
        others += [alt_url(c.url, c.title) for c in cands if not c.novel]
        for alt in others:
            if all((a.kind, a.value) != (alt.kind, alt.value) for a in alts):
                alts.append(alt)
        return alts[: MAX_ALTERNATIVES + 2]

    def _build_step(self, res: _Resolved, intent: Intent) -> Step:
        alts = self._make_alternatives(res)
        if res.kind == "agent":
            kind = StepKind.AGENT_FOCUS if intent is Intent.FOCUS else StepKind.AGENT_OPEN
            return Step(kind, agent=res.name, alternatives=alts)
        if res.kind == "app":
            kind = StepKind.APP_FOCUS if intent is Intent.FOCUS else StepKind.APP_OPEN
            return Step(kind, app=res.name, name=res.name, alternatives=alts)
        cand = res.candidate
        assert cand is not None
        step = Step(
            StepKind.URL_OPEN,
            url=cand.url,
            novel=cand.novel,
            needs_confirm=cand.needs_confirm,
            query=cand.title if cand.novel else "",
            alternatives=alts,
        )
        if self._preview and self.resolver.last_tentative and cand.source in ("history", "novel"):
            step.tentative = True
        if cand.note:
            step.warnings.append(cand.note)
        if cand.context:
            step.context = cand.context
            step.container_id = self.resolver.container_for(cand.context)
            if step.container_id is None:
                step.warnings.append(
                    f"context '{cand.context}' has no container; opening in the current space"
                )
        return step

    # target resolution
    def _alias_hits(self, q: str) -> dict[str, str]:
        hits: dict[str, str] = {}
        for name, app in self.config.apps.items():
            if any(_norm(a) == q for a in [name, *app.aliases]):
                hits.setdefault("app", name)
        for name, site in self.config.sites.items():
            if any(_norm(a) == q for a in [name, *site.aliases]):
                hits.setdefault("site", name)
        for name, ag in self.config.agents.items():
            if any(_norm(a) == q for a in [name, *ag.aliases]):
                hits.setdefault("agent", name)
        return hits

    def _running_names(self) -> list[str]:
        running = getattr(self.apps, "preview_running_names", None) if self._preview else None
        names: list[str] = (running or self.apps.running_names)()
        return names

    def _app_pool(self) -> dict[str, str]:
        pool: dict[str, str] = {}
        lister = getattr(self.apps, "cached_apps", None) if self._preview else None
        for info in (lister or self.apps.list_apps)():
            pool[_norm(info.name)] = info.name
        for name in self._running_names():
            pool.setdefault(_norm(name), name)
        return pool

    def _record_candidates(self, cands: list[UrlCandidate]) -> None:
        self._detail["candidates"] = [
            {
                "url": c.url,
                "title": c.title[:80],
                "score": round(c.score, 1),
                "source": c.source,
                "coverage": round(c.coverage, 2),
            }
            for c in cands[:5]
        ]
        notes = [c.note for c in cands[:1] if c.note]
        if notes:
            self._detail["typo"] = notes[0]

    def _resolve(
        self, target: str, intent: Intent, in_span: bool, allow_history: bool = True
    ) -> _Resolved | None:
        self.resolver.last_embedded = False
        self.resolver.last_tentative = False
        self._opts = None
        res = self._resolve_inner(target, intent, in_span, allow_history)
        d = self._detail
        if res is None:
            d.setdefault("rule", "none")
        else:
            d.setdefault("rule", "app" if res.kind == "app" else res.kind)
        d["embedder_used"] = self.resolver.last_embedded
        return res

    def _resolve_inner(
        self, target: str, intent: Intent, in_span: bool, allow_history: bool = True
    ) -> _Resolved | None:
        q = _norm(target)
        hits = self._alias_hits(q)
        if hits:
            if intent is Intent.FOCUS:
                order = ["agent", "app", "site"]
            elif in_span or intent is Intent.GOTO:
                order = ["site", "app", "agent"]
            else:
                order = ["app", "agent", "site"]
            for kind in order:
                if kind in hits:
                    self._detail["rule"] = "alias"
                    self._detail["alias_kind"] = kind
                    if kind == "site":
                        cands = self.resolver.resolve(target, preview=self._preview)
                        self._record_candidates(cands)
                        return _Resolved("site", hits[kind], cands[0])
                    return _Resolved(kind, hits[kind])

        pick = self._picks.get(q)
        if pick:
            res = self._from_value(pick, target, remembered=False)
            if res is not None:
                saved = (self._picks, dict(self._detail), self._opts)
                self._picks = {}
                try:
                    base = self._resolve_inner(target, intent, in_span, allow_history)
                finally:
                    self._picks, self._detail, self._opts = saved
                self._detail["rule"] = "pick"
                res.pick_value = pick
                res.default_value = _value_of(base)
                return res
        for choice in self.db.get_choices(q, "target", self.clock(), prune=not self._preview):
            if choice.value.startswith("file:"):
                continue
            res = self._from_value(choice.value, target, remembered=True)
            if res is not None:
                res.strength = choice.strength
                self._detail["rule"] = "choice"
                self._detail["choice"] = {
                    "value": choice.value,
                    "strength": round(choice.strength, 2),
                }
                return res
            if not self._preview:
                self.db.delete_choice(q, "target", choice.value)

        app_name, app_score, app_alts, cands = self._gather(target, allow_history)
        self._opts = (app_name, app_score, app_alts, cands)
        self._record_candidates(cands)
        self._detail["app"] = {"name": app_name, "score": round(app_score, 1)}
        site = cands[0] if cands and not cands[0].novel else None
        app_res = _Resolved("app", app_name, score=app_score)
        site_res = _Resolved("site", "", site, site.score) if site else None

        if in_span or intent is Intent.GOTO:
            if site_res:
                return site_res
            if app_score >= APP_WEAK:
                return app_res
        else:
            if app_score >= APP_STRONG:
                running = {_norm(n) for n in self._running_names()}
                strong_site = (
                    site is not None and site.source in STRONG_SOURCES and site.score >= STRONG_SITE
                )
                if site_res is not None and strong_site and _norm(app_name) not in running:
                    return site_res
                return app_res
            if site_res:
                return site_res
            if app_score >= APP_WEAK:
                return app_res
        if intent is Intent.OPEN and cands and cands[0].novel:
            return _Resolved("site", "", cands[0])
        return None

    def _gather(
        self, target: str, allow_history: bool
    ) -> tuple[str, float, list[str], list[UrlCandidate]]:
        q = _norm(target)
        pool = self._app_pool()
        app_name, app_score = "", 0.0
        query_tokens = set(q.split())
        alternatives: list[str] = []
        for key, display in pool.items():
            score = float(fuzz.WRatio(q, key)) if key else 0.0
            if score >= 80:
                alternatives.append(display)
            if key and q and query_tokens.issubset(key.split()):
                score = max(score, APP_TOKEN_MATCH)
            if score > app_score:
                app_name, app_score = display, score
        app_alts = [d for d in alternatives if d != app_name]
        cands = self.resolver.resolve(target, allow_history=allow_history, preview=self._preview)
        return app_name, app_score, app_alts[:MAX_ALTERNATIVES], cands

    def _from_value(self, value: str, target: str, remembered: bool) -> _Resolved | None:
        """A pick / remembered choice, if what it names still exists."""
        if value.startswith("app:"):
            name = value[4:]
            known = set(self._app_pool().values()) | set(self.config.apps)
            if name not in known:
                return None
            res = _Resolved("app", name, remembered=remembered)
        elif value.startswith("url:"):
            cand = UrlCandidate(value[4:], title="", score=100.0, source="choice")
            res = _Resolved("site", "", cand, remembered=remembered)
        else:
            return None
        app_name, app_score, app_alts, cands = self._gather(target, True)
        self._opts = (app_name, app_score, app_alts, cands)
        self._record_candidates(cands)
        return res
