from __future__ import annotations

import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from dex.ui import app_icons


def test_encode_rgba_png_produces_valid_png() -> None:
    rgba = bytes([255, 0, 0, 255, 0, 255, 0, 128, 0, 0, 255, 255, 255, 255, 255, 0])
    png = app_icons.encode_rgba_png(2, 2, rgba)
    assert png.startswith(b"\x89PNG\r\n\x1a\n")
    assert png.endswith(b"IEND\xaeB`\x82")
    w, h, bit_depth, color_type = struct.unpack(">IIBB", png[16:26])
    assert (w, h, bit_depth, color_type) == (2, 2, 8, 6)
    idat_len = struct.unpack(">I", png[33:37])[0]
    raw = zlib.decompress(png[41 : 41 + idat_len])
    assert raw == b"\x00" + rgba[:8] + b"\x00" + rgba[8:]


def test_bgra_to_rgba_unpremultiplies_alpha_and_handles_opaque_fallback() -> None:
    # Premultiplied 50% alpha white-ish BGRA: (64, 128, 64, 128) -> ~(127, 255, 127, 128)
    out = app_icons._bgra_to_rgba(bytes([64, 128, 64, 128]))
    assert out[0] in (127, 128) and out[1] == 255 and out[2] in (127, 128) and out[3] == 128
    # Legacy 24-bit icon with all-zero alpha: non-black becomes opaque, black transparent
    legacy = app_icons._bgra_to_rgba(bytes([10, 20, 30, 0, 0, 0, 0, 0]))
    assert list(legacy) == [30, 20, 10, 255, 0, 0, 0, 0]


def test_shell_target_formats_app_ids_and_paths(tmp_path: Path) -> None:
    exe = tmp_path / "demo.exe"
    exe.write_bytes(b"")
    assert app_icons._shell_target(str(exe)) == str(exe)
    assert app_icons._shell_target("electron.app.Antigravity") == (
        "shell:AppsFolder\\electron.app.Antigravity"
    )
    assert app_icons._shell_target("shell:AppsFolder\\Brave") == "shell:AppsFolder\\Brave"
    assert app_icons._shell_target("") == ""


def test_app_icon_cache_memoizes_and_caches_misses(
    tk_root: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    png = app_icons.encode_rgba_png(1, 1, bytes([100, 168, 255, 255]))
    calls: list[tuple[str, int]] = []

    def fake_extract(target: str, size: int = 24) -> bytes | None:
        calls.append((target, size))
        return png if "Antigravity" in target else None

    monkeypatch.setattr(app_icons, "extract_shell_icon_png", fake_extract)
    cache = app_icons.AppIconCache(
        lambda: [("Antigravity", "electron.app.Antigravity"), ("Missing", "no.icon")],
        size=24,
    )
    img1 = cache.get(tk_root, "antigravity")
    img2 = cache.get(tk_root, "Antigravity")
    assert img1 is not None and img1 is img2
    assert cache.get(tk_root, "Missing") is None
    assert cache.get(tk_root, "Missing") is None  # miss was memoized
    assert cache.get(tk_root, "UnknownApp") is None
    assert len(calls) == 2
