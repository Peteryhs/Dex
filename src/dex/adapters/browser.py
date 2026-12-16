from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import secrets
import shutil
import subprocess
import sys
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil
from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed

from dex.config import Config
from dex.env import clean_env
from dex.types import AxNode, OpenResult, TabInfo

log = logging.getLogger("dex.bridge")
HELLO_TIMEOUT_S = 3.0
RPC_TIMEOUT_S = 5.0
CREATE_NO_WINDOW = 0x08000000

ClientHandler = Callable[[str, dict[str, Any]], Awaitable[Any]]


class BridgeError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(f"{code}: {message}" if message else code)
        self.code = code
        self.message = message


def load_or_create_token(path: Path) -> str:
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return text
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    path.write_text(token, encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)
    return token


class _ExtensionConn:
    def __init__(self, ws: ServerConnection) -> None:
        self.ws = ws
        self.pending: dict[int, asyncio.Future[Any]] = {}

    def fail_all(self, code: str, message: str) -> None:
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(BridgeError(code, message))
        self.pending.clear()


class Bridge:
    def __init__(
        self,
        token: str,
        host: str = "127.0.0.1",
        port: int = 17321,
        on_client_request: ClientHandler | None = None,
        hello_timeout_s: float = HELLO_TIMEOUT_S,
    ) -> None:
        self.token = token
        self.host = host
        self.port = port
        self.on_client_request = on_client_request
        self.hello_timeout_s = hello_timeout_s
        self.on_event: Callable[[str, dict[str, Any]], None] | None = None
        self.on_connection: Callable[[bool], None] | None = None
        self._listeners: dict[str, list[Callable[[dict[str, Any]], None]]] = {}
        self._server: Server | None = None
        self._ext: _ExtensionConn | None = None
        self._connected = asyncio.Event()
        self._next_id = 0

    @property
    def connected(self) -> bool:
        return self._ext is not None

    async def start(self) -> None:
        self._server = await serve(
            self._handle, self.host, self.port, process_request=self._process_request
        )
        for sock in self._server.sockets:
            self.port = int(sock.getsockname()[1])
            break

    async def stop(self) -> None:
        if self._ext is not None:
            self._ext.fail_all("closed", "bridge stopped")
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def wait_connected(self, timeout: float) -> bool:
        if self.connected:
            return True
        try:
            await asyncio.wait_for(self._connected.wait(), timeout)
        except TimeoutError:
            return False
        return True

    @staticmethod
    def _process_request(connection: ServerConnection, request: Any) -> Any:
        origin = request.headers.get("Origin", "")
        if origin.lower().startswith(("http://", "https://")):
            return connection.respond(HTTPStatus.FORBIDDEN, "web origins are not allowed\n")
        return None

    async def _handle(self, ws: ServerConnection) -> None:
        try:
            raw = await asyncio.wait_for(ws.recv(), self.hello_timeout_s)
            hello = json.loads(raw)
        except (TimeoutError, ValueError, ConnectionClosed):
            await ws.close(4002, "hello required")
            return
        token = str(hello.get("token", "")) if isinstance(hello, dict) else ""
        role = hello.get("role") if isinstance(hello, dict) else None
        if (
            not isinstance(hello, dict)
            or hello.get("type") != "hello"
            or role not in ("extension", "client")
            or not hmac.compare_digest(token.encode(), self.token.encode())
        ):
            await ws.close(4001, "unauthorized")
            return
        await ws.send(json.dumps({"type": "hello_ok", "role": role}))
        if role == "extension":
            await self._serve_extension(ws)
        else:
            await self._serve_client(ws)

    async def _serve_extension(self, ws: ServerConnection) -> None:
        conn = _ExtensionConn(ws)
        old = self._ext
        self._ext = conn
        self._connected.set()
        self._announce(True)
        if old is not None:
            old.fail_all("replaced", "a newer extension connection took over")
            with contextlib.suppress(Exception):
                await old.ws.close(4000, "replaced")
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("type") == "event":
                    self._dispatch_event(msg)
                    continue
                rid = msg.get("id") if isinstance(msg, dict) else None
                fut = conn.pending.pop(rid, None) if isinstance(rid, int) else None
                if fut is None or fut.done():
                    continue
                if "error" in msg:
                    err = msg["error"] or {}
                    fut.set_exception(BridgeError(err.get("code", "error"), err.get("message", "")))
                else:
                    fut.set_result(msg.get("result"))
        except ConnectionClosed:
            pass
        finally:
            conn.fail_all("disconnected", "extension disconnected")
            if self._ext is conn:
                self._ext = None
                self._connected.clear()
                self._announce(False)

    def _announce(self, connected: bool) -> None:
        log.info("browser extension %s", "connected" if connected else "disconnected")
        if self.on_connection is not None:
            try:
                self.on_connection(connected)
            except Exception:
                log.exception("connection handler failed")

    def _dispatch_event(self, msg: dict[str, Any]) -> None:
        name, data = msg.get("event"), msg.get("data")
        if not isinstance(name, str) or not isinstance(data, dict):
            return
        callbacks = list(self._listeners.get(name, []))
        if self.on_event is not None:
            callbacks.append(lambda d: self.on_event(name, d) if self.on_event else None)
        for callback in callbacks:
            try:
                callback(data)
            except Exception:
                log.exception("event handler failed for %s", name)

    def subscribe(self, event: str, callback: Callable[[dict[str, Any]], None]) -> None:
        self._listeners.setdefault(event, []).append(callback)

    def unsubscribe(self, event: str, callback: Callable[[dict[str, Any]], None]) -> None:
        listeners = self._listeners.get(event, [])
        if callback in listeners:
            listeners.remove(callback)

    async def _serve_client(self, ws: ServerConnection) -> None:
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                    rid, method, params = msg["id"], msg["method"], msg.get("params") or {}
                except (ValueError, KeyError, TypeError):
                    continue
                reply: dict[str, Any] = {"id": rid}
                try:
                    if self.on_client_request is None:
                        raise BridgeError("unsupported", "no client handler")
                    reply["result"] = await self.on_client_request(method, params)
                except BridgeError as exc:
                    reply["error"] = {"code": exc.code, "message": exc.message}
                except Exception as exc:
                    reply["error"] = {"code": "internal", "message": str(exc)}
                await ws.send(json.dumps(reply, default=str))
        except ConnectionClosed:
            pass

    async def call(
        self, method: str, params: dict[str, Any] | None = None, timeout: float = RPC_TIMEOUT_S
    ) -> Any:
        conn = self._ext
        if conn is None:
            raise BridgeError("not_connected", "extension not connected")
        self._next_id += 1
        rid = self._next_id
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        conn.pending[rid] = fut
        try:
            await conn.ws.send(json.dumps({"id": rid, "method": method, "params": params or {}}))
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError as exc:
            raise BridgeError("timeout", f"{method} timed out after {timeout:g}s") from exc
        except ConnectionClosed as exc:
            raise BridgeError("disconnected", "extension disconnected") from exc
        finally:
            conn.pending.pop(rid, None)


def find_zen_exe(config: Config) -> str | None:
    if config.browser.exe:
        return config.browser.exe if Path(config.browser.exe).is_file() else None
    candidates: list[Path] = []
    for var, sub in (
        ("ProgramFiles", "Zen Browser"),
        ("LOCALAPPDATA", "Programs/Zen Browser"),
    ):
        base = os.environ.get(var)
        if base:
            candidates.append(Path(base) / sub / "zen.exe")
    candidates.append(Path("/Applications/Zen.app/Contents/MacOS/zen"))
    for c in candidates:
        if c.is_file():
            return str(c)
    return shutil.which("zen") or shutil.which("zen-browser")


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


class ZenBrowser:
    def __init__(
        self,
        config: Config,
        bridge: Bridge,
        focus: Callable[[], object] | None = None,
        is_running: Callable[[], bool] | None = None,
        launcher: Callable[[list[str]], object] | None = None,
        expect_extension: bool = True,
    ) -> None:
        self.config = config
        self.expect_extension = expect_extension
        self.bridge = bridge
        self._focus = focus
        self._is_running = is_running or self._default_is_running
        self._launcher = launcher or self._default_launch

    @property
    def connected(self) -> bool:
        return self.bridge.connected

    def _process_stem(self) -> str:
        app = self.config.browser_app()
        return (app.process if app and app.process else self.config.browser.name).lower()

    def _default_is_running(self) -> bool:
        want = self._process_stem()
        for p in psutil.process_iter():
            try:
                name = p.name().lower()
            except psutil.Error:
                continue
            if name.removesuffix(".exe") == want:
                return True
        return False

    @staticmethod
    def _default_launch(args: list[str]) -> None:
        kwargs: dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "env": clean_env(),
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = 0x00000008 | CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(args, **kwargs)

    async def _focus_browser(self) -> None:
        if self._focus is not None:
            with contextlib.suppress(Exception):
                await asyncio.to_thread(self._focus)

    async def _rpc_open(self, url: str, container_id: str | None) -> OpenResult:
        params: dict[str, Any] = {"url": url, "reuse": True}
        warning = ""
        if container_id:
            params["cookieStoreId"] = f"firefox-container-{container_id}"
        try:
            res = await self.bridge.call("tabs.open", params)
        except BridgeError as exc:
            if exc.code != "no_container" or not container_id:
                return OpenResult(False, detail=str(exc))
            params.pop("cookieStoreId")
            warning = f"container {container_id} doesn't exist in the browser; opened without it"
            try:
                res = await self.bridge.call("tabs.open", params)
            except BridgeError as exc2:
                return OpenResult(False, detail=str(exc2))
        await self._focus_browser()
        res = res or {}
        return OpenResult(
            True,
            tab_id=res.get("tabId"),
            host=_host(res.get("url") or url),
            detail="reused existing tab" if res.get("reused") else f"opened {url}",
            warning=warning,
        )

    def _cli_open(self, url: str, why: str) -> OpenResult:
        exe = find_zen_exe(self.config)
        if exe is None:
            return OpenResult(False, detail="couldn't find the browser executable")
        self._launcher([exe, "--new-tab", url])
        return OpenResult(
            True, host=_host(url), detail=f"opened {url} via command line", warning=why
        )

    async def open_url(
        self, url: str, context: str | None = None, container_id: str | None = None
    ) -> OpenResult:
        ctx_note = " (context ignored)" if container_id else ""
        if self.connected:
            return await self._rpc_open(url, container_id)
        if not self.expect_extension:
            return self._cli_open(url, f"Dex daemon not running; extension unavailable{ctx_note}")
        if self._is_running():
            return self._cli_open(url, f"extension not connected{ctx_note}")
        exe = find_zen_exe(self.config)
        if exe is None:
            return OpenResult(False, detail="couldn't find the browser executable")
        self._launcher([exe])
        if await self.bridge.wait_connected(self.config.browser.connect_wait_s):
            return await self._rpc_open(url, container_id)
        return self._cli_open(url, f"extension never connected{ctx_note}")

    async def snapshot(
        self, tab_id: int | None, *, context: bool = False
    ) -> list[AxNode]:
        params: dict[str, Any] = {} if tab_id is None else {"tabId": tab_id}
        if context:
            params["context"] = True
        try:
            res = await self.bridge.call("page.snapshot", params, timeout=10.0)
        except BridgeError:
            return []
        nodes = []
        for i, n in enumerate((res or {}).get("nodes", [])):
            nodes.append(
                AxNode(
                    id=str(n.get("id")),
                    name=str(n.get("name", "")),
                    role=str(n.get("role", "")),
                    in_viewport=bool(n.get("inViewport", True)),
                    index=i,
                    context=str(n.get("context", "")),
                )
            )
        return nodes

    async def follow_link(self, tab_id: int, url: str, label: str) -> str:
        """Navigate one checked anchor in the tab opened for this specific request."""
        params = {"tabId": tab_id, "url": url, "label": label}
        try:
            response = await self.bridge.call("page.follow", params, timeout=12.0)
        except BridgeError as exc:
            message = {
                "ambiguous_link": "several links match",
                "unsafe_link": "requires a safe link on the same site",
                "stale_page": "the tab changed during navigation",
                "no_link": "no matching visible link",
                "unknown_method": "rebuild and reinstall the Dex extension",
            }.get(exc.code, "the browser could not follow the link")
            raise ValueError(f"Stopped at ‘{label}’ · {message}") from exc
        dest = response.get("url") if isinstance(response, dict) and response.get("ok") else None
        if not isinstance(dest, str) or not dest:
            raise ValueError(f"Missing browser destination for ‘{label}’.")
        before, after = urlsplit(url), urlsplit(dest)
        if (after.scheme not in ("http", "https") or after.username is not None
                or before.scheme != after.scheme or before.netloc.lower() != after.netloc.lower()):
            raise ValueError("The destination changed sites.")
        return dest

    async def tab_info(self, tab_id: int | None) -> TabInfo | None:
        params: dict[str, Any] = {} if tab_id is None else {"tabId": tab_id}
        try:
            res = await self.bridge.call("tabs.get", params, timeout=5.0)
        except BridgeError:
            return None
        if not isinstance(res, dict) or "id" not in res:
            return None
        return TabInfo(int(res["id"]), str(res.get("url", "")), str(res.get("title", "")))

    async def click(self, tab_id: int | None, node_id: str) -> bool:
        params: dict[str, Any] = {"nodeId": node_id}
        if tab_id is not None:
            params["tabId"] = tab_id
        try:
            res = await self.bridge.call("page.click", params)
        except BridgeError:
            return False
        return bool((res or {}).get("ok"))
