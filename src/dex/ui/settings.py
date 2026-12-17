"""One native settings window. Edits stay in memory until explicitly saved."""

from __future__ import annotations

import platform
import tkinter as tk
import webbrowser
from collections.abc import Callable
from functools import partial
from tkinter import messagebox, ttk
from typing import Any

from PIL import Image, ImageTk

from dex.config import Config
from dex.settings_store import SettingsStore
from dex.ui import theme as t
from dex.ui.flight import ASSETS, Panorama, button, stripes
from dex.ui.format import FAIL
from dex.ui.settings_panel import SECTIONS, SettingsPanel
from dex.version import version_string

REPO = "https://github.com/Peteryhs/Dex"
PAGES = {**SECTIONS, "about": ("About Dex", "Your desktop command launcher.")}


class SettingsWindow:
    def __init__(
        self, root: tk.Tk, config: Config, on_restart: Callable[[], None] | None = None
    ) -> None:
        self.store = SettingsStore(config)
        self.on_restart = on_restart
        self.shown = self.dirty = False
        self.section = ""
        win = self.window = tk.Toplevel(root, bg=t.BG, bd=0, highlightthickness=0)
        win.withdraw()
        win.title("Dex  /  Settings")
        win.protocol("WM_DELETE_WINDOW", self.close)
        self.scale = t.scale(root)
        self.face, self.mono = t.family(root), t.mono_family(root)
        self.icons = t.load_icons(root, self.scale)
        px = self.px
        with Image.open(ASSETS / "wordmark.png") as src:
            self.brand = ImageTk.PhotoImage(
                src.resize((px(113), px(33)), Image.Resampling.LANCZOS), master=win
            )
            symbol = ImageTk.PhotoImage(src.crop((0, 0, 330, 258)).resize((48, 38)), master=win)
            win.iconphoto(False, str(symbol))
        left, top, w, h = t.work_area(win)
        width, height = min(px(956), w - px(26)), min(px(718), h - px(60))
        win.minsize(min(px(734), width), min(px(540), height))
        win.geometry(f"{width}x{height}+{left + (w - width) // 2}+{top + (h - height) // 2}")
        self.rail = tk.Frame(win, bg=t.CARD, width=px(221))
        self.rail.pack(side="left", fill="y")
        self.rail.pack_propagate(False)
        tk.Frame(win, bg=t.BORDER_SUBTLE, width=1).pack(side="left", fill="y")
        self.nav: dict[str, tk.Button] = {}
        self._navigation(height)
        self.rail.bind("<Configure>", self._fit_nav)
        main = tk.Frame(win, bg=t.BG)
        main.pack(side="left", fill="both", expand=True)
        self.banner = Panorama(main, px(129))
        self.banner.pack(fill="x")
        self._stripes = stripes(self.banner, self.scale)
        self.banner.create_image(px(30), px(39), anchor="w", image=self._stripes)
        self.eyebrow = self.banner.create_text(
            px(62), px(39), anchor="w", fill=t.ICE, font=(self.mono, -px(11), "bold")
        )
        self.title = self.banner.create_text(
            px(29), px(76), anchor="w", fill=t.FG, font=(self.face, -px(30), "bold")
        )
        self._actions(main)
        self._scroll_area(main)
        self.panel = SettingsPanel(self.body, self.store.values, self._mark_dirty, self.scale)
        self.about = tk.Frame(self.body, bg=t.BG)
        self._about()
        win.bind("<Control-s>", lambda _: self.save())
        win.bind("<Escape>", lambda _: self.close())
        win.bind("<Control-Tab>", lambda _: self.cycle(1))
        win.bind("<Control-Shift-Tab>", lambda _: self.cycle(-1))
        win.bind("<FocusIn>", self._reveal, add="+")

    def px(self, n: int) -> int:
        return round(n * self.scale)

    def _navigation(self, height: int) -> None:
        px = self.px
        compact = height < px(640)
        tk.Label(self.rail, image=self.brand, bg=t.CARD).pack(
            anchor="w", padx=px(21), pady=px(13 if compact else 25)
        )
        for page, (label, _) in PAGES.items():
            if page in ("voice", "apps"):
                tk.Label(
                    self.rail,
                    text="PREFERENCES" if page == "voice" else "LIBRARY",
                    font=(self.mono, -px(10), "bold"),
                    bg=t.CARD,
                    fg=t.MUTED,
                ).pack(anchor="w", padx=px(23), pady=(px(4 if compact else 16), px(6)))
            item = tk.Button(
                self.rail,
                text="   " + label,
                image=self.icons.get(page + "_sm", ""),
                compound="left",
                anchor="w",
                bg=t.CARD,
                fg=t.MUTED,
                activebackground=t.SELECTED,
                activeforeground=t.FG,
                font=(self.face, -px(14)),
                highlightthickness=1,
                highlightbackground=t.CARD,
                highlightcolor=t.ACCENT,
                relief="flat",
                bd=0,
                padx=px(11),
                pady=px(6 if compact else 10),
                cursor="hand2",
                command=partial(self.navigate, page),
            )
            item.pack(
                side="bottom" if page == "about" else "top",
                fill="x",
                padx=px(11),
                pady=px(10) if page == "about" else 1,
            )
            item.bind("<Enter>", lambda e: e.widget.configure(bg=t.SURFACE))
            item.bind("<Leave>", partial(self._nav_style, page))
            item.bind("<Return>", lambda e: e.widget.invoke())
            self.nav[page] = item

    def _fit_nav(self, event: tk.Event[Any]) -> None:
        # Keep all ten destinations reachable on a short work area at high DPI.
        space = max(0, event.height - self.px(215))
        height = min(self.px(10), max(0, (space // len(self.nav) - self.px(22)) // 2))
        for item in self.nav.values():
            item.configure(pady=height)

    def _nav_style(self, page: str, _event: object = None) -> None:
        selected = page == self.section
        self.nav[page].configure(
            bg=t.SELECTED if selected else t.CARD, fg=t.ICE if selected else t.FG
        )

    def _actions(self, main: tk.Frame) -> None:
        px = self.px
        footer = tk.Frame(main, bg=t.BG)
        footer.pack(side="bottom", fill="x", padx=px(24), pady=px(16))
        tk.Frame(main, bg=t.BORDER, height=1).pack(side="bottom", fill="x")
        self.apply = button(
            footer,
            "Save and restart" if self.on_restart else "Save changes",
            self.save,
            primary=True,
            scale=self.scale,
        )
        self.apply.pack(side="right")
        self.revert = button(footer, "Revert", self._revert, scale=self.scale)
        self.revert.pack(side="right", padx=px(10))
        self.message = tk.Label(
            footer, bg=t.BG, fg=t.MUTED, anchor="w", justify="left", font=(self.face, -px(13))
        )
        self.message.pack(side="left", fill="x", expand=True)
        self.message.bind(
            "<Configure>", lambda e: self.message.configure(wraplength=max(30, e.width - 8))
        )
        self._clean()

    def _clean(self) -> None:
        self.dirty = False
        self.apply.configure(state="disabled", bg=t.SURFACE, highlightbackground=t.SURFACE)
        self.revert.configure(state="disabled")
        self.message.configure(text="No unsaved changes", fg=t.MUTED)

    def _mark_dirty(self) -> None:
        self.dirty = True
        self.apply.configure(state="normal", bg=t.ICE, highlightbackground=t.ICE)
        self.revert.configure(state="normal")
        self.message.configure(text="Unsaved changes", fg=t.ICE)

    def _scroll_area(self, main: tk.Frame) -> None:
        style = ttk.Style(main)
        # Use a dedicated layout so the system theme cannot add a bright trough.
        if "Flight.trough" not in style.element_names():
            for element in ("trough", "thumb"):
                style.element_create(
                    "Flight." + element, "from", "clam", "Vertical.Scrollbar." + element
                )
            style.layout(
                "Flight.Vertical.TScrollbar",
                [
                    (  # type: ignore[list-item]
                        "Flight.trough",
                        {
                            "sticky": "ns",
                            "children": [("Flight.thumb", {"sticky": "nswe", "expand": True})],
                        },
                    )
                ],
            )
        style.configure(
            "Flight.Vertical.TScrollbar",
            troughcolor=t.BG,
            background=t.BORDER,
            bordercolor=t.BG,
            lightcolor=t.BORDER,
            darkcolor=t.BORDER,
            arrowsize=self.px(9),
            gripcount=0,
        )
        style.map(
            "Flight.Vertical.TScrollbar", background=[("disabled", t.BG), ("active", t.SELECTED)]
        )
        self.canvas = tk.Canvas(main, bg=t.BG, highlightthickness=0, bd=0, width=1, height=1)
        scroll = ttk.Scrollbar(
            main, orient="vertical", command=self.canvas.yview, style="Flight.Vertical.TScrollbar"
        )
        scroll.pack(side="right", fill="y", pady=self.px(6))
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=scroll.set)
        self.body = tk.Frame(self.canvas, bg=t.BG)
        slot = self.canvas.create_window(self.px(31), 0, anchor="nw", window=self.body)
        self.body.bind(
            "<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        )
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(slot, width=max(1, e.width - self.px(54))),
        )
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.window.bind(sequence, self._wheel)
        self.window.bind("<Next>", lambda _: self.canvas.yview_scroll(1, "pages"))
        self.window.bind("<Prior>", lambda _: self.canvas.yview_scroll(-1, "pages"))

    def _wheel(self, event: tk.Event[Any]) -> str:
        if self.body.winfo_height() > self.canvas.winfo_height():
            direction = -1 if event.num == 4 or event.delta > 0 else 1
            self.canvas.yview_scroll(direction * max(1, abs(event.delta) // 120), "units")
        return "break"

    def _reveal(self, event: tk.Event[Any]) -> None:
        if not str(event.widget).startswith(str(self.body) + "."):
            return
        top = event.widget.winfo_rooty() - self.canvas.winfo_rooty()
        overflow = top + event.widget.winfo_height() - self.canvas.winfo_height()
        if top < 0 or overflow > 0:
            offset = top - self.px(12) if top < 0 else overflow + self.px(12)
            self.canvas.yview_moveto(
                (self.canvas.canvasy(0) + offset) / max(1, self.body.winfo_height())
            )

    def _about(self) -> None:
        px = self.px

        def line(text: str, size: int, fg: str, bold: bool = False) -> tk.Label:
            label = tk.Label(
                self.about,
                text=text,
                bg=t.BG,
                fg=fg,
                anchor="w",
                justify="left",
                font=(self.face, -px(size), "bold" if bold else "normal"),
            )
            label.pack(fill="x", pady=(px(12), 0))
            label.bind("<Configure>", lambda e: label.configure(wraplength=max(1, e.width - 8)))
            return label

        line("A keyboard and voice launcher for your desktop.", 19, t.FG, True)
        line(
            "Open apps, jump to a page, or control the current window. Dex interprets "
            "commands locally. "
            "Web requests and connected agents can use the network.",
            15,
            t.MUTED,
        )
        for key, value in (
            ("Version", version_string()),
            ("System", f"{platform.system()}  /  {platform.machine()}"),
            ("Settings file", str(self.store.path)),
        ):
            tk.Frame(self.about, bg=t.BORDER_SUBTLE, height=1).pack(fill="x", pady=(px(18), 0))
            row = tk.Frame(self.about, bg=t.BG)
            row.pack(fill="x", pady=(px(11), 0))
            tk.Label(row, text=key, bg=t.BG, fg=t.MUTED, font=(self.face, -px(14))).pack(
                side="left"
            )
            info = tk.Label(
                row,
                text=value,
                bg=t.BG,
                fg=t.FG,
                font=(self.mono, -px(12)),
                anchor="e",
                justify="right",
            )
            info.pack(side="right", fill="x", expand=True)
            info.bind("<Configure>", lambda e: e.widget.configure(wraplength=max(1, e.width - 6)))
        bar = tk.Frame(self.about, bg=t.BG)
        bar.pack(fill="x", pady=px(24))
        button(bar, "GitHub", lambda: webbrowser.open(REPO), scale=self.scale).pack(side="left")
        button(
            bar,
            "Voice guide",
            lambda: webbrowser.open(REPO + "/blob/feature/hey-dex/docs/HEY_DEX.md"),
            scale=self.scale,
        ).pack(side="left", padx=px(10))
        button(bar, "Copy settings path", self._copy_path, scale=self.scale).pack(side="left")

    def _copy_path(self) -> None:
        self.window.clipboard_clear()
        self.window.clipboard_append(str(self.store.path))
        self.message.configure(text="Settings path copied", fg=t.ICE)

    def navigate(self, page: str) -> None:
        self.section = page
        self.banner.configure(height=self.px(184 if page == "about" else 129))
        for key in self.nav:
            self._nav_style(key)
        self.banner.itemconfigure(
            self.eyebrow, text=f"SETTINGS    /    {list(PAGES).index(page) + 1:02d}"
        )
        self.banner.itemconfigure(self.title, text=PAGES[page][0])
        self.panel.pack_forget()
        self.about.pack_forget()
        if page == "about":
            self.about.pack(fill="x", pady=self.px(20))
        else:
            self.panel.show(page)
            self.panel.pack(fill="x", pady=(self.px(5), self.px(26)))
        self.canvas.yview_moveto(0)

    def cycle(self, delta: int) -> str:
        order = list(PAGES)
        self.navigate(order[(order.index(self.section) + delta) % len(order)])
        return "break"

    def _reload(self) -> bool:
        try:
            self.store.reload()
        except (OSError, ValueError) as exc:
            self.message.configure(text=str(exc), fg=t.COLORS[FAIL])
            return False
        self.panel.destroy()
        self.panel = SettingsPanel(self.body, self.store.values, self._mark_dirty, self.scale)
        self._clean()
        return True

    def _revert(self) -> None:
        if self._reload():
            self.navigate(self.section)

    def save(self) -> None:
        if not self.dirty:
            return
        try:
            self.store.save(self.panel.collect())
        except (ValueError, OSError) as exc:
            self.message.configure(text=str(exc), fg=t.COLORS[FAIL])
            return
        self._clean()
        self.message.configure(text="Saved. Restart Dex to apply.", fg=t.ICE)
        if self.on_restart:
            self.on_restart()

    def show(self, section: str = "voice") -> None:
        if not self.shown and not self.dirty:
            self._reload()
        self.navigate(section)
        self.shown = True
        t.style_window(self.window, caption=True)
        self.window.deiconify()
        self.window.lift()
        self.window.focus_force()

    def close(self) -> None:
        if self.dirty and not messagebox.askyesno(
            "Discard changes?",
            "Close Settings and discard your edits?",
            parent=self.window,
            default="no",
        ):
            return
        self.dirty = False
        self.shown = False
        self.window.withdraw()

    def destroy(self) -> None:
        self.shown = False
        self.window.destroy()


def standalone(config: Config) -> int:
    import sys

    t.enable_dpi_awareness()
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Cannot open Settings: {exc}", file=sys.stderr)
        return 1
    root.withdraw()
    settings = SettingsWindow(root, config)
    settings.window.bind("<Unmap>", lambda event: root.quit() if not settings.shown else None)
    settings.show()
    root.mainloop()
    root.destroy()
    return 0
