"""Win32 helpers. All ctypes/user32 access is confined to functions so the module imports
anywhere; every function raises RuntimeError off Windows."""

from __future__ import annotations

import ctypes
import os
import sys
import time
from dataclasses import dataclass

import psutil

SW_RESTORE = 9
WM_CLOSE = 0x0010
VK_MENU = 0x12
VK_CONTROL = 0x11
VK_V = 0x56
VK_RETURN = 0x0D
KEYEVENTF_KEYUP = 0x0002
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
INPUT_KEYBOARD = 1


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    pid: int


def _require_windows() -> None:
    if sys.platform != "win32":
        raise RuntimeError("Windows only")


def _user32() -> ctypes.WinDLL:
    _require_windows()
    from ctypes import wintypes

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.GetForegroundWindow.restype = wintypes.HWND
    u.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.IsWindowVisible.argtypes = [wintypes.HWND]
    u.IsIconic.argtypes = [wintypes.HWND]
    u.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.BringWindowToTop.argtypes = [wintypes.HWND]
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]
    u.OpenClipboard.argtypes = [wintypes.HWND]
    u.GetClipboardData.argtypes = [wintypes.UINT]
    u.GetClipboardData.restype = wintypes.HANDLE
    u.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    u.SetClipboardData.restype = wintypes.HANDLE
    return u


def list_windows() -> list[WindowInfo]:
    from ctypes import wintypes

    user32 = _user32()
    found: list[WindowInfo] = []
    own_pid = os.getpid()
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == own_pid:
            return True  # asking our own windows for text can deadlock against the UI thread
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        found.append(WindowInfo(int(hwnd), buf.value, int(pid.value)))
        return True

    user32.EnumWindows(proc_type(callback), 0)
    return found


def process_stem(pid: int) -> str:
    try:
        name = psutil.Process(pid).name().lower()
    except (psutil.Error, OSError):
        return ""
    return name[:-4] if name.endswith(".exe") else name


def foreground_hwnd() -> int:
    return int(_user32().GetForegroundWindow() or 0)


def focus_window(hwnd: int) -> bool:
    """Restore if minimized and bring to the foreground, using the ALT-key workaround."""
    user32 = _user32()
    if user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, SW_RESTORE)
    elif int(user32.GetForegroundWindow() or 0) == hwnd:
        return True
    if user32.SetForegroundWindow(hwnd):
        return True
    user32.keybd_event(VK_MENU, 0, 0, 0)
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    user32.BringWindowToTop(hwnd)
    ok = bool(user32.SetForegroundWindow(hwnd))
    return ok or int(user32.GetForegroundWindow() or 0) == hwnd


def force_focus(hwnd: int) -> bool:
    """Take the keyboard when Windows refuses a plain request, by briefly sharing the input
    queue of the window that has it."""
    from ctypes import wintypes

    user32 = _user32()
    kernel32 = ctypes.WinDLL("kernel32")
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    front = user32.GetForegroundWindow()
    theirs = user32.GetWindowThreadProcessId(front, None) if front else 0
    mine = kernel32.GetCurrentThreadId()
    attached = bool(theirs and theirs != mine and user32.AttachThreadInput(mine, theirs, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(mine, theirs, False)
    return int(user32.GetForegroundWindow() or 0) == hwnd


def find_window(match: str, process: str = "") -> WindowInfo | None:
    """First visible window whose process stem equals `process`, else title contains `match`."""
    windows = list_windows()
    if process:
        want = process.lower().removesuffix(".exe")
        for w in windows:
            if process_stem(w.pid) == want:
                return w
    needle = match.lower()
    for w in windows:
        if needle and (needle in w.title.lower() or needle in process_stem(w.pid)):
            return w
    return None


def get_clipboard_text() -> str | None:
    user32 = _user32()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    if not _open_clipboard(user32):
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _open_clipboard(user32: ctypes.WinDLL) -> bool:
    for _ in range(10):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.02)
    return False


def set_clipboard_text(text: str) -> bool:
    user32 = _user32()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GlobalAlloc.restype = ctypes.c_void_p
    kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    data = (text + "\0").encode("utf-16-le")
    if not _open_clipboard(user32):
        return False
    try:
        user32.EmptyClipboard()
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return False
        ptr = kernel32.GlobalLock(handle)
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(handle)
        return bool(user32.SetClipboardData(CF_UNICODETEXT, handle))
    finally:
        user32.CloseClipboard()


def send_keys_paste_enter() -> None:
    user32 = _user32()

    def tap(vk: int, up: bool) -> None:
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP if up else 0, 0)

    tap(VK_CONTROL, False)
    tap(VK_V, False)
    tap(VK_V, True)
    tap(VK_CONTROL, True)
    time.sleep(0.05)
    tap(VK_RETURN, False)
    tap(VK_RETURN, True)


def tk_toplevel_hwnd(winfo_id: int) -> int:
    from ctypes import wintypes

    user32 = _user32()
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    return int(user32.GetParent(winfo_id) or winfo_id)


def post_close(hwnd: int) -> bool:
    from ctypes import wintypes

    user32 = _user32()
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))


def get_foreground() -> WindowInfo | None:
    from ctypes import wintypes

    user32 = _user32()
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(length, 0) + 1)
    user32.GetWindowTextW(hwnd, buf, len(buf))
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return WindowInfo(int(hwnd), buf.value, int(pid.value))
