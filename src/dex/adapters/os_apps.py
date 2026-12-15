from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol

import psutil
from rapidfuzz import fuzz

from dex.config import Config
from dex.env import clean_env
from dex.storage.db import Database
from dex.types import AppInfo, ProcInfo, ProcResult

PROTECTED = {
    "csrss", "wininit", "winlogon", "lsass", "services", "smss", "svchost", "dwm", "explorer",
    "system", "registry", "init", "systemd", "launchd", "kernel_task", "windowserver",
    "loginwindow", "system idle process", "secure system", "memory compression",
}  # fmt: skip
FUZZY_THRESHOLD = 90
GRACE_S = 3.0
APPS_TTL_S = 24 * 3600
RUNNING_TTL_S = 2.0
CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008


class ProcLike(Protocol):
    pid: int

    def name(self) -> str: ...


def stem(name: str) -> str:
    low = name.strip().lower()
    return low[:-4] if low.endswith(".exe") else low


def own_pids() -> set[int]:
    pids = {os.getpid()}
    try:
        pids.update(p.pid for p in psutil.Process().parents())
    except psutil.Error:
        pass
    return pids


def _target_stem(name: str, config: Config | None) -> str:
    key = " ".join(name.lower().split())
    if config is not None:
        for app in config.apps.values():
            names = [app.name, *app.aliases]
            if app.process and any(" ".join(n.lower().split()) == key for n in names):
                return stem(app.process)
    return stem(name)


def is_protected(pid: int, name: str, exclude: set[int] | None = None) -> bool:
    if pid in (0, 4):
        return True
    if pid in (own_pids() if exclude is None else exclude):
        return True
    return stem(name) in PROTECTED


def match_processes(
    name: str,
    procs: Iterable[Any],
    config: Config | None = None,
    exclude: set[int] | None = None,
) -> list[Any]:
    """Exact stem match (config process override first), else fuzzy >= 90 on the best stem."""
    target = _target_stem(name, config)
    skip = own_pids() if exclude is None else exclude
    candidates: list[tuple[str, Any]] = []
    for p in procs:
        try:
            pname = p.name()
        except (psutil.Error, OSError):
            continue
        if is_protected(p.pid, pname, skip):
            continue
        candidates.append((stem(pname), p))
    exact = [p for s, p in candidates if s == target]
    if exact:
        return exact
    best_score, best_stem = 0.0, ""
    for s, _ in candidates:
        score = float(fuzz.ratio(target, s))
        if score > best_score:
            best_score, best_stem = score, s
    if best_score >= FUZZY_THRESHOLD:
        return [p for s, p in candidates if s == best_stem]
    return []


def _with_children(procs: list[psutil.Process]) -> list[psutil.Process]:
    ordered: list[psutil.Process] = []
    seen: set[int] = set()
    for p in procs:
        try:
            kids = p.children(recursive=True)
        except psutil.Error:
            kids = []
        for q in [*reversed(kids), p]:
            if q.pid not in seen:
                seen.add(q.pid)
                ordered.append(q)
    return ordered


def _terminate(procs: list[psutil.Process], force: bool) -> ProcResult:
    skip = own_pids()
    targets: list[psutil.Process] = []
    for p in _with_children(procs):
        try:
            if is_protected(p.pid, p.name(), skip):
                continue
        except psutil.Error:
            continue
        targets.append(p)
    if not targets:
        return ProcResult(False, "no killable processes")
    count = 0
    if force:
        for p in targets:
            try:
                p.kill()
                count += 1
            except psutil.NoSuchProcess:
                count += 1
            except psutil.Error:
                pass
        psutil.wait_procs(targets, timeout=GRACE_S)
    else:
        for p in targets:
            try:
                p.terminate()
            except psutil.Error:
                pass
        _gone, alive = psutil.wait_procs(targets, timeout=GRACE_S)
        for p in alive:
            try:
                p.kill()
            except psutil.Error:
                pass
        psutil.wait_procs(alive, timeout=GRACE_S)
    still = [p for p in targets if p.is_running() and _alive(p)]
    count = len(targets) - len(still)
    if still:
        return ProcResult(False, f"{len(still)} process(es) refused to exit", count)
    return ProcResult(True, f"ended {count} process(es)", count)


def _alive(p: psutil.Process) -> bool:
    try:
        return p.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def _popen_detached(args: list[str], cwd: str | None = None) -> None:
    kwargs: dict[str, Any] = {
        "cwd": cwd or None,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "env": clean_env(),
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = DETACHED_PROCESS | CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(args, **kwargs)


class _Remembered:
    def __init__(self, exe: str, args: list[str], cwd: str) -> None:
        self.exe, self.args, self.cwd = exe, args, cwd


class PsutilProcessAdapter:
    def __init__(self, config: Config | None = None, apps: AppAdapterLike | None = None) -> None:
        self.config = config
        self.apps = apps

    def _procs(self) -> list[psutil.Process]:
        return list(psutil.process_iter())

    def find(self, name: str) -> list[ProcInfo]:
        out = []
        for p in match_processes(name, self._procs(), self.config):
            try:
                out.append(ProcInfo(p.pid, p.name(), _safe_exe(p)))
            except psutil.Error:
                continue
        return out

    def kill(self, name: str, force: bool) -> ProcResult:
        matched = match_processes(name, self._procs(), self.config)
        if not matched:
            return ProcResult(False, f"{name} is not running")
        return _terminate(matched, force)

    def _known_app(self, name: str) -> str | None:
        if self.apps is None:
            return None
        key = _target_stem(name, self.config)
        for app in self.apps.list_apps():
            if stem(app.name) == key or app.name.lower() == name.lower():
                return app.name
        if self.config is not None:
            for cfg_name in self.config.apps:
                if _target_stem(cfg_name, self.config) == key:
                    return cfg_name
        return None

    def restart(self, name: str) -> ProcResult:
        matched = match_processes(name, self._procs(), self.config)
        remembered: _Remembered | None = None
        if matched:
            pids = {p.pid for p in matched}
            root = next((p for p in matched if _ppid(p) not in pids), matched[0])
            try:
                remembered = _Remembered(_safe_exe(root), root.cmdline()[1:], _safe_cwd(root))
            except psutil.Error:
                remembered = None
            res = _terminate(matched, False)
            if not res.ok:
                return res
        app = self._known_app(name)
        if app is not None and self.apps is not None:
            launched = self.apps.launch(app)
            return ProcResult(launched.ok, f"restarted {app}: {launched.detail}")
        if remembered is not None and remembered.exe:
            _popen_detached([remembered.exe, *remembered.args], remembered.cwd or None)
            return ProcResult(True, f"relaunched {remembered.exe}")
        return ProcResult(False, f"{name} was not running and is not a known app")


class AppAdapterLike(Protocol):
    def list_apps(self) -> list[AppInfo]: ...

    def launch(self, app: str) -> ProcResult: ...


def _ppid(p: psutil.Process) -> int:
    try:
        return p.ppid()
    except psutil.Error:
        return -1


def _safe_exe(p: psutil.Process) -> str:
    try:
        return p.exe()
    except (psutil.Error, OSError):
        return ""


def _safe_cwd(p: psutil.Process) -> str:
    try:
        return p.cwd()
    except (psutil.Error, OSError):
        return ""


class _AppsBase:
    def __init__(self, config: Config, db: Database | None = None) -> None:
        self.config = config
        self.db = db
        self._running_cache: tuple[float, list[str]] = (0.0, [])
        self._lock = threading.Lock()

    def _config_app(self, name: str) -> Any:
        key = " ".join(name.lower().split())
        for cfg_name, app in self.config.apps.items():
            if any(" ".join(n.lower().split()) == key for n in [cfg_name, *app.aliases]):
                return app
        return None

    def _config_exe(self, name: str) -> str | None:
        app = self._config_app(name)
        if app is None:
            return None
        if app.exe:
            return str(app.exe)
        if app.browser:
            from dex.adapters.browser import find_zen_exe

            return find_zen_exe(self.config)
        return None

    def running_names(self) -> list[str]:
        now = time.monotonic()
        with self._lock:
            ts, cached = self._running_cache
            if now - ts < RUNNING_TTL_S:
                return list(cached)
        names = self._compute_running()
        with self._lock:
            self._running_cache = (now, names)
        return list(names)

    def _compute_running(self) -> list[str]:
        names: set[str] = set()
        for p in psutil.process_iter():
            try:
                names.add(stem(p.name()))
            except psutil.Error:
                continue
        return sorted(names - PROTECTED)

    def list_apps(self) -> list[AppInfo]:
        return []

    def launch(self, app: str) -> ProcResult:
        return ProcResult(False, "unsupported platform")

    def focus(self, name: str) -> bool:
        return False


class WindowsApps(_AppsBase):
    def _cached(self) -> list[AppInfo]:
        if self.db is None:
            return []
        return [AppInfo(n, i, s) for n, i, s in self.db.apps_all()]

    def refresh(self) -> list[AppInfo]:
        cmd = ["powershell", "-NoProfile", "-Command", "Get-StartApps | ConvertTo-Json -Compress"]
        try:
            out = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=CREATE_NO_WINDOW if sys.platform == "win32" else 0,
            )
            data = json.loads(out.stdout) if out.returncode == 0 and out.stdout.strip() else None
        except (OSError, subprocess.SubprocessError, ValueError):
            data = None
        if data is None:
            return self._cached()
        if isinstance(data, dict):
            data = [data]
        apps = [
            AppInfo(str(d["Name"]), str(d.get("AppID", "")), "startapps")
            for d in data
            if d.get("Name")
        ]
        if self.db is not None:
            self.db.replace_apps([(a.name, a.app_id, a.source) for a in apps])
            self.db.set_meta("apps_refreshed", str(time.time()))
        return apps

    def list_apps(self) -> list[AppInfo]:
        cached = self._cached()
        stamp = self.db.get_meta("apps_refreshed") if self.db is not None else None
        fresh = stamp is not None and time.time() - float(stamp) < APPS_TTL_S
        if cached and fresh:
            return cached
        return self.refresh() or cached

    def _app_id(self, name: str) -> str | None:
        app = self._config_app(name)
        if app is not None and app.app_id:
            return str(app.app_id)
        key = name.casefold()
        for info in self.list_apps():
            if info.name.casefold() == key:
                return info.app_id
        return None

    def launch(self, app: str) -> ProcResult:
        exe = self._config_exe(app)
        if exe:
            _popen_detached([exe])
            return ProcResult(True, f"launched {exe}")
        app_id = self._app_id(app)
        if not app_id:
            return ProcResult(False, f"don't know how to launch '{app}'")
        if Path(app_id).is_file():
            _popen_detached([app_id])
        else:
            # ShellExecute; `explorer.exe shell:AppsFolder\<aumid>` silently fails for custom AUMIDs
            os.startfile(f"shell:AppsFolder\\{app_id}")
        return ProcResult(True, f"launched {app}")

    def _target(self, name: str) -> tuple[str, str]:
        cfg = self._config_app(name)
        process = _target_stem(name, self.config)
        match = cfg.name if cfg is not None else name
        return match, process

    def focus(self, name: str) -> bool:
        from dex.adapters import winutil

        match, process = self._target(name)
        win = winutil.find_window(match, process)
        return win is not None and winutil.focus_window(win.hwnd)

    def _compute_running(self) -> list[str]:
        from dex.adapters import winutil

        try:
            stems = {winutil.process_stem(w.pid) for w in winutil.list_windows()}
        except RuntimeError:
            return super()._compute_running()
        return sorted(s for s in stems if s and s not in PROTECTED)


class MacApps(_AppsBase):
    def list_apps(self) -> list[AppInfo]:
        apps: list[AppInfo] = []
        for folder in (Path("/Applications"), Path.home() / "Applications"):
            if folder.is_dir():
                apps.extend(AppInfo(p.stem, str(p), "applications") for p in folder.glob("*.app"))
        return apps

    def launch(self, app: str) -> ProcResult:
        exe = self._config_exe(app)
        cmd = [exe] if exe else ["open", "-a", app]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        return ProcResult(res.returncode == 0, res.stderr.strip())

    def focus(self, name: str) -> bool:
        script = f'tell application "{name.replace(chr(34), "")}" to activate'
        res = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
        return res.returncode == 0


class LinuxApps(_AppsBase):
    def list_apps(self) -> list[AppInfo]:
        apps = []
        for folder in (Path("/usr/share/applications"), Path.home() / ".local/share/applications"):
            if not folder.is_dir():
                continue
            for desktop in folder.glob("*.desktop"):
                try:
                    for line in desktop.read_text(encoding="utf-8", errors="ignore").splitlines():
                        if line.startswith("Name="):
                            apps.append(AppInfo(line[5:].strip(), desktop.name, "desktop"))
                            break
                except OSError:
                    continue
        return apps

    def launch(self, app: str) -> ProcResult:
        exe = self._config_exe(app)
        if exe:
            _popen_detached([exe])
            return ProcResult(True, f"launched {exe}")
        for info in self.list_apps():
            if info.name.casefold() == app.casefold() and shutil.which("gtk-launch"):
                _popen_detached(["gtk-launch", info.app_id])
                return ProcResult(True, f"launched {app}")
        return ProcResult(False, f"don't know how to launch '{app}'")

    def focus(self, name: str) -> bool:
        if not shutil.which("wmctrl"):
            return False
        res = subprocess.run(["wmctrl", "-a", name], capture_output=True, timeout=5)
        return res.returncode == 0


def make_app_adapter(config: Config, db: Database | None = None) -> _AppsBase:
    if sys.platform == "win32":
        return WindowsApps(config, db)
    if sys.platform == "darwin":
        return MacApps(config, db)
    return LinuxApps(config, db)
