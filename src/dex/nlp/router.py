from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from rapidfuzz import fuzz

from dex.adapters.null import NullFiles
from dex.config import Config
from dex.files import DIR_KIND, query_tokens
from dex.nlp.ax_ranker import tokens
from dex.nlp.files_nl import FileRequest, folder_lookup, parse_file_request
from dex.nlp.grammar import PRONOUNS, Parsed, literal_url, parse_clause
from dex.nlp.itn import normalize
from dex.nlp.splitter import split
from dex.storage.db import Database
from dex.types import Intent, Plan, Step, StepKind, UrlCandidate

if TYPE_CHECKING:
    from dex.adapters.base import AppAdapter, FileAdapter
    from dex.adapters.url_resolver import UrlResolver
    from dex.nlp.embeddings import Embedder

APP_STRONG = 95.0
APP_WEAK = 88.0
APP_TOKEN_MATCH = 92.0
STRONG_SITE = 95.0
STRONG_SOURCES = {"alias", "pin", "bookmark"}
STRICT_SOURCES = {"alias", "pin", "bookmark", "origin", "literal", "choice"}
MAX_ALTERNATIVES = 3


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
    alternatives: list[str] | None = None
    score: float = 100.0


def _norm(text: str) -> str:
    return " ".join(tokens(text))


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def active_from_step(step: Step, previous: ActiveTarget | None) -> ActiveTarget | None:
    k = step.kind
    if k in (StepKind.APP_OPEN, StepKind.APP_FOCUS):
        return ActiveTarget("app", step.app or step.name)
    if k is StepKind.URL_OPEN:
        return ActiveTarget("site", step.url)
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
        self.config = config
        self.db = db
        self.apps = apps
        self.resolver = resolver
        self.embedder = embedder

    # public
    def plan(self, utterance: str, session: Session | None = None) -> Plan:
        session = session or Session()
        normalized = normalize(utterance)
        plan = Plan(utterance=utterance, normalized=normalized)
        clauses = split(normalized)
        if not clauses:
            plan.errors.append("empty command")
            return plan
        agent_aliases = [a for ag in self.config.agents.values() for a in ag.aliases]
        active = session.active_target
        in_span, span_host = False, ""
        can_click = bool(session.last_host)
        for clause in clauses:
            parsed = parse_clause(clause, agent_aliases, self.embedder)
            self._detail = {}
            steps, error = self._plan_clause(parsed, active, in_span, span_host, can_click)
            plan.trace.append(self._trace_entry(clause, parsed, steps, error))
            if error:
                plan.errors.append(error)
                break
            for step in steps:
                active = active_from_step(step, active)
            plan.steps.extend(steps)
            in_span, span_host = self._span_after(parsed, steps, in_span, span_host)
        plan.steps = self._collapse(plan.steps)
        return plan

    _DEFAULT_RULES = {
        Intent.SYSTEM: "system",
        Intent.TELL: "agent",
        Intent.CLOSE: "process",
        Intent.KILL: "process",
        Intent.RESTART: "process",
        Intent.CLICK: "page",
        Intent.SEARCH: "search",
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
        can_click: bool = False,
    ) -> tuple[list[Step], str]:
        intent = p.intent
        if intent is Intent.SYSTEM:
            return [self._system_step(p)], ""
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
            if not in_span and not can_click:
                return [], "nothing to click on: no page is open"
            return [Step(StepKind.PAGE_CLICK, query=p.target.casefold())], ""
        if intent is Intent.GOTO and in_span and span_host:
            return [
                Step(StepKind.PAGE_GOTO, query=p.target.casefold(), fallback_host=span_host)
            ], ""
        return self._plan_target(p, active, in_span)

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
        if not hits:
            what = req.query or "that kind of file"
            where = req.folder.capitalize() if req.folder else "your folders"
            return [], f"no file matching '{what}' in {where}"
        best = hits[0]
        is_dir = req.kinds == {DIR_KIND}
        if reveal:
            kind = StepKind.FILE_REVEAL
        else:
            kind = StepKind.FOLDER_OPEN if is_dir else StepKind.FILE_OPEN
        step = Step(kind, path=best.path, name=best.name, query=req.query)
        step.alternatives = [h.path for h in hits[1 : 1 + MAX_ALTERNATIVES + 2]]
        return [step], ""

    @staticmethod
    def _system_step(p: Parsed) -> Step:
        if p.action.startswith("media:"):
            return Step(StepKind.SYSTEM, action="media", name=p.action.split(":", 1)[1])
        return Step(StepKind.SYSTEM, action=p.action, value=p.value)

    def _proc_name(self, target: str) -> str:
        key = _norm(target)
        for app in self.config.apps.values():
            if any(_norm(a) == key for a in [app.name, *app.aliases]):
                return (app.process or app.name).casefold()
        return target.strip().casefold()

    def _plan_proc(self, p: Parsed, active: ActiveTarget | None) -> tuple[list[Step], str]:
        target = p.target
        if target.casefold() in PRONOUNS:
            if active is None or active.kind not in ("app", "proc", "agent"):
                return [], f"don't know what '{target}' refers to"
            target = active.name
        if not target:
            return [], f"didn't understand '{p.raw}'"
        name = self._proc_name(target)
        if p.intent is Intent.RESTART:
            return [Step(StepKind.PROC_RESTART, name=name)], ""
        if p.intent is Intent.CLOSE:
            return [Step(StepKind.PROC_CLOSE, name=name)], ""
        return [Step(StepKind.PROC_KILL, name=name, force=p.force)], ""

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
        if target.casefold() in PRONOUNS:
            if active is None:
                return [], f"don't know what '{target}' refers to"
            return [self._step_for_active(active, p.intent)], ""
        if not target:
            return [], f"didn't understand '{p.raw}'"
        res = self._resolve(target, p.intent, in_span, allow_history=not p.implicit)
        if res is None or (p.implicit and not self._strict_ok(res)):
            return [], f"didn't understand '{p.raw}'"
        return [self._build_step(res, p.intent)], ""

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

    def _build_step(self, res: _Resolved, intent: Intent) -> Step:
        alts = res.alternatives or []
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

    def _app_pool(self) -> dict[str, str]:
        pool: dict[str, str] = {}
        for info in self.apps.list_apps():
            pool[_norm(info.name)] = info.name
        for name in self.apps.running_names():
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
                        cands = self.resolver.resolve(target)
                        self._record_candidates(cands)
                        return _Resolved("site", hits[kind], cands[0])
                    return _Resolved(kind, hits[kind])

        choice = self.db.get_choice(q, "target")
        if choice is not None:
            self._detail["rule"] = "choice"
            if choice.value.startswith("app:"):
                return _Resolved("app", choice.value[4:])
            if choice.value.startswith("url:"):
                return _Resolved(
                    "site", "", UrlCandidate(choice.value[4:], score=100.0, source="choice")
                )

        pool = self._app_pool()
        app_name, app_score = "", 0.0
        for key, display in pool.items():
            score = float(fuzz.WRatio(q, key)) if key else 0.0
            if key and q and set(q.split()) <= set(key.split()):
                score = max(score, APP_TOKEN_MATCH)
            if score > app_score:
                app_name, app_score = display, score
        app_alts = [d for k, d in pool.items() if d != app_name and fuzz.WRatio(q, k) >= 80]

        cands = self.resolver.resolve(target, allow_history=allow_history)
        self._record_candidates(cands)
        self._detail["app"] = {"name": app_name, "score": round(app_score, 1)}
        site = cands[0] if cands and not cands[0].novel else None
        site_alts = [c.url for c in cands[1 : 1 + MAX_ALTERNATIVES] if not c.novel]

        app_res = _Resolved(
            "app", app_name, alternatives=app_alts[:MAX_ALTERNATIVES], score=app_score
        )
        site_res = _Resolved("site", "", site, site_alts, site.score) if site else None

        if in_span or intent is Intent.GOTO:
            if site_res:
                return site_res
            if app_score >= APP_WEAK:
                return app_res
        else:
            if app_score >= APP_STRONG:
                running = {_norm(n) for n in self.apps.running_names()}
                strong_site = (
                    site is not None and site.source in STRONG_SOURCES and site.score >= STRONG_SITE
                )
                if site_res is not None and strong_site and _norm(app_name) not in running:
                    site_res.alternatives = [app_name, *(site_res.alternatives or [])]
                    return site_res
                if site is not None:
                    app_res.alternatives = [site.url, *(app_res.alternatives or [])]
                return app_res
            if site_res:
                return site_res
            if app_score >= APP_WEAK:
                return app_res
        if intent is Intent.OPEN and cands and cands[0].novel:
            return _Resolved("site", "", cands[0])
        return None
