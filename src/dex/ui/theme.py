"""Flight color tokens and native display metrics."""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from typing import Any

from dex.ui.format import FAIL, INFO, OK, WARN

BG = "#0A1120"
CARD = "#101C30"
SURFACE = "#172942"
SELECTED = "#203E61"
BORDER = "#2A405E"
BORDER_SUBTLE = "#1A2A43"
FG = "#EDF6FF"
MUTED = "#A4BAD4"
ACCENT = "#8CCBFF"
ICE = "#95F1DE"
COLORS = {
    OK: ICE,
    WARN: "#FFCA84",
    FAIL: "#FF90A1",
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
TEXT_FAMILIES = (
    "Segoe UI Variable Text",
    "Segoe UI",
    "SF Pro Text",
    "Inter",
    "Liberation Sans",
    "DejaVu Sans",
)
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
    "settings",
    "browser",
    "shortcuts",
    "files",
    "behavior",
    "apps",
    "sites",
    "agents",
    "contexts",
    "about",
    "return",
    "close",
    "search",
    "history",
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
    from PIL import Image, ImageTk

    size = 48 if display_scale >= 1.35 else 32
    path = Path(__file__).resolve().parents[1] / "assets" / f"palette-{size}.png"
    if not path.is_file():
        return {}
    try:
        icons: dict[str, tk.PhotoImage] = {}
        # Resize the entire sheet once. Tk subsampling drops thin strokes at 125% DPI.
        with Image.open(path) as sheet:
            side = round(20 * display_scale)
            raster = sheet.convert("RGBA").resize(
                (side * len(ICON_NAMES), side), Image.Resampling.LANCZOS
            )
        source = ImageTk.PhotoImage(raster, master=root)
        for i, name in enumerate(ICON_NAMES):
            icon = tk.PhotoImage(master=root, width=side, height=side)
            icon.tk.call(str(icon), "copy", str(source), "-from", i * side, 0, (i + 1) * side, side)
            icons[name] = icon
            if name in SMALL_ICON_NAMES:
                icons[name + "_sm"] = icon
        return icons
    except tk.TclError:
        return {}


def style_window(window: tk.Misc, *, caption: bool = False, rounded: bool = False) -> None:
    """Keep the desktop accent out of the window frame on Windows 11."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        from dex.adapters.winutil import tk_toplevel_hwnd

        hwnd = ctypes.c_void_p(tk_toplevel_hwnd(window.winfo_id()))

        def set_attribute(key: int, value: int) -> None:
            pref = ctypes.c_uint32(value)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, key, ctypes.byref(pref), ctypes.sizeof(pref)
            )

        set_attribute(34, 0xFFFFFFFE)  # DWMWA_BORDER_COLOR = DWMWA_COLOR_NONE
        if rounded:
            set_attribute(33, 2)  # DWMWA_WINDOW_CORNER_PREFERENCE = DWMWCP_ROUND
        if caption:
            set_attribute(20, 1)  # DWMWA_USE_IMMERSIVE_DARK_MODE
            rgb = BG.lstrip("#")
            set_attribute(35, int(rgb[4:] + rgb[2:4] + rgb[:2], 16))  # caption COLORREF
    except (AttributeError, OSError, tk.TclError):
        pass  # DWM styling is optional on older Windows.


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
    return _first_installed(root, TEXT_FAMILIES, "") or str(
        tkfont.nametofont("TkDefaultFont", root=root).actual("family")
    )


def display_family(root: tk.Misc) -> str:
    return _first_installed(root, DISPLAY_FAMILIES, "") or family(root)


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
