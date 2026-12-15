from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from dex.adapters.browser import Bridge, BridgeError
from dex.config import Config
from dex.engine import DexEngine
from dex.storage.db import Database
from tests.fakes import FakeAgent, FakeAppAdapter, FakeBrowser, FakeProcessAdapter

TOKEN = "s3cret-token"

Responder = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]


@pytest.fixture
async def bridge() -> AsyncIterator[Bridge]:
    b = Bridge(TOKEN, port=0, hello_timeout_s=0.3)
    await b.start()
    yield b
    await b.stop()


def url(b: Bridge) -> str:
    return f"ws://127.0.0.1:{b.port}"


async def hello(ws: ClientConnection, role: str = "extension", token: str = TOKEN) -> None:
    await ws.send(json.dumps({"type": "hello", "role": role, "token": token}))


async def fake_extension(
    b: Bridge, responder: Responder
) -> tuple[ClientConnection, asyncio.Task[None]]:
    ws = await connect(url(b))
    await hello(ws)
    assert json.loads(await ws.recv())["type"] == "hello_ok"

    async def loop() -> None:
        try:
            async for raw in ws:
                req = json.loads(raw)
                reply = await responder(req)
                if reply is not None:
                    await ws.send(json.dumps({"id": req["id"], **reply}))
        except ConnectionClosed:
            pass

    return ws, asyncio.create_task(loop())


async def echo(req: dict[str, Any]) -> dict[str, Any]:
    return {"result": {"method": req["method"], "params": req["params"]}}


async def test_bad_token_rejected(bridge: Bridge) -> None:
    async with connect(url(bridge)) as ws:
        await hello(ws, token="wrong")
        with pytest.raises(ConnectionClosed):
            await ws.recv()
        assert ws.close_code == 4001
    assert not bridge.connected


async def test_bad_role_and_garbage_rejected(bridge: Bridge) -> None:
    async with connect(url(bridge)) as ws:
        await hello(ws, role="admin")
        with pytest.raises(ConnectionClosed):
            await ws.recv()
    async with connect(url(bridge)) as ws:
        await ws.send("not json")
        with pytest.raises(ConnectionClosed):
            await ws.recv()
        assert ws.close_code == 4002


async def test_hello_timeout(bridge: Bridge) -> None:
    async with connect(url(bridge)) as ws:
        with pytest.raises(ConnectionClosed):
            await asyncio.wait_for(ws.recv(), 2)
        assert ws.close_code == 4002


async def test_http_origin_refused(bridge: Bridge) -> None:
    with pytest.raises(InvalidStatus) as exc:
        await connect(url(bridge), origin="https://evil.example")
    assert exc.value.response.status_code == 403
    with pytest.raises(InvalidStatus):
        await connect(url(bridge), origin="http://localhost:3000")
    ws = await connect(url(bridge), origin="moz-extension://abc-123")
    await hello(ws)
    assert json.loads(await ws.recv())["type"] == "hello_ok"
    await ws.close()


async def test_rpc_round_trip(bridge: Bridge) -> None:
    ws, task = await fake_extension(bridge, echo)
    assert await bridge.wait_connected(1)
    res = await bridge.call("tabs.open", {"url": "https://x.test"})
    assert res == {"method": "tabs.open", "params": {"url": "https://x.test"}}
    await ws.close()
    await task


async def test_rpc_without_extension(bridge: Bridge) -> None:
    with pytest.raises(BridgeError) as exc:
        await bridge.call("ping")
    assert exc.value.code == "not_connected"
    assert await bridge.wait_connected(0.05) is False


async def test_rpc_timeout(bridge: Bridge) -> None:
    async def silent(req: dict[str, Any]) -> None:
        return None

    ws, task = await fake_extension(bridge, silent)
    with pytest.raises(BridgeError) as exc:
        await bridge.call("ping", timeout=0.2)
    assert exc.value.code == "timeout"
    assert bridge._ext is not None and not bridge._ext.pending
    await ws.close()
    await task


async def test_error_propagation(bridge: Bridge) -> None:
    async def failing(req: dict[str, Any]) -> dict[str, Any]:
        return {"error": {"code": "no_container", "message": "container 9 does not exist"}}

    ws, task = await fake_extension(bridge, failing)
    with pytest.raises(BridgeError) as exc:
        await bridge.call("tabs.open", {"url": "u"})
    assert (exc.value.code, exc.value.message) == ("no_container", "container 9 does not exist")
    await ws.close()
    await task


async def test_newest_extension_replaces_old_and_fails_pending_fast(bridge: Bridge) -> None:
    async def silent(req: dict[str, Any]) -> None:
        return None

    old, old_task = await fake_extension(bridge, silent)
    pending = asyncio.create_task(bridge.call("ping", timeout=10))
    await asyncio.sleep(0.05)
    new, new_task = await fake_extension(bridge, echo)
    started = asyncio.get_running_loop().time()
    with pytest.raises(BridgeError) as exc:
        await pending
    assert exc.value.code == "replaced"
    assert asyncio.get_running_loop().time() - started < 1
    assert (await bridge.call("ping"))["method"] == "ping"
    await asyncio.wait_for(old_task, 2)
    assert old.close_code == 4000
    assert bridge.connected
    await new.close()
    await new_task


async def test_disconnect_fails_pending_and_reconnect_works(bridge: Bridge) -> None:
    async def silent(req: dict[str, Any]) -> None:
        return None

    ws, task = await fake_extension(bridge, silent)
    pending = asyncio.create_task(bridge.call("ping", timeout=10))
    await asyncio.sleep(0.05)
    await ws.close()
    with pytest.raises(BridgeError) as exc:
        await pending
    assert exc.value.code == "disconnected"
    await task
    await asyncio.sleep(0.05)
    assert not bridge.connected
    ws2, task2 = await fake_extension(bridge, echo)
    assert (await bridge.call("ping"))["method"] == "ping"
    await ws2.close()
    await task2


async def test_client_role_dex_run_dry_run_through_real_engine(
    bridge: Bridge, config: Config, synced_db: Database
) -> None:
    browser = FakeBrowser()
    engine = DexEngine(
        config, synced_db, FakeAppAdapter(), FakeProcessAdapter(), browser,
        {"hermes": FakeAgent()},
    )  # fmt: skip

    async def on_client(method: str, params: dict[str, Any]) -> Any:
        if method == "dex.run":
            result = await engine.run(params["utterance"], dry_run=params.get("dry_run", False))
            return result.to_dict()
        raise BridgeError("unsupported", method)

    bridge.on_client_request = on_client
    async with connect(url(bridge)) as ws:
        await hello(ws, role="client")
        assert json.loads(await ws.recv())["role"] == "client"
        await ws.send(
            json.dumps(
                {
                    "id": 1,
                    "method": "dex.run",
                    "params": {"utterance": "open gemini", "dry_run": True},
                }
            )
        )
        reply = json.loads(await ws.recv())
        assert reply["id"] == 1 and reply["result"]["ok"] is True
        assert reply["result"]["plan"]["steps"][0]["url"] == "https://gemini.google.com/app"
        await ws.send(json.dumps({"id": 2, "method": "nope", "params": {}}))
        err = json.loads(await ws.recv())
        assert err["error"]["code"] == "unsupported"
    assert browser.calls == []


async def test_client_without_handler_gets_error(bridge: Bridge) -> None:
    async with connect(url(bridge)) as ws:
        await hello(ws, role="client")
        await ws.recv()
        await ws.send(json.dumps({"id": 7, "method": "dex.status", "params": {}}))
        assert json.loads(await ws.recv())["error"]["code"] == "unsupported"
