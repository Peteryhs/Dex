"""Start-menu / Startup shortcuts for the Dex daemon (Windows; created through WScript.Shell)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

SHORTCUT = "Dex.lnk"
DESCRIPTION = "Dex command palette"


def assets_dir() -> Path:
    return Path(__file__).resolve().parent / "assets"


def icon_path() -> Path:
    return assets_dir() / "dex.ico"


def default_programs_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"


def shortcut_paths(directory: Path | None = None) -> tuple[Path, Path]:
    """(start menu shortcut, startup shortcut); `directory` replaces the Programs folder."""
    programs = directory if directory is not None else default_programs_dir()
    return programs / SHORTCUT, programs / "Startup" / SHORTCUT


def pythonw() -> Path:
    from dex.launcher import interpreter

    return interpreter()[0]


@dataclass
class ShortcutInfo:
    target: str
    arguments: str
    working_dir: str
    icon: str
    description: str


def _shell():  # type: ignore[no-untyped-def]
    from comtypes.client import CreateObject

    return CreateObject("WScript.Shell", dynamic=True)


def daemon_arguments(config_path: Path | None, *, show: bool = False) -> str:
    args = "-m dex.main" if show else "-m dex.main daemon"
    if config_path is not None:
        args += f' --config "{config_path}"'
    return args + " start --show" if show else args


def write_shortcut(path: Path, config_path: Path | None, *, show: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    shortcut = _shell().CreateShortcut(str(path))
    shortcut.TargetPath = str(pythonw())
    shortcut.Arguments = daemon_arguments(config_path, show=show)
    workdir = config_path.parent if config_path is not None else Path.home()
    shortcut.WorkingDirectory = str(workdir)
    shortcut.IconLocation = f"{icon_path()},0"
    shortcut.Description = DESCRIPTION
    shortcut.Save()


def read_shortcut(path: Path) -> ShortcutInfo:
    shortcut = _shell().CreateShortcut(str(path))
    return ShortcutInfo(
        str(shortcut.TargetPath),
        str(shortcut.Arguments),
        str(shortcut.WorkingDirectory),
        str(shortcut.IconLocation),
        str(shortcut.Description),
    )


def create_shortcuts(
    config_path: Path | None, startup: bool = True, directory: Path | None = None
) -> list[Path]:
    menu, auto = shortcut_paths(directory)
    made = [menu]
    write_shortcut(menu, config_path, show=True)
    if startup:
        write_shortcut(auto, config_path)
        made.append(auto)
    return made


def remove_shortcuts(directory: Path | None = None) -> list[Path]:
    removed = []
    for path in shortcut_paths(directory):
        if path.is_file():
            path.unlink()
            removed.append(path)
    return removed


def startup_enabled(directory: Path | None = None) -> bool:
    return shortcut_paths(directory)[1].is_file()


def set_startup(enabled: bool, config_path: Path | None, directory: Path | None = None) -> None:
    """Toggle only the Startup shortcut (the tray's "Start at login")."""
    auto = shortcut_paths(directory)[1]
    if enabled:
        write_shortcut(auto, config_path)
    elif auto.is_file():
        auto.unlink()
