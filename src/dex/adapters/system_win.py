from __future__ import annotations

import sys
from typing import Literal

from dex.types import ProcResult

VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF
VK_MEDIA_NEXT_TRACK = 0xB0
VK_MEDIA_PREV_TRACK = 0xB1
VK_MEDIA_PLAY_PAUSE = 0xB3
KEYEVENTF_KEYUP = 0x0002
STEP_PERCENT = 2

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


class WindowsSystem:
    def lock(self) -> ProcResult:
        import ctypes

        ok = bool(ctypes.WinDLL("user32", use_last_error=True).LockWorkStation())
        return ProcResult(ok, "locked" if ok else "LockWorkStation failed")

    # shortcut: volume via media keys (2% steps, shows the OSD), switch to IAudioEndpointVolume when exact levels matter  # noqa: E501
    def volume_set(self, percent: int) -> ProcResult:
        percent = max(0, min(100, percent))
        _press(VK_VOLUME_DOWN, 100 // STEP_PERCENT)
        _press(VK_VOLUME_UP, round(percent / STEP_PERCENT))
        return ProcResult(True, f"volume set to about {percent}%")

    def volume_step(self, delta: int) -> ProcResult:
        presses = round(abs(delta) / STEP_PERCENT)
        _press(VK_VOLUME_UP if delta > 0 else VK_VOLUME_DOWN, presses)
        return ProcResult(True, f"volume {'up' if delta > 0 else 'down'} {abs(delta)}%")

    def mute_toggle(self) -> ProcResult:
        _press(VK_VOLUME_MUTE)
        return ProcResult(True, "toggled mute")

    def media(self, key: Literal["play_pause", "next", "previous"]) -> ProcResult:
        _press(MEDIA_KEYS[key])
        return ProcResult(True, f"media {key}")


class UnsupportedSystem:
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

    def media(self, key: Literal["play_pause", "next", "previous"]) -> ProcResult:
        return self._no()


def make_system_adapter() -> WindowsSystem | UnsupportedSystem:
    return WindowsSystem() if sys.platform == "win32" else UnsupportedSystem()
