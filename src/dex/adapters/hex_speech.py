"""Use the running Hex app's selected dictation model through its loopback API."""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import sys
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import psutil

from dex.adapters.hex_bridge import HexBridge, HexError

_RATE = 16000
_MAX_REPLY = 1024 * 1024


def support_dir() -> Path:
    if override := os.getenv("HEX_APPLICATION_SUPPORT_DIR"):
        return Path(override)
    if sys.platform == "win32":
        return Path(os.getenv("APPDATA") or Path.home() / "AppData/Roaming") / "hex"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/hex"
    return Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "hex"


def model_dirs() -> list[Path]:
    """Diagnostic only. Hex handles its own downloads and custom model locations."""
    paths = [support_dir() / "models"]
    if sys.platform == "win32" and not os.getenv("HEX_APPLICATION_SUPPORT_DIR"):
        if local := os.getenv("LOCALAPPDATA"):
            paths.insert(0, Path(local) / "hex/models")
    return [path for path in paths if path.is_dir()]


@dataclass(frozen=True)
class HexSpeech:
    port: int
    token: str = field(repr=False)
    model: str
    language: str

    @classmethod
    def discover(cls) -> HexSpeech | None:
        root = support_dir()
        try:
            doc = json.loads((root / "local-api.json").read_bytes())
            port, pid, token = doc["port"], doc["pid"], doc["token"]
            if (
                doc["apiVersion"] != "2"
                or type(port) is not int
                or not 0 < port <= 65535
                or type(pid) is not int
                or not 0 < pid <= 0x7FFFFFFF
                or not isinstance(token, str)
                or not re.fullmatch("hex_[0-9a-f]{64}", token)
                or not psutil.pid_exists(pid)
            ):
                return None
            try:
                settings = json.loads((root / "settings.json").read_bytes())["transcription"]
                model, language = settings["model"], settings["language"]
            except (FileNotFoundError, KeyError):
                selection = HexBridge().active_model(pid)
                if not selection:
                    return None
                model, language = selection
            if not all(
                isinstance(v, str) and v.isprintable() and v.strip() for v in (model, language)
            ):
                return None
            return cls(port, token, model, language)
        except (OSError, ValueError, TypeError, KeyError, psutil.Error):
            return None

    def _request(self, path: str, body: bytes | None = None) -> dict[str, Any]:
        # Never follow redirects, consult HTTP proxies or accept a host from disk.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20 if body else 1)
        headers = {"Authorization": f"Bearer {self.token}"}
        if body:
            headers["Content-Type"] = "audio/wav"
        try:
            conn.request("POST" if body else "GET", path, body, headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise HexError(f"Hex returned HTTP {response.status}. Check the model in Hex.")
                raw = response.read(_MAX_REPLY + 1)
                if len(raw) <= _MAX_REPLY:
                    reply = json.loads(raw)
                    if isinstance(reply, dict):
                        return reply
        except (OSError, http.client.HTTPException, ValueError):
            raise HexError("Hex did not respond. Check that Hex is running.") from None
        finally:
            conn.close()
        raise HexError("Invalid Hex transcription response.")

    def ready(self) -> bool:
        try:
            return self._request("/health").get("apiVersion") == "2"
        except HexError:
            return False

    def transcribe(self, pcm: bytes) -> str:
        query = urlencode({"model": self.model, "language": self.language})
        parts = []
        # Hex routes requests up to 30 seconds to its resident dictation model.
        while pcm:
            end = 30 * 2 * _RATE
            if len(pcm) > end:
                import numpy as np

                window = np.frombuffer(pcm[26 * 2 * _RATE : end], "<i2").astype("float32")
                pauses = np.mean(window.reshape(-1, _RATE // 10) ** 2, axis=1)
                end = 26 * 2 * _RATE + (2 * int(np.argmin(pauses)) + 1) * (_RATE // 10)
            data = io.BytesIO()
            with wave.open(data, "wb") as wav:
                wav.setparams((1, 2, _RATE, 0, "NONE", "NONE"))
                wav.writeframes(pcm[:end])
            pcm = pcm[end:]
            reply = self._request("/transcriptions?" + query, data.getvalue())
            text = reply.get("transcript")
            if not isinstance(text, str):
                raise HexError("Hex returned no transcript.")
            if not text.strip():
                return ""
            parts.append(text.strip())
        return " ".join(parts)
