"""One small, always-on-top, non-activating badge for everything that happens without the palette:
listening, transcribing, a result flash and workflow recording. It never takes focus."""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any

from dex.ui import dismiss, theme
from dex.ui.format import FAIL, INFO, OK, WARN
from dex.ui.theme import COLORS, FG, SURFACE

NO_ACTIVATE = 0x08000000
TOOL_WINDOW = 0x00000080
GWL_EXSTYLE = -20
FLASH_MAX_CHARS = 90

LISTENING_HOLD = "listening\u2026 release to run"
LISTENING_LOCKED = "listening\u2026 press again to run"
TRANSCRIBING = "transcribing\u2026"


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
        self.window.configure(bg=SURFACE, highlightthickness=1, highlightbackground=theme.BORDER)
        self.scale = theme.scale(root)
        family = theme.family(root)
        px = self._px
        self.dot = tk.Label(
            self.window, text="\u25cf", bg=SURFACE, fg=COLORS[FAIL], font=(family, 11)
        )
        lines = tk.Frame(self.window, bg=SURFACE)
        self.heard = tk.Label(
            lines,
            text="",
            bg=SURFACE,
            fg=theme.MUTED,
            font=(family, 9),
            wraplength=min(px(540), self.window.winfo_screenwidth() - px(60)),
            justify="left",
        )
        self.label = tk.Label(
            lines,
            text="",
            bg=SURFACE,
            fg=FG,
            font=(family, 10),
            wraplength=min(px(650), self.window.winfo_screenwidth() - px(60)),
            justify="left",
        )
        self.dot.pack(side="left", padx=(px(14), px(6)), pady=px(8))
        lines.pack(side="left", padx=(0, px(16)), pady=px(8))
        self.label.pack(anchor="w")

    def show_transcript(self, text: str) -> None:
        if self.mode == "flash" and text.strip():
            self.heard.configure(text=f"“{truncate(text, 115)}”")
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
        self.window.update_idletasks()
        width = self.window.winfo_reqwidth()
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
