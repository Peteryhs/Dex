from __future__ import annotations

import math
import re
import zlib
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from dex.types import (
    AgentResult,
    AppInfo,
    AxNode,
    FileHit,
    OpenResult,
    ProcInfo,
    ProcResult,
    TabInfo,
    WindowRef,
)


class FakeProcessAdapter:
    def __init__(self, running: list[str] | None = None) -> None:
        self.running = list(running or [])
        self.calls: list[tuple[Any, ...]] = []

    def find(self, name: str) -> list[ProcInfo]:
        self.calls.append(("find", name))
        return [ProcInfo(i + 100, n) for i, n in enumerate(self.running) if n == name]

    def kill(self, name: str, force: bool) -> ProcResult:
        self.calls.append(("kill", name, force))
        return ProcResult(True, f"killed {name}", 1)

    def close(self, name: str) -> ProcResult:
        self.calls.append(("close", name))
        return ProcResult(True, f"closed {name}", 1)

    def kill_pid(self, pid: int, force: bool) -> ProcResult:
        self.calls.append(("kill_pid", pid, force))
        return ProcResult(True, f"killed {pid}", 1)

    def restart_pid(self, pid: int) -> ProcResult:
        self.calls.append(("restart_pid", pid))
        return ProcResult(True, f"restarted {pid}", 1)

    def restart(self, name: str) -> ProcResult:
        self.calls.append(("restart", name))
        return ProcResult(True, f"restarted {name}", 1)


class FakeAppAdapter:
    def __init__(
        self,
        apps: list[str] | None = None,
        running: list[str] | None = None,
        focus_ok: bool | None = None,
    ) -> None:
        self.apps = apps if apps is not None else ["Spotify", "Discord", "Notepad", "Calculator"]
        self.running = list(running or [])
        self.focus_ok = focus_ok
        self.calls: list[tuple[Any, ...]] = []

    def list_apps(self) -> list[AppInfo]:
        return [AppInfo(name, f"{name}.id", "fake") for name in self.apps]

    def launch(self, app: str) -> ProcResult:
        self.calls.append(("launch", app))
        return ProcResult(True, f"launched {app}")

    def focus(self, name: str) -> bool:
        self.calls.append(("focus", name))
        if self.focus_ok is not None:
            return self.focus_ok
        return name.casefold() in {r.casefold() for r in self.running}

    def running_names(self) -> list[str]:
        return list(self.running)


class FakeBrowser:
    """pages: url -> nodes visible immediately. late_pages: url -> nodes that appear only from
    snapshot number `late_after` (1-based count of snapshots on that page) onwards."""

    def __init__(
        self,
        pages: dict[str, list[AxNode]] | None = None,
        connected: bool = True,
        late_pages: dict[str, list[AxNode]] | None = None,
        late_after: int = 2,
        nav: dict[str, dict[str, str]] | None = None,
        nav_delay: int = 0,
    ) -> None:
        self._connected = connected
        self.nav = nav or {}
        self.nav_delay = nav_delay
        self._pending_nav: list[Any] | None = None
        self.pages = pages or {}
        self.late_pages = late_pages or {}
        self.late_after = late_after
        self.calls: list[tuple[Any, ...]] = []
        self.current_url = ""
        self.snapshots_taken = 0
        self._tab = 0

    @property
    def connected(self) -> bool:
        return self._connected

    async def open_url(
        self, url: str, context: str | None = None, container_id: str | None = None
    ) -> OpenResult:
        self.calls.append(("open_url", url, context, container_id))
        self._tab += 1
        self.current_url = url
        self.snapshots_taken = 0
        host = (urlsplit(url).hostname or "").lower()
        warning = "" if self._connected else "extension not connected; opened via command line"
        return OpenResult(True, tab_id=self._tab, host=host, warning=warning)

    def _tick(self) -> None:
        """A scripted navigation (from `nav[url][node_id]`) lands after `nav_delay` polls."""
        if self._pending_nav is None:
            return
        self._pending_nav[1] -= 1
        if self._pending_nav[1] <= 0:
            self.current_url = self._pending_nav[0]
            self.snapshots_taken = 0
            self._pending_nav = None

    async def follow_link(self, tab_id: int, url: str, label: str) -> str:
        self.calls.append(("follow", tab_id, url, label))
        target = self.nav.get(url, {}).get(label)
        if not target:
            raise ValueError(f"No unique link matching {label}")
        self.current_url = target
        return target

    async def tab_info(self, tab_id: int | None) -> TabInfo | None:
        self.calls.append(("tab_info", tab_id))
        self._tick()
        return TabInfo(self._tab or 1, self.current_url)

    async def snapshot(
        self, tab_id: int | None, *, context: bool = False
    ) -> list[AxNode]:
        self.calls.append(("snapshot", tab_id))
        self._tick()
        self.snapshots_taken += 1
        nodes = list(self.pages.get(self.current_url, []))
        if self.snapshots_taken >= self.late_after:
            nodes += self.late_pages.get(self.current_url, [])
        return nodes

    async def click(self, tab_id: int | None, node_id: str) -> bool:
        self.calls.append(("click", tab_id, node_id))
        target = self.nav.get(self.current_url, {}).get(node_id)
        if target is not None:
            self._pending_nav = [target, self.nav_delay]
            if self.nav_delay <= 0:
                self._tick()
        return True

    def non_snapshot_calls(self) -> list[tuple[Any, ...]]:
        return [c for c in self.calls if c[0] != "snapshot"]


class FakeAgent:
    def __init__(self, focus_ok: bool = True) -> None:
        self.focus_ok = focus_ok
        self.calls: list[tuple[Any, ...]] = []

    def focus(self) -> bool:
        self.calls.append(("focus",))
        return self.focus_ok

    def send(self, payload: str) -> AgentResult:
        self.calls.append(("send", payload))
        return AgentResult(True, "sent")


class StubEmbedder:
    """Deterministic hashed bag-of-words vectors. `synonyms` maps a word to another word so
    tests can force two different words to embed identically."""

    def __init__(self, dim: int = 128, synonyms: dict[str, str] | None = None) -> None:
        self.dim = dim
        self.synonyms = synonyms or {}
        self.calls = 0
        self.texts: list[str] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        self.texts.extend(texts)
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for word in re.findall(r"\w+", text.casefold()):
                word = self.synonyms.get(word, word)
                vec[zlib.crc32(word.encode()) % self.dim] += 1.0
            norm = math.sqrt(sum(v * v for v in vec)) or 1.0
            out.append([v / norm for v in vec])
        return out


class FakeSystem:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []

    def storage(self, drive: str | None = None) -> ProcResult:
        self.calls.append(("storage", drive))
        return ProcResult(True, "storage result")

    def battery(self) -> ProcResult:
        self.calls.append(("battery",))
        return ProcResult(True, "battery result")

    def memory(self) -> ProcResult:
        self.calls.append(("memory",))
        return ProcResult(True, "memory result")

    def cpu(self) -> ProcResult:
        self.calls.append(("cpu",))
        return ProcResult(True, "cpu result")

    def uptime(self) -> ProcResult:
        self.calls.append(("uptime",))
        return ProcResult(True, "uptime result")

    def system_status(self) -> ProcResult:
        self.calls.append(("system_status",))
        return ProcResult(True, "system_status result")

    def volume_get(self) -> ProcResult:
        self.calls.append(("volume_get",))
        return ProcResult(True, "volume_get result")

    def mute_set(self, muted: bool) -> ProcResult:
        self.calls.append(("mute_set", muted))
        return ProcResult(True, "mute_set result")

    def brightness_get(self) -> ProcResult:
        self.calls.append(("brightness_get",))
        return ProcResult(True, "brightness_get result")

    def brightness_set(self, percent: int) -> ProcResult:
        self.calls.append(("brightness_set", percent))
        return ProcResult(True, "brightness_set result")

    def brightness_step(self, delta: int) -> ProcResult:
        self.calls.append(("brightness_step", delta))
        return ProcResult(True, "brightness_step result")

    def lock(self) -> ProcResult:
        self.calls.append(("lock",))
        return ProcResult(True, "locked")

    def volume_set(self, percent: int) -> ProcResult:
        self.calls.append(("volume_set", percent))
        return ProcResult(True)

    def volume_step(self, delta: int) -> ProcResult:
        self.calls.append(("volume_step", delta))
        return ProcResult(True)

    def mute_toggle(self) -> ProcResult:
        self.calls.append(("mute_toggle",))
        return ProcResult(True)

    def media(self, key: str) -> ProcResult:
        self.calls.append(("media", key))
        return ProcResult(True)


class FakeFiles:
    def __init__(
        self, hits: list[FileHit] | None = None, folders: dict[str, str] | None = None
    ) -> None:
        self.hits = hits or []
        self.folders = folders or {
            "downloads": "/home/u/Downloads",
            "documents": "/home/u/Documents",
            "desktop": "/home/u/Desktop",
            "pictures": "/home/u/Pictures",
        }
        self.calls: list[tuple[Any, ...]] = []

    def search(
        self, query: str, folder: str | None, kinds: set[str] | None, recent: bool = False
    ) -> list[FileHit]:
        self.calls.append(("search", query, folder, kinds and sorted(kinds), recent))
        return list(self.hits)

    def open(self, path: str) -> ProcResult:
        self.calls.append(("open", path))
        return ProcResult(True, f"opened {path}")

    def reveal(self, path: str) -> ProcResult:
        self.calls.append(("reveal", path))
        return ProcResult(True, f"revealed {path}")

    def folder_path(self, name: str) -> Path | None:
        found = self.folders.get(name)
        return Path(found) if found else None


class FakeUi:
    """Scriptable UiAdapter. `windows` are what wait_window can find; `snapshots[hwnd]` is a list
    of node lists, one per snapshot() call (the last one repeats)."""

    def __init__(
        self,
        windows: list[WindowRef] | None = None,
        foreground: WindowRef | None = None,
        snapshots: dict[int, list[list[AxNode]]] | None = None,
    ) -> None:
        self.windows = windows or []
        self.fg = foreground
        self.snapshots = snapshots or {}
        self.focus_ok = True
        self.ready = True
        self.elevated: set[int] = set()
        self.click_ok = True
        self.type_ok = True
        self.calls: list[tuple[Any, ...]] = []
        self._snap_count: dict[int, int] = {}

    def foreground(self) -> WindowRef | None:
        return self.fg

    def focus(self, win: WindowRef) -> bool:
        self.calls.append(("focus", win.hwnd))
        if self.focus_ok:
            self.fg = win
        return self.focus_ok

    def wait_window(self, process: str, title: str, timeout: float) -> WindowRef | None:
        self.calls.append(("wait_window", process, title))
        for w in self.windows:
            if (process and w.process == process) or (title and title.lower() in w.title.lower()):
                self.fg = w
                return w
        return None

    def ready_for_text(self, win: WindowRef, timeout: float) -> bool:
        self.calls.append(("ready_for_text", win.hwnd, timeout))
        return self.ready

    def type_text(self, text: str) -> ProcResult:
        self.calls.append(("type_text", text))
        return ProcResult(self.type_ok, "" if self.type_ok else "typing failed")

    def send_keys(self, combo: str) -> ProcResult:
        self.calls.append(("send_keys", combo))
        return ProcResult(True)

    def snapshot(self, win: WindowRef) -> list[AxNode]:
        self.calls.append(("snapshot", win.hwnd))
        seq = self.snapshots.get(win.hwnd, [[]])
        n = self._snap_count.get(win.hwnd, 0)
        self._snap_count[win.hwnd] = n + 1
        return list(seq[min(n, len(seq) - 1)])

    def click(self, win: WindowRef, node_id: str) -> bool:
        self.calls.append(("click", win.hwnd, node_id))
        return self.click_ok

    def window_op(self, win: WindowRef, action: str) -> ProcResult:
        self.calls.append(("window_op", win.hwnd, action))
        return ProcResult(True)

    def is_elevated(self, win: WindowRef) -> bool:
        return win.hwnd in self.elevated
