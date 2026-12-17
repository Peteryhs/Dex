"""Build Windows shortcut and tray icons from the Flight symbol.

    uv run python scripts/make_icons.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from PIL import Image, ImageDraw

SIZES = (16, 32, 48)
ACCENTS = {
    "dex.ico": "#95F1DE",
    "dex-listening.ico": "#8CCBFF",
    "dex-recording.ico": "#FF90A1",
}


def render(size: int, accent: str) -> bytes:
    with Image.open(Path(__file__).resolve().parents[1] / "src/dex/assets/wordmark.png") as img:
        mask = img.crop((0, 0, 330, 258)).getchannel("A")
    base = Image.new("RGBA", (360, 360))
    draw = ImageDraw.Draw(base)
    draw.rounded_rectangle((0, 0, 359, 359), radius=86, fill="#101C30")
    base.paste(accent, (15, 51, 345, 309), mask)
    pixels = base.resize((size, size), Image.Resampling.LANCZOS).tobytes()
    return b"".join(
        b"\0" + pixels[pos : pos + size * 4] for pos in range(0, len(pixels), size * 4)
    )


def png(size: int, accent: str) -> bytes:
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


def ico(accent: str) -> bytes:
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
