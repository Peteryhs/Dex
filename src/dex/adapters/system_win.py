from __future__ import annotations

import sys
from typing import Literal

from dex.adapters import hardware_win
from dex.adapters.system_info import SystemInfo
from dex.types import ProcResult

VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002

MEDIA_KEYS = {
    "play_pause": VK_MEDIA_PLAY_PAUSE,
    "next": VK_MEDIA_NEXT_TRACK,
    "previous": VK_MEDIA_PREV_TRACK,
}


def _press(vk: int, times: int = 1) -> None:
    import ctypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    for _ in range(times):
        user32.keybd_event(vk, 0, 0, 0)
        user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)


class WindowsSystem(SystemInfo):
    def lock(self) -> ProcResult:
        import ctypes

        ok = bool(ctypes.WinDLL("user32", use_last_error=True).LockWorkStation())
        return ProcResult(ok, "locked" if ok else "LockWorkStation failed")

    def volume_get(self) -> ProcResult:
        return hardware_win.audio()

    def volume_set(self, percent: int) -> ProcResult:
        return hardware_win.audio(level=percent)

    def volume_step(self, delta: int) -> ProcResult:
        return hardware_win.audio(delta=delta)

    def mute_set(self, muted: bool) -> ProcResult:
        return hardware_win.audio(muted=muted)

    def mute_toggle(self) -> ProcResult:
        return hardware_win.audio(toggle=True)

    def brightness_get(self) -> ProcResult:
        return hardware_win.brightness()

    def brightness_set(self, percent: int) -> ProcResult:
        return hardware_win.brightness(level=percent)

    def brightness_step(self, delta: int) -> ProcResult:
        return hardware_win.brightness(delta=delta)

    def media(self, key: Literal["play_pause", "next", "previous"]) -> ProcResult:
        _press(MEDIA_KEYS[key])
        return ProcResult(True, f"media {key}")


class UnsupportedSystem(SystemInfo):
    def _no(self) -> ProcResult:
        return ProcResult(False, "not supported on this OS")

    def lock(self) -> ProcResult:
        return self._no()

    def volume_set(self, percent: int) -> ProcResult:
        return self._no()

    def volume_step(self, delta: int) -> ProcResult:
        return self._no()

    def mute_toggle(self) -> ProcResult:
        return self._no()

    def volume_get(self) -> ProcResult:
        return self._no()

    def mute_set(self, muted: bool) -> ProcResult:
        return self._no()

    def brightness_get(self) -> ProcResult:
        return self._no()

    def brightness_set(self, percent: int) -> ProcResult:
        return self._no()

    def brightness_step(self, delta: int) -> ProcResult:
        return self._no()

    def media(self, key: Literal["play_pause", "next", "previous"]) -> ProcResult:
        return self._no()


def make_system_adapter() -> WindowsSystem | UnsupportedSystem:
    return WindowsSystem() if sys.platform == "win32" else UnsupportedSystem()
