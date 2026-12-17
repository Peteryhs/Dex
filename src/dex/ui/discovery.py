"""The launcher’s discovery card. All artwork is drawn locally at display scale."""

from __future__ import annotations

import math
import tkinter as tk
from collections.abc import Callable
from functools import partial
from typing import Any

from dex.discovery import PLACES, TOPICS, Place
from dex.ui import theme as t


class DiscoveryCard(tk.Frame):
    def __init__(
        self,
        parent: tk.Misc,
        scale: float,
        fonts: dict[str, Any],
        choose_topic: Callable[[str], None],
        shuffle: Callable[[], object],
    ) -> None:
        super().__init__(parent, bg=t.BG)
        self.scale = scale
        px = self.px
        filters = tk.Frame(self, bg=t.BG)
        filters.pack(fill="x", pady=(0, px(10)))
        self.topics = {}
        for topic in ("all", *TOPICS):
            item = tk.Button(
                filters,
                text=topic.title(),
                font=fonts["caption"],
                relief="flat",
                bd=0,
                highlightthickness=0,
                activebackground=t.SURFACE,
                activeforeground=t.ICE,
                cursor="hand2",
                command=partial(choose_topic, topic),
                pady=px(4),
                padx=0,
            )
            item.pack(side="left", fill="x", expand=True)
            self.topics[topic] = item

        card = tk.Frame(self, bg=t.CARD)
        card.pack(fill="x")
        self.sky = tk.Canvas(
            card, width=px(112), height=px(112), highlightthickness=0, bd=0, bg=t.CARD
        )
        self.sky.pack(side="left")
        controls = tk.Frame(card, bg=t.CARD)
        controls.pack(side="right", padx=px(14))
        self.position = tk.Label(controls, bg=t.CARD, fg=t.MUTED, font=fonts["micro"])
        self.position.pack(pady=(0, px(7)))
        self.shuffle = tk.Button(
            controls,
            text="Shuffle",
            font=fonts["caption"],
            bg=t.SURFACE,
            fg=t.ICE,
            activebackground=t.SELECTED,
            activeforeground=t.FG,
            cursor="hand2",
            relief="flat",
            command=shuffle,
            highlightthickness=1,
            highlightcolor=t.ACCENT,
            highlightbackground=t.BORDER,
            bd=0,
            padx=px(12),
            pady=px(5),
        )
        self.shuffle.pack()
        text = tk.Frame(card, bg=t.CARD)
        text.pack(side="left", fill="x", expand=True, padx=(px(6), 0), pady=px(10))
        self.meta = tk.Button(
            text,
            bg=t.CARD,
            fg=t.ICE,
            font=fonts["micro"],
            cursor="hand2",
            relief="flat",
            command=self.copy_link,
            anchor="w",
            activebackground=t.CARD,
            activeforeground=t.FG,
            padx=2,
            pady=1,
            bd=0,
            highlightthickness=0,
        )
        self.meta.bind("<Enter>", lambda _: self._show_host("Copy link"))
        self.meta.bind("<Leave>", lambda _: self._show_host())
        self.meta.pack(fill="x")
        self.title = tk.Label(text, bg=t.CARD, fg=t.FG, font=(fonts["body"][0], -px(19), "bold"))
        self.title.pack(anchor="w", pady=(px(3), 0))
        self.idea = tk.Label(text, bg=t.CARD, fg=t.MUTED, font=fonts["caption"], justify="left")
        self.idea.pack(anchor="w")
        text.bind("<Configure>", self._wrap)

    def pending(self) -> None:
        # The filters stay available while the worker recomputes the deck.
        self.meta.configure(
            text="Finding a destination…", state="disabled", disabledforeground=t.MUTED
        )
        self.title.configure(text="")
        self.idea.configure(text="")
        self.position.configure(text="")
        self.shuffle.configure(state="disabled")

    def copy_link(self) -> None:
        if self.meta["state"] == "disabled":
            return
        self.clipboard_clear()
        self.clipboard_append(self.destination.url)
        self._show_host("Copied")

    def _show_host(self, action: str = "") -> None:
        if self.meta["state"] == "disabled":
            return
        label = action or self.destination.topic.upper()
        self.meta.configure(text=f"{label}   /   {self.destination.host}")

    def _wrap(self, event: tk.Event[Any]) -> None:
        available = max(self.px(110), event.width - self.px(6))
        self.title.configure(wraplength=available, justify="left")
        self.idea.configure(wraplength=available)

    def px(self, n: float) -> int:
        return round(n * self.scale)

    def display(self, place: Place, index: int, count: int) -> None:
        active = "all" if count == len(PLACES) else place.topic
        for topic, item in self.topics.items():
            item.configure(
                fg=t.ICE if topic == active else t.MUTED,
                bg=t.SELECTED if topic == active else t.BG,
            )
        self.position.configure(text=f"{index + 1:02d} / {count:02d}")
        self.meta.configure(state="normal")
        self.shuffle.configure(state="normal")
        self.destination = place
        self._show_host()
        self.title.configure(text=place.name)
        self.idea.configure(text=place.idea)
        self._planet(TOPICS.index(place.topic))

    def _planet(self, index: int) -> None:
        """A different orbital diagram for each channel."""
        sky, px = self.sky, self.px
        sky.delete("all")
        angle = math.radians((-23, 18, -42, 36, -8, 55, -58)[index])
        tint = (t.ICE, t.ACCENT, "#CCB8FF", "#9CF1F0", "#FFC595", "#BBE7AC", "#FFB9D5")[index]
        for x, y in ((19, 25), (74, 12), (93, 80), (30, 94), (101, 55), (57, 85), (88, 34)):
            sky.create_line(px(x), px(y), px(x + 1.5), px(y), fill=t.MUTED, width=px(1.5))

        def orbit(a: int, radius: float = 46) -> tuple[int, int]:
            u, v = radius * math.cos(math.radians(a)), 14 * math.sin(math.radians(a))
            return (
                px(57 + u * math.cos(angle) - v * math.sin(angle)),
                px(55 + v * math.cos(angle) + u * math.sin(angle)),
            )

        def arc(start: int, color: str) -> None:
            path = [v for a in range(start, start + 181, 6) for v in orbit(a)]
            sky.create_line(*path, fill=color, width=px(1))

        arc(180, t.BORDER)
        sky.create_oval(px(30), px(28), px(84), px(82), outline="", fill=t.SELECTED)
        for y in range(-26, 27, 3):
            w = math.sqrt(27**2 - y * y)
            color = t.lerp_color(tint, t.SELECTED, (y + 26) / 54)
            sky.create_line(
                px(57 - w), px(55 + y), px(57 + w), px(55 + y), fill=color, width=px(1.5)
            )
        arc(0, tint)
        x, y = orbit(16 + index * 24)
        sky.create_oval(x - px(3), y - px(3), x + px(3), y + px(3), fill=t.FG, outline="")
