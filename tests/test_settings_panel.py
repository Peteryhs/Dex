"""Settings controls preserve values across navigation."""

import tkinter as tk
from collections.abc import Iterator
from dataclasses import asdict
from typing import Any

import pytest

from dex.config import Config
from dex.ui.settings_panel import _GROUPS, _VOICE, SECTIONS, SettingsPanel

Panel = tuple[SettingsPanel, dict[str, Any]]


@pytest.fixture
def panel(tk_root: tk.Tk) -> Iterator[Panel]:
    root = tk.Frame(tk_root)
    values = asdict(Config())
    for name in ("source", "data_dir", "model_dir"):
        values.pop(name)
    for group in ("apps", "sites", "agents", "contexts", "folders"):
        for record in values[group].values():
            record.pop("name", None)
    widget = SettingsPanel(root, values, lambda: None, 1.0)
    yield widget, values
    root.destroy()


def test_sections_round_trip(panel: Panel) -> None:
    widget, values = panel
    assert set(values) == {group for page in _GROUPS.values() for group in page}
    assert set(values["voice"]) == {key for group in _VOICE.values() for key in group}
    for section in SECTIONS:
        widget.show(section)
    assert widget.collect() == values


def test_dynamic_names_are_validated(panel: Panel) -> None:
    widget, _ = panel
    widget.show("sites")
    widget._add("sites")
    with pytest.raises(ValueError, match="needs a name"):
        widget.collect()
    widget.dynamic["sites"][0]["name"] = "Example"
    widget.dynamic["sites"][0]["value"]["aliases"] = ["a, b", "c d"]
    widget.show("voice")
    assert widget.collect()["sites"]["Example"]["aliases"] == ["a, b", "c d"]
