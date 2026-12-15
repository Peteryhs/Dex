from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from dex.nlp.itn import number_fold
from dex.types import Intent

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
}

VERBS: list[tuple[str, Intent]] = sorted(
    ((p, i) for i, phrases in _PHRASES.items() for p in phrases),
    key=lambda pi: -len(pi[0]),
)
SINK_VERBS = ("tell", "ask", "say", "type", "search for", "search", "google", "look up")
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
_FILE_EXTENSIONS = {
    "txt", "md", "py", "js", "ts", "json", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
    "png", "jpg", "jpeg", "gif", "exe", "zip", "csv", "log", "toml", "yaml", "yml", "html",
}  # fmt: skip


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


def match_verb(text: str) -> tuple[str, Intent, str] | None:
    for rx, phrase, intent in _VERB_RE:
        m = rx.match(text)
        if m:
            return phrase, intent, text[m.end() :].lstrip(" ,:")
    return None


def starts_with_verb(text: str) -> bool:
    return match_verb(text) is not None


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
) -> Parsed:
    clause = clause.strip()
    system = parse_system(clause)
    if system is not None:
        return Parsed(Intent.SYSTEM, action=system[0], value=system[1], raw=clause)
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
    return Parsed(
        intent,
        target=clean_target(rest),
        force=intent is Intent.KILL and phrase.startswith("force"),
        verb=phrase,
        raw=clause,
    )
