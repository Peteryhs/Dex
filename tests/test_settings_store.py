import copy
from pathlib import Path

import pytest

from dex.config import load_config
from dex.settings_store import SettingsStore


def test_preserves_comments_unknown_and_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "dex.toml"
    path.write_text(
        '# top\n[browser]\nport = 1234 # keep\nfuture = "yes"\n\n'
        '[sites.foo]\nurl = "https://example.com"\n[sites.foo.links]\n'
        'help = "https://example.com/help"\n'
    )
    store = SettingsStore(load_config(path))
    values = copy.deepcopy(store.values)
    values["browser"]["port"] = 4321
    values["sites"]["foo"]["links"]["other"] = "https://example.com/other"
    store.save(values)
    text = path.read_text()
    assert "# top" in text and "# keep" in text and 'future = "yes"' in text
    store.reload()
    assert store.values["browser"]["port"] == 4321
    assert store.values["sites"]["foo"]["links"]["other"].endswith("/other")


def test_validation_and_external_change(tmp_path: Path) -> None:
    path = tmp_path / "dex.toml"
    path.write_text("")
    store = SettingsStore(load_config(path))
    values = copy.deepcopy(store.values)
    values["voice"]["max_s"] = 301
    with pytest.raises(ValueError):
        store.save(values)
    values = copy.deepcopy(store.values)
    values["hotkeys"]["voice"] = "ctrl+nonsense"
    with pytest.raises(ValueError):
        store.save(values)
    path.write_text("# changed\n")
    with pytest.raises(ValueError, match="externally"):
        store.save(store.values)


def test_normalized_names_new_records_and_fractional_seconds(tmp_path: Path) -> None:
    path = tmp_path / "dex.toml"
    path.write_text('[folders.Projects]\npath = "old"\n[keys]\nCopy = "ctrl+c"\n')
    store = SettingsStore(load_config(path))
    values = copy.deepcopy(store.values)
    values["folders"]["projects"]["path"] = "new"
    values["keys"]["copy"] = "ctrl+shift+c"
    values["contexts"]["work"] = {"container": None}
    values["sites"]["news"] = {
        "url": "https://example.com",
        "aliases": ["news"],
        "context": None,
        "links": {},
    }
    values["browser"]["connect_wait_s"] = 1.5
    store.save(values)
    assert "[folders.Projects]" in path.read_text()
    assert "Copy = " in path.read_text()
    store.reload()
    assert store.values["browser"]["connect_wait_s"] == 1.5
    assert store.values["contexts"]["work"]["container"] is None
    assert store.values["sites"]["news"]["context"] is None
    values = copy.deepcopy(store.values)
    del values["folders"]["projects"]
    del values["keys"]["copy"]
    store.save(values)
    assert "[folders.Projects]" not in path.read_text()
    assert "Copy =" not in path.read_text()


def test_hotkey_requires_modifier(tmp_path: Path) -> None:
    path = tmp_path / "dex.toml"
    path.write_text("")
    store = SettingsStore(load_config(path))
    values = copy.deepcopy(store.values)
    values["hotkeys"]["voice"] = "a"
    with pytest.raises(ValueError, match="modifier"):
        store.save(values)
