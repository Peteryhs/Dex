"""Integration tests for the native Settings shell and file editor."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock

import pytest

from dex.config import load_config
from dex.ui.settings import SettingsWindow


def descendants(parent: tk.Misc) -> Iterator[tk.Misc]:
    for child in parent.winfo_children():
        yield child
        yield from descendants(child)


@pytest.fixture
def settings(
    tk_root: tk.Tk, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[SettingsWindow]:
    path = tmp_path / "dex.toml"
    path.write_text("[voice]\nidle_s = 5 # keep this\n")
    window = SettingsWindow(tk_root, load_config(path), on_restart=Mock())
    # Exercise the native controls without surfacing test windows on a real desktop.
    monkeypatch.setattr(window.window, "deiconify", lambda: None)
    monkeypatch.setattr(window.window, "focus_force", lambda: None)
    window.show()
    tk_root.update()
    yield window
    window.destroy()


def test_edit_navigate_and_restart(settings: SettingsWindow) -> None:
    widgets = list(descendants(settings.panel))
    next(w for w in widgets if isinstance(w, tk.Checkbutton)).invoke()
    idle = next(w for w in widgets if isinstance(w, tk.Entry))
    idle.delete(0, "end")
    idle.insert(0, "8.25")
    settings.nav["browser"].invoke()
    settings.show("about")
    settings.window.update()
    path = settings.store.path
    assert settings.dirty and settings.about.winfo_manager() == "pack"
    assert load_config(path).voice.idle_s == 5
    settings.apply.invoke()
    assert not settings.dirty and "# keep this" in path.read_text()
    voice = load_config(path).voice
    assert voice.wake_enabled and voice.idle_s == 8.25
    settings.save()
    assert isinstance(settings.on_restart, Mock)
    settings.on_restart.assert_called_once()


def test_invalid_input_and_revert(settings: SettingsWindow) -> None:
    idle = next(w for w in descendants(settings.panel) if isinstance(w, tk.Entry))
    idle.delete(0, "end")
    settings.cycle(1)
    settings.save()
    assert settings.dirty and "invalid" in settings.message["text"]
    assert isinstance(settings.on_restart, Mock)
    settings.on_restart.assert_not_called()
    settings.revert.invoke()
    assert not settings.dirty and settings.panel.collect()["voice"]["idle_s"] == 5
    settings.close()
    assert not settings.shown


def test_repeated_navigation_releases_traces(settings: SettingsWindow) -> None:
    def count() -> int:
        return len(settings.window.tk.call("info", "vars", "PY_VAR*"))

    settings.navigate("files")
    baseline = count()
    for _ in range(4):
        for section in ("voice", "apps", "browser", "files"):
            settings.navigate(section)
        assert count() == baseline


def test_site_links_survive_navigation_and_reject_duplicates(settings: SettingsWindow) -> None:
    settings.navigate("sites")
    settings.panel._add("sites")
    target = settings.panel.dynamic["sites"][0]
    target["name"] = "Zen"
    target["value"]["url"] = "https://zen-browser.app"
    settings.navigate("voice")
    settings.navigate("sites")
    for path in ("/download", "/release-notes"):
        add = next(
            w
            for w in descendants(settings.panel)
            if isinstance(w, tk.Button) and w["text"] == "+ Add link"
        )
        add.invoke()
        entries = [w for w in descendants(settings.panel) if isinstance(w, tk.Entry)]
        entries[-2].insert(0, "download")
        entries[-1].insert(0, path)
    settings.navigate("about")
    settings.save()
    assert settings.dirty and "unique name" in settings.message["text"]
    settings.navigate("sites")
    entries = [w for w in descendants(settings.panel) if isinstance(w, tk.Entry)]
    entries[-2].delete(0, "end")
    entries[-2].insert(0, "changes")
    settings.save()
    assert load_config(settings.store.path).sites["Zen"].links == {
        "download": "/download",
        "changes": "/release-notes",
    }
