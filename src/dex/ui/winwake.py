"""Thread-safe wake-up for the Tk thread on Windows.

Windows Tk has no createfilehandler, so `Palette.post` used to call
`root.event_generate` from other threads. A Tk call from the wrong thread, or from inside
another window's WndProc, can crash Tcl with no Python error. This module creates a
message-only window on the Tk thread: any thread posts WM_WAKE to it, Tk's own message pump
dispatches the message, and the WndProc runs the callback on the Tk thread.
"""

from __future__ import annotations

import ctypes
import logging
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

log = logging.getLogger("dex.wake")

WM_WAKE = 0x8002  # WM_APP + 2
HWND_MESSAGE = -3
LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(
    LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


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


def _api() -> tuple[Any, Any]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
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
    user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]  # fmt: skip
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
    return user32, kernel32


class WinWake:
    """A message-only window created on the calling (Tk) thread."""

    def __init__(self, callback: Callable[[], None]) -> None:
        self._callback = callback
        self._user32, self._kernel32 = _api()
        self._proc = WNDPROC(self._wndproc)
        self._class_name = f"DexWakeWindow{id(self):x}"
        self._hinst = self._kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = self._hinst
        wc.lpszClassName = self._class_name
        if not self._user32.RegisterClassW(ctypes.byref(wc)):
            raise OSError(f"RegisterClassW failed ({ctypes.get_last_error()})")
        handle = self._user32.CreateWindowExW(
            0, self._class_name, self._class_name, 0, 0, 0, 0, 0,
            HWND_MESSAGE, None, self._hinst, None,
        )  # fmt: skip
        if not handle:
            raise OSError(f"CreateWindowExW failed ({ctypes.get_last_error()})")
        self.hwnd: int = int(handle)

    def post(self) -> None:
        if self.hwnd:
            self._user32.PostMessageW(self.hwnd, WM_WAKE, 0, 0)

    def close(self) -> None:
        if self.hwnd:
            self._user32.DestroyWindow(self.hwnd)
            self.hwnd = 0
            self._user32.UnregisterClassW(self._class_name, self._hinst)

    def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        try:
            if msg == WM_WAKE:
                self._callback()
                return 0
        except Exception:
            log.exception("wake handler failed")
        return int(self._user32.DefWindowProcW(hwnd, msg, wparam, lparam))
