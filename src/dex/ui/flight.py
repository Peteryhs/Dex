"""Responsive artwork and controls shared by Dex's native windows."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, ImageTk

from dex.ui import theme as t

ASSETS = Path(__file__).resolve().parents[1] / "assets"


def artwork(size: tuple[int, int], *, logo: int = 0, fade_right: bool = False) -> Image.Image:
    """Compose once per window size, outside the keyboard and audio paths."""
    w, h = size
    with Image.open(ASSETS / "flight.jpg") as source:
        original: Image.Image = source
        # A wide crop keeps the mountain skyline visible on compact launchers.
        if w / h > 4.4:
            original = original.crop((0, 138, original.width, 550))
        scene = ImageOps.fit(original, size, Image.Resampling.LANCZOS, centering=(0.68, 0.45))
    if not logo:
        # Preserve contrast behind page titles on narrow monitors.
        mask = Image.new("L", (w, 1))
        fade_end = 0.69 if w / h < 5 else 0.61
        mask.putdata([round(203 * max(0, min(1, (fade_end - x / w) / 0.29))) for x in range(w)])
        scene.paste(t.BG, (0, 0, w, h), mask.resize(size))
    if fade_right:
        mask = Image.new("L", (w, 1))
        mask.putdata([round(215 * max(0, (x / w - 0.82) / 0.18)) for x in range(w)])
        scene.paste(t.BG, (0, 0, w, h), mask.resize(size))
    if logo:
        with Image.open(ASSETS / "wordmark.png") as wordmark:
            stamp = wordmark.resize((logo, round(logo * 86 / 293)), Image.Resampling.LANCZOS)
        scene.paste(stamp, (round(logo * 0.19), (h - stamp.height) // 2), stamp)
    return scene


class Panorama(tk.Canvas):
    def __init__(self, parent: tk.Misc, height: int, logo: int, fade: bool = False) -> None:
        super().__init__(parent, bg=t.BG, height=height, width=1, bd=0, highlightthickness=0)
        self._image: ImageTk.PhotoImage | None = None
        self._size = (0, 0)
        self._logo = logo
        self._fade = fade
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
        art = artwork(size, logo=self._logo, fade_right=self._fade)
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
