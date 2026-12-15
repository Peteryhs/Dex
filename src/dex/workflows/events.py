"""The one event format every recording source emits.

The compiler, storage, review and replay never know which source produced an event.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

KINDS = ("open", "navigate", "click", "keys", "download", "focus")
CAUSES = ("typed", "link", "redirect", "reload", "other")


@dataclass
class Surface:
    kind: str = "page"  # "page" | "window"
    host: str = ""
    url: str = ""
    title: str = ""
    process: str = ""
    context: str | None = None
    tab_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return dict(vars(self))

    @classmethod
    def from_dict(cls, raw: Any) -> Surface:
        if not isinstance(raw, dict):
            return cls()
        tab = raw.get("tab_id", raw.get("tabId"))
        return cls(
            kind="window" if raw.get("kind") == "window" else "page",
            host=str(raw.get("host") or ""),
            url=str(raw.get("url") or ""),
            title=str(raw.get("title") or ""),
            process=str(raw.get("process") or ""),
            context=raw.get("context") if isinstance(raw.get("context"), str) else None,
            tab_id=int(tab) if isinstance(tab, (int, float)) else None,
        )


@dataclass
class RecEvent:
    ts: float
    kind: str
    surface: Surface = field(default_factory=Surface)
    data: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts, "kind": self.kind, "surface": self.surface.to_dict(), "data": self.data,
        }  # fmt: skip

    @classmethod
    def from_dict(cls, raw: Any) -> RecEvent | None:
        if not isinstance(raw, dict) or raw.get("kind") not in KINDS:
            return None
        ts = raw.get("ts")
        data = raw.get("data")
        return cls(
            float(ts) if isinstance(ts, (int, float)) else time.time(),
            str(raw["kind"]),
            Surface.from_dict(raw.get("surface")),
            data if isinstance(data, dict) else {},
        )


class RecordSource(Protocol):
    """A producer of RecEvents. `start`/`stop` are async: sources may talk to a remote."""

    name: str

    async def start(self, sink: Callable[[RecEvent], None]) -> None: ...

    async def stop(self) -> None: ...

    def available(self) -> tuple[bool, str]: ...


class RecorderError(Exception):
    pass


class Recorder:
    def __init__(
        self,
        sources: list[RecordSource],
        max_events: int = 300,
        max_seconds: float = 600.0,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.sources = sources
        self.max_events = max_events
        self.max_seconds = max_seconds
        self.clock = clock
        self.on_event: Callable[[RecEvent], None] | None = None
        self.on_limit: Callable[[], None] | None = None
        self.active = False
        self.name = ""
        self.started_at = 0.0
        self.limit_hit = False
        self.events: list[RecEvent] = []
        self._source: RecordSource | None = None

    @property
    def event_count(self) -> int:
        return len(self.events)

    def limit_reached(self) -> bool:
        """Checked on event arrival and on the next palette summon; there is no timer."""
        return self.active and (self.limit_hit or self.clock() - self.started_at > self.max_seconds)

    async def start(self, name: str) -> None:
        if self.active:
            raise RecorderError(f"already recording '{self.name}'")
        reasons: list[str] = []
        for source in self.sources:
            ok, why = source.available()
            if ok:
                self.events = []
                self.limit_hit = False
                self.name = name
                self.started_at = self.clock()
                self._source = source
                self.active = True
                try:
                    await source.start(self._sink)
                except Exception as exc:
                    self.active = False
                    self._source = None
                    raise RecorderError(f"couldn't start recording: {exc}") from exc
                return
            if why and why != "not implemented":
                reasons.append(why)
        raise RecorderError("; ".join(dict.fromkeys(reasons)) or "no recording source available")

    async def stop(self) -> list[RecEvent]:
        source, self._source = self._source, None
        if source is not None:
            try:
                await source.stop()
            finally:
                self.active = False
        self.active = False
        events, self.events = self.events, []
        self.limit_hit = False
        return events

    def _sink(self, event: RecEvent) -> None:
        if not self.active:
            return
        if self.limit_hit or self.clock() - self.started_at > self.max_seconds:
            if not self.limit_hit:
                self.limit_hit = True
                if self.on_limit is not None:
                    self.on_limit()
            return
        self.events.append(event)
        if self.on_event is not None:
            self.on_event(event)
        if len(self.events) >= self.max_events:
            self.limit_hit = True
            if self.on_limit is not None:
                self.on_limit()
