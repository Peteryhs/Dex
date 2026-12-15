from __future__ import annotations

from pathlib import Path
from typing import Any

import psutil
import pytest

from dex.adapters import os_apps
from dex.adapters.os_apps import PsutilProcessAdapter, _terminate, match_windows
from dex.adapters.winutil import WindowInfo
from dex.config import Config
from dex.types import AppInfo, ProcResult


class FP:
    def __init__(self, pid: int, name: str) -> None:
        self.pid = pid
        self._name = name

    def name(self) -> str:
        return self._name


def adapter(
    procs: list[FP],
    windows: list[WindowInfo] | None = None,
    apps: Any = None,
    **kw: Any,
) -> PsutilProcessAdapter:
    return PsutilProcessAdapter(
        Config(data_dir=Path(".")),
        apps,
        windows=lambda: windows or [],
        process_source=lambda: procs,  # type: ignore[arg-type,return-value]
        **kw,
    )


def pids(found: list[Any]) -> list[int]:
    return sorted(p.pid for p in found)


@pytest.fixture(autouse=True)
def no_own_pids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os_apps, "own_pids", lambda: {-1})


def test_whole_title_matches_process_with_different_stem() -> None:
    procs = [FP(10, "Taskmgr.exe"), FP(11, "chrome.exe")]
    wins = [WindowInfo(1, "Task Manager", 10), WindowInfo(2, "Inbox - Mail", 11)]
    found, err = adapter(procs, wins).resolve("task manager")
    assert err == "" and pids(found) == [10]
    assert pids(adapter(procs, wins).resolve("TASK   MANAGER")[0]) == [10]


def test_title_segments_match() -> None:
    procs = [FP(20, "np.exe")]
    for title in ("Untitled - Notepad", "Untitled \u2013 Notepad", "Notepad | Untitled"):
        found, _ = adapter(procs, [WindowInfo(1, title, 20)]).resolve("notepad")
        assert pids(found) == [20], title
    found, _ = adapter(procs, [WindowInfo(1, "Notepad++ docs", 20)]).resolve("notepad")
    assert found == []


def test_stem_beats_window_title() -> None:
    procs = [FP(30, "notepad.exe"), FP(31, "other.exe")]
    wins = [WindowInfo(1, "Notepad", 31)]
    assert pids(adapter(procs, wins).resolve("notepad")[0]) == [30]


def test_ambiguity_never_matches_several_programs() -> None:
    procs = [FP(40, "a.exe"), FP(41, "b.exe")]
    wins = [WindowInfo(1, "x - Docs", 40), WindowInfo(2, "y - Docs", 41)]
    found, err = adapter(procs, wins).resolve("docs")
    assert found == [] and err == "ambiguous: a, b"
    res = adapter(procs, wins).kill("docs", True)
    assert not res.ok and res.detail == "ambiguous: a, b"


def test_whole_title_preferred_when_ambiguous() -> None:
    procs = [FP(50, "a.exe"), FP(51, "b.exe"), FP(52, "a.exe")]
    wins = [WindowInfo(1, "Docs", 50), WindowInfo(2, "y - Docs", 51)]
    found, err = adapter(procs, wins).resolve("docs")
    assert err == "" and pids(found) == [50, 52]


def test_installed_app_name_maps_to_exe_stem(tmp_path: Path) -> None:
    exe = tmp_path / "Taskmgr.exe"
    exe.write_text("x")

    class Apps:
        def list_apps(self) -> list[AppInfo]:
            return [AppInfo("Task Manager", str(exe), "startapps"), AppInfo("Notes", "pkg!App", "")]

        def launch(self, app: str) -> ProcResult:
            return ProcResult(True)

    procs = [FP(60, "taskmgr.exe")]
    found, err = adapter(procs, [], Apps()).resolve("task manager")
    assert err == "" and pids(found) == [60]
    assert adapter(procs, [], Apps()).resolve("notes")[0] == []


def test_fuzzy_stem_is_last_resort_and_full_string() -> None:
    procs = [FP(70, "spotify.exe"), FP(71, "zenmap.exe")]
    assert pids(adapter(procs).resolve("spotfy")[0]) == [70]
    assert adapter(procs).resolve("zen")[0] == []


def test_protected_process_windows_never_match() -> None:
    procs = [FP(80, "explorer.exe")]
    found, err = adapter(procs, [WindowInfo(1, "File Explorer", 80)]).resolve("file explorer")
    assert found == [] and err == ""
    assert match_windows("x", procs, [], exclude=set()) == ([], "")


class DeniedProc:
    pid = 900

    def __init__(self) -> None:
        self.killed = False

    def name(self) -> str:
        return "Taskmgr.exe"

    def children(self, recursive: bool = True) -> list[Any]:
        return []

    def kill(self) -> None:
        raise psutil.AccessDenied(self.pid)

    terminate = kill

    def is_running(self) -> bool:
        return True

    def status(self) -> str:
        return psutil.STATUS_RUNNING


@pytest.mark.parametrize("force", [True, False])
def test_access_denied_is_reported_as_elevation(
    force: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = DeniedProc()
    monkeypatch.setattr(os_apps.psutil, "wait_procs", lambda procs, timeout=None: ([], list(procs)))
    res = _terminate([proc], force, "task manager")  # type: ignore[list-item]
    assert not res.ok
    assert res.detail == (
        "task manager is running as administrator; Dex can't end it unless it is started elevated"
    )


def test_kill_goes_through_terminate_with_name(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Any, ...]] = []

    def fake(procs: list[Any], force: bool, label: str = "") -> ProcResult:
        seen.append((pids(procs), force, label))
        return ProcResult(True)

    monkeypatch.setattr(os_apps, "_terminate", fake)
    a = adapter([FP(90, "Taskmgr.exe")], [WindowInfo(1, "Task Manager", 90)])
    assert a.kill("task manager", False).ok
    assert a.kill("task manager", True).ok
    assert seen == [([90], False, "task manager"), ([90], True, "task manager")]
    assert a.kill("nothing here", False).detail == "nothing here is not running"


def test_close_posts_wm_close_and_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        os_apps, "_terminate", lambda *a, **k: pytest.fail("must not terminate when windows exist")
    )
    posted: list[int] = []
    procs = [FP(100, "app.exe"), FP(101, "app.exe"), FP(102, "other.exe")]
    wins = [WindowInfo(11, "App", 100), WindowInfo(12, "App 2", 101), WindowInfo(13, "x", 102)]

    gone = adapter(procs, wins, post_close=lambda h: posted.append(h) or True, wait=lambda p, t: [])
    res = gone.close("app")
    assert res.ok and res.detail == "closed app" and sorted(posted) == [11, 12]

    posted.clear()
    stuck = adapter(
        procs,
        wins,
        post_close=lambda h: posted.append(h) or True,
        wait=lambda p, t: [p[0]],
    )
    res = stuck.close("app")
    assert res.ok and res.detail == "asked app to close (it may be waiting on a prompt)"
    assert sorted(posted) == [11, 12]


def test_close_without_windows_terminates_gracefully(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Any, ...]] = []

    def fake(procs: list[Any], force: bool, label: str = "") -> ProcResult:
        seen.append((pids(procs), force, label))
        return ProcResult(True, "ended")

    monkeypatch.setattr(os_apps, "_terminate", fake)
    res = adapter([FP(110, "daemon.exe")]).close("daemon")
    assert res.ok and seen == [([110], False, "daemon")]
    assert not adapter([]).close("daemon").ok
