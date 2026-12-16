"""Colours, fonts, Material 3 motion, icons and screen geometry shared by the palette and badge.

Everything here adapts to the machine it runs on: fonts fall back when missing, pixel sizes
follow the display scaling, and windows are placed on the monitor the pointer is on.
"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from typing import Any

from dex.ui.format import FAIL, INFO, OK, WARN

BG = "#0d1321"
CARD = "#11192b"
SURFACE = "#151e32"
SELECTED = "#1f3052"
BORDER = "#283a5e"
BORDER_SUBTLE = "#1e2c48"
FG = "#edf2fc"
MUTED = "#8da0c4"
ACCENT = "#64a8ff"
COLORS = {
    OK: "#5ce0b8",
    WARN: "#f6bd60",
    FAIL: "#ff7b89",
    INFO: MUTED,
    "text": FG,
    "accent": ACCENT,
    "bg": BG,
    "card": CARD,
    "panel": SURFACE,
    "border": BORDER,
    "border_subtle": BORDER_SUBTLE,
    "fg": FG,
    "muted": MUTED,
    "selected": SELECTED,
    "selected_fg": FG,
}

# First installed family wins; Tk's own default is used if none are.
TEXT_FAMILIES = ("Segoe UI Variable Text", "Segoe UI", "SF Pro Text", "Inter", "Cantarell")
DISPLAY_FAMILIES = ("Segoe UI Variable Display", "Segoe UI Variable Text", *TEXT_FAMILIES)
SEMIBOLD_FAMILIES = ("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
MONO_FAMILIES = ("Cascadia Mono", "Cascadia Code", "Consolas", "SF Mono", "DejaVu Sans Mono")

ICON_NAMES = (
    "dex",
    "ok",
    "fail",
    "warn",
    "info",
    "voice",
    "app",
    "site",
    "file",
    "copy",
    "thumb_up",
    "thumb_down",
    "system",
    "storage",
    "memory",
    "battery",
    "clock",
    "volume",
    "brightness",
)
SMALL_ICON_NAMES = ICON_NAMES[1:]


def _cubic_bezier(t: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """Evaluate a monotonic cubic-bezier curve y(x) at x = clamp(t, 0, 1)."""
    if t <= 0.0:
        return 0.0
    if t >= 1.0:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(14):
        u = 0.5 * (lo + hi)
        inv = 1.0 - u
        bx = 3.0 * inv * inv * u * x1 + 3.0 * inv * u * u * x2 + u * u * u
        if bx < t:
            lo = u
        else:
            hi = u
    u = 0.5 * (lo + hi)
    inv = 1.0 - u
    return 3.0 * inv * inv * u * y1 + 3.0 * inv * u * u * y2 + u * u * u


def emphasized_decelerate(t: float) -> float:
    """Material 3 Emphasized Decelerate easing: cubic-bezier(0.05, 0.7, 0.1, 1.0)."""
    return _cubic_bezier(t, 0.05, 0.7, 0.1, 1.0)


def emphasized_accelerate(t: float) -> float:
    """Material 3 Emphasized Accelerate easing: cubic-bezier(0.3, 0.0, 0.8, 0.15)."""
    return _cubic_bezier(t, 0.3, 0.0, 0.8, 0.15)


def lerp_color(c1: str, c2: str, t: float) -> str:
    """Linear RGB hex interpolation between two #rrggbb colors."""
    t = max(0.0, min(1.0, t))
    h1, h2 = c1.lstrip("#"), c2.lstrip("#")
    r1, g1, b1 = int(h1[0:2], 16), int(h1[2:4], 16), int(h1[4:6], 16)
    r2, g2, b2 = int(h2[0:2], 16), int(h2[2:4], 16), int(h2[4:6], 16)
    r = round(r1 + (r2 - r1) * t)
    g = round(g1 + (g2 - g1) * t)
    b = round(b1 + (b2 - b1) * t)
    return f"#{r:02x}{g:02x}{b:02x}"


def load_icons(root: tk.Misc, display_scale: float) -> dict[str, tk.PhotoImage]:
    """Slice the theme sprite sheet into named Tk PhotoImages (empty dict if unavailable)."""
    size = 48 if display_scale >= 1.35 else 32
    path = Path(__file__).resolve().parents[1] / "assets" / f"palette-{size}.png"
    if not path.is_file():
        return {}
    try:
        sheet = tk.PhotoImage(master=root, file=str(path))
        sheet_w = sheet.width()
        icons: dict[str, tk.PhotoImage] = {}
        for i, name in enumerate(ICON_NAMES):
            if (i + 1) * size > sheet_w:
                break
            icon = tk.PhotoImage(master=root, width=size, height=size)
            icon.tk.call(str(icon), "copy", str(sheet), "-from", i * size, 0, (i + 1) * size, size)
            icons[name] = icon
            if name in SMALL_ICON_NAMES:
                icons[f"{name}_sm"] = icon.subsample(2)
        return icons
    except tk.TclError:
        return {}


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


def _first_installed(root: tk.Misc, candidates: tuple[str, ...], fallback: str) -> str:
    installed = set(tkfont.families(root))
    for name in candidates:
        if name in installed:
            return name
    return fallback


def family(root: tk.Misc) -> str:
    default = str(tkfont.nametofont("TkDefaultFont", root=root).actual("family"))
    return _first_installed(root, TEXT_FAMILIES, default)


def display_family(root: tk.Misc) -> str:
    return _first_installed(root, DISPLAY_FAMILIES, family(root))


def font_semibold(root: tk.Misc, size: int) -> tuple[str, ...]:
    installed = set(tkfont.families(root))
    for name in SEMIBOLD_FAMILIES:
        if name in installed:
            return (name, size)  # type: ignore[return-value]
    return (family(root), size, "bold")  # type: ignore[return-value]


def mono_family(root: tk.Misc) -> str:
    return _first_installed(root, MONO_FAMILIES, "TkFixedFont")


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
