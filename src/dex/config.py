from __future__ import annotations

import os
import sys
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_type_hints

from dex.keys import normalize_combo

DEFAULT_NOVEL_TEMPLATE = "https://duckduckgo.com/?q=!ducky+{query}"
MODEL_NAME = "bge-micro-v2"
DEFAULT_SEARCH_TEMPLATE = "https://duckduckgo.com/?q={query}"


@dataclass
class BrowserConfig:
    name: str = "zen"
    exe: str = ""
    data_root: str = ""
    profile: str = ""
    port: int = 17321
    connect_wait_s: float = 12
    page_wait_s: float = 8


@dataclass
class UrlsConfig:
    novel_template: str = DEFAULT_NOVEL_TEMPLATE
    confirm_novel: bool = True
    search_template: str = DEFAULT_SEARCH_TEMPLATE


@dataclass
class HistoryConfig:
    max_rows: int = 30000
    min_sync_interval_s: float = 600


@dataclass
class EmbeddingsConfig:
    enabled: bool = True
    idle_unload_s: float = 120


@dataclass
class HotkeysConfig:
    palette: str = ""
    voice: str = ""


@dataclass
class AppConfig:
    name: str
    aliases: list[str] = field(default_factory=list)
    process: str = ""
    app_id: str = ""
    exe: str = ""
    browser: bool = False


@dataclass
class SiteConfig:
    name: str
    url: str = ""
    aliases: list[str] = field(default_factory=list)
    context: str | None = None
    links: dict[str, str] = field(default_factory=dict)


@dataclass
class AgentConfig:
    name: str
    aliases: list[str] = field(default_factory=list)
    window: str = ""
    app: str = ""
    strategies: list[str] = field(default_factory=lambda: ["cli"])
    command: list[str] = field(default_factory=list)
    cwd: str = ""
    session: str = ""


@dataclass
class FolderConfig:
    name: str
    path: str = ""
    aliases: list[str] = field(default_factory=list)


@dataclass
class FilesConfig:
    roots: list[str] = field(default_factory=lambda: ["desktop", "documents", "downloads"])
    max_depth: int = 4
    max_entries: int = 20000
    skip: list[str] = field(
        default_factory=lambda: [".git", "node_modules", "__pycache__", ".venv", "AppData"]
    )


@dataclass
class InputConfig:
    window_wait_s: float = 8
    click_wait_s: float = 4
    type_ready_s: float = 6
    enabled: bool = True


@dataclass
class LearningConfig:
    enabled: bool = True
    rephrase_window_s: float = 20
    quick_close_s: float = 8
    promote_after: int = 2


@dataclass
class VoiceConfig:
    hold_ms: int = 350
    max_s: float = 45
    submit_hex_paste: bool = True
    auto_start_hex: bool = True
    dictation: str = "auto"
    wake_enabled: bool = False
    continuous: bool = True
    follow_up_s: float = 12
    idle_s: float = 5.0
    show_transcript: bool = True
    dismiss_on_click: bool = True
    speaker_only: bool = False
    speaker_threshold: float = 0.55


@dataclass
class ContextConfig:
    name: str
    container: str | None = None


def default_data_dir(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("DEX_DATA_DIR"):
        return Path(env["DEX_DATA_DIR"])
    if sys.platform == "win32":
        base = env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "dex"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "dex"
    return Path.home() / ".local" / "share" / "dex"


def platform_config_path(env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    if sys.platform == "win32":
        base = env.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "dex" / "dex.toml"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "dex" / "dex.toml"
    base = env.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "dex" / "dex.toml"


def _default_apps() -> dict[str, AppConfig]:
    return {
        "zen": AppConfig(
            name="zen",
            aliases=["zen", "zen browser", "browser"],
            process="zen",
            browser=True,
        )
    }


def _default_agents() -> dict[str, AgentConfig]:
    return {
        "hermes": AgentConfig(
            name="hermes",
            aliases=["hermes", "hermes agent"],
            window="Hermes",
            app="Hermes",
            strategies=["cli"],
            command=[
                "hermes",
                "chat",
                "--query-file",
                "-",
                "-Q",
                "-c",
                "dex",
                "--create-if-missing",
            ],
            session="dex",
        )
    }


@dataclass
class Config:
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    urls: UrlsConfig = field(default_factory=UrlsConfig)
    history: HistoryConfig = field(default_factory=HistoryConfig)
    embeddings: EmbeddingsConfig = field(default_factory=EmbeddingsConfig)
    hotkeys: HotkeysConfig = field(default_factory=HotkeysConfig)
    apps: dict[str, AppConfig] = field(default_factory=_default_apps)
    sites: dict[str, SiteConfig] = field(default_factory=dict)
    agents: dict[str, AgentConfig] = field(default_factory=_default_agents)
    contexts: dict[str, ContextConfig] = field(default_factory=dict)
    folders: dict[str, FolderConfig] = field(default_factory=dict)
    files: FilesConfig = field(default_factory=FilesConfig)
    input: InputConfig = field(default_factory=InputConfig)
    learning: LearningConfig = field(default_factory=LearningConfig)
    voice: VoiceConfig = field(default_factory=VoiceConfig)
    keys: dict[str, str] = field(default_factory=dict)
    data_dir: Path = field(default_factory=default_data_dir)
    model_dir: Path | None = None
    source: Path | None = None

    def __post_init__(self) -> None:
        if self.model_dir is None:
            override = os.environ.get("DEX_MODEL_DIR")
            self.model_dir = Path(override) if override else self.data_dir / "models" / MODEL_NAME

    @property
    def db_path(self) -> Path:
        return self.data_dir / "dex.db"

    @property
    def token_path(self) -> Path:
        return self.data_dir / "token"

    def browser_app(self) -> AppConfig | None:
        for app in self.apps.values():
            if app.browser:
                return app
        return None


def find_config_path(
    explicit: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Path | None:
    env = dict(os.environ) if env is None else env
    if explicit:
        return Path(explicit)
    if env.get("DEX_CONFIG"):
        return Path(env["DEX_CONFIG"])
    local = (cwd or Path.cwd()) / "dex.toml"
    if local.is_file():
        return local
    plat = platform_config_path(env)
    return plat if plat.is_file() else None


def _str_list(value: Any, default: list[str] | None = None) -> list[str]:
    if value is None:
        return list(default or [])
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


def _overlay(obj: Any, data: dict[str, Any]) -> None:
    types = get_type_hints(type(obj))
    for key, value in data.items():
        if hasattr(obj, key) and not key.startswith("_"):
            target = types.get(key, type(getattr(obj, key)))
            setattr(obj, key, target(value) if value is not None else value)


def parse_config(data: dict[str, Any], env: Mapping[str, str] | None = None) -> Config:
    env = dict(os.environ) if env is None else env
    cfg = Config(data_dir=default_data_dir(env))
    if env.get("DEX_MODEL_DIR"):
        cfg.model_dir = Path(env["DEX_MODEL_DIR"])
    else:
        cfg.model_dir = cfg.data_dir / "models" / MODEL_NAME

    _overlay(cfg.browser, data.get("browser", {}))
    _overlay(cfg.urls, data.get("urls", {}))
    _overlay(cfg.history, data.get("history", {}))
    _overlay(cfg.embeddings, data.get("embeddings", {}))
    _overlay(cfg.hotkeys, data.get("hotkeys", {}))
    if env.get("DEX_PORT"):
        cfg.browser.port = int(env["DEX_PORT"])

    for name, raw in data.get("apps", {}).items():
        base = cfg.apps.get(name) or AppConfig(name=name, aliases=[name])
        cfg.apps[name] = AppConfig(
            name=name,
            aliases=_str_list(raw.get("aliases"), base.aliases),
            process=str(raw.get("process", base.process)),
            app_id=str(raw.get("app_id", base.app_id)),
            exe=str(raw.get("exe", base.exe)),
            browser=bool(raw.get("browser", base.browser)),
        )
    for name, raw in data.get("sites", {}).items():
        links = raw.get("links", {})
        if not isinstance(links, dict) or any(
            not key.strip() or not isinstance(url, str) or not url.strip()
            for key, url in links.items()
        ):
            raise ValueError(f"[sites.{name}.links] needs named URL strings")
        cfg.sites[name] = SiteConfig(
            name=name,
            url=str(raw.get("url", "")),
            aliases=_str_list(raw.get("aliases"), [name]),
            context=raw.get("context"),
            links=dict(links),
        )
    for name, raw in data.get("agents", {}).items():
        base_agent = cfg.agents.get(name) or AgentConfig(name=name, aliases=[name])
        cfg.agents[name] = AgentConfig(
            name=name,
            aliases=_str_list(raw.get("aliases"), base_agent.aliases),
            window=str(raw.get("window", base_agent.window)),
            app=str(raw.get("app", base_agent.app)),
            strategies=_str_list(raw.get("strategies"), base_agent.strategies),
            command=_str_list(raw.get("command"), base_agent.command),
            cwd=str(raw.get("cwd", base_agent.cwd)),
            session=str(raw.get("session", base_agent.session)),
        )
    _overlay(cfg.input, data.get("input", {}))
    _overlay(cfg.learning, data.get("learning", {}))
    voice = data.get("voice", {})
    for field_name in (
        "wake_enabled",
        "continuous",
        "speaker_only",
        "show_transcript",
        "dismiss_on_click",
    ):
        if field_name in voice and not isinstance(voice[field_name], bool):
            raise ValueError(f"[voice] {field_name} must be true or false")
    if "idle_s" in voice and type(voice["idle_s"]) not in (float, int):
        raise ValueError("[voice] idle_s must be a number")
    _overlay(cfg.voice, voice)
    if cfg.voice.dictation not in ("auto", "whisper", "hex"):
        raise ValueError("[voice] dictation must be auto, whisper or hex")
    if not 1 <= cfg.voice.max_s <= 300:
        raise ValueError("[voice] max_s must be between 1 and 300")
    if not 1 <= cfg.voice.idle_s <= 120:
        raise ValueError("[voice] idle_s must be between 1 and 120")
    if not 1 <= cfg.voice.follow_up_s <= 120:
        raise ValueError("[voice] follow_up_s must be between 1 and 120")
    if not 0 < cfg.voice.speaker_threshold <= 1:
        raise ValueError("[voice] speaker_threshold must be in (0, 1]")
    for phrase, combo in data.get("keys", {}).items():
        try:
            cfg.keys[" ".join(str(phrase).lower().split())] = normalize_combo(str(combo))
        except ValueError as exc:
            raise ValueError(f"[keys] {phrase!r}: {exc}") from exc
    raw_files = data.get("files", {})
    cfg.files = FilesConfig(
        roots=_str_list(raw_files.get("roots"), cfg.files.roots),
        max_depth=int(raw_files.get("max_depth", cfg.files.max_depth)),
        max_entries=int(raw_files.get("max_entries", cfg.files.max_entries)),
        skip=_str_list(raw_files.get("skip"), cfg.files.skip),
    )
    for name, raw in data.get("folders", {}).items():
        cfg.folders[name.lower()] = FolderConfig(
            name=name.lower(),
            path=str(raw.get("path", "")),
            aliases=_str_list(raw.get("aliases")),
        )
    for name, raw in data.get("contexts", {}).items():
        container = raw.get("container")
        cfg.contexts[name] = ContextConfig(
            name=name, container=None if container is None else str(container)
        )
    return cfg


def load_config(
    path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
) -> Config:
    found = find_config_path(path, env, cwd)
    data: dict[str, Any] = {}
    if found is not None:
        with open(found, "rb") as fh:
            data = tomllib.load(fh)
    cfg = parse_config(data, env)
    cfg.source = found
    return cfg
