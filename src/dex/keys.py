"""Shared key table: combo parsing for hotkeys, in-app key presses and spoken key phrases."""

from __future__ import annotations

import re
from dataclasses import dataclass

from dex.nlp.itn import number_fold

MOD_ORDER = ("ctrl", "alt", "shift", "win")
MOD_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl", "alt": "alt", "option": "alt", "shift": "shift",
    "win": "win", "windows": "win", "super": "win", "cmd": "win", "meta": "win",
}  # fmt: skip
NAMED_KEYS = {
    "space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "backspace": 0x08, "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pagedown": 0x22, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
}  # fmt: skip
PUNCTUATION = {
    ",": 0xBC, ".": 0xBE, "/": 0xBF, ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD,
    "-": 0xBD, "=": 0xBB, "`": 0xC0,
}  # fmt: skip
EXTENDED = {"insert", "delete", "home", "end", "pageup", "pagedown", "left", "up", "right", "down"}
CANONICAL = {"return": "enter", "escape": "esc"}
VK_MODS = {"ctrl": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}


@dataclass(frozen=True)
class Combo:
    mods: tuple[str, ...]
    key: str

    def __str__(self) -> str:
        return "+".join([*self.mods, self.key])


def is_named_key(key: str) -> bool:
    return key in NAMED_KEYS or _is_function_key(key)


def _is_function_key(key: str) -> bool:
    return key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24


def valid_key(key: str) -> bool:
    return (
        is_named_key(key)
        or key in PUNCTUATION
        or (len(key) == 1 and key.isascii() and key.isalnum())
    )


def vk_of(key: str) -> int:
    if key in NAMED_KEYS:
        return NAMED_KEYS[key]
    if key in PUNCTUATION:
        return PUNCTUATION[key]
    if _is_function_key(key):
        return 0x70 + int(key[1:]) - 1
    if len(key) == 1 and key.isalnum():
        return ord(key.upper())
    raise ValueError(f"unknown key {key!r}")


def parse_combo(spec: str) -> Combo:
    """'ctrl+shift+p' -> Combo(('ctrl','shift'), 'p'); raises ValueError when invalid."""
    text = spec.strip().lower()
    if text.endswith("++"):  # "ctrl++" means ctrl and the plus key
        parts = [p for p in text[:-2].split("+") if p] + ["="]
    else:
        parts = [p.strip() for p in text.split("+") if p.strip()]
    if not parts:
        raise ValueError(f"empty key combination: {spec!r}")
    *mod_names, key = parts
    mods: set[str] = set()
    for m in mod_names:
        if m not in MOD_ALIASES:
            raise ValueError(f"unknown modifier {m!r} in {spec!r}")
        mods.add(MOD_ALIASES[m])
    key = CANONICAL.get(key, key)
    if not valid_key(key):
        raise ValueError(f"unknown key {key!r} in {spec!r}")
    return Combo(tuple(m for m in MOD_ORDER if m in mods), key)


def normalize_combo(spec: str) -> str:
    return str(parse_combo(spec))


def spoken_to_combo(text: str) -> str | None:
    """Spoken key specs ("control shift p", "alt f four", "page down") -> 'ctrl+shift+p'."""
    folded = number_fold(text.lower().strip().rstrip(".!?,;:"))
    folded = re.sub(r"\bpage\s+(up|down)\b", r"page\1", folded)
    folded = re.sub(r"\bf\s+(\d{1,2})\b", r"f\1", folded)
    tokens = [t for t in re.split(r"[+\s]+", folded) if t]
    if not tokens:
        return None
    *mod_names, key = tokens
    if any(m not in MOD_ALIASES for m in mod_names):
        return None
    key = CANONICAL.get(key, key)
    if not valid_key(key):
        return None
    if not mod_names and not is_named_key(key):
        return None  # a bare letter, digit or symbol is a click target, not a key press
    try:
        return normalize_combo("+".join([*mod_names, key]))
    except ValueError:
        return None
