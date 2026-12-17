"""Responsive artwork and controls shared by Dex's native windows."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps, ImageTk

from dex.ui import theme as t

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def launch_art(size: tuple[int, int]) -> Image.Image:
    """One antialiased diagonal cut. The input area stays solid at every size."""
    w, h = (n * 3 for n in size)
    with Image.open(ASSETS / "flight.jpg") as source:
        scene = ImageOps.fit(source, (w, h), Image.Resampling.LANCZOS, centering=(0.56, 0.42))
    # Shade the mountains only under the wordmark.
    mask = Image.new("L", (w, 1))
    mask.putdata([round(158 * min(1, max(0, (0.7 - x / w) / 0.22))) for x in range(w)])
    scene.paste(t.BG, (0, 0, w, h), mask.resize((w, h)))
    with Image.open(ASSETS / "wordmark.png") as wordmark:
        logo = wordmark.resize(
            (round(w * 0.49), round(w * 0.49 * 86 / 293)), Image.Resampling.LANCZOS
        )
    scene.paste(logo, (round(w * 0.10), (h - logo.height) // 2), logo)
    draw = ImageDraw.Draw(scene)
    inset = round(h * 0.42)
    draw.polygon([(w, 0), (w, h), (w - inset, h)], fill=t.BG)
    draw.line([(w - 2, 0), (w - inset - 2, h)], fill=t.ICE, width=round(h * 0.018))
    return scene.resize(size, Image.Resampling.LANCZOS)


def artwork(size: tuple[int, int]) -> Image.Image:
    """Compose the settings panorama once per window size."""
    w, h = size
    with Image.open(ASSETS / "flight.jpg") as source:
        original: Image.Image = source
        if w / h > 4.4:
            original = original.crop((0, 138, original.width, 550))
        scene = ImageOps.fit(original, size, Image.Resampling.LANCZOS, centering=(0.68, 0.45))
    # Preserve contrast behind page titles on narrow monitors.
    mask = Image.new("L", (w, 1))
    fade_end = 0.69 if w / h < 5 else 0.61
    mask.putdata([round(203 * max(0, min(1, (fade_end - x / w) / 0.29))) for x in range(w)])
    scene.paste(t.BG, (0, 0, w, h), mask.resize(size))
    return scene


class Panorama(tk.Canvas):
    def __init__(self, parent: tk.Misc, height: int) -> None:
        super().__init__(parent, bg=t.BG, height=height, width=1, bd=0, highlightthickness=0)
        self._image: ImageTk.PhotoImage | None = None
        self._size = (0, 0)
        self._item = self.create_image(0, 0, anchor="nw")
        self._job: str | None = None
        self.bind("<Configure>", self._changed)
        self.bind("<Destroy>", self._cancel)

    def _cancel(self, _event: object = None) -> None:
        if self._job:
            self.after_cancel(self._job)
            self._job = None

    def _changed(self, event: tk.Event[Any]) -> None:
        self._cancel()
        size = event.width, event.height
        if size == self._size or min(size) <= 1:
            return
        if not self._image:
            self.paint(size)
        else:
            self._job = self.after(75, lambda: self.paint(size))

    def paint(self, size: tuple[int, int]) -> None:
        self._job = None
        self._size = size
        art = artwork(size)
        self._image = ImageTk.PhotoImage(art, master=self)
        self.itemconfigure(self._item, image=self._image)
        self.tag_lower(self._item)


def button(
    parent: tk.Misc,
    text: str,
    command: Callable[[], object],
    *,
    primary: bool = False,
    icon: tk.PhotoImage | str = "",
    scale: float = 1,
    bg: str = t.SURFACE,
    compact: bool = False,
) -> tk.Button:
    bg = t.ICE if primary else bg
    fg = t.BG if primary else t.FG
    hover = "#BCFFF2" if primary else t.SELECTED
    btn = tk.Button(
        parent,
        text=text,
        command=command,
        image=icon,
        compound="right",
        relief="flat",
        bd=0,
        highlightthickness=1,
        highlightbackground=bg,
        highlightcolor=t.ACCENT,
        bg=bg,
        activebackground=hover,
        fg=fg,
        activeforeground=fg,
        cursor="hand2",
        disabledforeground=t.MUTED,
        padx=round((8 if compact else 15) * scale),
        pady=round((5 if compact else 8) * scale),
        font=(t.family(parent), -round(13 * scale), "bold" if primary else "normal"),
    )
    btn.bind("<Enter>", lambda _: btn.configure(bg=hover) if btn["state"] != "disabled" else None)
    btn.bind("<Leave>", lambda _: btn.configure(bg=bg) if btn["state"] != "disabled" else None)
    btn.bind("<Return>", lambda _: btn.invoke())
    return btn
