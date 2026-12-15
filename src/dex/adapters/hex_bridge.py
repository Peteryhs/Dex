from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
EXIT_HEX_NOT_RUNNING = 3
EXIT_NO_SPEECH = 4
START_TIMEOUT_S = 5
STOP_TIMEOUT_S = 30


class HexError(RuntimeError):
    pass


def find_hex() -> str | None:
    found = shutil.which("hex")
    if found:
        return found
    appdata = os.environ.get("APPDATA")
    if appdata:
        cand = Path(appdata) / "hex" / "bin" / "hex.com"
        if cand.is_file():
            return str(cand)
    return None


class HexBridge:
    def __init__(self, command: list[str] | None = None) -> None:
        if command is None:
            exe = find_hex()
            command = [exe] if exe else []
        self.command = command

    @property
    def available(self) -> bool:
        return bool(self.command)

    def _run(self, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        if not self.command:
            raise HexError("Hex binary not found (looked on PATH and %APPDATA%\\hex\\bin)")
        try:
            return subprocess.run(
                [*self.command, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
        except subprocess.TimeoutExpired as exc:
            raise HexError(f"hex {' '.join(args)} timed out after {timeout:g}s") from exc
        except OSError as exc:
            raise HexError(f"couldn't run hex: {exc}") from exc

    def _check(self, res: subprocess.CompletedProcess[str]) -> None:
        if res.returncode == EXIT_HEX_NOT_RUNNING:
            raise HexError("Hex isn't running")
        if res.returncode != 0:
            raise HexError((res.stderr or res.stdout).strip() or f"hex exited {res.returncode}")

    def start(self) -> None:
        self._check(self._run(["dictation", "start"], START_TIMEOUT_S))

    def stop(self) -> str | None:
        res = self._run(["dictation", "stop", "--print"], STOP_TIMEOUT_S)
        if res.returncode == EXIT_NO_SPEECH:
            return None
        self._check(res)
        text = res.stdout.strip()
        return text or None

    def cancel(self) -> None:
        """Abort a dictation in progress without transcribing it."""
        self._check(self._run(["dictation", "cancel"], START_TIMEOUT_S))

    def status_line(self) -> str:
        res = self._run(["status"], START_TIMEOUT_S)
        lines = (res.stdout or res.stderr).strip().splitlines()
        return lines[0] if lines else f"exit {res.returncode}"
