from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

from dex.config import AgentConfig
from dex.env import clean_env
from dex.types import AgentResult

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


class CommandAgent:
    def __init__(self, name: str, cfg: AgentConfig, data_dir: Path) -> None:
        self.name = name
        self.cfg = cfg
        self.data_dir = data_dir

    def resolve_command(self) -> list[str] | None:
        if not self.cfg.command:
            return None
        exe = shutil.which(self.cfg.command[0])
        if exe is None:
            return None
        return [exe, *self.cfg.command[1:]]

    # focus
    def focus(self) -> bool:
        if sys.platform != "win32":
            return False
        from dex.adapters import winutil

        win = winutil.find_window(self.cfg.window or self.name)
        return win is not None and winutil.focus_window(win.hwnd)

    # send
    def send(self, payload: str) -> AgentResult:
        errors: list[str] = []
        for strategy in self.cfg.strategies or ["cli"]:
            handler = {
                "cli": self._send_cli,
                "tmux": self._send_tmux,
                "window_paste": self._send_window_paste,
            }.get(strategy)
            if handler is None:
                errors.append(f"unknown strategy '{strategy}'")
                continue
            try:
                result = handler(payload)
            except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
                errors.append(f"{strategy}: {exc}")
                continue
            if result.ok:
                return result
            errors.append(f"{strategy}: {result.detail}")
        return AgentResult(False, "; ".join(errors) or "no strategy available")

    def _send_cli(self, payload: str) -> AgentResult:
        command = self.resolve_command()
        if command is None:
            want = self.cfg.command[0] if self.cfg.command else "(no command configured)"
            return AgentResult(False, f"executable not found: {want}")
        logs = self.data_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        log_path = logs / f"{self.name}-{time.strftime('%Y%m%d-%H%M%S')}.log"
        cwd = self.cfg.cwd or str(Path.home())
        kwargs: dict[str, object] = {}
        if sys.platform == "win32":
            kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        with open(log_path, "wb") as log:
            proc = subprocess.Popen(  # noqa: S603 - argv list, payload goes to stdin only
                command,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=cwd,
                env=clean_env(),
                **kwargs,  # type: ignore[call-overload]
            )
        assert proc.stdin is not None
        try:
            proc.stdin.write(payload.encode("utf-8"))
        finally:
            proc.stdin.close()
        return AgentResult(True, f"sent to {self.name} (log: {log_path})")

    def _send_tmux(self, payload: str) -> AgentResult:
        tmux = shutil.which("tmux")
        if tmux is None:
            return AgentResult(False, "tmux not found")
        target = self.cfg.session or self.name
        first = subprocess.run(
            [tmux, "send-keys", "-t", target, "-l", "--", payload], capture_output=True, timeout=5
        )
        if first.returncode != 0:
            return AgentResult(False, first.stderr.decode("utf-8", "replace").strip())
        second = subprocess.run(
            [tmux, "send-keys", "-t", target, "Enter"], capture_output=True, timeout=5
        )
        return AgentResult(second.returncode == 0, f"sent to tmux target {target}")

    def _send_window_paste(self, payload: str) -> AgentResult:
        if sys.platform != "win32":
            return AgentResult(False, "window_paste is Windows only")
        from dex.adapters import winutil

        win = winutil.find_window(self.cfg.window or self.name)
        if win is None or not winutil.focus_window(win.hwnd):
            return AgentResult(False, "agent window not found")
        previous = winutil.get_clipboard_text()
        time.sleep(0.15)
        try:
            if not winutil.set_clipboard_text(payload):
                return AgentResult(False, "couldn't set the clipboard")
            winutil.send_keys_paste_enter()
            time.sleep(0.3)
        finally:
            if previous is not None:
                winutil.set_clipboard_text(previous)
        return AgentResult(True, f"pasted into {win.title}")
