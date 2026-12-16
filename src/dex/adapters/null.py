from __future__ import annotations

from pathlib import Path
from typing import Literal

from dex.types import (
    AgentResult,
    AppInfo,
    AxNode,
    FileHit,
    OpenResult,
    ProcInfo,
    ProcResult,
    WindowRef,
)


class NullProcesses:
    def find(self, name: str) -> list[ProcInfo]:
        return []

    def kill(self, name: str, force: bool) -> ProcResult:
        return ProcResult(False, "no process adapter")

    def close(self, name: str) -> ProcResult:
        return ProcResult(False, "no process adapter")

    def kill_pid(self, pid: int, force: bool) -> ProcResult:
        return ProcResult(False, "no process adapter")

    def restart_pid(self, pid: int) -> ProcResult:
        return ProcResult(False, "no process adapter")

    def restart(self, name: str) -> ProcResult:
        return ProcResult(False, "no process adapter")


class NullApps:
    def list_apps(self) -> list[AppInfo]:
        return []

    def launch(self, app: str) -> ProcResult:
        return ProcResult(False, "no app adapter")

    def focus(self, name: str) -> bool:
        return False

    def running_names(self) -> list[str]:
        return []


class NullBrowser:
    @property
    def connected(self) -> bool:
        return False

    async def open_url(
        self, url: str, context: str | None = None, container_id: str | None = None
    ) -> OpenResult:
        return OpenResult(False, detail="no browser adapter")

    async def follow_link(self, tab_id: int, url: str, label: str) -> str:
        raise ValueError("No browser adapter")

    async def snapshot(
        self, tab_id: int | None, *, context: bool = False
    ) -> list[AxNode]:
        return []

    async def click(self, tab_id: int | None, node_id: str) -> bool:
        return False


class NullAgent:
    def focus(self) -> bool:
        return False

    def send(self, payload: str) -> AgentResult:
        return AgentResult(False, "no agent adapter")


class NullSystem:
    def storage(self, drive: str | None = None) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def battery(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def memory(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def cpu(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def uptime(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def system_status(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def volume_get(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def mute_set(self, muted: bool) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def brightness_get(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def brightness_set(self, percent: int) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def brightness_step(self, delta: int) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def lock(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def volume_set(self, percent: int) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def volume_step(self, delta: int) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def mute_toggle(self) -> ProcResult:
        return ProcResult(False, "no system adapter")

    def media(self, key: Literal["play_pause", "next", "previous"]) -> ProcResult:
        return ProcResult(False, "no system adapter")


class NullFiles:
    def search(
        self, query: str, folder: str | None, kinds: set[str] | None, recent: bool = False
    ) -> list[FileHit]:
        return []

    def open(self, path: str) -> ProcResult:
        return ProcResult(False, "no file adapter")

    def reveal(self, path: str) -> ProcResult:
        return ProcResult(False, "no file adapter")

    def folder_path(self, name: str) -> Path | None:
        return None


class NullUi:
    def foreground(self) -> WindowRef | None:
        return None

    def focus(self, win: WindowRef) -> bool:
        return False

    def wait_window(self, process: str, title: str, timeout: float) -> WindowRef | None:
        return None

    def ready_for_text(self, win: WindowRef, timeout: float) -> bool:
        return False

    def type_text(self, text: str) -> ProcResult:
        return ProcResult(False, "no UI adapter")

    def send_keys(self, combo: str) -> ProcResult:
        return ProcResult(False, "no UI adapter")

    def snapshot(self, win: WindowRef) -> list[AxNode]:
        return []

    def click(self, win: WindowRef, node_id: str) -> bool:
        return False

    def window_op(self, win: WindowRef, action: str) -> ProcResult:
        return ProcResult(False, "no UI adapter")

    def is_elevated(self, win: WindowRef) -> bool:
        return False
