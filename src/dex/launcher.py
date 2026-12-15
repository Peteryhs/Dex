"""Starting and stopping the daemon from the command line, without a console window."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from dex.client import DaemonError, DaemonUnavailable, call_daemon
from dex.config import Config
from dex.env import clean_env

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
START_WAIT_S = 10.0
STOP_WAIT_S = 6.0


def daemon_status(config: Config, timeout: float = 1.5) -> dict[str, Any] | None:
    try:
        status = call_daemon(config, "dex.status", connect_timeout=timeout, timeout=timeout)
    except (DaemonUnavailable, DaemonError):
        return None
    return status if isinstance(status, dict) else None


def interpreter() -> tuple[Path, bool]:
    """(python to run the daemon with, whether it is windowless).

    Prefers the environment's own interpreter (`sys.prefix`): when `dex.exe` runs, `sys.executable`
    can be the base Python, which cannot import dex.
    """
    exe = Path(sys.executable)
    if sys.platform == "win32":
        scripts = Path(sys.prefix) / "Scripts"
        for candidate in (scripts / "pythonw.exe", exe.with_name("pythonw.exe")):
            if candidate.is_file():
                return candidate, True
        if (scripts / "python.exe").is_file():
            return scripts / "python.exe", False
    return exe, False


def daemon_command(config_path: Path | None, extra: list[str] | None = None) -> list[str]:
    python, _windowless = interpreter()
    cmd = [str(python), "-m", "dex.main", "daemon"]
    if config_path is not None:
        cmd += ["--config", str(config_path)]
    return cmd + list(extra or [])


def spawn_daemon(
    config_path: Path | None, extra: list[str] | None = None, cwd: Path | None = None
) -> subprocess.Popen[bytes]:
    """Start the daemon detached from this console, with no window of its own."""
    _python, windowless = interpreter()
    flags = 0
    if sys.platform == "win32":
        flags = CREATE_NEW_PROCESS_GROUP | (DETACHED_PROCESS if windowless else CREATE_NO_WINDOW)
    return subprocess.Popen(
        daemon_command(config_path, extra),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
        env=clean_env(),
        cwd=str(cwd) if cwd else None,
    )


def wait_until(predicate: Any, timeout: float, interval: float = 0.2) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            return None
        time.sleep(interval)


def start_daemon(
    config: Config, config_path: Path | None, extra: list[str] | None = None
) -> tuple[str, dict[str, Any] | None]:
    """('already' | 'started' | 'failed', status)."""
    status = daemon_status(config)
    if status is not None:
        return "already", status
    spawn_daemon(config_path, extra)
    status = wait_until(lambda: daemon_status(config, 1.0), START_WAIT_S)
    return ("started", status) if status else ("failed", None)


def stop_daemon(config: Config) -> bool:
    """Ask the daemon to quit and wait until it stops answering."""
    try:
        call_daemon(config, "dex.quit", connect_timeout=1.0)
    except DaemonUnavailable:
        return False
    except DaemonError:
        pass
    wait_until(lambda: daemon_status(config, 0.5) is None, STOP_WAIT_S, 0.2)
    return True
