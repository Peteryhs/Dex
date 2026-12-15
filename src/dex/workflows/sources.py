"""Recording sources. Each emits `RecEvent`s into the sink it is started with."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dex.adapters.browser import Bridge, BridgeError
from dex.workflows.events import RecEvent


class BrowserRecordSource:
    """Records through the browser extension: `rec.start` / `rec.stop` RPCs and
    `{type: "event", event: "rec.event", data: {kind, surface, data, ts}}` frames."""

    name = "browser"

    def __init__(self, bridge: Bridge) -> None:
        self.bridge = bridge
        self._sink: Callable[[RecEvent], None] | None = None

    def available(self) -> tuple[bool, str]:
        if self.bridge.connected:
            return True, ""
        return False, "browser extension not connected"

    async def start(self, sink: Callable[[RecEvent], None]) -> None:
        self._sink = sink
        self.bridge.subscribe("rec.event", self._on_event)
        try:
            await self.bridge.call("rec.start", {})
        except BridgeError:
            self.bridge.unsubscribe("rec.event", self._on_event)
            self._sink = None
            raise

    async def stop(self) -> None:
        try:
            await self.bridge.call("rec.stop", {})
        except BridgeError:
            pass  # the extension went away: keep what already arrived
        finally:
            self.bridge.unsubscribe("rec.event", self._on_event)

    def _on_event(self, data: dict[str, Any]) -> None:
        event = RecEvent.from_dict(data)
        if event is not None and self._sink is not None:
            self._sink(event)


class UiaRecordSource:
    """Placeholder for recording through UI Automation (not implemented).

    It will emit, in the same event format as the browser source and with `Surface(kind="window",
    process=..., title=...)`: `focus` when a different application window becomes foreground,
    `click` {name, role} for invoked UIA elements, and `keys` {combo} for shortcuts (never typed
    text). The compiler already turns those into `app_focus`, `ui_click` and `keys` steps.
    """

    name = "uia"

    def available(self) -> tuple[bool, str]:
        return False, "not implemented"

    async def start(self, sink: Callable[[RecEvent], None]) -> None:
        raise NotImplementedError

    async def stop(self) -> None:
        return None
