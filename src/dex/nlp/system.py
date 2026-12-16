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
_SET = re.compile(
    rf"(?:(?:set|turn|put) )?(?:(?:the|my) )?({_LEVEL}) (?:to |at )?"
    r"(\d+\s*%?|half|maximum|max|minimum|min)"
)
_EXTREME = re.compile(rf"(max|maximum|min|minimum) (?:(?:the|my) )?({_LEVEL})")
_AMOUNT = r"(?: (?:by )?(?P<amount>\d+)\s*%?)?"
_CHANGE = re.compile(
    rf"(?:(?:(?:turn )?(?:(?:the|my) )?{_LEVEL}|turn it) (?P<dir>up|down)"
    r"|(?P<verb>raise|increase|lower|decrease|turn up|turn down) "
    rf"(?:(?:the|my) )?{_LEVEL}"
    r"|(?:(?:make|i need) (?:the |my )?(?:screen |display |it )"
    r"(?:(?:a little|a bit) )?)?(?P<adj>brighter|dimmer|louder|quieter))"
    + _AMOUNT
    + r"(?P<small> (?:a bit|a little))?"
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
    if re.fullmatch(r"what(?: time is it|(?:'s| is) the time)", text):
        return "time", 0
    if re.fullmatch(
        r"what(?: day is it|(?:'s| is) (?:today's date|the date(?: today)?))", text
    ):
        return "date", 0
    query = _QUERY.sub("", text, count=1)
    if m := _STORAGE.fullmatch(query):
        drive = m[1]
        return ("storage:" + drive.upper() if drive else "storage"), 0
    for action, pattern in _READINGS.items():
        if re.fullmatch(pattern, query):
            return action, 0
    if m := _SET.fullmatch(text):
        level = m[2].rstrip("% ")
        value = {"half": 50, "max": 100, "maximum": 100, "min": 0, "minimum": 0}
        return m[1].split()[-1] + "_set", value[level] if level in value else _percent(level)
    if m := _EXTREME.fullmatch(text):
        return m[2].split()[-1] + "_set", 100 if m[1].startswith("max") else 0
    if m := _CHANGE.fullmatch(text):
        direction = m["dir"] or m["verb"] or m["adj"]
        display = direction in ("brighter", "dimmer") or "brightness" in text
        action = "brightness_step" if display else "volume_step"
        up = direction in ("up", "raise", "increase", "turn up", "louder", "brighter")
        small = m["small"] or "a little" in text or "a bit" in text
        amount = _percent(m["amount"] or ("5" if small else "10"))
        return action, amount if up else -amount
    for action, pattern in _SIMPLE.items():
        if re.fullmatch(pattern, text):
            return action, 0
    return None
