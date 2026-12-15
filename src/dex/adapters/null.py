from __future__ import annotations

from pathlib import Path
from typing import Literal

from dex.types import AgentResult, AppInfo, AxNode, FileHit, OpenResult, ProcInfo, ProcResult


class NullProcesses:
    def find(self, name: str) -> list[ProcInfo]:
        return []

    def kill(self, name: str, force: bool) -> ProcResult:
        return ProcResult(False, "no process adapter")

    def close(self, name: str) -> ProcResult:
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

    async def snapshot(self, tab_id: int | None) -> list[AxNode]:
        return []

    async def click(self, tab_id: int | None, node_id: str) -> bool:
        return False


class NullAgent:
    def focus(self) -> bool:
        return False

    def send(self, payload: str) -> AgentResult:
        return AgentResult(False, "no agent adapter")


class NullSystem:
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
