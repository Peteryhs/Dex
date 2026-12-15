"""Windows notification-area icon (ctypes only).

A hidden message-only window receives the icon's callback messages. Its WndProc runs on the
thread that created it; that is the Tk thread, whose message pump dispatches it. The menu itself
is data (`tray_menu.build_menu`); this module only draws it.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Any

from dex.ui.tray_menu import MenuItem, TrayStatus, build_menu, icon_name, tooltip

log = logging.getLogger("dex.tray")

WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_TRAY = 0x8001  # WM_APP + 1
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
MF_STRING, MF_GRAYED, MF_CHECKED, MF_SEPARATOR = 0x0, 0x1, 0x8, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x2, 0x100
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x10, 0x40
HWND_MESSAGE = -3
TIP_CHARS = 127

LRESULT = ctypes.c_ssize_t
_FACTORY = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
WNDPROC = _FACTORY(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8),
    ]  # fmt: skip


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeout", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


def available() -> bool:
    return sys.platform == "win32"


def _api() -> tuple[Any, Any, Any]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]  # fmt: skip
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]  # fmt: skip
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
        wintypes.LPVOID,
    ]  # fmt: skip
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    return user32, shell32, kernel32


class Tray:
    def __init__(
        self,
        on_command: Callable[[str], None],
        status: Callable[[], TrayStatus],
        assets: Path,
    ) -> None:
        self.on_command = on_command
        self.status = status
        self.assets = assets
        self.added = False
        self.removed = False
        self.hwnd: int | None = None
        self._icons: dict[str, int] = {}
        self._wndproc = WNDPROC(self._proc)
        self._taskbar_created = 0
        self._user32: Any = None
        self._shell32: Any = None
        self._class_name = "DexTrayWindow"

    # ---- lifecycle
    def start(self) -> bool:
        if not available():
            log.info("tray: not available on this OS")
            return False
        self._user32, self._shell32, kernel32 = _api()
        hinst = kernel32.GetModuleHandleW(None)
        cls = WNDCLASSW()
        cls.lpfnWndProc = self._wndproc
        cls.hInstance = hinst
        cls.lpszClassName = self._class_name
        self._user32.RegisterClassW(ctypes.byref(cls))  # 0 when it already exists: fine
        self.hwnd = self._user32.CreateWindowExW(
            0, self._class_name, "Dex", 0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, None
        )
        if not self.hwnd:
            log.warning(
                "tray: couldn't create the message window (error %s)", ctypes.get_last_error()
            )
            return False
        self._taskbar_created = self._user32.RegisterWindowMessageW("TaskbarCreated")
        return self._add()

    def stop(self) -> None:
        if self.hwnd is None or self._shell32 is None:
            return
        data = self._data(NIF_MESSAGE)
        ok = bool(self._shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(data)))
        self.removed = ok
        log.info("tray: icon removed (%s)", "ok" if ok else "failed")
        self._user32.DestroyWindow(self.hwnd)
        self.hwnd = None
        for icon in self._icons.values():
            self._user32.DestroyIcon(icon)
        self._icons.clear()
        self.added = False

    def refresh(self) -> None:
        """Update the tooltip and icon after the status changed (call on the Tk thread)."""
        if self.hwnd is None or not self.added:
            return
        data = self._data(NIF_ICON | NIF_TIP | NIF_MESSAGE)
        self._shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    # ---- internals
    def _icon(self, name: str) -> int:
        if name not in self._icons:
            handle = self._user32.LoadImageW(
                None, str(self.assets / name), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE
            )
            self._icons[name] = int(handle or 0)
        return self._icons[name]

    def _data(self, flags: int) -> NOTIFYICONDATAW:
        status = self.status()
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = self.hwnd
        data.uID = 1
        data.uFlags = flags
        data.uCallbackMessage = WM_TRAY
        data.hIcon = self._icon(icon_name(status))
        data.szTip = tooltip(status)[:TIP_CHARS]
        return data

    def _add(self) -> bool:
        data = self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        ok = bool(self._shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(data)))
        self.added = ok
        if ok:
            log.info("tray: icon added")
        else:
            log.warning(
                "tray: Shell_NotifyIconW(NIM_ADD) failed (error %s)", ctypes.get_last_error()
            )
        return ok

    def _proc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        try:
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                if event == WM_LBUTTONUP:
                    self.on_command("toggle_palette")
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._popup(hwnd)
                return 0
            if self._taskbar_created and msg == self._taskbar_created:
                log.info("tray: the taskbar restarted; re-adding the icon")
                self._add()
                return 0
        except Exception:
            log.exception("tray message handler failed")
        return int(self._user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _popup(self, hwnd: int) -> None:
        items: list[MenuItem] = build_menu(self.status())
        menu = self._user32.CreatePopupMenu()
        for index, item in enumerate(items, start=1):
            if item.separator:
                self._user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
                continue
            flags = (
                MF_STRING | (0 if item.enabled else MF_GRAYED) | (MF_CHECKED if item.checked else 0)
            )
            self._user32.AppendMenuW(menu, flags, index, item.label)
        point = wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(point))
        self._user32.SetForegroundWindow(hwnd)  # so the menu closes when you click elsewhere
        chosen = self._user32.TrackPopupMenu(
            menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, point.x, point.y, 0, hwnd, None
        )
        self._user32.PostMessageW(hwnd, WM_NULL, 0, 0)
        self._user32.DestroyMenu(menu)
        if chosen:
            self.on_command(items[int(chosen) - 1].id)
