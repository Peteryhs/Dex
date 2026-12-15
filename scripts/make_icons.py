"""Generate the tray/shortcut icons (src/dex/assets/*.ico). Pure stdlib: no Pillow needed.

Each .ico holds 16, 32 and 48 px PNG images: a dark rounded square with an accent ring and a
lighter "D". Idle is green, listening red, recording amber.

    uv run python scripts/make_icons.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

SIZES = (16, 32, 48)
BASE = (0x1B, 0x1D, 0x23)
ACCENTS = {
    "dex.ico": (0x7F, 0xD1, 0x8B),
    "dex-listening.ico": (0xF0, 0x6A, 0x6A),
    "dex-recording.ico": (0xF0, 0xB2, 0x4A),
}
SUPER = 4


def _in_rounded_square(u: float, v: float, radius: float) -> bool:
    cx = min(max(u, radius), 1 - radius)
    cy = min(max(v, radius), 1 - radius)
    return (u - cx) ** 2 + (v - cy) ** 2 <= radius**2


def _in_d(u: float, v: float) -> bool:
    outer_r, inner_r, cx, cy = 0.25, 0.12, 0.46, 0.5
    if not 0.30 <= u <= cx + outer_r or abs(v - cy) > outer_r:
        return False
    outer = u <= cx or ((u - cx) / outer_r) ** 2 + ((v - cy) / outer_r) ** 2 <= 1
    if not outer:
        return False
    inner_box = 0.42 <= u <= cx and abs(v - cy) <= inner_r
    inner_bowl = u >= cx and ((u - cx) / (inner_r + 0.02)) ** 2 + ((v - cy) / inner_r) ** 2 <= 1
    return not (inner_box or inner_bowl)


def render(size: int, accent: tuple[int, int, int]) -> bytes:
    """RGBA rows for one image, anti-aliased by supersampling."""
    radius = 0.22
    ring = max(1.0, size / 14) / size
    rows = bytearray()
    for y in range(size):
        rows.append(0)  # PNG filter: none
        for x in range(size):
            r = g = b = a = 0
            for sy in range(SUPER):
                for sx in range(SUPER):
                    u = (x + (sx + 0.5) / SUPER) / size
                    v = (y + (sy + 0.5) / SUPER) / size
                    if not _in_rounded_square(u, v, radius):
                        continue
                    inner = _in_rounded_square(
                        0.5 + (u - 0.5) / (1 - 2 * ring), 0.5 + (v - 0.5) / (1 - 2 * ring), radius
                    )
                    color = accent if (not inner or _in_d(u, v)) else BASE
                    r, g, b, a = r + color[0], g + color[1], b + color[2], a + 1
            n = SUPER * SUPER
            if a:
                rows += bytes((round(r / a), round(g / a), round(b / a), round(255 * a / n)))
            else:
                rows += bytes((0, 0, 0, 0))
    return bytes(rows)


def png(size: int, accent: tuple[int, int, int]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(render(size, accent), 9))
        + chunk(b"IEND", b"")
    )


def ico(accent: tuple[int, int, int]) -> bytes:
    images = [png(size, accent) for size in SIZES]
    out = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    for size, image in zip(SIZES, images, strict=True):
        out += struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    return out + b"".join(images)


def main() -> None:
    target = Path(__file__).resolve().parents[1] / "src" / "dex" / "assets"
    target.mkdir(parents=True, exist_ok=True)
    for name, accent in ACCENTS.items():
        (target / name).write_bytes(ico(accent))
        print(f"wrote {target / name}")


if __name__ == "__main__":
    main()
