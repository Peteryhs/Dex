"""In-app input for Windows: SendInput typing/keys, UI Automation snapshot/click, window ops.

ctypes only, except UI Automation which needs `comtypes` (imported lazily, on the first
snapshot / click / ready_for_text, and only ever on the dedicated COM worker thread).
Pure helpers (event planning, role mapping) are importable and testable anywhere.
"""

from __future__ import annotations

import ctypes
import os
import queue
import sys
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from typing import Any, TypeVar

from dex.adapters.base import WindowAction
from dex.adapters.null import NullUi
from dex.keys import EXTENDED, VK_MODS, parse_combo, vk_of
from dex.types import AxNode, ProcResult, WindowRef

T = TypeVar("T")

INPUT_KEYBOARD = 1
INPUT_MOUSE = 0
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
VK_RETURN = 0x0D
CHUNK_CHARS = 64
PASTE_THRESHOLD = 500
MODIFIER_WAIT_S = 0.3
HELD_KEYS = (0x11, 0x12, 0x10, 0x5B, 0x5C)  # ctrl, alt, shift, lwin, rwin
MAX_NODES = 800
SW_MINIMIZE, SW_MAXIMIZE, SW_RESTORE = 6, 3, 9

# UIA control type ids
CT_BUTTON, CT_CHECKBOX, CT_COMBOBOX, CT_EDIT, CT_HYPERLINK = 50000, 50002, 50003, 50004, 50005
CT_LISTITEM, CT_MENUITEM, CT_RADIO, CT_TABITEM, CT_TEXT = 50007, 50011, 50013, 50019, 50020
CT_TREEITEM, CT_DOCUMENT, CT_SPLITBUTTON, CT_DATAITEM = 50024, 50030, 50031, 50029
TEXT_INPUT_TYPES = {CT_EDIT, CT_DOCUMENT, CT_COMBOBOX}
ROLES = {
    CT_BUTTON: "button", CT_SPLITBUTTON: "button", CT_CHECKBOX: "checkbox", CT_COMBOBOX: "combobox",
    CT_EDIT: "textbox", CT_HYPERLINK: "link", CT_LISTITEM: "listitem", CT_DATAITEM: "listitem",
    CT_MENUITEM: "menuitem", CT_RADIO: "radio", CT_TABITEM: "tab", CT_TREEITEM: "treeitem",
}  # fmt: skip


# ---------- pure helpers
def role_of(control_type: int, has_invoke: bool = False) -> str | None:
    if control_type == CT_TEXT:
        return "button" if has_invoke else None
    return ROLES.get(control_type)


def chunk_text(text: str, size: int = CHUNK_CHARS) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


def text_events(text: str) -> list[tuple[str, int]]:
    """Key events (kind, code) to type `text`: ('unicode', utf16_unit) or ('vk', VK_RETURN)."""
    out: list[tuple[str, int]] = []
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    for ch in normalized:
        if ch == "\n":
            out.append(("vk", VK_RETURN))
            continue
        data = ch.encode("utf-16-le")
        for i in range(0, len(data), 2):
            out.append(("unicode", int.from_bytes(data[i : i + 2], "little")))
    return out


def combo_events(combo: str) -> list[tuple[int, bool, bool]]:
    """(vk, is_down, extended) for modifiers down, key down/up, modifiers up."""
    parsed = parse_combo(combo)
    mods = [VK_MODS[m] for m in parsed.mods]
    key = vk_of(parsed.key)
    ext = parsed.key in EXTENDED
    events = [(m, True, False) for m in mods]
    events += [(key, True, ext), (key, False, ext)]
    events += [(m, False, False) for m in reversed(mods)]
    return events


# ---------- ctypes structures (definitions are import-safe everywhere)
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", ctypes.c_ushort),
        ("wScan", ctypes.c_ushort),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", ctypes.c_int32),
        ("dy", ctypes.c_int32),
        ("mouseData", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("time", ctypes.c_uint32),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", ctypes.c_uint32),
        ("wParamL", ctypes.c_ushort),
        ("wParamH", ctypes.c_ushort),
    ]


class _InputUnion(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", _InputUnion)]


def _user32() -> Any:
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(INPUT), ctypes.c_int]
    user32.SendInput.restype = ctypes.c_uint
    return user32


def _send(inputs: list[INPUT]) -> bool:
    if not inputs:
        return True
    array = (INPUT * len(inputs))(*inputs)
    sent = _user32().SendInput(len(inputs), array, ctypes.sizeof(INPUT))
    return int(sent) == len(inputs)


def _key_input(vk: int, scan: int, flags: int) -> INPUT:
    item = INPUT(type=INPUT_KEYBOARD)
    item.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return item


def _wait_modifiers_released() -> None:
    user32 = _user32()
    deadline = time.monotonic() + MODIFIER_WAIT_S
    while time.monotonic() < deadline:
        if not any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in HELD_KEYS):
            return
        time.sleep(0.01)


# ---------- COM worker
class _Worker:
    """One thread that owns every COM object (STA apartment rules)."""

    def __init__(self) -> None:
        self._queue: queue.Queue[tuple[Callable[[], Any], Future[Any]] | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def call(self, fn: Callable[[], T], timeout: float = 30.0) -> T:
        with self._lock:
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="dex-uia", daemon=True)
                self._thread.start()
        future: Future[T] = Future()
        self._queue.put((fn, future))
        return future.result(timeout)

    def _run(self) -> None:
        import comtypes

        comtypes.CoInitializeEx()
        try:
            while True:
                item = self._queue.get()
                if item is None:
                    return
                fn, future = item
                try:
                    future.set_result(fn())
                except BaseException as exc:
                    future.set_exception(exc)
        finally:
            comtypes.CoUninitialize()


class _Uia:
    """UI Automation session; create and use only on the worker thread."""

    def __init__(self) -> None:
        from comtypes.client import CreateObject, GetModule

        GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as uia_mod

        self.mod = uia_mod
        self.auto = CreateObject(uia_mod.CUIAutomation8, interface=uia_mod.IUIAutomation)
        self.elements: dict[int, list[Any]] = {}

    def snapshot(self, hwnd: int) -> list[AxNode]:
        m = self.mod
        cache = self.auto.CreateCacheRequest()
        for prop in (
            m.UIA_NamePropertyId,
            m.UIA_ControlTypePropertyId,
            m.UIA_IsOffscreenPropertyId,
            m.UIA_IsEnabledPropertyId,
            m.UIA_BoundingRectanglePropertyId,
        ):
            cache.AddProperty(prop)
        cache.AddPattern(m.UIA_InvokePatternId)
        onscreen = self.auto.CreatePropertyCondition(m.UIA_IsOffscreenPropertyId, False)
        cond = self.auto.CreateAndCondition(self.auto.ControlViewCondition, onscreen)
        root = self._root(hwnd)
        found = root.FindAllBuildCache(m.TreeScope_Descendants, cond, cache)
        kept: list[Any] = []
        nodes: list[AxNode] = []
        for i in range(found.Length):
            if len(nodes) >= MAX_NODES:
                break
            el = found.GetElement(i)
            try:
                name = (el.CachedName or "").strip()
                if not name or not el.CachedIsEnabled:
                    continue
                ctype = int(el.CachedControlType)
                has_invoke = False
                if ctype == CT_TEXT:
                    try:
                        has_invoke = bool(el.GetCachedPattern(m.UIA_InvokePatternId))
                    except Exception:
                        has_invoke = False
                role = role_of(ctype, has_invoke)
            except Exception:
                continue
            if role is None:
                continue
            nodes.append(AxNode(f"u{len(kept)}", name, role, True, len(kept)))
            kept.append(el)
        self.elements[hwnd] = kept
        return nodes

    def _root(self, hwnd: int) -> Any:
        try:
            return self.auto.ElementFromHandle(hwnd)
        except Exception:
            return self.auto.ElementFromHandle(ctypes.c_void_p(hwnd))

    def focused_is_text(self) -> bool:
        try:
            el = self.auto.GetFocusedElement()
            return int(el.CurrentControlType) in TEXT_INPUT_TYPES
        except Exception:
            return False

    def click(self, hwnd: int, node_id: str) -> bool:
        try:
            el = self.elements.get(hwnd, [])[int(node_id.lstrip("u"))]
            _ = el.CurrentName  # raises when the element is gone
        except Exception:
            return False
        m = self.mod
        attempts: list[tuple[int, Any, str]] = [
            (m.UIA_InvokePatternId, m.IUIAutomationInvokePattern, "Invoke"),
            (m.UIA_SelectionItemPatternId, m.IUIAutomationSelectionItemPattern, "Select"),
            (m.UIA_TogglePatternId, m.IUIAutomationTogglePattern, "Toggle"),
            (m.UIA_ExpandCollapsePatternId, m.IUIAutomationExpandCollapsePattern, "Expand"),
            (
                m.UIA_LegacyIAccessiblePatternId,
                m.IUIAutomationLegacyIAccessiblePattern,
                "DoDefaultAction",
            ),
        ]  # fmt: skip
        for pattern_id, iface, method in attempts:
            try:
                pattern = el.GetCurrentPattern(pattern_id)
                if not pattern:
                    continue
                getattr(pattern.QueryInterface(iface), method)()
                return True
            except Exception:
                continue
        try:
            el.SetFocus()
            rect = el.CurrentBoundingRectangle
            center = ((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
        except Exception:
            return False
        return _real_click(center)


# Windows reports SendInput clicks to GetAsyncKeyState just like a mouse press.
# Let the voice pill ignore each click Dex injected itself.
injected_clicks = 0


def _real_click(point: tuple[int, int]) -> bool:
    global injected_clicks
    user32 = _user32()

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]

    previous = POINT()
    user32.GetCursorPos(ctypes.byref(previous))
    vx, vy = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)
    vw, vh = max(user32.GetSystemMetrics(78), 2), max(user32.GetSystemMetrics(79), 2)
    nx = int((point[0] - vx) * 65535 / (vw - 1))
    ny = int((point[1] - vy) * 65535 / (vh - 1))
    flags = MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
    events = []
    for extra in (MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP):
        item = INPUT(type=INPUT_MOUSE)
        item.mi = MOUSEINPUT(nx, ny, 0, flags | extra, 0, 0)
        events.append(item)
    injected_clicks += 1
    ok = _send(events)
    user32.SetCursorPos(previous.x, previous.y)
    return ok


def _process_elevated(pid: int) -> bool | None:
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    adv.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    adv.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]  # fmt: skip
    handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        token = wintypes.HANDLE()
        if not adv.OpenProcessToken(handle, 0x8, ctypes.byref(token)):  # TOKEN_QUERY
            return None
        try:
            elevation = wintypes.DWORD()
            size = wintypes.DWORD()
            ok = adv.GetTokenInformation(
                token, 20, ctypes.byref(elevation), ctypes.sizeof(elevation), ctypes.byref(size)
            )  # TokenElevation
            return bool(elevation.value) if ok else None
        finally:
            k32.CloseHandle(token)
    finally:
        k32.CloseHandle(handle)


def window_ref(info: Any) -> WindowRef:
    from dex.adapters import winutil

    return WindowRef(info.hwnd, info.pid, winutil.process_stem(info.pid), info.title)


class WindowsUi:
    def __init__(self) -> None:
        self._worker = _Worker()
        self._uia: _Uia | None = None

    def _com(self, fn: Callable[[_Uia], T], timeout: float = 30.0) -> T:
        def run() -> T:
            if self._uia is None:
                self._uia = _Uia()
            return fn(self._uia)

        return self._worker.call(run, timeout)

    # ---- windows
    def foreground(self) -> WindowRef | None:
        from dex.adapters import winutil

        info = winutil.get_foreground()
        return window_ref(info) if info is not None else None

    def focus(self, win: WindowRef) -> bool:
        from dex.adapters import winutil

        winutil.focus_window(win.hwnd)
        current = winutil.get_foreground()
        return current is not None and current.hwnd == win.hwnd

    def wait_window(self, process: str, title: str, timeout: float) -> WindowRef | None:
        from dex.adapters import winutil

        want = process.lower().removesuffix(".exe")
        needle = title.lower()
        deadline = time.monotonic() + timeout
        while True:
            windows = winutil.list_windows()
            found = None
            if want:
                found = next((w for w in windows if winutil.process_stem(w.pid) == want), None)
            if found is None and needle:
                found = next((w for w in windows if needle in w.title.lower()), None)
            if found is not None:
                winutil.focus_window(found.hwnd)
                return window_ref(found)
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.1)

    def window_op(self, win: WindowRef, action: WindowAction) -> ProcResult:
        from dex.adapters import winutil

        user32 = _user32()
        if action == "close":
            ok = winutil.post_close(win.hwnd)
            return ProcResult(ok, f"asked {win.title} to close" if ok else "couldn't close it")
        if action in ("minimize", "maximize", "restore"):
            cmd = {"minimize": SW_MINIMIZE, "maximize": SW_MAXIMIZE, "restore": SW_RESTORE}[action]
            user32.ShowWindow(win.hwnd, cmd)
            return ProcResult(True, f"{action}d {win.title}")
        if not self.focus(win):
            return ProcResult(False, f"couldn't bring {win.title} to the front")
        return self.send_keys("win+left" if action == "snap_left" else "win+right")

    def is_elevated(self, win: WindowRef) -> bool:
        target = _process_elevated(win.pid)
        if target is None:
            return True  # can't even open it: higher integrity than us
        ours = _process_elevated(os.getpid())
        return target and not ours

    # ---- input
    def type_text(self, text: str) -> ProcResult:
        if not text:
            return ProcResult(True, "nothing to type")
        _wait_modifiers_released()
        if len(text) > PASTE_THRESHOLD:
            return self._paste(text)
        for chunk in chunk_text(text):
            inputs: list[INPUT] = []
            for kind, code in text_events(chunk):
                if kind == "vk":
                    inputs.append(_key_input(code, 0, 0))
                    inputs.append(_key_input(code, 0, KEYEVENTF_KEYUP))
                else:
                    inputs.append(_key_input(0, code, KEYEVENTF_UNICODE))
                    inputs.append(_key_input(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
            if not _send(inputs):
                return ProcResult(False, "Windows blocked the input (is the target elevated?)")
        return ProcResult(True, f"typed {len(text)} characters")

    def _paste(self, text: str) -> ProcResult:
        from dex.adapters import winutil

        previous = winutil.get_clipboard_text()
        try:
            if not winutil.set_clipboard_text(text):
                return ProcResult(False, "couldn't set the clipboard")
            res = self.send_keys("ctrl+v")
            time.sleep(0.2)
            return ProcResult(res.ok, f"pasted {len(text)} characters")
        finally:
            if previous is not None:
                winutil.set_clipboard_text(previous)

    def send_keys(self, combo: str) -> ProcResult:
        try:
            events = combo_events(combo)
        except ValueError as exc:
            return ProcResult(False, str(exc))
        _wait_modifiers_released()
        inputs = [
            _key_input(
                vk, 0, (0 if down else KEYEVENTF_KEYUP) | (KEYEVENTF_EXTENDEDKEY if ext else 0)
            )
            for vk, down, ext in events
        ]
        if not _send(inputs):
            return ProcResult(False, "Windows blocked the input (is the target elevated?)")
        return ProcResult(True, f"pressed {combo}")

    # ---- UI Automation
    def ready_for_text(self, win: WindowRef, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            if self._com(lambda u: u.focused_is_text(), timeout=10.0):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)

    def snapshot(self, win: WindowRef) -> list[AxNode]:
        return self._com(lambda u: u.snapshot(win.hwnd))

    def click(self, win: WindowRef, node_id: str) -> bool:
        return self._com(lambda u: u.click(win.hwnd, node_id))


def make_ui_adapter() -> WindowsUi | NullUi:
    return WindowsUi() if sys.platform == "win32" else NullUi()
