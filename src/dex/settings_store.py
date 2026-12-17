"""Comment-preserving, validated persistence for editable configuration."""

from __future__ import annotations

import copy
import dataclasses
import math
import os
import tempfile
import tomllib
from pathlib import Path
from typing import Any

import tomlkit

from dex.config import (
    AgentConfig,
    AppConfig,
    Config,
    ContextConfig,
    FolderConfig,
    SiteConfig,
    parse_config,
    platform_config_path,
)
from dex.keys import normalize_combo
from dex.ui.hotkey import parse_hotkey

_GROUPS = {
    "apps": AppConfig,
    "sites": SiteConfig,
    "agents": AgentConfig,
    "contexts": ContextConfig,
    "folders": FolderConfig,
}
_SECTIONS = (
    "browser",
    "urls",
    "history",
    "embeddings",
    "hotkeys",
    "apps",
    "sites",
    "agents",
    "contexts",
    "folders",
    "files",
    "input",
    "learning",
    "voice",
    "keys",
)


def _values(config: Config) -> dict[str, Any]:
    result = {key: copy.deepcopy(getattr(config, key)) for key in _SECTIONS}
    for key, value in result.items():
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            result[key] = dataclasses.asdict(value)
        elif key in _GROUPS:
            result[key] = {
                name: {k: v for k, v in dataclasses.asdict(obj).items() if k != "name"}
                for name, obj in value.items()
            }
    return result


def _validate(values: dict[str, Any]) -> None:
    defaults = _values(Config())
    if not isinstance(values, dict) or set(values) != set(_SECTIONS):
        raise ValueError("Settings must contain exactly the supported sections")

    def check(value: Any, sample: Any, path: str) -> None:
        if sample is None:
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{path} must be text or empty")
        elif isinstance(sample, bool):
            if type(value) is not bool:
                raise ValueError(f"{path} must be true or false")
        elif isinstance(sample, int):
            numeric_float = path.endswith("_s") or path.endswith("speaker_threshold")
            if type(value) is not int and not (
                numeric_float and type(value) is float and math.isfinite(value)
            ):
                raise ValueError(f"{path} must be an integer")
        elif isinstance(sample, float):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f"{path} must be a finite number")
        elif isinstance(sample, str):
            if not isinstance(value, str):
                raise ValueError(f"{path} must be text")
        elif isinstance(sample, list):
            if not isinstance(value, list) or any(not isinstance(x, str) for x in value):
                raise ValueError(f"{path} must be a list of text")
        elif isinstance(sample, dict):
            if not isinstance(value, dict) or set(value) != set(sample):
                raise ValueError(f"{path} has unsupported or missing fields")
            for k, v in sample.items():
                check(value[k], v, f"{path}.{k}")

    for section in _SECTIONS:
        data = values[section]
        if section in _GROUPS:
            if not isinstance(data, dict):
                raise ValueError(f"{section} must be a table")
            for name, item in data.items():
                if not isinstance(name, str) or not name.strip():
                    raise ValueError(f"{section} names must be nonempty text")
                sample = dataclasses.asdict(_GROUPS[section](name=name))
                del sample["name"]
                if section == "sites":
                    links = item.get("links") if isinstance(item, dict) else None
                    if not isinstance(links, dict) or any(
                        not isinstance(k, str)
                        or not k.strip()
                        or not isinstance(v, str)
                        or not v.strip()
                        for k, v in links.items()
                    ):
                        raise ValueError(f"{section}.{name}.links must contain named URLs")
                    sample["links"] = links
                check(item, sample, f"{section}.{name}")
        elif section == "keys":
            if not isinstance(data, dict):
                raise ValueError("keys must be a table")
            for phrase, combo in data.items():
                if not isinstance(phrase, str) or not phrase.strip() or not isinstance(combo, str):
                    raise ValueError("keys must contain named key combinations")
                normalize_combo(combo)
        else:
            check(data, defaults[section], section)
    for combo in values["hotkeys"].values():
        if combo:
            parse_hotkey(combo)
    for section, fields in {
        "browser": ("port", "connect_wait_s", "page_wait_s"),
        "history": ("max_rows", "min_sync_interval_s"),
        "embeddings": ("idle_unload_s",),
        "files": ("max_depth", "max_entries"),
        "input": ("window_wait_s", "click_wait_s", "type_ready_s"),
        "learning": ("rephrase_window_s", "quick_close_s", "promote_after"),
        "voice": ("hold_ms",),
    }.items():
        for key in fields:
            if values[section][key] < 0:
                raise ValueError(f"{section}.{key} must be nonnegative")
    if not 1 <= values["browser"]["port"] <= 65535:
        raise ValueError("browser.port must be between 1 and 65535")
    parse_config(values)


class SettingsStore:
    def __init__(self, config: Config):
        self.path = Path(config.source).absolute() if config.source else platform_config_path()
        self.values = _values(config)
        self._original = copy.deepcopy(self.values)
        self._bytes = self.path.read_bytes() if self.path.exists() else None

    def reload(self) -> None:
        snapshot = self.path.read_bytes() if self.path.exists() else None
        config = (
            parse_config(tomllib.loads(snapshot.decode("utf-8")))
            if snapshot is not None
            else Config()
        )
        self.values = _values(config)
        self._original = copy.deepcopy(self.values)
        self._bytes = snapshot

    def save(self, values: dict[str, Any]) -> None:
        values = copy.deepcopy(values)
        _validate(values)
        for section, normalize in (
            ("folders", str.lower),
            ("keys", lambda s: " ".join(s.lower().split())),
        ):
            normalized = {normalize(k): v for k, v in values[section].items()}
            if len(normalized) != len(values[section]):
                raise ValueError(f"{section} contains duplicate names")
            values[section] = normalized
        current = self.path.read_bytes() if self.path.exists() else None
        if current != self._bytes:
            raise ValueError("Settings file changed externally; reload before saving")
        for section in ("apps", "agents"):
            missing = set(_values(Config())[section]) - set(values[section])
            if missing:
                raise ValueError(
                    f"Default {section} cannot be removed: {', '.join(sorted(missing))}"
                )
        doc = tomlkit.parse((current or b"").decode("utf-8"))

        # Resolve names using the parser's normalization while retaining TOML spelling.
        for section, normalize in (
            ("folders", str.lower),
            ("keys", lambda s: " ".join(s.lower().split())),
        ):
            if section in doc:
                names = [normalize(k) for k in doc[section]]
                if len(names) != len(set(names)):
                    raise ValueError(f"{section} contains duplicate normalized names")

        # A removed named group must not silently erase unrecognized settings.
        for section in _GROUPS:
            if section not in doc:
                continue
            for name in self._original[section].keys() - values[section].keys():
                spelling = next(
                    (k for k in doc[section] if (k.lower() if section == "folders" else k) == name),
                    name,
                )
                raw = doc[section].get(spelling)
                if raw is not None and set(raw) - set(self._original[section][name]):
                    raise ValueError(
                        f"Cannot remove {section}.{name}: it contains unknown settings"
                    )

        def update(table: Any, old: dict, new: dict, section: str = "") -> None:
            def spelling(key: str) -> str:
                if section == "folders":
                    return next((k for k in table if k.lower() == key), key)
                if section == "keys":
                    return next((k for k in table if " ".join(k.lower().split()) == key), key)
                return key

            for key in old.keys() - new.keys():
                actual = spelling(key)
                if actual in table:
                    del table[actual]
            for key, value in new.items():
                previous = old.get(key, object())
                if value == previous:
                    continue
                actual = spelling(key)
                if isinstance(value, dict):
                    if actual not in table:
                        table[actual] = tomlkit.table()
                    update(
                        table[actual],
                        previous if isinstance(previous, dict) else {},
                        value,
                        key if not section else "nested",
                    )
                elif value is None:
                    if actual in table:
                        del table[actual]
                else:
                    table[actual] = value

        update(doc, self._original, values)
        rendered = tomlkit.dumps(doc).encode("utf-8")
        if rendered != (current or b""):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
            try:
                with os.fdopen(fd, "wb") as fh:
                    if self.path.exists() and hasattr(os, "fchmod"):
                        os.fchmod(fh.fileno(), self.path.stat().st_mode & 0o777)
                    fh.write(rendered)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
        self._bytes = rendered if rendered != (current or b"") else current
        self.values = copy.deepcopy(values)
        self._original = copy.deepcopy(values)
