from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
import websockets

from dex.adapters.browser import Bridge
from dex.workflows.compile import compile_events
from dex.workflows.events import Recorder, RecorderError
from dex.workflows.sources import BrowserRecordSource
from tests.test_workflows_compile import canonical


async def fake_extension(port: int, script: list[dict[str, Any]], log: list[str]) -> None:
    async with websockets.connect(f"ws://127.0.0.1:{port}") as ws:
        await ws.send(json.dumps({"type": "hello", "role": "extension", "token": "tok"}))
        assert json.loads(await ws.recv())["type"] == "hello_ok"
        async for raw in ws:
            msg = json.loads(raw)
            if "method" not in msg:
                continue
            log.append(msg["method"])
            await ws.send(json.dumps({"id": msg["id"], "result": {"ok": True}}))
            if msg["method"] == "rec.start":
                for frame in script:
                    await ws.send(json.dumps(frame))
            if msg["method"] == "rec.stop":
                return


def frame(event: Any) -> dict[str, Any]:
    return {"type": "event", "event": "rec.event", "data": event.to_dict()}


async def test_browser_source_streams_events_from_a_live_bridge() -> None:
    bridge = Bridge("tok", port=0)
    await bridge.start()
    try:
        source = BrowserRecordSource(bridge)
        assert source.available() == (False, "browser extension not connected")
        rec = Recorder([source])
        with pytest.raises(RecorderError, match="^browser extension not connected$"):
            await rec.start("x")

        script = [frame(e) for e in canonical()]
        script.insert(2, {"type": "event", "event": "rec.event", "data": {"kind": "bogus"}})
        script.insert(3, {"type": "event", "event": "rec.event", "data": "nonsense"})
        log: list[str] = []
        task = asyncio.create_task(fake_extension(bridge.port, script, log))
        assert await bridge.wait_connected(3)
        assert source.available() == (True, "")
        await rec.start("exam 115")
        for _ in range(200):
            if rec.event_count >= len(canonical()):
                break
            await asyncio.sleep(0.02)
        assert rec.event_count == len(canonical())
        events = await rec.stop()
        await asyncio.wait_for(task, 3)
    finally:
        await bridge.stop()
    assert log == ["rec.start", "rec.stop"]
    draft = compile_events("open exam 115", events)
    assert draft.template == "exam {n1}"
    assert [s.kind for s in draft.steps] == ["open_page", "page_click", "page_click", "page_click"]
    assert bridge._listeners.get("rec.event") == []  # unsubscribed again


async def test_stopping_after_the_extension_left_keeps_what_arrived() -> None:
    bridge = Bridge("tok", port=0)
    await bridge.start()
    try:
        script = [frame(e) for e in canonical()[:4]]
        task = asyncio.create_task(fake_extension(bridge.port, script, []))
        assert await bridge.wait_connected(3)
        rec = Recorder([BrowserRecordSource(bridge)])
        await rec.start("x")
        for _ in range(200):
            if rec.event_count >= 4:
                break
            await asyncio.sleep(0.02)
        task.cancel()
        await asyncio.sleep(0.1)
        events = await rec.stop()
        assert len(events) == 4
    finally:
        await bridge.stop()
