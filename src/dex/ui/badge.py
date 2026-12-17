"""One small, always-on-top, non-activating badge for everything that happens without the palette:
listening, transcribing, a result flash and workflow recording. It never takes focus."""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any

from dex.ui import dismiss, theme
from dex.ui.format import FAIL, INFO, OK, WARN
from dex.ui.theme import COLORS, FG

NO_ACTIVATE = 0x08000000
TOOL_WINDOW = 0x00000080
GWL_EXSTYLE = -20
FLASH_MAX_CHARS = 90

LISTENING_HOLD = "Listening... release to run"
LISTENING_LOCKED = "Listening... pauses automatically"
TRANSCRIBING = "Transcribing..."


def recording_text(name: str, steps: int, hotkey: str) -> str:
    unit = "step" if steps == 1 else "steps"
    return f'recording "{name}" \u00b7 {steps} {unit} \u00b7 {hotkey} to finish'


def truncate(text: str, limit: int = FLASH_MAX_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


class Badge:
    def __init__(self, root: tk.Tk, hotkey_label: str) -> None:
        self.hotkey = hotkey_label
        self.root = root
        self.mode = "idle"  # idle | listening | transcribing | flash | recording
        self.visible = False
        self._awake = False
        self.on_dismiss: Callable[[], None] | None = None
        self._watch: dismiss.Watcher | None = None
        self._click_job: str | None = None
        self._phase = ""
        self._recording: tuple[str, int] | None = None
        self._job: str | None = None
        self._generation = 0
        self.colors = COLORS
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        edge = "#010203" if sys.platform == "win32" else theme.BG
        self.window.configure(bg=edge)
        if sys.platform == "win32":
            self.window.attributes("-transparentcolor", edge)
        self.scale = theme.scale(root)
        family = theme.family(root)
        px = self._px
        # The canvas supplies the capsule edge; the content itself stays native Tk.
        self.canvas = tk.Canvas(self.window, bg=edge, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.content = tk.Frame(self.canvas, bg=theme.CARD)
        self.wave = tk.Canvas(
            self.content, width=px(32), height=px(28), bg=theme.CARD, highlightthickness=0, bd=0
        )
        heights = (5, 10, 17, 24, 14, 20, 9, 5)
        for i, height in enumerate(heights):
            x = px(2 + i * 4)
            self.wave.create_line(
                x,
                px(14) - px(height) / 2,
                x,
                px(14) + px(height) / 2,
                fill=COLORS[OK],
                width=max(1, px(2)),
                capstyle="round",
            )
        self.wave.pack(side="left", padx=(0, px(12)))
        # Keep the status label available for inspection and accessibility of state.
        self.dot = tk.Label(
            self.content, text="●", bg=theme.CARD, fg=COLORS[FAIL], font=(family, 9)
        )
        self.live = tk.Label(
            self.content, text="Listening", bg=theme.CARD, fg=theme.ICE, font=(family, -px(12))
        )
        lines = tk.Frame(self.content, bg=theme.CARD)
        self.heard = tk.Label(
            lines,
            text="",
            bg=theme.CARD,
            fg=theme.MUTED,
            font=(family, 9),
            wraplength=min(px(540), self.window.winfo_screenwidth() - px(100)),
            justify="left",
        )
        self.label = tk.Label(
            lines,
            text="",
            bg=theme.CARD,
            fg=FG,
            font=(family, 10),
            wraplength=min(px(650), self.window.winfo_screenwidth() - px(100)),
            justify="left",
        )
        lines.pack(side="left")
        self.label.pack(anchor="w")
        self._content_item = self.canvas.create_window(0, 0, anchor="nw", window=self.content)

    def show_transcript(self, text: str) -> None:
        if self.mode == "flash" and text.strip():
            self.heard.configure(text=f'"{truncate(text, 115)}"')
            self.heard.pack(anchor="w")
            self._place()

    def _sync_clicks(self) -> None:
        # Focus often changes as a result of the command itself. Only dismiss on a click.
        active = self._awake or self.mode in ("listening", "transcribing")
        if active and self.on_dismiss and self._watch is None and sys.platform == "win32":
            from dex.adapters.winutil import tk_toplevel_hwnd

            self._watch = dismiss.watcher(tk_toplevel_hwnd(self.window.winfo_id()))
            if self._watch:
                self._click_job = self.window.after(35, self._check_click)
        elif not active and self._click_job:
            self.window.after_cancel(self._click_job)
            self._click_job = self._watch = None

    def _check_click(self) -> None:
        if self._watch and self.on_dismiss and self._watch.clicked_outside():
            self._click_job = self._watch = None
            self._awake = False
            self._restore()
            self.on_dismiss()
        elif self._watch:
            self._click_job = self.window.after(35, self._check_click)

    def _px(self, value: int) -> int:
        return round(value * self.scale)

    # ---- inspection (tests)
    def text(self) -> str:
        return str(self.label.cget("text"))

    def dot_color(self) -> str:
        return str(self.dot.cget("fg"))

    # ---- states
    def _apply(self, mode: str, text: str, level: str, dot: str = "\u25cf") -> None:
        self._cancel_job()
        self.mode = mode
        self.dot.configure(text=dot, fg=COLORS.get(level, FG))
        self.label.configure(text=text)
        self._present()
        self._sync_clicks()

    def set_awake(self, awake: bool, phase: str = "") -> None:
        """Keep the current result until it expires, then restore the live cue."""
        self._awake = awake
        self._phase = phase if awake else ""
        if awake and self.mode in ("idle", "awake"):
            message = {"checking": "Checking voice…", "processing": "Transcribing…"}.get(
                phase, "listening"
            )
            self._apply("awake", f"Hey Dex  ·  {message}", INFO)
        elif not awake and self.mode == "awake":
            self._restore()
        elif self.mode == "flash":
            self.dot.configure(text="●  Listening  ·" if awake else "●")
            self._place()
        self._sync_clicks()

    def set_listening(self, locked: bool) -> None:
        self._apply("listening", LISTENING_LOCKED if locked else LISTENING_HOLD, FAIL)

    def set_transcribing(self) -> None:
        self._apply("transcribing", TRANSCRIBING, INFO, dot="\u2026")

    def flash(self, text: str, level: str = INFO, ms: int = 1800) -> None:
        """Show a line for `ms` (one-shot timer), then go back to recording or disappear."""
        limit = 240 if level == OK else FLASH_MAX_CHARS
        color = level if level in (OK, WARN, FAIL, INFO) else INFO
        dot = "●  Listening  ·" if self._awake else "●"
        self._apply("flash", truncate(text, limit), color, dot=dot)
        generation = self._generation
        self._job = self.window.after(ms, lambda: self._flash_done(generation))

    def _flash_done(self, generation: int) -> None:
        if generation != self._generation or self.mode != "flash":
            return
        self._job = None
        self._restore()

    def update(self, name: str, steps: int) -> None:
        """Recording state: `recording "<name>" · N steps · <hotkey> to finish`."""
        self._recording = (name, steps)
        if self.mode in ("flash", "listening", "transcribing"):
            return  # a transient state is showing; recording text returns afterwards
        self.mode = "recording"
        self.dot.configure(text="\u25cf", fg=COLORS[FAIL])
        self.label.configure(text=recording_text(name, steps, self.hotkey))
        if self.visible:
            self._place()

    def show(self) -> None:
        """Show the recording badge."""
        if self._recording is not None and self.mode in ("idle", "recording"):
            self.mode = "recording"
            self.dot.configure(text="\u25cf", fg=COLORS[FAIL])
            self.label.configure(text=recording_text(*self._recording, self.hotkey))
        self._present()

    def hide(self) -> None:
        self._cancel_job()
        self.mode = "idle"
        self._recording = None
        self._withdraw()

    def stop_transient(self) -> None:
        """End voice capture without dismissing a result already being displayed."""
        if self.mode in ("listening", "transcribing"):
            self._restore()

    def _restore(self) -> None:
        self._cancel_job()
        if self._recording is not None:
            self.mode = "idle"
            self.update(*self._recording)
            self._sync_clicks()
            self._present()
        elif self._awake:
            self.mode = "idle"
            self.set_awake(True, self._phase)
        else:
            self.mode = "idle"
            self._withdraw()

    def _cancel_job(self) -> None:
        self.heard.pack_forget()
        self.heard.configure(text="")
        self._generation += 1
        if self._job is not None:
            try:
                self.window.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    # ---- window
    def _place(self) -> None:
        if self.mode == "flash" and self._awake:
            self.live.pack(side="left", padx=(self._px(14), 0))
        else:
            self.live.pack_forget()
        self.wave.itemconfigure(
            "all", fill=theme.ICE if self.mode in ("listening", "awake") else self.dot_color()
        )
        self.window.update_idletasks()
        width = self.content.winfo_reqwidth() + self._px(36)
        height = max(self._px(52), self.content.winfo_reqheight() + self._px(20))
        self.canvas.configure(width=width, height=height)
        self.canvas.delete("shell")
        r = height / 2
        self.canvas.create_polygon(
            r,
            1,
            width - r,
            1,
            width - 1,
            1,
            width - 1,
            r,
            width - 1,
            height - 1,
            width - r,
            height - 1,
            r,
            height - 1,
            1,
            height - 1,
            1,
            r,
            1,
            1,
            smooth=True,
            fill=theme.CARD,
            outline=theme.BORDER,
            width=1,
            tags="shell",
        )
        self.canvas.tag_lower("shell")
        self.canvas.coords(
            self._content_item, self._px(18), (height - self.content.winfo_reqheight()) / 2
        )
        left, top, area_w, _area_h = theme.work_area(self.window)
        x = left + (area_w - width) // 2
        self.window.geometry(f"+{x}+{top + self._px(12)}")

    def _present(self) -> None:
        self._place()
        if self.visible:
            return
        self.visible = True
        self._no_focus()
        self.window.deiconify()
        self.window.attributes("-topmost", True)

    def _withdraw(self) -> None:
        self.visible = False
        self.window.withdraw()
        self._sync_clicks()

    def _no_focus(self) -> None:
        if sys.platform != "win32":
            return
        try:
            import ctypes

            from dex.adapters import winutil

            hwnd = winutil.tk_toplevel_hwnd(self.window.winfo_id())
            user32: Any = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | NO_ACTIVATE | TOOL_WINDOW)
        except Exception:
            pass

    def destroy(self) -> None:
        self._cancel_job()
        if self._click_job:
            self.window.after_cancel(self._click_job)
        try:
            self.window.destroy()
        except tk.TclError:
            pass
