"""Native Windows shell icon extraction (`IShellItemImageFactory`) for Dex UI.

Imports cleanly off Windows (returns None / no-op). Zero external dependencies beyond comtypes.
"""

from __future__ import annotations

import base64
import ctypes
import struct
import sys
import tkinter as tk
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

SIIGBF_RESIZETOFIT = 0x00000000
SIIGBF_BIGGERSIZEOK = 0x00000001
SIIGBF_ICONONLY = 0x00000004
BI_RGB = 0
DIB_RGB_COLORS = 0


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)


def encode_rgba_png(width: int, height: int, rgba: bytes) -> bytes:
    """Encode raw top-down RGBA bytes into a valid PNG."""
    stride = width * 4
    rows = b"".join(b"\x00" + rgba[y * stride : (y + 1) * stride] for y in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(rows, 6))
        + _png_chunk(b"IEND", b"")
    )


def _bgra_to_rgba(raw: bytes) -> bytes:
    out = bytearray(len(raw))
    has_alpha = any(raw[i + 3] for i in range(0, len(raw), 4))
    for i in range(0, len(raw), 4):
        b, g, r, a = raw[i], raw[i + 1], raw[i + 2], raw[i + 3]
        if not has_alpha:
            a = 255 if (r or g or b) else 0
        elif 0 < a < 255 and r <= a and g <= a and b <= a:
            # Windows shell bitmaps use premultiplied alpha; un-premultiply for PNG.
            r = min(255, (r * 255) // a)
            g = min(255, (g * 255) // a)
            b = min(255, (b * 255) // a)
        out[i] = r
        out[i + 1] = g
        out[i + 2] = b
        out[i + 3] = a
    return bytes(out)


def _hbitmap_to_png(hbm: int) -> bytes | None:
    from ctypes import wintypes

    class BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", wintypes.LONG),
            ("bmWidth", wintypes.LONG),
            ("bmHeight", wintypes.LONG),
            ("bmWidthBytes", wintypes.LONG),
            ("bmPlanes", wintypes.WORD),
            ("bmBitsPixel", wintypes.WORD),
            ("bmBits", ctypes.c_void_p),
        ]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    gdi32: Any = ctypes.WinDLL("gdi32")
    user32: Any = ctypes.WinDLL("user32")
    bm = BITMAP()
    if not gdi32.GetObjectW(wintypes.HBITMAP(hbm), ctypes.sizeof(bm), ctypes.byref(bm)):
        return None
    w, h = int(bm.bmWidth), int(bm.bmHeight)
    if w <= 0 or h <= 0:
        return None

    bmi = BITMAPINFOHEADER(
        biSize=ctypes.sizeof(BITMAPINFOHEADER),
        biWidth=w,
        biHeight=-h,  # top-down scanlines
        biPlanes=1,
        biBitCount=32,
        biCompression=BI_RGB,
    )
    buf = ctypes.create_string_buffer(w * h * 4)
    hdc = user32.GetDC(None)
    try:
        copied = gdi32.GetDIBits(
            hdc, wintypes.HBITMAP(hbm), 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS
        )
    finally:
        user32.ReleaseDC(None, hdc)
    if not copied:
        return None
    return encode_rgba_png(w, h, _bgra_to_rgba(buf.raw))


def extract_shell_icon_png(parsing_name: str, size: int = 24) -> bytes | None:
    """Extract a Windows shell icon for a file path or `shell:AppsFolder\\<AppID>` as PNG bytes."""
    if sys.platform != "win32" or not parsing_name:
        return None
    try:
        from ctypes import wintypes

        import comtypes

        ole32: Any = ctypes.WinDLL("ole32")
        shell32: Any = ctypes.WinDLL("shell32")
        gdi32: Any = ctypes.WinDLL("gdi32")

        class SIZE(ctypes.Structure):
            _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]

        iid = comtypes.GUID("{bcc18b79-ba16-442f-80c4-8a59c30c463b}")  # IShellItemImageFactory
        shell32.SHCreateItemFromParsingName.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(comtypes.GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        shell32.SHCreateItemFromParsingName.restype = ctypes.HRESULT

        co_hr = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
        need_uninit = co_hr in (0, 1)  # S_OK or S_FALSE
        try:
            ptr = ctypes.c_void_p()
            hr = shell32.SHCreateItemFromParsingName(
                parsing_name, None, ctypes.byref(iid), ctypes.byref(ptr)
            )
            if hr != 0 or not ptr.value:
                return None
            obj = int(ptr.value)

            vtbl = ctypes.cast(
                ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p)).contents,
                ctypes.POINTER(ctypes.c_void_p * 4),
            ).contents
            release_fn = ctypes.WINFUNCTYPE(wintypes.ULONG, ctypes.c_void_p)(int(vtbl[2] or 0))
            get_image_fn = ctypes.WINFUNCTYPE(
                ctypes.HRESULT,
                ctypes.c_void_p,
                SIZE,
                ctypes.c_int,
                ctypes.POINTER(wintypes.HBITMAP),
            )(int(vtbl[3] or 0))

            hbm = wintypes.HBITMAP()
            try:
                img_hr = get_image_fn(
                    obj,
                    SIZE(size, size),
                    SIIGBF_ICONONLY | SIIGBF_BIGGERSIZEOK,
                    ctypes.byref(hbm),
                )
                if img_hr != 0 or not hbm.value:
                    return None
                try:
                    return _hbitmap_to_png(int(hbm.value))
                finally:
                    gdi32.DeleteObject(hbm)
            finally:
                release_fn(obj)
        finally:
            if need_uninit:
                ole32.CoUninitialize()
    except Exception:
        return None


def _shell_target(app_id: str) -> str:
    if not app_id:
        return ""
    if Path(app_id).is_file() or (len(app_id) >= 3 and app_id[1:3] == ":\\"):
        return app_id
    if app_id.startswith("shell:"):
        return app_id
    return f"shell:AppsFolder\\{app_id}"


class AppIconCache:
    """Lazy, memoized Tk PhotoImage cache backed by native Windows shell icons."""

    def __init__(
        self,
        apps_lookup: Callable[[], list[tuple[str, str]]] | None = None,
        size: int = 24,
    ) -> None:
        self._apps_lookup = apps_lookup or list
        self.size = size
        self._cache: dict[tuple[str, str], tk.PhotoImage | None] = {}

    def _resolve_app_id(self, name: str) -> str:
        needle = " ".join(name.casefold().split())
        if not needle:
            return ""
        for app_name, app_id in self._apps_lookup():
            if not app_id:
                continue
            if " ".join(app_name.casefold().split()) == needle:
                return app_id
            if app_id.lower().endswith(".exe") and Path(app_id).stem.casefold() == needle:
                return app_id
        return ""

    def _load(self, root: tk.Misc, key: tuple[str, str], target: str) -> tk.PhotoImage | None:
        if key in self._cache:
            return self._cache[key]
        png = extract_shell_icon_png(target, self.size)
        photo: tk.PhotoImage | None = None
        if png:
            try:
                photo = tk.PhotoImage(master=root, data=base64.b64encode(png).decode("ascii"))
            except tk.TclError:
                photo = None
        self._cache[key] = photo
        return photo

    def get(self, root: tk.Misc, name: str, app_id: str = "") -> tk.PhotoImage | None:
        norm = " ".join(name.casefold().split())
        resolved = app_id or self._resolve_app_id(name)
        if not resolved:
            return None
        target = _shell_target(resolved)
        if not target:
            return None
        return self._load(root, ("app", norm or resolved.casefold()), target)

    def get_for_file(self, root: tk.Misc, path: str) -> tk.PhotoImage | None:
        if not path or not Path(path).is_file():
            return None
        return self._load(root, ("file", path.casefold()), path)
