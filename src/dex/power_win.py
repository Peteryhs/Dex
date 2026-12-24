"""Windows display and sleep notifications (ctypes only).

Windows calls back on its own thread, so handlers must be quick and must never touch Tk.
"""

from __future__ import annotations

import ctypes
import logging
import sys
from collections.abc import Callable
from ctypes import wintypes
from typing import Any

log = logging.getLogger("dex.power")

DEVICE_NOTIFY_CALLBACK = 2
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
PBT_POWERSETTINGCHANGE = 0x8013
DISPLAY_OFF = 0

_FACTORY = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
CALLBACK = _FACTORY(wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8),
    ]  # fmt: skip


# GUID_SESSION_DISPLAY_STATUS: the display of this user's session turned on, off or dimmed.
SESSION_DISPLAY_STATUS = GUID(
    0x2B84C20E, 0xAD23, 0x4DDF, (ctypes.c_ubyte * 8)(0x93, 0xDB, 0x05, 0xFF, 0xBD, 0x7E, 0xFC, 0xA5)
)


class SUBSCRIBE(ctypes.Structure):
    _fields_ = [("Callback", CALLBACK), ("Context", ctypes.c_void_p)]


class SETTING(ctypes.Structure):
    _fields_ = [
        ("PowerSetting", GUID),
        ("DataLength", ctypes.c_uint32),
        ("Data", ctypes.c_uint32),
    ]


def available() -> bool:
    return sys.platform == "win32"


def decode(kind: int, setting: int | None) -> str | None:
    """Translate a notification to display_on, display_off, suspend or resume."""
    if kind == PBT_APMSUSPEND:
        return "suspend"
    if kind in (PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC):
        return "resume"
    if kind != PBT_POWERSETTINGCHANGE or not setting:
        return None
    data = SETTING.from_address(setting)
    if bytes(data.PowerSetting) != bytes(SESSION_DISPLAY_STATUS) or data.DataLength < 4:
        return None
    return "display_off" if data.Data == DISPLAY_OFF else "display_on"


class PowerWatcher:
    def __init__(self, on_event: Callable[[str], None]) -> None:
        self.on_event = on_event
        # Windows keeps this pointer until we unregister, so it must outlive start().
        self._params = SUBSCRIBE(CALLBACK(self._proc), None)
        self._handles: list[tuple[Any, wintypes.HANDLE]] = []

    def start(self) -> bool:
        """Subscribe. Windows reports the current display state straight away."""
        if not available():
            return False
        api = ctypes.WinDLL("powrprof")
        recipient = ctypes.byref(self._params)
        handle = wintypes.HANDLE()
        api.PowerSettingRegisterNotification.argtypes = [
            ctypes.POINTER(GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.HANDLE),
        ]  # fmt: skip
        api.PowerSettingUnregisterNotification.argtypes = [wintypes.HANDLE]
        error = api.PowerSettingRegisterNotification(
            ctypes.byref(SESSION_DISPLAY_STATUS),
            DEVICE_NOTIFY_CALLBACK,
            recipient,
            ctypes.byref(handle),
        )
        if error:
            log.warning("display notifications unavailable (error %s)", error)
        else:
            self._handles.append((api.PowerSettingUnregisterNotification, handle))
        handle = wintypes.HANDLE()
        api.PowerRegisterSuspendResumeNotification.argtypes = [
            wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.HANDLE),
        ]  # fmt: skip
        api.PowerUnregisterSuspendResumeNotification.argtypes = [wintypes.HANDLE]
        error = api.PowerRegisterSuspendResumeNotification(
            DEVICE_NOTIFY_CALLBACK, recipient, ctypes.byref(handle)
        )
        if error:
            log.warning("sleep notifications unavailable (error %s)", error)
        else:
            self._handles.append((api.PowerUnregisterSuspendResumeNotification, handle))
        return bool(self._handles)

    def stop(self) -> None:
        while self._handles:
            unregister, handle = self._handles.pop()
            unregister(handle)

    def _proc(self, _context: int | None, kind: int, setting: int | None) -> int:
        try:
            if event := decode(kind, setting):
                self.on_event(event)
        except Exception:
            log.exception("power notification failed")
        return 0
