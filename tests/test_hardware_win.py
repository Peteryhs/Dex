from __future__ import annotations

import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from dex.adapters import hardware_win
from dex.adapters.system_win import UnsupportedSystem, WindowsSystem


def test_audio_state_and_clamp(monkeypatch: pytest.MonkeyPatch) -> None:
    endpoint = Mock()
    endpoint.GetMasterVolumeLevelScalar.return_value = 0.95
    endpoint.GetMute.return_value = True
    com = Mock()
    utilities = Mock()
    utilities.GetSpeakers.return_value.EndpointVolume = endpoint
    monkeypatch.setitem(sys.modules, "comtypes", com)
    monkeypatch.setitem(sys.modules, "pycaw.utils", SimpleNamespace(AudioUtilities=utilities))
    system = WindowsSystem()
    assert system.volume_get().detail == "volume 95% (muted)"
    endpoint.SetMasterVolumeLevelScalar.assert_not_called()
    assert system.volume_step(20).ok
    endpoint.SetMasterVolumeLevelScalar.assert_called_once_with(1.0, None)
    assert system.volume_set(37).ok
    endpoint.SetMasterVolumeLevelScalar.assert_called_with(0.37, None)
    assert system.mute_set(True).ok and system.mute_set(True).ok
    endpoint.SetMute.assert_called_with(True, None)
    assert system.mute_set(False).ok
    endpoint.SetMute.assert_called_with(False, None)
    utilities.GetSpeakers.return_value = None
    assert not system.volume_get().ok
    assert com.CoInitialize.call_count == com.CoUninitialize.call_count == 7


def test_brightness_reads_back_panel_and_handles_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "42\n"))
    monkeypatch.setattr(hardware_win.subprocess, "run", run)
    system = WindowsSystem()
    assert system.brightness_get().detail == "brightness 42%"
    assert run.call_args.args[0][-1].startswith("$target = $null\n$delta = 0\n")
    assert system.brightness_set(110).detail == "brightness 42%"
    assert run.call_args.args[0][-1].startswith("$target = 100\n")
    assert system.brightness_step(-10).ok
    assert run.call_args.args[0][-1].startswith("$target = $null\n$delta = -10\n")
    assert "$null -ne $result.ReturnValue" in hardware_win._BRIGHTNESS
    assert "$result.ReturnValue -ne $true" in hardware_win._BRIGHTNESS
    run.return_value = subprocess.CompletedProcess([], 1, "")
    assert not system.brightness_get().ok
    run.side_effect = subprocess.TimeoutExpired("powershell", 8)
    assert not system.brightness_get().ok


def test_unsupported_hardware() -> None:
    system = UnsupportedSystem()
    assert not system.volume_get().ok
    assert not system.mute_set(False).ok
    assert not system.brightness_get().ok
    assert not system.brightness_set(50).ok
    assert not system.brightness_step(10).ok
