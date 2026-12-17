"""One small, always-on-top, non-activating badge for everything that happens without the palette:
listening, transcribing, a result flash and workflow recording. It never takes focus."""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any

from PIL import Image, ImageTk

from dex.ui import dismiss, theme
from dex.ui.flight import ASSETS
from dex.ui.format import FAIL, INFO, OK, WARN
from dex.ui.spectrum import SpectrumView
from dex.ui.theme import COLORS, FG
from dex.voice_spectrum import VoiceSpectrum

NO_ACTIVATE = 0x08000000
TOOL_WINDOW = 0x00000080
GWL_EXSTYLE = -20
FLASH_MAX_CHARS = 90

LISTENING_HOLD = "Release to run"
LISTENING_LOCKED = "Auto stop"
TRANSCRIBING = "Transcribing…"


def recording_text(name: str, steps: int, hotkey: str) -> str:
    unit = "step" if steps == 1 else "steps"
    return f'recording "{name}" \u00b7 {steps} {unit} \u00b7 {hotkey} to finish'


def truncate(text: str, limit: int = FLASH_MAX_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "\u2026"


class Badge:
    def __init__(
        self, root: tk.Tk, hotkey_label: str, *, spectrum: VoiceSpectrum | None = None
    ) -> None:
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
        self._level = INFO
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        edge = "#010203" if sys.platform == "win32" else theme.BG
        self.window.configure(bg=edge, bd=0, highlightthickness=0)
        if sys.platform == "win32":
            self.window.attributes("-transparentcolor", edge)
        self.scale = theme.scale(root)
        family = theme.family(root)
        px = self._px
        # The canvas supplies the capsule edge; the content itself stays native Tk.
        self.canvas = tk.Canvas(self.window, bg=edge, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.content = tk.Frame(self.canvas, bg=theme.CARD)
        with Image.open(ASSETS / "wordmark.png") as wordmark:
            symbol = wordmark.crop((0, 0, 330, 258))
            self._symbol = ImageTk.PhotoImage(
                symbol.resize((px(38), px(30)), Image.Resampling.LANCZOS), master=self.content
            )
        tk.Label(self.content, image=self._symbol, bg=theme.CARD, bd=0).pack(
            side="left", padx=(0, px(13))
        )
        self.wave = SpectrumView(self.content, spectrum, self.scale) if spectrum else None
        lines = tk.Frame(self.content, bg=theme.CARD)
        self.live = tk.Label(
            lines,
            bg=theme.CARD,
            fg=theme.ICE,
            font=(theme.mono_family(root), -px(10), "bold"),
            padx=1,
            pady=0,
        )
        wrap = max(px(110), self.window.winfo_screenwidth() - px(280))
        self.heard = tk.Label(
            lines,
            text="",
            bg=theme.CARD,
            fg=theme.MUTED,
            font=(family, -px(13)),
            wraplength=min(px(490), wrap),
            justify="left",
        )
        self.label = tk.Label(
            lines,
            text="",
            bg=theme.CARD,
            fg=FG,
            font=(family, -px(15)),
            wraplength=min(px(540), wrap),
            justify="left",
        )
        lines.pack(side="left")
        self.live.pack(anchor="w")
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

    # ---- states
    def _apply(self, mode: str, text: str, level: str = INFO) -> None:
        self._cancel_job()
        self.mode = mode
        self._level = level
        self.label.configure(text=text)
        self._present()
        self._sync_clicks()

    def set_awake(self, awake: bool, phase: str = "") -> None:
        """Keep the current result until it expires, then restore the live cue."""
        self._awake = awake
        self._phase = phase if awake else ""
        if awake and (self.mode in ("idle", "awake") or (self.mode == "flash" and phase)):
            message = {"checking": "Checking voice…", "processing": TRANSCRIBING}.get(
                phase, "Hey Dex"
            )
            self._apply("awake", message, INFO)
        elif not awake and self.mode == "awake":
            self._restore()
        elif self.mode == "flash":
            self._place()
        self._sync_clicks()

    def set_listening(self, locked: bool) -> None:
        self._apply("listening", LISTENING_LOCKED if locked else LISTENING_HOLD)

    def set_transcribing(self) -> None:
        self._apply("transcribing", TRANSCRIBING)

    def flash(self, text: str, level: str = INFO, ms: int = 1800) -> None:
        """Show a line for `ms` (one-shot timer), then go back to recording or disappear."""
        limit = 240 if level == OK else FLASH_MAX_CHARS
        color = level if level in (OK, WARN, FAIL, INFO) else INFO
        self._apply("flash", truncate(text, limit), color)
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
        self.label.configure(text=recording_text(name, steps, self.hotkey))
        if self.visible:
            self._place()

    def show(self) -> None:
        """Show the recording badge."""
        if self._recording is not None and self.mode in ("idle", "recording"):
            self.mode = "recording"
            self.label.configure(text=recording_text(*self._recording, self.hotkey))
        self._present()

    def hide(self) -> None:
        self._cancel_job()
        self.mode = "idle"
        self._recording = None
        self._awake = False
        self._phase = ""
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
        listening = self.mode == "listening" or (
            self._awake and not self._phase and self.mode in ("awake", "flash")
        )
        if self.wave:
            if listening:
                self.wave.pack(side="right", padx=(self._px(22), 0))
                self.wave.start()
            else:
                self.wave.stop()
                self.wave.pack_forget()
        if listening:
            caption, color = "LISTENING", theme.ICE
        elif self.mode == "recording":
            caption, color = "RECORDING", COLORS[FAIL]
        elif self.mode == "flash":
            caption = {WARN: "NOTICE", FAIL: "ERROR", OK: "DONE"}.get(self._level, "DEX")
            color = COLORS[self._level]
        else:
            caption, color = "VOICE", theme.ACCENT
        self.live.configure(text=caption, fg=color)
        alert = self.mode == "flash" and self._level in (WARN, FAIL)
        self.label.configure(fg=COLORS[self._level] if alert else FG)
        self.window.update_idletasks()
        width = self.content.winfo_reqwidth() + self._px(36)
        height = max(self._px(62), self.content.winfo_reqheight() + self._px(20))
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
        theme.style_window(self.window)
        self.window.deiconify()
        self.window.attributes("-topmost", True)

    def _withdraw(self) -> None:
        self.visible = False
        if self.wave:
            self.wave.stop()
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
        if self.wave:
            self.wave.stop()
        self._cancel_job()
        if self._click_job:
            self.window.after_cancel(self._click_job)
        try:
            self.window.destroy()
        except tk.TclError:
            pass
