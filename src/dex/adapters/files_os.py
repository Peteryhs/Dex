from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

from dex.config import Config
from dex.env import clean_env
from dex.files import CachedScan, search_tree
from dex.types import FileHit, ProcResult

_KNOWN_FOLDER_IDS = {
    "downloads": "374DE290-123F-4565-9164-39C4925E467B",
    "documents": "FDD39AD0-238F-46AF-ADB4-6C85480369C7",
    "desktop": "B4BFCC3A-DB2C-424C-B029-7FE99A87C641",
    "pictures": "33E28130-4E1E-4676-835A-98395C3BC3BB",
    "videos": "18989B1D-99B5-455B-841C-AB7C74E4DDFC",
    "music": "4BD8D571-6D19-48D3-BE97-422220080E43",
}


def _windows_known_folder(guid_text: str) -> Path | None:
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    u = uuid.UUID(guid_text)
    guid = GUID(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    shell32 = ctypes.WinDLL("shell32")
    ole32 = ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(GUID),
        wintypes.DWORD,
        wintypes.HANDLE,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    out = ctypes.c_void_p()
    if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
        return None
    try:
        return Path(ctypes.wstring_at(out.value)) if out.value else None
    finally:
        ole32.CoTaskMemFree(out)


def known_folder_path(name: str) -> Path | None:
    name = name.lower()
    if name == "home":
        return Path.home()
    if sys.platform == "win32" and name in _KNOWN_FOLDER_IDS:
        try:
            found = _windows_known_folder(_KNOWN_FOLDER_IDS[name])
        except (OSError, ValueError):
            found = None
        if found is not None:
            return found
    return Path.home() / name.capitalize()


def _spawn(args: list[str]) -> ProcResult:
    try:
        subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=clean_env(),
            start_new_session=sys.platform != "win32",
        )
    except OSError as exc:
        return ProcResult(False, f"couldn't run {args[0]}: {exc}")
    return ProcResult(True, "")


class OsFiles:
    def __init__(self, config: Config, scan: CachedScan | None = None) -> None:
        self.config = config
        self._scan = scan or CachedScan()

    def folder_path(self, name: str) -> Path | None:
        key = name.lower()
        for cfg in self.config.folders.values():
            if (cfg.name == key or key in (a.lower() for a in cfg.aliases)) and cfg.path:
                return Path(os.path.expandvars(os.path.expanduser(cfg.path)))
        return known_folder_path(key)

    def search(
        self,
        query: str,
        folder: str | None,
        kinds: set[str] | None,
        recent: bool = False,
    ) -> list[FileHit]:
        names = [folder] if folder else list(self.config.files.roots)
        roots = [p for p in (self.folder_path(n) for n in names) if p is not None]
        return search_tree(roots, query, kinds, recent, self.config.files, self._scan)

    def open(self, path: str) -> ProcResult:
        if not os.path.exists(path):
            return ProcResult(False, f"{path} no longer exists")
        if sys.platform == "win32":
            os.startfile(path)
            return ProcResult(True, f"opened {path}")
        res = _spawn(["open" if sys.platform == "darwin" else "xdg-open", path])
        return ProcResult(res.ok, res.detail or f"opened {path}")

    def reveal(self, path: str) -> ProcResult:
        if not os.path.exists(path):
            return ProcResult(False, f"{path} no longer exists")
        if sys.platform == "win32":
            res = _spawn(["explorer.exe", f"/select,{path}"])
        elif sys.platform == "darwin":
            res = _spawn(["open", "-R", path])
        else:
            res = _spawn(["xdg-open", str(Path(path).parent)])
        return ProcResult(res.ok, res.detail or f"revealed {path}")
