from __future__ import annotations

import importlib.util
import platform
import sys
import time
from pathlib import Path

from dex.adapters.agent_bridge import CommandAgent
from dex.adapters.browser import find_zen_exe
from dex.adapters.hex_bridge import HexBridge, HexError, find_hex
from dex.client import DaemonError, DaemonUnavailable, call_daemon
from dex.config import Config
from dex.logsetup import log_path
from dex.model_files import verify
from dex.storage import zen_discovery
from dex.storage.db import Database

OK, WARN, FAIL = "OK  ", "WARN", "FAIL"


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".dex-doctor"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def run_doctor(config: Config) -> tuple[list[str], int]:
    lines: list[str] = []

    def add(level: str, text: str) -> None:
        lines.append(f"{level} {text}")

    add(OK, f"python {platform.python_version()} on {platform.system()} {platform.machine()}")
    add(
        OK if config.source else WARN,
        f"config: {config.source or 'none found (using defaults; run `dex init`)'}",
    )
    add(OK if _writable(config.data_dir) else FAIL, f"data dir: {config.data_dir}")

    db: Database | None = None
    if config.db_path.is_file():
        try:
            db = Database(config.db_path)
            last = db.get_meta("last_sync")
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(float(last))) if last else "never"
            rows = db.history_count()
            add(
                OK if rows else WARN,
                f"db: {config.db_path} (history rows {rows}, "
                f"origins {len(db.origins_all())}, pins {len(db.pins_all())}, last sync {when})",
            )
        except Exception as exc:
            add(FAIL, f"db: {config.db_path} unreadable: {exc}")
    else:
        add(WARN, f"db: {config.db_path} not created yet (run `dex sync`)")

    exe = find_zen_exe(config)
    add(OK if exe else WARN, f"browser exe: {exe or 'not found (set [browser] exe)'}")
    profile = zen_discovery.find_profile_dir(config)
    if profile is None:
        add(WARN, "browser profile: not found (set [browser] data_root / profile)")
    else:
        has_places = (profile / "places.sqlite").is_file()
        add(
            OK if has_places else WARN,
            f"browser profile: {profile}" + ("" if has_places else " (no places.sqlite)"),
        )
    if db is not None:
        ctxs = db.contexts_all()
        ws = [
            f"{c.name}->{c.container_id or 'no container'}" for c in ctxs if c.kind == "workspace"
        ]
        ct = [f"{c.name}={c.container_id}" for c in ctxs if c.kind == "container"]
        add(OK if ws else WARN, "workspaces: " + (", ".join(ws) or "none discovered"))
        add(OK if ct else WARN, "containers: " + (", ".join(ct) or "none discovered"))

    status: dict[str, object] | None = None
    try:
        status = call_daemon(config, "dex.status", timeout=3)
    except DaemonUnavailable as exc:
        add(WARN, f"daemon: not reachable on port {config.browser.port} ({exc})")
    except DaemonError as exc:
        add(WARN, f"daemon: {exc}")
    if status is not None:
        add(OK, f"daemon: pid {status['pid']}, rss {status['rss_mb']} MB, ui={status['ui']}")
        connected = bool(status["extension_connected"])
        add(
            OK if connected else WARN, f"extension: {'connected' if connected else 'not connected'}"
        )
        hk = status.get("hotkeys") or {}
        if isinstance(hk, dict):
            for name, err in (hk.get("errors") or {}).items():
                add(WARN, f"hotkey {name}: {err}")
    add(OK if config.token_path.is_file() else WARN, f"token: {config.token_path}")

    model_dir = Path(config.model_dir) if config.model_dir else None
    if model_dir is not None and model_dir.is_dir():
        res = verify(model_dir)
        bad = [n for n, ok in res.items() if not ok]
        add(
            OK if not bad else WARN,
            f"model: {model_dir} " + ("sha256 ok" if not bad else f"bad/missing {bad}"),
        )
    else:
        add(
            WARN,
            f"model: missing at {model_dir}; run scripts/fetch_model.py (lexical-only until then)",
        )
    for pkg in ("onnxruntime", "tokenizers", "numpy"):
        found = importlib.util.find_spec(pkg) is not None
        add(
            OK if found else WARN,
            f"{pkg}: {'importable' if found else 'missing (install the ml extra)'}",
        )

    from dex.adapters.hex_speech import model_dirs
    from dex.offline_voice import dex_capture, speech_label, whisper_installed

    local = dex_capture(config.data_dir / "voice", config.voice)
    if local or config.voice.wake_enabled:
        root = config.data_dir / "voice"
        label = speech_label(root, config.voice)
        ready = not label.startswith("Hex unavailable")
        add(OK if ready else FAIL, f"Transcription · {label}")
        if config.voice.dictation != "whisper":
            for path in model_dirs():
                add(OK, f"Hex models · {path}")
        if not (root / "silero_vad.onnx").is_file() or (
            label.startswith("Whisper") and not whisper_installed(root)
        ):
            add(FAIL, "Run dex voice setup and restart")
        for name in ("sounddevice", "sherpa_onnx"):
            if importlib.util.find_spec(name) is None:
                add(FAIL, f"Missing {name}. Run uv sync --extra handsfree --inexact")
    if config.voice.wake_enabled:
        wake = (status or {}).get("wake", {})
        if isinstance(wake, dict):
            state = wake.get("state", "daemon unavailable")
            level = FAIL if state == "error" else OK if state in ("listening", "armed") else WARN
            add(level, f"Hey Dex: {state} {wake.get('error', '')}".rstrip())

    hex_exe = find_hex()
    if not local and hex_exe is None:
        add(WARN, "hex: binary not found on PATH or %APPDATA%\\hex\\bin")
    elif not local and hex_exe is not None:
        try:
            add(OK, f"hex: {hex_exe}; status: {HexBridge([hex_exe]).status_line()}")
        except HexError as exc:
            add(WARN, f"hex: {hex_exe}; status failed: {exc}")

    for name, acfg in config.agents.items():
        cmd = CommandAgent(name, acfg, config.data_dir).resolve_command()
        want = acfg.command[0] if acfg.command else "(no command)"
        add(
            OK if cmd else WARN,
            f"agent {name}: " + (cmd[0] if cmd else f"{want} not found on PATH"),
        )

    if sys.platform == "win32":
        add(OK, "hotkeys: RegisterHotKey (ctypes)")
    elif importlib.util.find_spec("pynput") is not None:
        add(OK, "hotkeys: pynput")
    else:
        add(WARN, "hotkeys: pynput missing (install the hotkeys extra)")

    log_file = log_path(config)
    add(
        OK if log_file.is_file() else WARN,
        f"daemon log: {log_file}" + ("" if log_file.is_file() else " (not written yet)"),
    )
    if sys.platform == "win32":
        from dex import install_win

        startup = install_win.shortcut_paths()[1]
        add(
            OK if startup.is_file() else WARN,
            f"start at login: {'shortcut present' if startup.is_file() else 'no shortcut'} "
            f"({startup}; `dex install` creates it)",
        )
        add(OK, "tray: Shell_NotifyIcon (ctypes)")
    else:
        add(WARN, "tray: not available on this OS")

    code = 1 if any(line.startswith(FAIL) for line in lines) else 0
    return lines, code
