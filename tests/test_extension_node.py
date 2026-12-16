from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from dex.adapters.browser import Bridge, BridgeError, ZenBrowser
from dex.config import Config

ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
SCHEMA = json.loads((ROOT / "schemas" / "ws_protocol.json").read_text(encoding="utf-8"))
HANDLER_JS = ROOT / "extension" / "handler.js"


def handler_methods() -> list[str]:
    text = HANDLER_JS.read_text(encoding="utf-8")
    m = re.search(r"const METHODS = \[(.*?)\];", text, re.S)
    assert m
    return re.findall(r'"([^"]+)"', m.group(1))


def test_schema_covers_handler_methods_and_python_calls() -> None:
    methods = set(SCHEMA["methods"])
    assert set(handler_methods()) <= methods
    source = "\n".join(p.read_text(encoding="utf-8") for p in (ROOT / "src" / "dex").rglob("*.py"))
    called = set(re.findall(r'\.call\(\s*"([a-z]+\.[a-z]+|ping)"', source))
    called |= set(re.findall(r'method == "([a-z]+\.[a-z]+)"', source))
    assert {"tabs.open", "page.snapshot", "page.click"} <= called
    assert called <= methods, called - methods
    frames = SCHEMA["frames"]
    assert {"hello", "hello_ok", "request", "response"} <= set(frames)
    for name, spec in SCHEMA["methods"].items():
        assert {"direction", "params", "result", "errors"} <= set(spec), name
        for code in spec["errors"]:
            assert code in SCHEMA["$defs"]["error_code"]["enum"], (name, code)


def test_manifest() -> None:
    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 2
    assert manifest["browser_specific_settings"]["gecko"]["id"] == "dex@local"
    assert {
        "tabs", "cookies", "contextualIdentities", "<all_urls>", "webNavigation", "downloads",
    } <= set(manifest["permissions"])  # fmt: skip
    assert manifest["version"] == "0.3.0"
    assert manifest["background"]["scripts"] == [
        "handler.js", "recorder.js", "connect.js", "background.js",
    ]  # fmt: skip
    assert manifest["background"]["persistent"] is True


@pytest.mark.skipif(NODE is None, reason="node not installed")
async def test_real_handler_over_live_bridge(config: Config) -> None:
    assert NODE is not None
    token = "node-test-token"
    bridge = Bridge(token, port=0)
    await bridge.start()
    env = {
        **os.environ,
        "DEX_BRIDGE_URL": f"ws://127.0.0.1:{bridge.port}",
        "DEX_BRIDGE_TOKEN": token,
    }
    proc = await asyncio.create_subprocess_exec(
        NODE, "--test", "--test-name-pattern=bridge session",
        str(ROOT / "tests" / "extension" / "handler.test.mjs"),
        env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )  # fmt: skip
    try:
        assert await bridge.wait_connected(15), "node extension never connected"
        call = bridge.call
        assert (await call("ping"))["pong"] is True

        fresh = await call("tabs.open", {"url": "https://new.test/x", "reuse": True})
        assert fresh["reused"] is False
        again = await call("tabs.open", {"url": "https://new.test/x/#h", "reuse": True})
        assert again["reused"] is True and again["tabId"] == fresh["tabId"]
        container = await call(
            "tabs.open",
            {"url": "https://a.test/page", "cookieStoreId": "firefox-container-2", "reuse": True},
        )
        assert container["reused"] is False
        with pytest.raises(BridgeError) as exc:
            await call(
                "tabs.open", {"url": "https://q.test/", "cookieStoreId": "firefox-container-9"}
            )
        assert exc.value.code == "no_container"

        snap = await call("page.snapshot", {})
        assert snap["nodes"][0]["name"] == "MATH 117"
        assert (await call("page.click", {"nodeId": "n1"})) == {"ok": True}
        with pytest.raises(BridgeError) as exc:
            await call("page.click", {"nodeId": "bad"})
        assert exc.value.code == "stale_node"
        with pytest.raises(BridgeError) as exc:
            await call("nope")
        assert exc.value.code == "unknown_method"

        zen = ZenBrowser(config, bridge)
        start = await zen.open_url("https://guide.test/")
        assert start.tab_id is not None
        docs = await zen.follow_link(start.tab_id, "https://guide.test/", "Docs")
        assert docs == "https://guide.test/docs"
        assert await zen.follow_link(start.tab_id, docs, "API") == "https://guide.test/docs/api"
        with pytest.raises(ValueError, match="tab changed"):
            await zen.follow_link(start.tab_id, docs, "API")

        res = await zen.open_url("https://new.test/x", "Work", "2")
        assert res.ok and res.warning == ""
        res = await zen.open_url("https://new.test/y", "Nine", "9")
        assert res.ok and "doesn't exist" in res.warning
        nodes = await zen.snapshot(None)
        assert [n.name for n in nodes] == ["MATH 117"] and nodes[0].role == "link"
        assert await zen.click(None, "n1") is True
        assert await zen.click(None, "bad") is False

        await call("test.done")
        out, _ = await asyncio.wait_for(proc.communicate(), 20)
        text = out.decode("utf-8", "replace")
        assert proc.returncode == 0, text
        assert "pass 1" in text, text
    finally:
        if proc.returncode is None:
            proc.kill()
        await bridge.stop()


def test_schema_covers_the_recording_protocol() -> None:
    methods = SCHEMA["methods"]
    for name in ("rec.start", "rec.stop", "dex.resume", "dex.workflows", "dex.learn"):
        assert name in methods, name
    assert methods["rec.start"]["direction"] == "dex->extension"
    assert methods["dex.resume"]["direction"] == "client->daemon"
    event = SCHEMA["$defs"]["event"]
    assert set(event["properties"]["event"]["enum"]) == {"tab.closed", "rec.event"}
    assert "event" in SCHEMA["frames"]
    assert {"rec.start", "rec.stop"} <= set(handler_methods())


def test_extension_package_lists_every_script_the_manifest_loads(tmp_path: Path) -> None:
    from dex.extension_build import PACKAGE_FILES, build

    # config.json is generated at build time and never checked in.
    shutil.copytree(ROOT / "extension", tmp_path / "extension")
    build(Config(data_dir=tmp_path / "data"), tmp_path)

    manifest = json.loads((ROOT / "extension" / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["background"]["scripts"]) <= set(PACKAGE_FILES)
    assert {"rec_content.js", "content.js", "recorder.js"} <= set(PACKAGE_FILES)
    for name in PACKAGE_FILES:
        assert (tmp_path / "extension" / name).is_file(), name
