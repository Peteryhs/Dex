from __future__ import annotations

import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from dex.ui.tray_menu import (
    IDLE_ICON,
    LISTENING_ICON,
    RECORDING_ICON,
    TrayStatus,
    build_menu,
    icon_name,
    tooltip,
)

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "src" / "dex" / "assets"
ICONS = ("dex.ico", "dex-listening.ico", "dex-recording.ico")


def by_id(status: TrayStatus) -> dict[str, Any]:
    return {item.id: item for item in build_menu(status) if not item.separator}


# ---- the menu as data
@pytest.mark.parametrize(
    ("status", "text", "icon"),
    [
        (TrayStatus(extension_connected=True), "Dex", IDLE_ICON),
        (TrayStatus(), "Dex \u00b7 extension offline", IDLE_ICON),
        (
            TrayStatus(extension_connected=True, listening=True),
            "Dex \u00b7 listening",
            LISTENING_ICON,
        ),
        (
            TrayStatus(extension_connected=True, recording=True),
            "Dex \u00b7 recording",
            RECORDING_ICON,
        ),
        (
            TrayStatus(listening=True),
            "Dex \u00b7 extension offline \u00b7 listening",
            LISTENING_ICON,
        ),
        (
            TrayStatus(listening=True, recording=True),
            "Dex \u00b7 extension offline \u00b7 listening \u00b7 recording",
            LISTENING_ICON,
        ),
        (
            TrayStatus(recording=True),
            "Dex \u00b7 extension offline \u00b7 recording",
            RECORDING_ICON,
        ),
    ],
)
def test_tooltip_and_icon_follow_the_status(status: TrayStatus, text: str, icon: str) -> None:
    assert tooltip(status) == text
    assert icon_name(status) == icon


def test_menu_layout_and_labels() -> None:
    items = build_menu(TrayStatus(extension_connected=True, palette_hotkey="Ctrl+Alt+Space"))
    assert [("---" if i.separator else i.id) for i in items] == [
        "open_palette", "toggle_listening", "record_workflow", "---", "extension_status",
        "open_config", "open_log", "run_doctor", "startup", "---", "quit",
    ]  # fmt: skip
    ids = by_id(TrayStatus(extension_connected=True, palette_hotkey="Ctrl+Alt+Space"))
    assert ids["open_palette"].label == "Open palette\tCtrl+Alt+Space"
    assert ids["toggle_listening"].label == "Start listening"
    assert ids["record_workflow"].label == "Record a workflow\u2026"
    assert ids["extension_status"].label == "Browser extension: connected"
    assert (ids["open_config"].label, ids["open_log"].label) == ("Open config file", "Open log")
    assert (ids["run_doctor"].label, ids["quit"].label) == ("Run doctor", "Quit Dex")


@pytest.mark.parametrize("connected", [True, False])
@pytest.mark.parametrize("listening", [True, False])
@pytest.mark.parametrize("startup", [True, False])
def test_menu_flags_for_every_status_combination(
    connected: bool, listening: bool, startup: bool
) -> None:
    ids = by_id(
        TrayStatus(extension_connected=connected, listening=listening, startup_enabled=startup)
    )
    assert ids["extension_status"].enabled is False  # informational only
    assert ids["extension_status"].label.endswith("connected" if connected else "offline")
    assert ids["toggle_listening"].label == ("Stop listening" if listening else "Start listening")
    assert ids["startup"].checked is startup and ids["startup"].label == "Start at login"
    others = [i for k, i in ids.items() if k not in ("extension_status",)]
    assert all(i.enabled for i in others)
    assert [i.checked for k, i in ids.items() if k != "startup"] == [False] * (len(ids) - 1)


def test_the_menu_is_rebuilt_from_the_status_each_time() -> None:
    first = build_menu(TrayStatus())
    second = build_menu(TrayStatus(listening=True))
    assert first != second and build_menu(TrayStatus()) == first


# ---- icons
def parse_ico(path: Path) -> list[tuple[int, int, int, bytes]]:
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data, 0)
    assert (reserved, kind) == (0, 1)
    images = []
    for i in range(count):
        w, h, _c, _r, planes, bpp, size, offset = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
        images.append((w, h, bpp, data[offset : offset + size]))
        assert planes == 1 and offset + size <= len(data)
    return images


@pytest.mark.parametrize("name", ICONS)
def test_icon_files_are_valid_icos_with_three_sizes(name: str) -> None:
    images = parse_ico(ASSETS / name)
    assert [(w, h) for w, h, _b, _d in images] == [(16, 16), (32, 32), (48, 48)]
    for w, _h, bpp, payload in images:
        assert bpp == 32 and payload.startswith(b"\x89PNG\r\n\x1a\n")
        width, height = struct.unpack(">II", payload[16:24])
        assert (width, height) == (w, w)
        assert payload.endswith(b"IEND\xaeB`\x82")


def test_icons_use_the_idle_listening_and_recording_accents() -> None:
    import zlib

    def center_ring_pixel(name: str) -> tuple[int, ...]:
        payload = parse_ico(ASSETS / name)[1][3]  # 32 px
        pos, idat = 8, b""
        while pos < len(payload):
            length = struct.unpack(">I", payload[pos : pos + 4])[0]
            kind = payload[pos + 4 : pos + 8]
            if kind == b"IDAT":
                idat += payload[pos + 8 : pos + 8 + length]
            pos += 12 + length
        raw = zlib.decompress(idat)
        stride = 1 + 32 * 4
        row = raw[16 * stride + 1 : 17 * stride]  # a middle row: its left edge is the ring
        return tuple(row[1 * 4 : 1 * 4 + 4])

    assert center_ring_pixel("dex.ico")[:3] == (0x7F, 0xD1, 0x8B)
    assert center_ring_pixel("dex-listening.ico")[:3] == (0xF0, 0x6A, 0x6A)
    assert center_ring_pixel("dex-recording.ico")[:3] == (0xF0, 0xB2, 0x4A)


def test_install_win_points_at_the_packaged_icon() -> None:
    from dex.install_win import assets_dir, icon_path

    assert assets_dir() == ASSETS and icon_path() == ASSETS / "dex.ico"


def test_icons_are_in_the_built_wheel(tmp_path: Path) -> None:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv not installed")
    out = tmp_path / "wheel"
    proc = subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(out), str(ROOT)],
        capture_output=True,
        text=True,
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr[-800:]
    wheels = list(out.glob("dex-*.whl"))
    assert len(wheels) == 1
    names = zipfile.ZipFile(wheels[0]).namelist()
    for icon in (*ICONS, "palette-32.png", "palette-48.png"):
        assert f"dex/assets/{icon}" in names, names
    assert "dex/__main__.py" in names and sys.platform
