from __future__ import annotations

import sys
from pathlib import Path

import pytest

from dex import install_win
from dex.main import main

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows shortcuts")


@pytest.fixture
def cfg(tmp_path: Path) -> Path:
    path = tmp_path / "conf dir" / "dex.toml"  # a space: the argument must be quoted
    path.parent.mkdir()
    path.write_text("[browser]\nname = 'zen'\n", encoding="utf-8")
    return path


def test_install_creates_both_shortcuts_and_reads_back(
    cfg: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "programs"
    assert main(["--config", str(cfg), "install", "--dir", str(out), "--no-start"]) == 0
    menu, startup = install_win.shortcut_paths(out)
    assert menu.is_file() and startup.is_file()
    assert menu == out / "Dex.lnk" and startup == out / "Startup" / "Dex.lnk"
    printed = capsys.readouterr().out
    assert str(menu) in printed and str(startup) in printed
    for path in (menu, startup):
        info = install_win.read_shortcut(path)
        assert Path(info.target).name.lower() == "pythonw.exe"
        assert Path(info.target) == install_win.pythonw()
        assert info.arguments == (
            f'-m dex.main --config "{cfg.resolve()}" start --show'
            if path == menu else f'-m dex.main daemon --config "{cfg.resolve()}"'
        )
        assert Path(info.working_dir) == cfg.parent
        assert info.icon.lower() == f"{install_win.icon_path()},0".lower()
        assert info.description == "Dex command palette"
    assert install_win.startup_enabled(out)


def test_no_startup_makes_only_the_start_menu_shortcut(cfg: Path, tmp_path: Path) -> None:
    out = tmp_path / "p"
    assert (
        main(["--config", str(cfg), "install", "--dir", str(out), "--no-start", "--no-startup"])
        == 0
    )
    menu, startup = install_win.shortcut_paths(out)
    assert menu.is_file() and not startup.exists()
    assert not install_win.startup_enabled(out)


def test_the_trays_start_at_login_toggles_only_the_startup_shortcut(
    cfg: Path, tmp_path: Path
) -> None:
    out = tmp_path / "p"
    install_win.create_shortcuts(cfg.resolve(), startup=False, directory=out)
    menu, startup = install_win.shortcut_paths(out)
    install_win.set_startup(True, cfg.resolve(), out)
    assert startup.is_file() and menu.is_file()
    assert install_win.read_shortcut(startup).arguments.endswith(f'"{cfg.resolve()}"')
    install_win.set_startup(False, cfg.resolve(), out)
    assert not startup.exists() and menu.is_file()
    install_win.set_startup(False, cfg.resolve(), out)  # already off: no error


def test_uninstall_removes_both(
    cfg: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "p"
    main(["--config", str(cfg), "install", "--dir", str(out), "--no-start"])
    capsys.readouterr()
    assert main(["uninstall", "--dir", str(out)]) == 0
    text = capsys.readouterr().out
    assert text.count("removed ") == 2
    assert not any(p.exists() for p in install_win.shortcut_paths(out))
    assert main(["uninstall", "--dir", str(out)]) == 0
    assert "no Dex shortcuts found" in capsys.readouterr().out


def test_install_without_a_config_runs_init_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    appdata = tmp_path / "appdata"
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.delenv("DEX_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "p"
    assert main(["install", "--dir", str(out), "--no-start"]) == 0
    written = appdata / "dex" / "dex.toml"
    assert written.is_file()
    assert f"wrote {written}" in capsys.readouterr().out
    info = install_win.read_shortcut(install_win.shortcut_paths(out)[0])
    assert info.arguments == f'-m dex.main --config "{written.resolve()}" start --show'


def test_install_starts_the_daemon_unless_told_not_to(
    cfg: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []
    from dex import launcher

    monkeypatch.setattr(
        launcher,
        "start_daemon",
        lambda config, path, extra=None: (started.append(extra or []), ("started", {"pid": 1}))[1],
    )
    assert main(["--config", str(cfg), "install", "--dir", str(tmp_path / "p")]) == 0
    assert started == [[]]
