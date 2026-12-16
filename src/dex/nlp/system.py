"""Deterministic whole-clause commands. A question never invokes a level change."""

from __future__ import annotations

import re

from dex.nlp.itn import number_fold

_QUERY = re.compile(
    r"(?:(?:check|show(?: me)?|tell me|get|read|what(?:'s| is)|how much) )?"
    r"(?:(?:the|my) )?(?:current )?"
)
_STORAGE = re.compile(
    r"(?:available |free |remaining )?(?:storage(?: space| usage)?|disk(?: space| usage)?|space)"
    r"(?: (?:do i have|is there|is))?(?: (?:left|free|available|remaining))?"
    r"(?: on (?:my |the )?(?:(?:drive )?([a-z]):?(?: drive)?|pc|laptop|computer))?"
)
_READINGS = {
    "volume_get": r"(?:sound |audio |system )?volume(?: level| set to| at)?|am i muted"
    r"|is (?:my |the )?(?:computer|audio|sound|volume) muted",
    "brightness_get": r"(?:(?:screen|display) )?brightness(?: level| set to| at)?"
    r"|how bright is (?:my |the )?(?:screen|display)",
    "battery": r"battery(?: level| status| percentage| life| charge)?"
    r"(?: do i have| is)?(?: left| remaining)?|am i plugged in",
    "memory": r"(?:ram|memory)(?: usage|(?: is)? (?:available|free|left)| do i have(?: left)?)?",
    "cpu": r"(?:cpu|processor)(?: usage| load)?",
    "uptime": r"(?:system )?uptime|how long has (?:my |the )?(?:pc|computer|laptop) been on",
    "system_status": r"(?:system|computer|pc|laptop) (?:status|stats|overview|health)",
}
_LEVEL = r"(?:volume|(?:(?:screen|display) )?brightness)"
_SET = re.compile(rf"(?:(?:set|turn|put) )?(?:(?:the|my) )?({_LEVEL}) (?:to |at )?(\d+)\s*%?")
_AMOUNT = r"(?: (?:by )?(?P<amount>\d+)\s*%?)?"
_CHANGE = re.compile(
    rf"(?:(?:(?:turn )?(?:(?:the|my) )?{_LEVEL}|turn it) (?P<dir>up|down)"
    r"|(?P<verb>raise|increase|lower|decrease|turn up|turn down) "
    rf"(?:(?:the|my) )?{_LEVEL}"
    r"|(?:make (?:the |my )?(?:screen |display |it ))?(?P<adj>brighter|dimmer|louder|quieter))"
    + _AMOUNT
)
_SIMPLE = {
    "lock": r"lock(?: (?:(?:the|my) (?:screen|computer|pc|laptop|device)|it))?",
    "mute": r"mute(?: (?:the )?(?:volume|sound|audio))?",
    "unmute": r"unmute(?: (?:the )?(?:volume|sound|audio))?",
    "mute_toggle": r"toggle mute",
    "media:play_pause": r"pause|play|resume|play pause",
    "media:next": r"(?:next|skip)(?: (?:track|song))?",
    "media:previous": r"previous(?: (?:track|song))?|(?:last|go back a) (?:track|song)",
}


def _percent(digits: str) -> int:
    return min(100, int(digits.lstrip("0")[:3] or "0"))


def parse_system(clause: str) -> tuple[str, int] | None:
    """Return (action[:name], value). Named actions carry a media key or drive letter."""
    text = number_fold(" ".join(clause.lower().split()).rstrip(".!?,;: ")).replace("’", "'")
    text = re.sub(r"(\d+)\s*per\s*cent\b", r"\1%", text)
    query = _QUERY.sub("", text, count=1)
    if m := _STORAGE.fullmatch(query):
        drive = m[1]
        return ("storage:" + drive.upper() if drive else "storage"), 0
    for action, pattern in _READINGS.items():
        if re.fullmatch(pattern, query):
            return action, 0
    if m := _SET.fullmatch(text):
        return m[1].split()[-1] + "_set", _percent(m[2])
    if m := _CHANGE.fullmatch(text):
        direction = m["dir"] or m["verb"] or m["adj"]
        display = direction in ("brighter", "dimmer") or "brightness" in text
        action = "brightness_step" if display else "volume_step"
        up = direction in ("up", "raise", "increase", "turn up", "louder", "brighter")
        amount = _percent(m["amount"] or "10")
        return action, amount if up else -amount
    for action, pattern in _SIMPLE.items():
        if re.fullmatch(pattern, text):
            return action, 0
    return None
