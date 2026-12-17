"""Daemon logging that also works windowless (under pythonw, stdout/stderr are None)."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from dex.config import Config

MAX_BYTES = 1_000_000
BACKUPS = 3
FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_TAG = "_dex_handler"

log = logging.getLogger("dex")


def log_path(config: Config) -> Path:
    return config.data_dir / "logs" / "daemon.log"


def setup_daemon_logging(config: Config, level: int = logging.INFO) -> Path:
    """Rotating file log (1 MB x 3) in <data>/logs, plus stderr when there is one."""
    path = log_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _TAG, False):
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)
    handlers: list[logging.Handler] = [
        RotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8")
    ]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler(sys.stderr))
    for handler in handlers:
        handler.setFormatter(logging.Formatter(FORMAT))
        setattr(handler, _TAG, True)
        root.addHandler(handler)
    install_excepthooks()
    install_fatal_log(path.parent / "fatal.log")
    return path


def install_fatal_log(path: Path) -> None:
    """Write fatal Python errors and their tracebacks to a file.

    A `Py_FatalError` (abort from a C callback, broken thread state) bypasses the logging
    module and dies silently under pythonw, where stderr is None.
    """
    try:
        import faulthandler

        fatal = open(path, "a", encoding="utf-8")  # noqa: SIM115 - owned by faulthandler
        faulthandler.enable(file=fatal, all_threads=True)
    except (OSError, RuntimeError, ValueError):
        log.exception("fatal error log unavailable")


def install_excepthooks() -> None:
    def on_exception(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            return
        log.critical("unhandled exception", exc_info=(exc_type, exc, tb))

    def on_thread_exception(args: threading.ExceptHookArgs) -> None:
        if args.exc_type is SystemExit or args.exc_value is None:
            return
        name = args.thread.name if args.thread else "?"
        log.critical(
            "unhandled exception in thread %s",
            name,
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = on_exception
    threading.excepthook = on_thread_exception


def asyncio_exception_handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
    exc = context.get("exception")
    message = context.get("message", "asyncio error")
    if isinstance(exc, BaseException):
        log.error("asyncio: %s", message, exc_info=(type(exc), exc, exc.__traceback__))
    else:
        log.error("asyncio: %s", message)
