from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from dex.files import ALL_EXTENSIONS
from dex.nlp.itn import number_fold
from dex.types import Intent
from dex.workflows.words import parse_rec, workflow_words

if TYPE_CHECKING:
    from dex.nlp.embeddings import Embedder

_PHRASES: dict[Intent, tuple[str, ...]] = {
    Intent.OPEN: ("open", "launch", "start", "run", "bring up", "pull up", "show me"),
    Intent.GOTO: ("go to", "navigate to", "head to", "visit", "take me to", "load"),
    Intent.FOCUS: ("switch to", "focus on", "focus", "jump to", "go back to"),
    Intent.CLOSE: ("close", "quit", "exit"),
    Intent.KILL: ("force kill", "force quit", "force close", "kill", "terminate", "end task"),
    Intent.RESTART: ("restart", "relaunch", "reboot"),
    Intent.TELL: ("tell", "ask"),
    Intent.CLICK: ("click on", "click", "press", "tap", "select", "hit"),
    Intent.SEARCH: ("search for", "search", "google", "look up"),
    Intent.REVEAL: ("reveal", "find", "show"),
    Intent.TYPE: ("type in", "enter text", "type", "write"),
}

VERBS: list[tuple[str, Intent]] = sorted(
    ((p, i) for i, phrases in _PHRASES.items() for p in phrases),
    key=lambda pi: -len(pi[0]),
)
SINK_VERBS = (
    "tell", "ask", "say", "type in", "enter text", "type", "write", "search for", "search",
    "google", "look up",
)  # fmt: skip
TYPE_VERBS = ("type in", "enter text", "type", "write")
ORIGIN_WORDS = {
    "this", "here", "this window", "this app", "current window", "active window",
    "this program", "the current window", "current", "active",
}  # fmt: skip
FALLBACK_INTENTS = {Intent.OPEN, Intent.GOTO, Intent.FOCUS, Intent.SEARCH}
FALLBACK_THRESHOLD = 0.75
PRONOUNS = {"it", "that", "them", "there", "this"}

_VERB_RE = [(re.compile(rf"^{re.escape(p)}(?=\s|$)", re.I), p, i) for p, i in VERBS]
_SINK_RE = [re.compile(rf"^{re.escape(p)}(?=\s|$)", re.I) for p in SINK_VERBS]
_TRAILING_NOUNS = re.compile(r"\s+(?:page|website|site|app|tab|window)$", re.I)
_LEADING_ARTICLES = re.compile(r"^(?:the|my|a|an)\s+", re.I)
_POSSESSIVE = re.compile(r"(?<=\w)['\u2019]s\b")


_PFX = r"(?:(?:set|turn|put)\s+)?(?:(?:the|my)\s+)?"
_PCT = r"\s*(?:%|percent)?"
_SYSTEM_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"^lock(?:\s+(?:(?:the|my)\s+(?:screen|computer|pc|laptop|device)|it))?$", re.I),
        "lock",
    ),
    (re.compile(rf"^{_PFX}volume\s+(?:(?:to|at)\s+)?(\d+){_PCT}$", re.I), "volume_set"),
    (
        re.compile(
            r"^(?:turn\s+(?:it|(?:the\s+)?volume)|(?:the\s+)?volume)\s+(up|down)"
            rf"(?:\s+(?:by\s+)?(\d+){_PCT})?$",
            re.I,
        ),
        "volume_step",
    ),
    (re.compile(r"^(louder|quieter)$", re.I), "volume_step"),
    (re.compile(r"^(?:un)?mute(?:\s+(?:the\s+)?(?:volume|sound|audio))?$", re.I), "mute_toggle"),
    (re.compile(r"^(?:pause|play|resume|play\s+pause)$", re.I), "media:play_pause"),
    (
        re.compile(r"^(?:next(?:\s+(?:track|song))?|skip(?:\s+(?:track|song))?)$", re.I),
        "media:next",
    ),
    (
        re.compile(
            r"^(?:previous(?:\s+(?:track|song))?|last\s+(?:track|song)"
            r"|go\s+back\s+a\s+(?:track|song))$",
            re.I,
        ),
        "media:previous",
    ),
]
DEFAULT_STEP = 10


def parse_system(clause: str) -> tuple[str, int] | None:
    """Whole-clause system commands -> (action, value). Media actions are 'media:<key>'."""
    text = number_fold(clause.strip().rstrip(".!?,;: "))
    for rx, action in _SYSTEM_PATTERNS:
        m = rx.match(text)
        if m is None:
            continue
        if action == "volume_set":
            return action, max(0, min(100, int(m.group(1))))
        if action == "volume_step":
            sign = 1 if m.group(1).lower() in ("up", "louder") else -1
            amount = DEFAULT_STEP
            if rx.groups >= 2 and m.group(2):
                amount = int(m.group(2))
            return action, sign * max(0, min(100, amount))
        return action, 0
    return None


_LITERAL = re.compile(
    r"^(?:https?://)?(?P<host>[a-z0-9-]+(?:\.[a-z0-9-]+)+)(?::\d+)?(?:/\S*)?$", re.I
)
_FILE_EXTENSIONS = ALL_EXTENSIONS | {"txt", "doc", "docx", "xls", "xlsx", "ppt", "pptx"}


def literal_url(target: str) -> str | None:
    """'google.com' / 'http://x.io/a' -> an openable URL, else None."""
    text = target.strip()
    m = _LITERAL.match(text)
    if m is None:
        return None
    tld = m.group("host").rsplit(".", 1)[1].lower()
    if not tld.isalpha() or len(tld) < 2 or tld in _FILE_EXTENSIONS:
        return None
    return text if re.match(r"https?://", text, re.I) else f"https://{text}"


DEFAULT_KEY_ALIASES: dict[str, str] = {
    "copy": "ctrl+c", "paste": "ctrl+v", "cut": "ctrl+x", "undo": "ctrl+z", "redo": "ctrl+y",
    "select all": "ctrl+a", "save": "ctrl+s", "new tab": "ctrl+t", "close tab": "ctrl+w",
    "reopen tab": "ctrl+shift+t", "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab",
    "reload": "f5", "refresh": "f5", "go back": "alt+left", "go forward": "alt+right",
    "zoom in": "ctrl+=", "zoom out": "ctrl+-", "fullscreen": "f11", "scroll down": "pagedown",
    "scroll up": "pageup", "scroll to top": "ctrl+home", "scroll to bottom": "ctrl+end",
    "send": "enter", "submit": "enter",
}  # fmt: skip
_ALIAS_SUFFIX = re.compile(r"\s+(?:this|it|that)$")
_ORIGINISH = r"(?:this|it|that|this window|the window|current window|active window|this app)"
_WINDOW_CLOSE = re.compile(rf"^close\s+{_ORIGINISH}$", re.I)
_WINDOW_STATE = re.compile(r"^(minimize|maximize|restore)(?:\s+(?P<t>.+))?$", re.I)
_WINDOW_SNAP = re.compile(
    r"^(?:snap|move|put)\s+(?:(?P<t>.+?)\s+)?(?:to\s+)?(?:the\s+)?(?P<d>left|right)"
    r"(?:\s+(?:side|half))?$",
    re.I,
)


def key_aliases(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    merged = dict(DEFAULT_KEY_ALIASES)
    merged.update(extra or {})
    return merged


def parse_key_alias(clause: str, aliases: Mapping[str, str]) -> str | None:
    text = " ".join(clause.lower().strip().rstrip(".!?,;: ").split())
    if text in aliases:
        return aliases[text]
    trimmed = _ALIAS_SUFFIX.sub("", text)
    if trimmed != text and trimmed in aliases:
        return aliases[trimmed]
    return None


def parse_window_op(clause: str) -> tuple[str, str] | None:
    """Whole-clause window commands -> (action, target); target '' means the current window."""
    text = " ".join(clause.strip().rstrip(".!?,;: ").split())
    if _WINDOW_CLOSE.match(text):
        return "close", ""
    m = _WINDOW_STATE.match(text)
    if m:
        return m.group(1).lower(), _window_target(m.group("t"))
    m = _WINDOW_SNAP.match(text)
    if m:
        return f"snap_{m.group('d').lower()}", _window_target(m.group("t"))
    return None


def _window_target(raw: str | None) -> str:
    target = clean_target(raw or "")
    return "" if target.lower() in ORIGIN_WORDS or target.lower() in ("it", "that") else target


def parse_whole_clause(clause: str, aliases: Mapping[str, str] | None = None) -> Parsed | None:
    rec = parse_rec(clause)
    if rec is not None:
        return Parsed(Intent.REC, action=rec[0], target=rec[1], raw=clause)
    system = parse_system(clause)
    if system is not None:
        return Parsed(Intent.SYSTEM, action=system[0], value=system[1], raw=clause)
    combo = parse_key_alias(clause, DEFAULT_KEY_ALIASES if aliases is None else aliases)
    if combo is not None:
        return Parsed(Intent.KEYS, combo=combo, raw=clause)
    op = parse_window_op(clause)
    if op is not None:
        raw = " ".join(clause.lower().split())
        pronoun = bool(re.search(r"\b(it|that)$", raw)) and not op[1]
        return Parsed(
            Intent.WINDOW, action=op[0], target=op[1], raw=clause, verb="it" if pronoun else ""
        )
    return None


@dataclass
class Parsed:
    intent: Intent
    target: str = ""
    payload: str = ""
    agent: str = ""
    force: bool = False
    implicit: bool = False
    verb: str = ""
    raw: str = ""
    action: str = ""
    value: int = 0
    combo: str = ""


def match_verb(text: str) -> tuple[str, Intent, str] | None:
    for rx, phrase, intent in _VERB_RE:
        m = rx.match(text)
        if m:
            return phrase, intent, text[m.end() :].lstrip(" ,:")
    return None


def starts_with_verb(text: str) -> bool:
    return match_verb(text) is not None


def starts_with_type(text: str) -> bool:
    return any(re.match(rf"{re.escape(v)}(?=\s|$)", text, re.I) for v in TYPE_VERBS)


def starts_with_sink(text: str) -> bool:
    return any(rx.match(text) for rx in _SINK_RE)


def clean_target(text: str) -> str:
    text = _POSSESSIVE.sub("", text.strip())
    text = " ".join(text.split())
    prev = None
    while prev != text:
        prev = text
        text = _LEADING_ARTICLES.sub("", text)
        text = _TRAILING_NOUNS.sub("", text)
    return text.strip()


def _split_agent(rest: str, aliases: Iterable[str]) -> tuple[str, str]:
    for alias in sorted(aliases, key=len, reverse=True):
        m = re.match(rf"{re.escape(alias)}\b", rest, re.I)
        if m:
            return alias, rest[m.end() :].strip()
    first, _, tail = rest.partition(" ")
    return first, tail.strip()


def _strip_connector(payload: str) -> str:
    return re.sub(r"^(?:to|that|:)\s+", "", payload.strip(), flags=re.I).strip()


def _parse_tell(rest: str, verb: str, raw: str, aliases: Iterable[str]) -> Parsed:
    agent, remainder = _split_agent(rest, aliases)
    return Parsed(Intent.TELL, agent=agent, payload=_strip_connector(remainder), verb=verb, raw=raw)


def _embedding_fallback(clause: str, embedder: Embedder) -> tuple[Intent, str] | None:
    first, _, rest = clause.partition(" ")
    if not rest:
        return None
    phrases = [(p, i) for p, i in VERBS if i in FALLBACK_INTENTS]
    vecs = embedder.embed([first.lower()] + [p for p, _ in phrases])
    query = vecs[0]
    best_score = -1.0
    best_intent: Intent | None = None
    for k, (_, intent) in enumerate(phrases, start=1):
        score = float(sum(float(a) * float(b) for a, b in zip(query, vecs[k], strict=True)))
        if score > best_score:
            best_score, best_intent = score, intent
    if best_intent is not None and best_score >= FALLBACK_THRESHOLD:
        return best_intent, rest.strip()
    return None


def parse_clause(
    clause: str,
    agent_aliases: Iterable[str] = (),
    embedder: Embedder | None = None,
    key_aliases: Mapping[str, str] | None = None,
) -> Parsed:
    clause = clause.strip()
    whole = parse_whole_clause(clause, key_aliases)
    if whole is not None:
        return whole
    named = workflow_words(clause)
    if named:
        return Parsed(Intent.WORKFLOW, target=named, raw=clause)
    hit = match_verb(clause)
    if hit is None:
        if embedder is not None:
            fb = _embedding_fallback(clause, embedder)
            if fb is not None:
                intent, rest = fb
                verb = clause.split(" ", 1)[0]
                return Parsed(intent, target=clean_target(rest), verb=verb, raw=clause)
        return Parsed(Intent.OPEN, target=clean_target(clause), implicit=True, raw=clause)
    phrase, intent, rest = hit
    if intent is Intent.TELL:
        return _parse_tell(rest, phrase, clause, agent_aliases)
    if intent is Intent.SEARCH:
        return Parsed(intent, target=rest.strip(), verb=phrase, raw=clause)
    if intent is Intent.TYPE:
        return Parsed(intent, payload=rest.strip(), verb=phrase, raw=clause)
    return Parsed(
        intent,
        target=clean_target(rest),
        force=intent is Intent.KILL and phrase.startswith("force"),
        verb=phrase,
        raw=clause,
    )
