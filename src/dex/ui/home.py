"""Palette launch surface. Only the fixed set of read-only checks submits immediately."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from dex.storage.db import WorkflowRecord
from dex.workflows.compile import fill_template

TABS = ("Quick actions", "Recent", "Workflows")
PAGE_SIZE = 5


@dataclass(frozen=True)
class Item:
    title: str
    command: str
    detail: str = ""
    selection: tuple[int, int] | None = None


CHECKS = (
    Item("System status", "system status"),
    Item("Storage", "check storage"),
    Item("Volume", "check volume"),
    Item("Brightness", "check brightness"),
    Item("Battery", "check battery"),
)


def workflow_item(record: WorkflowRecord) -> Item:
    examples = {s["name"]: s["example"] for s in record.slots}
    prefix = "run workflow "
    command = prefix + fill_template(record.template, examples)
    selection = None
    if examples:
        name = next(iter(examples))
        start = record.template.find("{" + name + "}")
        if start >= 0:
            start += len(prefix)
            selection = start, start + len(examples[name])
    n = len(record.steps)
    return Item(record.name, command, f"{n} step" if n == 1 else f"{n} steps", selection)


def icons(root: tk.Tk, scale: float) -> list[tk.PhotoImage]:
    size = 48 if scale >= 1.35 else 32
    path = Path(__file__).resolve().parents[1] / "assets" / f"palette-{size}.png"
    sheet = tk.PhotoImage(master=root, file=str(path))
    result = []
    for i in range(7):
        icon = tk.PhotoImage(master=root, width=size, height=size)
        icon.tk.call(str(icon), "copy", str(sheet), "-from", i * size, 0, (i + 1) * size, size)
        result.append(icon)
    return result


class Home(tk.Frame):
    def __init__(
        self,
        parent: tk.Frame,
        colors: dict[str, str],
        fonts: dict[str, tuple[str, int]],
        images: list[tk.PhotoImage],
        scale: float,
        activate: Callable[[int], str],
        resize: Callable[[], None],
        workflows: Callable[[], list[WorkflowRecord]],
    ) -> None:
        super().__init__(parent, bg=colors["bg"])
        self.colors = colors
        self.fonts = fonts
        self.images = images
        self.scale = scale
        self.activate = activate
        self.resize = resize
        self.workflows = workflows
        self.tab = self.page = 0
        self.items: list[Item] = []
        self.history: list[str] = []
        self.tabs: list[tk.Label] = []
        bar = tk.Frame(self, bg=colors["bg"])
        bar.pack(fill="x", pady=(0, 10))
        for i, title in enumerate(TABS):
            label = tk.Label(
                bar,
                text=title,
                font=fonts["body"],
                bg=colors["bg"],
                pady=5,
                cursor="hand2",
                borderwidth=0,
            )
            label.pack(side="left", padx=(0, 20))
            label.bind("<Button-1>", partial(self._select_tab, i))
            self.tabs.append(label)
        self.indicator = tk.Frame(bar, bg=colors["accent"], height=2)
        self.tip = tk.Label(bar, font=fonts["ctx"], fg=colors["muted"], bg=colors["bg"])
        self.tip.pack(side="right")
        self.body = tk.Frame(self, bg=colors["bg"])
        self.body.pack(fill="x")
        self.open(0, resize=False)

    def _select_tab(self, index: int, _event: object) -> None:
        self.open(index)

    def _page_click(self, delta: int, _event: object) -> None:
        self.change_page(delta)

    def open(self, tab: int, resize: bool = True) -> None:
        self.tab = tab % len(TABS)
        self.page = 0
        for i, label in enumerate(self.tabs):
            label.configure(fg=self.colors["accent" if i == self.tab else "muted"])
        self.indicator.place(in_=self.tabs[self.tab], relwidth=1, rely=1, anchor="sw")
        self.indicator.lift()
        if self.tab == 0:
            self.items = list(CHECKS)
        elif self.tab == 1:
            self.items = [Item(s, s, "Edit") for s in dict.fromkeys(self.history) if s.strip()]
        else:
            records = sorted(self.workflows(), key=lambda w: w.last_used or w.updated, reverse=True)
            self.items = [Item("+  Record a workflow", "learn workflow ", "Enter a name")]
            self.items.extend(workflow_item(w) for w in records)
        self._draw()
        if resize:
            self.resize()

    def change_page(self, delta: int) -> None:
        if 0 <= (self.page + delta) * PAGE_SIZE < len(self.items):
            self.page += delta
            self._draw()
            self.resize()

    def _draw(self) -> None:
        for child in self.body.winfo_children():
            child.destroy()
        c = self.colors
        start = self.page * PAGE_SIZE
        shown = self.items[start : start + PAGE_SIZE]
        hint = "Ctrl+Tab to switch"
        if shown:
            keys = "1" if len(shown) == 1 else f"1-{len(shown)}"
            hint = f"Alt+{keys}    ·    {hint}"
        self.tip.configure(text=hint)
        if not shown:
            tk.Label(
                self.body,
                text="Your recent commands will appear here.",
                pady=20,
                font=self.fonts["body"],
                fg=c["muted"],
                bg=c["bg"],
            ).pack()
        for i, item in enumerate(shown):
            if self.tab == 0:
                self._tile(i, item)
            else:
                self._row(i, item)
        if len(self.items) > PAGE_SIZE:
            pages = (len(self.items) + PAGE_SIZE - 1) // PAGE_SIZE
            nav = tk.Frame(self.body, bg=c["bg"])
            nav.pack(pady=(5, 0))
            for text, delta in (
                ("Previous", -1),
                (f"{self.page + 1} / {pages}", 0),
                ("Next", 1),
            ):
                enabled = delta and 0 <= self.page + delta < pages
                button = tk.Label(
                    nav,
                    text=text,
                    font=self.fonts["ctx"],
                    bg=c["bg"],
                    fg=c["accent" if enabled else "muted"],
                    padx=12,
                )
                button.pack(side="left")
                if enabled:
                    button.configure(cursor="hand2")
                    button.bind("<Button-1>", partial(self._page_click, delta))

    def _tile(self, i: int, item: Item) -> None:
        c = self.colors
        h, r = round(90 * self.scale), round(11 * self.scale)
        card = tk.Canvas(
            self.body, width=1, height=h, bg=c["bg"], bd=0, highlightthickness=0, cursor="hand2"
        )
        self.body.columnconfigure(i, weight=1, uniform="checks")
        card.grid(column=i, row=0, sticky="ew", padx=(0 if i == 0 else 4, 0 if i == 4 else 4))

        def draw(event: tk.Event[tk.Canvas]) -> None:
            card.delete("all")
            w = event.width - 1
            card.create_polygon(
                r,
                1,
                w - r,
                1,
                w,
                1,
                w,
                r,
                w,
                h - r,
                w,
                h - 1,
                w - r,
                h - 1,
                r,
                h - 1,
                1,
                h - 1,
                1,
                h - r,
                1,
                r,
                1,
                1,
                smooth=True,
                splinesteps=24,
                fill=c["panel"],
                outline=c["border"],
                tags="surface",
            )
            card.create_image(w / 2, h * 0.36, image=self.images[i + 1])
            card.create_text(
                w / 2,
                h * 0.76,
                text=item.title,
                fill=c["fg"],
                font=self.fonts["label"],
                tags="title",
            )

        def hover(active: bool) -> None:
            card.itemconfigure(
                "surface",
                fill=c["selected" if active else "panel"],
                outline=c["accent" if active else "border"],
            )
            card.itemconfigure("title", fill=c["selected_fg" if active else "fg"])

        card.bind("<Configure>", draw)
        card.bind("<Enter>", lambda e: hover(True))
        card.bind("<Leave>", lambda e: hover(False))
        card.bind("<Button-1>", lambda e: self.activate(i))

    def _row(self, i: int, item: Item) -> None:
        c = self.colors
        row = tk.Frame(self.body, bg=c["panel"], padx=10, pady=5, cursor="hand2")
        row.pack(fill="x", pady=1)
        key = tk.Label(row, text=str(i + 1), font=self.fonts["ctx"])
        key.pack(side="left", padx=(0, 12))
        detail = tk.Label(row, text=item.detail, font=self.fonts["ctx"])
        detail.pack(side="right")
        title = tk.Label(row, text=" ".join(item.title.split()), font=self.fonts["body"])
        title.pack(side="left")

        def hover(active: bool) -> None:
            for widget in (row, key, detail, title):
                widget.configure(bg=c["selected" if active else "panel"])
            for label in (key, detail, title):
                base = "fg" if label is title else "muted"
                label.configure(fg=c["selected_fg" if active else base])

        hover(False)
        row.bind("<Enter>", lambda e: hover(True))
        row.bind("<Leave>", lambda e: hover(False))
        for widget in (row, key, detail, title):
            widget.bind("<Button-1>", lambda e: self.activate(i))
