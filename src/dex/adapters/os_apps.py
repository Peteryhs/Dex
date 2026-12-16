from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Protocol

import psutil
from rapidfuzz import fuzz

from dex.adapters.winutil import WindowInfo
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
PREVIEW_RUNNING_TTL_S = 10.0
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
    fuzzy: bool = True,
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
    if exact or not fuzzy:
        return exact
    best_score, best_stem = 0.0, ""
    for s, _ in candidates:
        score = float(fuzz.ratio(target, s))
        if score > best_score:
            best_score, best_stem = score, s
    if best_score >= FUZZY_THRESHOLD:
        return [p for s, p in candidates if s == best_stem]
    return []


_TITLE_SEP = re.compile(r"\s+[-\u2013\u2014|]\s+")


def _norm_title(text: str) -> str:
    return " ".join(text.casefold().split())


def match_windows(
    name: str,
    procs: Iterable[Any],
    windows: Iterable[WindowInfo],
    exclude: set[int] | None = None,
) -> tuple[list[Any], str]:
    """Processes owning a visible window titled `name` (whole title or one " - " segment).

    Returns (processes, error). Several distinct programs never match: whole-title matches
    win, and anything still ambiguous is an error.
    """
    target = _norm_title(name)
    skip = own_pids() if exclude is None else exclude
    by_pid: dict[int, tuple[str, Any]] = {}
    for p in procs:
        try:
            pname = p.name()
        except (psutil.Error, OSError):
            continue
        if not is_protected(p.pid, pname, skip):
            by_pid[p.pid] = (stem(pname), p)
    whole: set[str] = set()
    segment: set[str] = set()
    for w in windows:
        hit = by_pid.get(w.pid)
        if hit is None:
            continue
        title = _norm_title(w.title)
        if title == target:
            whole.add(hit[0])
        elif target in _TITLE_SEP.split(title):
            segment.add(hit[0])
    stems = whole | segment
    if len(stems) > 1 and whole:
        stems = whole
    if len(stems) > 1:
        return [], f"ambiguous: {', '.join(sorted(stems))}"
    if not stems:
        return [], ""
    only = next(iter(stems))
    return [p for s, p in by_pid.values() if s == only], ""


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


def _terminate(procs: list[psutil.Process], force: bool, label: str = "") -> ProcResult:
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
    denied = False
    if force:
        for p in targets:
            try:
                p.kill()
            except psutil.AccessDenied:
                denied = True
            except psutil.Error:
                pass
        psutil.wait_procs(targets, timeout=GRACE_S)
    else:
        for p in targets:
            try:
                p.terminate()
            except psutil.AccessDenied:
                denied = True
            except psutil.Error:
                pass
        _gone, alive = psutil.wait_procs(targets, timeout=GRACE_S)
        for p in alive:
            try:
                p.kill()
            except psutil.AccessDenied:
                denied = True
            except psutil.Error:
                pass
        psutil.wait_procs(alive, timeout=GRACE_S)
    still = [p for p in targets if p.is_running() and _alive(p)]
    count = len(targets) - len(still)
    if still and denied:
        who = label or "the process"
        return ProcResult(
            False,
            f"{who} is running as administrator; Dex can't end it unless it is started elevated",
            count,
        )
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
    def __init__(
        self,
        config: Config | None = None,
        apps: AppAdapterLike | None = None,
        windows: Callable[[], list[WindowInfo]] | None = None,
        post_close: Callable[[int], bool] | None = None,
        wait: Callable[[list[Any], float], list[Any]] | None = None,
        process_source: Callable[[], list[Any]] | None = None,
    ) -> None:
        self.config = config
        self.apps = apps
        self._windows = windows or _default_windows
        self._post_close = post_close or _default_post_close
        self._wait = wait or _default_wait
        self._process_source = process_source

    def _procs(self) -> list[Any]:
        if self._process_source is not None:
            return self._process_source()
        return list(psutil.process_iter())

    def _installed_stem(self, name: str) -> str | None:
        if self.apps is None:
            return None
        target = _norm_title(name)
        for app in self.apps.list_apps():
            if _norm_title(app.name) == target and app.app_id.lower().endswith(".exe"):
                if Path(app.app_id).is_file():
                    return stem(Path(app.app_id).name)
        return None

    def resolve(self, name: str) -> tuple[list[Any], str]:
        """config process > exact stem > window title > installed app exe > fuzzy stem."""
        procs = self._procs()
        found = match_processes(name, procs, self.config, fuzzy=False)
        if found:
            return found, ""
        found, err = match_windows(name, procs, self._windows())
        if err or found:
            return found, err
        exe_stem = self._installed_stem(name)
        if exe_stem:
            found = match_processes(exe_stem, procs, None, fuzzy=False)
            if found:
                return found, ""
        return match_processes(name, procs, self.config), ""

    def find(self, name: str) -> list[ProcInfo]:
        out = []
        for p in self.resolve(name)[0]:
            try:
                out.append(ProcInfo(p.pid, p.name(), _safe_exe(p)))
            except psutil.Error:
                continue
        return out

    def kill(self, name: str, force: bool) -> ProcResult:
        matched, err = self.resolve(name)
        if err:
            return ProcResult(False, err)
        if not matched:
            return ProcResult(False, f"{name} is not running")
        return _terminate(matched, force, name)

    def close(self, name: str) -> ProcResult:
        """Ask windows to close (WM_CLOSE); never escalates when windows exist."""
        matched, err = self.resolve(name)
        if err:
            return ProcResult(False, err)
        if not matched:
            return ProcResult(False, f"{name} is not running")
        pids = {p.pid for p in matched}
        owned = [w for w in self._windows() if w.pid in pids]
        if not owned:
            return _terminate(matched, False, name)
        for w in owned:
            self._post_close(w.hwnd)
        alive = self._wait(matched, GRACE_S)
        if not alive:
            return ProcResult(True, f"closed {name}", len(matched))
        return ProcResult(
            True,
            f"asked {name} to close (it may be waiting on a prompt)",
            len(matched) - len(alive),
        )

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

    def kill_pid(self, pid: int, force: bool) -> ProcResult:
        try:
            proc = psutil.Process(pid)
            label = proc.name()
        except psutil.Error:
            return ProcResult(False, f"process {pid} is gone")
        return _terminate([proc], force, label)

    def restart_pid(self, pid: int) -> ProcResult:
        try:
            proc = psutil.Process(pid)
            label = proc.name()
        except psutil.Error:
            return ProcResult(False, f"process {pid} is gone")
        return self._restart_procs([proc], stem(label))

    def restart(self, name: str) -> ProcResult:
        matched, err = self.resolve(name)
        if err:
            return ProcResult(False, err)
        return self._restart_procs(matched, name)

    def _restart_procs(self, matched: list[Any], name: str) -> ProcResult:
        remembered: _Remembered | None = None
        if matched:
            pids = {p.pid for p in matched}
            root = next((p for p in matched if _ppid(p) not in pids), matched[0])
            try:
                remembered = _Remembered(_safe_exe(root), root.cmdline()[1:], _safe_cwd(root))
            except psutil.Error:
                remembered = None
            res = _terminate(matched, False, name)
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


def _default_windows() -> list[WindowInfo]:
    if sys.platform != "win32":
        return []
    from dex.adapters import winutil

    try:
        return winutil.list_windows()
    except RuntimeError:
        return []


def _default_post_close(hwnd: int) -> bool:
    from dex.adapters import winutil

    return winutil.post_close(hwnd)


def _default_wait(procs: list[Any], timeout: float) -> list[Any]:
    _gone, alive = psutil.wait_procs(procs, timeout=timeout)
    return list(alive)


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
        return self._running_names(RUNNING_TTL_S)

    def preview_running_names(self) -> list[str]:
        """Allow a slightly older snapshot while the user is typing."""
        return self._running_names(PREVIEW_RUNNING_TTL_S)

    def _running_names(self, ttl: float) -> list[str]:
        with self._lock:
            ts, cached = self._running_cache
            if ts and time.monotonic() - ts < ttl:
                return list(cached)
            # Keep concurrent previews and commands from enumerating processes twice.
            names = self._compute_running()
            self._running_cache = (time.monotonic(), names)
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
    def __init__(self, config: Config, db: Database | None = None) -> None:
        super().__init__(config, db)
        self._apps_lock = threading.Lock()
        self._memory_apps: list[AppInfo] = []
        self._next_apps_refresh = 0.0

    def _cached(self) -> list[AppInfo]:
        if self.db is None:
            return list(self._memory_apps)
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
            # Avoid repeatedly starting PowerShell when discovery is temporarily broken.
            self._next_apps_refresh = time.monotonic() + 60.0
            return self._cached()
        if isinstance(data, dict):
            data = [data]
        apps = [
            AppInfo(str(d["Name"]), str(d.get("AppID", "")), "startapps")
            for d in data
            if d.get("Name")
        ]
        if self.db is None:
            self._memory_apps = list(apps)
        self._next_apps_refresh = time.monotonic() + APPS_TTL_S
        if self.db is not None:
            self.db.replace_apps([(a.name, a.app_id, a.source) for a in apps])
            self.db.set_meta("apps_refreshed", str(time.time()))
        return apps

    def cached_apps(self) -> list[AppInfo]:
        """The app index as last stored; never runs PowerShell."""
        return self._cached()

    def list_apps(self) -> list[AppInfo]:
        # Serialize discovery so simultaneous requests share one PowerShell invocation.
        with self._apps_lock:
            cached = self._cached()
            if time.monotonic() < self._next_apps_refresh:
                return cached
            stamp = self.db.get_meta("apps_refreshed") if self.db is not None else None
            try:
                age = time.time() - float(stamp) if stamp is not None else APPS_TTL_S
            except ValueError:
                age = APPS_TTL_S
            if 0 <= age < APPS_TTL_S:
                self._next_apps_refresh = time.monotonic() + APPS_TTL_S - age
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
            self._focus_after_launch(app)
            return ProcResult(True, f"launched {exe}")
        app_id = self._app_id(app)
        if not app_id:
            return ProcResult(False, f"don't know how to launch '{app}'")
        if Path(app_id).is_file():
            _popen_detached([app_id])
        else:
            # ShellExecute; `explorer.exe shell:AppsFolder\<aumid>` silently fails for custom AUMIDs
            os.startfile(f"shell:AppsFolder\\{app_id}")
        self._focus_after_launch(app)
        return ProcResult(True, f"launched {app}")

    def _focus_after_launch(self, name: str) -> None:
        from dex.adapters import winutil

        # Stop if the user switches away while the app is starting. Never keep
        # forcing activation after a matching window has already been found.
        deadline = time.monotonic() + 3.0
        try:
            original = winutil.foreground_hwnd()
            while time.monotonic() < deadline:
                if winutil.foreground_hwnd() not in (0, original):
                    return
                win = self._window(name)
                if win is not None:
                    winutil.focus_window(win.hwnd)
                    return
                time.sleep(0.15)
        except (OSError, RuntimeError):
            return  # launch itself succeeded

    def _window(self, name: str) -> WindowInfo | None:
        from dex.adapters import winutil

        cfg = self._config_app(name)
        process = stem(cfg.process) if cfg and cfg.process else stem(name)
        if cfg and cfg.exe and not cfg.process:
            process = stem(Path(cfg.exe).name)
        windows = winutil.list_windows()
        for win in windows:
            if winutil.process_stem(win.pid) == process:
                return win
        if cfg and cfg.process:
            return None
        target = _norm_title(cfg.name if cfg else name)
        return next((w for w in windows if _norm_title(w.title) == target), None)

    def focus(self, name: str) -> bool:
        from dex.adapters import winutil

        win = self._window(name)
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
