from __future__ import annotations

import logging
import re
import sys
import threading
from pathlib import Path
from typing import Any

import psutil
import pytest

from dex import launcher
from dex.config import Config, load_config
from dex.logsetup import log_path, setup_daemon_logging
from dex.main import main
from tests.test_ui_daemon import free_port

HEADLESS = ["--no-ui", "--no-hotkeys", "--no-tray"]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    data = tmp_path / "data"
    port = free_port()
    monkeypatch.setenv("DEX_DATA_DIR", str(data))
    monkeypatch.setenv("DEX_PORT", str(port))
    monkeypatch.delenv("DEX_CONFIG", raising=False)
    monkeypatch.chdir(tmp_path)
    config = load_config(None)
    yield config
    launcher.stop_daemon(config)


def stopped(config: Config) -> bool:
    return launcher.wait_until(lambda: launcher.daemon_status(config, 0.3) is None, 8.0) is True


def test_start_stop_restart_and_single_instance(
    home: Config, capsys: pytest.CaptureFixture[str]
) -> None:
    config = home
    assert launcher.daemon_status(config) is None
    assert main(["stop"]) == 0 and "daemon is not running" in capsys.readouterr().out

    assert main(["start", *HEADLESS]) == 0
    out = capsys.readouterr().out
    assert re.match(r"dex started \(pid \d+, port \d+\); log .*daemon\.log", out), out
    status = launcher.daemon_status(config)
    assert status is not None and status["port"] == config.browser.port
    first_pid = status["pid"]

    assert main(["start", *HEADLESS]) == 0
    assert f"already running (pid {first_pid})" in capsys.readouterr().out

    # a second `dex daemon` wakes the first one and exits cleanly
    assert main(["daemon", *HEADLESS]) == 0
    assert "already running; asked it to show the palette" in capsys.readouterr().out
    assert launcher.daemon_status(config)["pid"] == first_pid  # type: ignore[index]

    assert main(["restart", *HEADLESS]) == 0
    status = launcher.daemon_status(config)
    assert status is not None and status["pid"] != first_pid
    capsys.readouterr()

    assert main(["stop"]) == 0 and "daemon stopping" in capsys.readouterr().out
    assert stopped(config)


@pytest.mark.skipif(sys.platform != "win32", reason="pythonw is Windows only")
def test_the_daemon_runs_windowless_and_logs_to_a_file(home: Config) -> None:
    config = home
    python, windowless = launcher.interpreter()
    assert windowless and python.name.lower() == "pythonw.exe"
    outcome, status = launcher.start_daemon(config, None, HEADLESS)
    assert outcome == "started" and status is not None
    proc = psutil.Process(status["pid"])
    assert proc.name().lower() == "pythonw.exe"  # no console, so stdout/stderr are None
    text = log_path(config).read_text(encoding="utf-8")
    assert "starting daemon" in text
    assert re.search(rf"listening on 127\.0\.0\.1:{config.browser.port}", text)
    assert "hotkeys disabled (--no-hotkeys)" not in text  # headless: the UI path never ran
    launcher.stop_daemon(config)
    assert stopped(config)
    assert launcher.daemon_status(config) is None


def test_daemon_command_line() -> None:
    cmd = launcher.daemon_command(Path("C:/x/dex.toml"), ["--no-ui"])
    assert cmd[1:] == [
        "-m",
        "dex.main",
        "daemon",
        "--config",
        str(Path("C:/x/dex.toml")),
        "--no-ui",
    ]
    assert launcher.daemon_command(None)[1:] == ["-m", "dex.main", "daemon"]


def test_python_dash_m_dex_works() -> None:
    import subprocess

    proc = subprocess.run(
        [sys.executable, "-m", "dex", "--help"], capture_output=True, text=True, timeout=60
    )
    assert proc.returncode == 0 and "start" in proc.stdout and "install" in proc.stdout


def test_start_reports_a_failed_launch(
    home: Config, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(launcher, "spawn_daemon", lambda *a, **k: None)
    monkeypatch.setattr(launcher, "START_WAIT_S", 0.3)
    assert main(["start"]) == 1
    assert "didn't start within 10 s; see" in capsys.readouterr().err


# ---- logging
@pytest.fixture
def clean_logging():  # type: ignore[no-untyped-def]
    root = logging.getLogger()
    before = list(root.handlers), root.level
    hooks = sys.excepthook, threading.excepthook
    yield
    for handler in list(root.handlers):
        if handler not in before[0]:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(before[1])
    sys.excepthook, threading.excepthook = hooks


def test_logging_goes_to_a_rotating_file_and_survives_no_stderr(
    config: Config, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clean_logging: Any
) -> None:
    config.data_dir = tmp_path / "d"
    monkeypatch.setattr(sys, "stderr", None)  # what pythonw gives us
    monkeypatch.setattr(sys, "stdout", None)
    path = setup_daemon_logging(config)
    assert path == config.data_dir / "logs" / "daemon.log"
    handlers = [h for h in logging.getLogger().handlers if getattr(h, "_dex_handler", False)]
    assert len(handlers) == 1  # no stderr handler without a stderr
    assert (handlers[0].maxBytes, handlers[0].backupCount) == (1_000_000, 3)  # type: ignore[attr-defined]
    logging.getLogger("dex.test").info("hello from the daemon")
    print("this must not raise with stdout=None")
    again = setup_daemon_logging(config)  # idempotent: no duplicate handlers
    assert again == path
    assert len([h for h in logging.getLogger().handlers if getattr(h, "_dex_handler", False)]) == 1
    for h in logging.getLogger().handlers:
        h.flush()
    text = path.read_text(encoding="utf-8")
    assert "dex.test: hello from the daemon" in text and " INFO " in text


def test_unhandled_exceptions_are_logged(
    config: Config, tmp_path: Path, clean_logging: Any
) -> None:
    config.data_dir = tmp_path / "d2"
    path = setup_daemon_logging(config)
    try:
        raise ValueError("main thread failure")
    except ValueError:
        sys.excepthook(*sys.exc_info())  # type: ignore[arg-type]

    def boom() -> None:
        raise RuntimeError("worker failure")

    t = threading.Thread(target=boom, name="dex-test-worker")
    t.start()
    t.join()
    import asyncio

    async def loop_failure() -> None:
        loop = asyncio.get_running_loop()
        from dex.logsetup import asyncio_exception_handler

        loop.set_exception_handler(asyncio_exception_handler)

        async def bad() -> None:
            raise KeyError("task failure")

        asyncio.ensure_future(bad())
        await asyncio.sleep(0.05)
        import gc

        gc.collect()
        await asyncio.sleep(0.05)

    asyncio.run(loop_failure())
    for h in logging.getLogger().handlers:
        h.flush()
    text = path.read_text(encoding="utf-8")
    assert "unhandled exception" in text and "main thread failure" in text
    assert "unhandled exception in thread dex-test-worker" in text and "worker failure" in text
    assert "task failure" in text


def test_daemon_accepts_config_after_the_subcommand_too(tmp_path: Path) -> None:
    from dex.main import build_parser

    parser = build_parser()
    assert parser.parse_args(["daemon", "--config", "x.toml", "--no-ui"]).config == "x.toml"
    assert parser.parse_args(["--config", "y.toml", "daemon"]).config == "y.toml"
    assert parser.parse_args(["daemon"]).config is None
    cmd = launcher.daemon_command(Path("C:/with space/dex.toml"))
    assert parser.parse_args(cmd[3:]).config == str(Path("C:/with space/dex.toml"))


def test_start_with_a_config_file_really_starts(
    home: Config,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = tmp_path / "dex.toml"  # found from the working directory, so it is passed on
    cfg.write_text("[browser]" + chr(10) + "name = 'zen'" + chr(10), encoding="utf-8")
    assert main(["start", *HEADLESS]) == 0
    assert "dex started" in capsys.readouterr().out
    assert launcher.daemon_status(home) is not None
    text = log_path(home).read_text(encoding="utf-8")
    assert f"config {cfg}" in text


def test_local_daemon_works_with_a_desktop_proxy(
    home: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setenv("ws_proxy", "http://127.0.0.1:1")
    outcome, status = launcher.start_daemon(home, None, HEADLESS)
    assert outcome == "started" and status is not None
    assert launcher.daemon_status(home) is not None
