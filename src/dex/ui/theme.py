"""Colours, fonts and screen geometry shared by the palette and the badge.

Everything here adapts to the machine it runs on: fonts fall back when missing, pixel sizes
follow the display scaling, and windows are placed on the monitor the pointer is on.
"""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import font as tkfont
from typing import Any

from dex.ui.format import FAIL, INFO, OK, WARN

BG = "#16171d"
SURFACE = "#1e2028"
SELECTED = "#2b2a42"
BORDER = "#34364a"
FG = "#f1f2f6"
MUTED = "#9aa0aa"
ACCENT = "#9d8cff"
COLORS = {OK: "#7fd18b", WARN: "#f0b24a", FAIL: "#f06a6a", INFO: MUTED, "text": FG}

# First installed family wins; Tk's own default is used if none are.
TEXT_FAMILIES = ("Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Inter", "Cantarell")


def enable_dpi_awareness() -> None:
    """Render at native resolution on scaled displays. Must run before the first Tk window."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # system aware: Windows 8.1+
        except (AttributeError, OSError):
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def family(root: tk.Misc) -> str:
    installed = set(tkfont.families(root))
    for name in TEXT_FAMILIES:
        if name in installed:
            return name
    return str(tkfont.nametofont("TkDefaultFont", root=root).actual("family"))


def scale(root: tk.Misc) -> float:
    """Pixels per design pixel: 1.0 at 100% display scaling, 1.5 at 150%."""
    return max(1.0, root.winfo_fpixels("1i") / 96.0)


def work_area(window: tk.Misc) -> tuple[int, int, int, int]:
    """(left, top, width, height) of the usable area on the monitor under the pointer."""
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes

            class MonitorInfo(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            user32: Any = ctypes.WinDLL("user32")  # private handle: argtypes stay local
            user32.MonitorFromPoint.restype = wintypes.HMONITOR
            user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]
            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            monitor = user32.MonitorFromPoint(point, 2)  # MONITOR_DEFAULTTONEAREST
            info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
            if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                r = info.rcWork
                return r.left, r.top, r.right - r.left, r.bottom - r.top
        except Exception:
            pass
    return 0, 0, window.winfo_screenwidth(), window.winfo_screenheight()
