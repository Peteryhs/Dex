from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from dex.adapters import os_apps, winutil
from dex.config import AppConfig, Config


def test_configured_process_beats_similar_title(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(data_dir=Path("."))
    cfg.apps["music"] = AppConfig("Music", ["tunes"], process="spotify.exe")
    apps = os_apps.WindowsApps(cfg)
    windows = [winutil.WindowInfo(1, "Music", 1), winutil.WindowInfo(2, "Other", 2)]
    monkeypatch.setattr(winutil, "list_windows", lambda: windows)
    monkeypatch.setattr(winutil, "process_stem", lambda pid: {1: "other", 2: "spotify"}[pid])
    focus = Mock(return_value=True)
    monkeypatch.setattr(winutil, "focus_window", focus)
    assert apps.focus("tunes")
    focus.assert_called_once_with(2)
    windows.pop()
    assert not apps.focus("tunes")


def test_launch_waits_for_the_window(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config(data_dir=Path("."))
    cfg.apps["music"] = AppConfig("music", [], exe="music.exe")
    apps = os_apps.WindowsApps(cfg)
    monkeypatch.setattr(os_apps, "_popen_detached", lambda args: None)
    monkeypatch.setattr(os_apps.time, "sleep", lambda _: None)
    monkeypatch.setattr(winutil, "foreground_hwnd", lambda: 15)
    focus = Mock()
    monkeypatch.setattr(winutil, "focus_window", focus)
    window = Mock(side_effect=[None, None, winutil.WindowInfo(42, "Music", 2)])
    monkeypatch.setattr(apps, "_window", window)
    assert apps.launch("music").ok
    focus.assert_called_once_with(42)


def test_stops_on_timeout_or_user_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    apps = os_apps.WindowsApps(Config(data_dir=Path(".")))
    monkeypatch.setattr(os_apps.time, "sleep", lambda _: None)
    monkeypatch.setattr(winutil, "foreground_hwnd", lambda: 10)
    window = Mock(return_value=None)
    monkeypatch.setattr(apps, "_window", window)
    clock = iter([0.0, 0.0, 1.0, 3.0])
    with monkeypatch.context() as patch:
        patch.setattr(os_apps.time, "monotonic", lambda: next(clock))
        apps._focus_after_launch("missing")
    assert window.call_count == 2
    monkeypatch.setattr(winutil, "foreground_hwnd", Mock(side_effect=[10, 11]))
    apps._focus_after_launch("missing")
    assert window.call_count == 2


def test_minimized_app_restores_before_activation(monkeypatch: pytest.MonkeyPatch) -> None:
    user = Mock()
    user.IsIconic.return_value = True
    user.SetForegroundWindow.return_value = True
    monkeypatch.setattr(winutil, "_user32", lambda: user)
    assert winutil.focus_window(123)
    user.ShowWindowAsync.assert_called_once_with(123, winutil.SW_RESTORE)
    user.SetForegroundWindow.assert_called_once_with(123)
    user.keybd_event.assert_not_called()
