from __future__ import annotations

from pathlib import Path

from dex.config import Config, default_data_dir, find_config_path, load_config, parse_config

ROOT = Path(__file__).resolve().parents[1]


def test_defaults_include_hermes_and_zen() -> None:
    cfg = Config(data_dir=Path("d"))
    hermes = cfg.agents["hermes"]
    assert hermes.aliases == ["hermes", "hermes agent"]
    assert hermes.strategies == ["cli"]
    assert hermes.command == [
        "hermes", "chat", "--query-file", "-", "-Q", "-c", "dex", "--create-if-missing",
    ]  # fmt: skip
    zen = cfg.apps["zen"]
    assert zen.aliases == ["zen", "zen browser", "browser"] and zen.process == "zen"
    assert cfg.browser_app() is zen
    assert cfg.browser.port == 17321 and cfg.browser.connect_wait_s == 12
    assert cfg.urls.novel_template == "https://duckduckgo.com/?q=!ducky+{query}"
    assert cfg.urls.confirm_novel is True
    assert cfg.urls.search_template == "https://duckduckgo.com/?q={query}"
    assert cfg.history.max_rows == 30000 and cfg.history.min_sync_interval_s == 600
    assert cfg.embeddings.enabled and cfg.embeddings.idle_unload_s == 120


def test_parse_overrides_and_merges_defaults() -> None:
    cfg = parse_config(
        {
            "browser": {"port": 9999, "profile": "p"},
            "urls": {"confirm_novel": False},
            "apps": {
                "spotify": {"aliases": ["music"], "process": "Spotify"},
                "zen": {"process": "zen2"},
            },
            "sites": {"learn": {"url": "https://l/", "context": "School"}},
            "agents": {"hermes": {"cwd": "C:/code"}, "other": {"command": ["x"]}},
            "contexts": {"School": {"container": 2}},
        },
        env={"DEX_DATA_DIR": "D"},
    )
    assert cfg.browser.port == 9999 and cfg.browser.profile == "p"
    assert cfg.urls.confirm_novel is False
    assert cfg.apps["spotify"].aliases == ["music"]
    assert cfg.apps["zen"].process == "zen2" and cfg.apps["zen"].browser is True
    assert cfg.apps["zen"].aliases == ["zen", "zen browser", "browser"]
    assert cfg.sites["learn"].aliases == ["learn"] and cfg.sites["learn"].context == "School"
    assert cfg.agents["hermes"].cwd == "C:/code" and cfg.agents["hermes"].command[0] == "hermes"
    assert cfg.agents["other"].aliases == ["other"]
    assert cfg.contexts["School"].container == "2"
    assert cfg.data_dir == Path("D") and cfg.model_dir == Path("D") / "models" / "bge-micro-v2"


def test_data_and_model_dir_env() -> None:
    assert default_data_dir({"DEX_DATA_DIR": "X"}) == Path("X")
    cfg = parse_config({}, env={"DEX_DATA_DIR": "X", "DEX_MODEL_DIR": "M"})
    assert cfg.model_dir == Path("M")
    assert cfg.db_path == Path("X") / "dex.db" and cfg.token_path == Path("X") / "token"


def test_lookup_order(tmp_path: Path) -> None:
    local = tmp_path / "dex.toml"
    local.write_text("[browser]\nport = 1\n", encoding="utf-8")
    other = tmp_path / "other.toml"
    other.write_text("[browser]\nport = 2\n", encoding="utf-8")
    env = {"DEX_CONFIG": str(other), "APPDATA": str(tmp_path / "nope")}
    assert find_config_path("explicit.toml", env, tmp_path) == Path("explicit.toml")
    assert find_config_path(None, env, tmp_path) == other
    assert find_config_path(None, {"APPDATA": str(tmp_path / "nope")}, tmp_path) == local
    empty = tmp_path / "empty"
    empty.mkdir()
    assert find_config_path(None, {"APPDATA": str(tmp_path / "nope")}, empty) is None
    assert load_config(None, env, tmp_path).browser.port == 2


def test_example_file_parses_and_documents_keys() -> None:
    cfg = load_config(ROOT / "dex.example.toml", env={"DEX_DATA_DIR": "x"})
    assert cfg.sites["learn"].url == "https://learn.uwaterloo.ca/"
    assert cfg.sites["learn"].context == "School"
    assert cfg.browser.port == 17321
    text = (ROOT / "dex.example.toml").read_text(encoding="utf-8")
    for key in (
        "exe", "data_root", "profile", "port", "connect_wait_s", "page_wait_s", "novel_template",
        "confirm_novel", "search_template", "max_rows", "min_sync_interval_s", "enabled",
        "idle_unload_s", "palette", "voice", "aliases", "process", "app_id", "context", "window",
        "strategies", "command", "cwd", "session", "container",
    ):  # fmt: skip
        assert key in text


def test_dex_port_env_overrides_port() -> None:
    cfg = parse_config({"browser": {"port": 5}}, env={"DEX_PORT": "18999", "DEX_DATA_DIR": "x"})
    assert cfg.browser.port == 18999
