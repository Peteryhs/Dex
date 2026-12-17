"""Decides when a launcher bar has been left and should close.

Windows does not always give a background process the keyboard, and Tk reports no focus change
for a window that never had it. So the bar is watched while it is up: it closes when it loses
the keyboard, when another window takes over, or on any click outside it.
"""

from __future__ import annotations

import sys
from typing import Any


class DismissRule:
    """Pure logic, fed one observation per tick."""

    def __init__(self, ours: int, foreground: int) -> None:
        self.ours = ours
        self.initial = foreground
        self.had_focus = False

    def should_close(self, foreground: int, clicked_outside: bool) -> bool:
        if clicked_outside:
            return True
        if foreground == self.ours:
            self.had_focus = True
            return False
        if not foreground:
            return False  # Windows reports no window for a moment while switching
        return self.had_focus or foreground != self.initial


class Watcher:
    """Reads the foreground window and mouse buttons for `DismissRule` (Windows only)."""

    def __init__(self, hwnd: int) -> None:
        import ctypes
        from ctypes import wintypes

        from dex.adapters import ui_win

        self._injected_clicks = ui_win.injected_clicks
        self._ctypes, self._types = ctypes, wintypes
        user32: Any = ctypes.WinDLL("user32")  # private handle: argtypes stay local
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        self._user32 = user32
        self.hwnd = hwnd
        self._down: set[int] = set()
        self._clicked()  # forget clicks from before the bar opened
        self.rule = DismissRule(hwnd, self._foreground())

    def _foreground(self) -> int:
        return int(self._user32.GetForegroundWindow() or 0)

    def _clicked(self) -> bool:
        # left, right, middle; the low bit catches a click that began and ended between ticks
        states = {vk: self._user32.GetAsyncKeyState(vk) for vk in (0x01, 0x02, 0x04)}
        pressed = any(v & 0x8001 and k not in self._down for k, v in states.items())
        self._down = {k for k, v in states.items() if v & 0x8000}
        return pressed

    def _pointer_outside(self) -> bool:
        point, rect = self._types.POINT(), self._types.RECT()
        self._user32.GetCursorPos(self._ctypes.byref(point))
        self._user32.GetWindowRect(self.hwnd, self._ctypes.byref(rect))
        return not (rect.left <= point.x < rect.right and rect.top <= point.y < rect.bottom)

    def clicked_outside(self) -> bool:
        from dex.adapters import ui_win

        clicked = self._clicked()
        injected = self._injected_clicks != ui_win.injected_clicks
        self._injected_clicks = ui_win.injected_clicks
        return clicked and not injected and self._pointer_outside()

    def should_close(self) -> bool:
        clicked = self._clicked() and self._pointer_outside()
        return self.rule.should_close(self._foreground(), clicked)


def watcher(hwnd: int) -> Watcher | None:
    return Watcher(hwnd) if sys.platform == "win32" else None
