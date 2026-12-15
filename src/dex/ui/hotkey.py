from __future__ import annotations

import ctypes
import logging
import sys
import threading
from collections.abc import Callable

from dex.keys import parse_combo, vk_of

log = logging.getLogger("dex.hotkey")

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

_MASKS = {"alt": MOD_ALT, "ctrl": MOD_CONTROL, "shift": MOD_SHIFT, "win": MOD_WIN}


def key_is_down(vk: int) -> bool:
    """Physical state of a virtual key right now (Windows only)."""
    if sys.platform != "win32":
        return False
    return bool(ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000)


def default_hotkeys() -> dict[str, str]:
    palette = "cmd+shift+space" if sys.platform == "darwin" else "ctrl+alt+space"
    return {"palette": palette, "voice": "ctrl+alt+d"}


def parse_hotkey(spec: str) -> tuple[int, int]:
    """'ctrl+alt+space' -> (modifier mask, Windows virtual-key code)."""
    combo = parse_combo(spec)
    if not combo.mods:
        raise ValueError(f"hotkey needs at least one modifier and a key: {spec!r}")
    mask = 0
    for m in combo.mods:
        mask |= _MASKS[m]
    return mask, vk_of(combo.key)


def to_pynput(spec: str) -> str:
    parts = [p.strip().lower() for p in spec.split("+") if p.strip()]
    *mods, key = parts
    mapped = {"control": "ctrl", "option": "alt", "win": "cmd", "super": "cmd", "meta": "cmd"}
    out = [f"<{mapped.get(m, m)}>" for m in mods]
    out.append(f"<{key}>" if len(key) > 1 else key)
    return "+".join(out)


class HotkeyListener:
    """Registers global hotkeys. Callbacks run on the listener thread and must be quick."""

    def __init__(self, bindings: dict[str, tuple[str, Callable[[], None]]]) -> None:
        self.bindings = bindings
        self.errors: dict[str, str] = {}
        self.registered: dict[str, str] = {}
        self.backend = "none"
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._pynput: object | None = None

    def start(self) -> None:
        if sys.platform == "win32":
            self.backend = "RegisterHotKey"
            self._thread = threading.Thread(target=self._win_loop, name="dex-hotkeys", daemon=True)
            self._thread.start()
            self._ready.wait(5)
        else:
            self._start_pynput()

    def stop(self) -> None:
        if sys.platform == "win32":
            if self._thread is not None and self._thread_id:
                ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
                self._thread.join(2)
        elif self._pynput is not None:
            self._pynput.stop()  # type: ignore[attr-defined]

    def _win_loop(self) -> None:
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()
        ids: dict[int, str] = {}
        for i, (name, (spec, _cb)) in enumerate(self.bindings.items(), start=1):
            try:
                mods, vk = parse_hotkey(spec)
            except ValueError as exc:
                self.errors[name] = str(exc)
                continue
            if user32.RegisterHotKey(None, i, mods | MOD_NOREPEAT, vk):
                ids[i] = name
                self.registered[name] = spec
            else:
                err = ctypes.get_last_error() or kernel32.GetLastError()
                self.errors[name] = f"{spec} is already in use or invalid (error {err})"
                log.warning("hotkey %s: %s", name, self.errors[name])
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY and int(msg.wParam) in ids:
                    cb = self.bindings[ids[int(msg.wParam)]][1]
                    try:
                        cb()
                    except Exception:
                        log.exception("hotkey callback failed")
        finally:
            for i in ids:
                user32.UnregisterHotKey(None, i)

    def _start_pynput(self) -> None:
        try:
            from pynput import keyboard
        except Exception as exc:
            self.backend = "unavailable"
            for name in self.bindings:
                self.errors[name] = f"pynput not available ({exc}); hotkeys disabled"
            log.warning("global hotkeys disabled: pynput import failed: %s", exc)
            return
        self.backend = "pynput"
        mapping = {to_pynput(spec): cb for spec, cb in self.bindings.values()}
        try:
            listener = keyboard.GlobalHotKeys(mapping)
            listener.start()
        except Exception as exc:
            for name in self.bindings:
                self.errors[name] = f"pynput failed: {exc}"
            return
        self._pynput = listener
        self.registered = {name: spec for name, (spec, _cb) in self.bindings.items()}
