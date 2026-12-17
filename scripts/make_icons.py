"""Build the Flight launcher cutout and Windows shortcut and tray icons.

uv run python scripts/make_icons.py
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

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
    return b"".join(b"\0" + pixels[pos : pos + size * 4] for pos in range(0, len(pixels), size * 4))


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


def launcher(target: Path) -> None:
    """Compose the 162 × 76 command bar artwork at 3x for high-DPI displays."""
    w, h = 162 * 3, 76 * 3
    with Image.open(target / "flight.jpg") as source:
        scene = ImageOps.fit(source, (w, h), Image.Resampling.LANCZOS, centering=(0.56, 0.42))
    # Shade the mountains only under the wordmark.
    mask = Image.new("L", (w, 1))
    mask.putdata([round(158 * min(1, max(0, (0.7 - x / w) / 0.22))) for x in range(w)])
    scene.paste("#0A1120", (0, 0, w, h), mask.resize((w, h)))
    with Image.open(target / "wordmark.png") as wordmark:
        logo = wordmark.resize(
            (round(w * 0.49), round(w * 0.49 * 86 / 293)), Image.Resampling.LANCZOS
        )
    scene.paste(logo, (round(w * 0.10), (h - logo.height) // 2), logo)
    # Clip the diagonal to the canvas, with no stroke along the cut.
    alpha = Image.new("L", (w, h), 255)
    inset = round(h * 0.42)
    ImageDraw.Draw(alpha).polygon([(w, 0), (w, h), (w - inset, h)], fill=0)
    scene.putalpha(alpha)
    scene.save(target / "launcher.png", optimize=True)


def main() -> None:
    target = Path(__file__).resolve().parents[1] / "src" / "dex" / "assets"
    target.mkdir(parents=True, exist_ok=True)
    launcher(target)
    for name, accent in ACCENTS.items():
        (target / name).write_bytes(ico(accent))
        print(f"wrote {target / name}")


if __name__ == "__main__":
    main()
