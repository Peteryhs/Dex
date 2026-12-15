from __future__ import annotations

from pathlib import Path

import pytest

from dex.config import Config, SiteConfig
from dex.storage import zen_discovery
from dex.storage.db import Database
from tests.fixtures.build import PROFILE_REL, build_profile_root


@pytest.fixture(scope="session")
def zen_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_profile_root(tmp_path_factory.mktemp("zen"))


@pytest.fixture(scope="session")
def plain_firefox_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_profile_root(
        tmp_path_factory.mktemp("firefox"), zen_tables=False, containers=False
    )


@pytest.fixture
def profile_dir(zen_root: Path) -> Path:
    return zen_root / PROFILE_REL


def make_config(data_root: Path, data_dir: Path) -> Config:
    cfg = Config(data_dir=data_dir, model_dir=data_dir / "models")
    cfg.browser.data_root = str(data_root)
    cfg.browser.page_wait_s = 0.5
    cfg.sites["learn"] = SiteConfig(
        "learn", "https://learn.uwaterloo.ca/", ["learn", "d2l"], context="School"
    )
    return cfg


@pytest.fixture
def config(zen_root: Path, tmp_path: Path) -> Config:
    return make_config(zen_root, tmp_path / "data")


@pytest.fixture
def db() -> Database:
    return Database(":memory:")


@pytest.fixture
def synced_db(config: Config, db: Database) -> Database:
    assert zen_discovery.sync(db, config)
    return db


@pytest.fixture(scope="session")
def tk_root():  # type: ignore[no-untyped-def]
    """One withdrawn Tk root for the whole run (creating and destroying roots repeatedly in a
    single process is what made the palette tests flaky)."""
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:  # no display at all
        pytest.skip(f"no display: {exc}")
    root.withdraw()
    yield root
    root.destroy()
