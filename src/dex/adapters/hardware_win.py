"""Windows playback and built-in display controls, called on engine worker threads."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

from dex.types import ProcResult


def _audio(
    device: Any, level: int | None, delta: int, muted: bool | None, toggle: bool
) -> ProcResult:
    if device is None:
        return ProcResult(False, "no default playback device")
    endpoint = device.EndpointVolume
    before = None
    if level is not None or delta:
        before = round(endpoint.GetMasterVolumeLevelScalar() * 100)
        if level is None:
            level = before + delta
        endpoint.SetMasterVolumeLevelScalar(max(0, min(level, 100)) / 100, None)
    if toggle:
        muted = not endpoint.GetMute()
    if muted is not None:
        endpoint.SetMute(muted, None)
    percent = round(endpoint.GetMasterVolumeLevelScalar() * 100)
    state = "muted" if endpoint.GetMute() else "unmuted"
    return ProcResult(True, f"volume {percent}% ({state})", previous_level=before)


def audio(
    *, level: int | None = None, delta: int = 0, muted: bool | None = None, toggle: bool = False
) -> ProcResult:
    import comtypes
    from pycaw.utils import AudioUtilities

    # Each thread in the executor needs its own COM apartment. Keep endpoint
    # references inside the call so they're released before CoUninitialize.
    comtypes.CoInitialize()
    try:
        return _audio(AudioUtilities.GetSpeakers(), level, delta, muted, toggle)
    except (comtypes.COMError, OSError):
        return ProcResult(False, "couldn't access the default playback device")
    finally:
        comtypes.CoUninitialize()


# Use the system CIM provider. Match the control interface to the same active
# panel that supplied the reading. Never guess between multiple displays.
_BRIGHTNESS = r"""
$ErrorActionPreference = 'Stop'
function Read-Panel {
    $panels = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness |
        Where-Object Active)
    if ($panels.Count -ne 1) { throw 'No unique active panel' }
    return $panels[0]
}
$panel = Read-Panel
$before = [int]$panel.CurrentBrightness
if ($null -ne $target -or $delta -ne 0) {
    if ($null -eq $target) { $target = [int]$panel.CurrentBrightness + $delta }
    $target = [Math]::Max(0, [Math]::Min(100, $target))
    $controls = @(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods |
        Where-Object { $_.InstanceName -eq $panel.InstanceName })
    if ($controls.Count -ne 1) { throw 'No matching control' }
    $params = @{Timeout = [uint32]0; Brightness = [byte]$target}
    $result = Invoke-CimMethod -InputObject $controls[0] -MethodName WmiSetBrightness `
        -Arguments $params
    if (
        $null -ne $result.ReturnValue
        -and $result.ReturnValue -ne 0
        -and $result.ReturnValue -ne $true
    ) {
        throw 'Display rejected brightness change'
    }
    $panel = Read-Panel
    $before
}
$panel.CurrentBrightness
"""


def brightness(*, level: int | None = None, delta: int = 0) -> ProcResult:
    # Only bounded integers enter the script, never the original utterance.
    target = "$null" if level is None else str(max(0, min(100, int(level))))
    change = max(-100, min(100, int(delta)))
    script = f"$target = {target}\n$delta = {change}\n" + _BRIGHTNESS
    shell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell"
    try:
        result = subprocess.run(
            [
                str(shell / "v1.0" / "powershell.exe"),
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=8,
            creationflags=0x08000000,
        )
        if result.returncode == 0:
            # Both readings come from the same PowerShell call.
            values = [int(line) for line in result.stdout.split()]
            if len(values) in (1, 2) and all(0 <= n <= 100 for n in values):
                before = values[0] if len(values) == 2 else None
                return ProcResult(True, f"brightness {values[-1]}%", previous_level=before)
    except subprocess.TimeoutExpired:
        return ProcResult(False, "display took too long to respond")
    except (OSError, ValueError):
        pass
    return ProcResult(False, "brightness unavailable · requires one supported built-in display")
