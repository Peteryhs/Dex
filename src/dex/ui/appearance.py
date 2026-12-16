"""Non-blocking native appearance hints for the Tk interface."""

from __future__ import annotations

import ctypes
import os
import sys
import tkinter as tk


class _HighContrast(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("dwFlags", ctypes.c_uint),
        ("lpszDefaultScheme", ctypes.c_wchar_p),
    ]


def _windows_contrast() -> bool:
    state = _HighContrast()
    state.cbSize = ctypes.sizeof(state)
    return bool(
        ctypes.windll.user32.SystemParametersInfoW(0x0042, state.cbSize, ctypes.byref(state), 0)
        and state.dwFlags & 1
    )


def _windows_dark() -> bool:
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
    ) as key:
        value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
    return value == 0


def _tk_dark(root: tk.Tk) -> bool:
    # Tk colors use 16-bit RGB components on all supported platforms.
    color = root.cget("background")
    red, green, blue = root.winfo_rgb(color)
    return (red * 299 + green * 587 + blue * 114) < 32768 * 1000


def detect_appearance(root: tk.Tk) -> str:
    """Return the system appearance, falling back to Tk's background color."""
    if sys.platform == "win32":
        try:
            if _windows_contrast():
                return "contrast"
        except (OSError, AttributeError):
            pass
        try:
            return "dark" if _windows_dark() else "light"
        except (OSError, ImportError, AttributeError):
            pass
    elif sys.platform.startswith("linux"):
        # GTK_THEME is a common explicit override; Tk's palette is the fallback.
        theme = os.environ.get("GTK_THEME", "").lower()
        if "dark" in theme:
            return "dark"
        if theme:
            return "light"
    try:
        return "dark" if _tk_dark(root) else "light"
    except (tk.TclError, ValueError, AttributeError):
        return "light"


def contrast_colors(root: tk.Tk) -> dict[str, str]:
    """Return system contrast colors when available, with a readable fallback."""
    fallback = {
        "bg": "#000000",
        "fg": "#ffffff",
        "accent": "#ffff00",
        "selected_fg": "#ffffff",
        "selected": "#000080",
        "muted": "#ffffff",
        "panel": "#000000",
        "border": "#ffffff",
    }
    if sys.platform != "win32":
        return fallback
    try:
        get_color = ctypes.windll.user32.GetSysColor

        def color(index: int) -> str:
            value = get_color(index)
            return f"#{value & 255:02x}{(value >> 8) & 255:02x}{(value >> 16) & 255:02x}"

        return {
            "bg": color(5),
            "fg": color(8),
            "accent": color(26),
            "selected_fg": color(14),
            "selected": color(13),
            "muted": color(8),
            "panel": color(5),
            "border": color(8),
        }
    except (OSError, AttributeError):
        return fallback


def colors_for(root: tk.Tk) -> dict[str, str]:
    mode = detect_appearance(root)
    if mode == "contrast":
        c = contrast_colors(root)
        c.update(ok=c["fg"], warn=c["fg"], fail=c["fg"])
    elif mode == "dark":
        c = dict(
            bg="#191d27",
            panel="#242a37",
            border="#373f51",
            fg="#f5f7fc",
            muted="#acb7cd",
            accent="#99bcff",
            selected="#303f61",
            selected_fg="#dbe8ff",
            ok="#62dfb4",
            warn="#ffc674",
            fail="#ff969f",
        )
    else:
        c = dict(
            bg="#f1f5fc",
            panel="#ffffff",
            border="#d8e1ef",
            fg="#162039",
            muted="#536581",
            accent="#2459cc",
            selected="#deebff",
            selected_fg="#113d92",
            ok="#087355",
            warn="#965305",
            fail="#bb293e",
        )
    return dict(c, info=c["muted"], text=c["fg"])


def font_family(root: tk.Tk) -> str:
    from tkinter import font

    installed = set(font.families(root))
    for family in ("Segoe UI Variable Text", "Segoe UI", "Noto Sans", "DejaVu Sans"):
        if family in installed:
            return family
    return str(font.nametofont("TkDefaultFont", root=root).actual("family"))
