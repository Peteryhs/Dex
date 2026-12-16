from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from dex.adapters import winutil
from dex.config import Config


def test_delayed_focus_retry_respects_foreground_and_listening(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("tkinter")
    from dex.ui.palette import Palette

    palette = Palette.__new__(Palette)
    palette.root = Mock()
    palette.root.winfo_id.return_value = 5
    palette.model = SimpleNamespace(mode="idle")
    palette.shown = True
    palette._grab_focus = Mock()
    monkeypatch.setattr(winutil, "tk_toplevel_hwnd", lambda _: 10)
    foreground = SimpleNamespace(hwnd=20)
    monkeypatch.setattr(winutil, "foreground_hwnd", lambda: foreground.hwnd)

    palette._retry_focus(20)
    palette._grab_focus.assert_called_once()
    foreground.hwnd = 30
    palette._retry_focus(20)
    palette.model.mode = "listening"
    foreground.hwnd = 20
    palette._retry_focus(20)
    palette.shown = False
    palette.model.mode = "idle"
    palette._retry_focus(20)
    palette._grab_focus.assert_called_once()


def test_hide_cancels_pending_focus() -> None:
    pytest.importorskip("tkinter")
    from dex.ui.palette import Palette

    palette = Palette.__new__(Palette)
    palette.root = Mock()
    palette._focus_job = "job"
    palette._hide_job = None
    palette._debounce_job = None
    palette.hide()
    palette.root.after_cancel.assert_called_once_with("job")
    assert palette._focus_job is None
    assert not palette.shown


def test_hotkey_refocuses_an_inactive_palette_and_tray_open_never_hides(config: Config) -> None:
    from dex.daemon import Daemon

    daemon = Daemon(config, ui=False)
    pal = Mock(shown=True)
    daemon.palette = pal
    pal.root.focus_displayof.return_value = None
    daemon._toggle_palette()
    pal.show.assert_called_once()
    pal.hide.assert_not_called()
    pal.root.focus_displayof.return_value = pal.entry
    daemon._toggle_palette()
    pal.hide.assert_called_once()
    daemon._tray_command("open_palette")
    assert pal.show.call_count == 2
    pal.hide.assert_called_once()


def test_menu_requests_palette_and_login_stays_hidden() -> None:
    from pathlib import Path

    from dex.install_win import daemon_arguments

    config = Path("a path/dex.toml")
    assert daemon_arguments(config, show=True) == f'-m dex.main --config "{config}" start --show'
    assert daemon_arguments(config) == f'-m dex.main daemon --config "{config}"'


def test_start_show_on_first_and_repeat_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    from dex import client, launcher
    from dex.main import main

    rpc = Mock()
    monkeypatch.setattr(client, "call_daemon", rpc)
    for outcome in ("started", "already"):
        monkeypatch.setattr(launcher, "start_daemon", Mock(return_value=(outcome, {})))
        assert main(["start", "--show"]) == 0
        assert rpc.call_args.args[1] == "dex.palette"
        assert main(["start"]) == 0
        assert rpc.call_count == 1
        rpc.reset_mock()
