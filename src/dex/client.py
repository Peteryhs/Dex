from __future__ import annotations

import json
from typing import Any

from dex.config import Config


class DaemonUnavailable(Exception):
    pass


class DaemonError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def call_daemon(
    config: Config,
    method: str,
    params: dict[str, Any] | None = None,
    connect_timeout: float = 0.3,
    timeout: float = 60.0,
) -> Any:
    """One request to a running daemon over the `client` role. Raises DaemonUnavailable quickly."""
    from websockets.sync.client import connect

    try:
        token = config.token_path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise DaemonUnavailable("no token file") from exc
    url = f"ws://127.0.0.1:{config.browser.port}"
    try:
        # This authenticated connection is always local, even on desktops with a proxy.
        with connect(url, proxy=None, open_timeout=connect_timeout, close_timeout=1) as ws:
            ws.send(json.dumps({"type": "hello", "role": "client", "token": token}))
            try:
                ack = json.loads(ws.recv(timeout=connect_timeout))
            except Exception as exc:
                raise DaemonUnavailable(f"handshake failed: {exc}") from exc
            if ack.get("type") != "hello_ok":
                raise DaemonUnavailable("handshake rejected")
            ws.send(json.dumps({"id": 1, "method": method, "params": params or {}}))
            reply = json.loads(ws.recv(timeout=timeout))
    except DaemonUnavailable:
        raise
    except Exception as exc:
        raise DaemonUnavailable(str(exc)) from exc
    if "error" in reply:
        err = reply["error"] or {}
        raise DaemonError(err.get("code", "error"), err.get("message", ""))
    return reply.get("result")
