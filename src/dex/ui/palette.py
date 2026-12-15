"""Tk command palette. Imported only by the daemon's UI path (tkinter is not a startup cost)."""

from __future__ import annotations

import queue
import sys
import tkinter as tk
from collections.abc import Callable

from dex.types import RunResult
from dex.ui.format import FAIL, INFO, OK, WARN, format_result

BG = "#1b1d23"
ENTRY_BG = "#23262e"
FG = "#e8eaed"
COLORS = {OK: "#7fd18b", WARN: "#f0b24a", FAIL: "#f06a6a", INFO: "#9aa0aa"}
WIDTH = 640
HIDE_AFTER_MS = 1000
CHARS_PER_LINE = 68

RunCallback = Callable[[str, bool], None]


class Palette:
    def __init__(self, on_run: RunCallback, withdrawn: bool = True) -> None:
        self.on_run = on_run
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG)
        self._queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._running = False
        self._awaiting_confirm = False
        self._last = ""
        self._pending_utterance = ""
        self._hide_job: str | None = None

        frame = tk.Frame(self.root, bg=BG, padx=16, pady=14, highlightthickness=1)
        frame.configure(highlightbackground="#3a3f4b", highlightcolor="#3a3f4b")
        frame.pack(fill="both", expand=True)
        self.entry = tk.Entry(
            frame, font=("Segoe UI", 20), bg=ENTRY_BG, fg=FG, insertbackground=FG,
            relief="flat", borderwidth=0, highlightthickness=0,
        )  # fmt: skip
        self.entry.pack(fill="x", ipady=8)
        self.status = tk.Text(
            frame, font=("Segoe UI", 11), bg=BG, fg=FG, height=1, width=1, wrap="word",
            relief="flat", borderwidth=0, highlightthickness=0, state="disabled",
            cursor="arrow", takefocus=0,
        )  # fmt: skip
        self.status.pack(fill="x", pady=(8, 0))
        for level, color in COLORS.items():
            self.status.tag_configure(level, foreground=color)

        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Escape>", lambda e: self.hide())
        self.entry.bind("<Up>", self._recall)
        self.entry.bind("<Key>", self._on_key, add="+")
        self.root.bind("<<DexWake>>", self._drain)
        self.root.bind("<Escape>", lambda e: self.hide())

    # cross-thread
    def post(self, fn: Callable[[], None]) -> None:
        self._queue.put(fn)
        try:
            self.root.event_generate("<<DexWake>>", when="tail")
        except tk.TclError:
            pass

    def _drain(self, _event: object = None) -> None:
        while True:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                return
            fn()

    # visibility
    def show(self) -> None:
        self._cancel_hide()
        self.root.update_idletasks()
        height = self.root.winfo_reqheight()
        x = (self.root.winfo_screenwidth() - WIDTH) // 2
        y = self.root.winfo_screenheight() // 3 - height // 2
        self.root.geometry(f"{WIDTH}x{height}+{x}+{max(y, 0)}")
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self._grab_focus()

    def _grab_focus(self) -> None:
        if sys.platform == "win32":
            try:
                from dex.adapters import winutil

                winutil.focus_window(winutil.tk_toplevel_hwnd(self.root.winfo_id()))
            except Exception:
                pass
        self.root.focus_force()
        self.entry.focus_force()

    def hide(self) -> None:
        self._cancel_hide()
        self._awaiting_confirm = False
        self.root.withdraw()

    def _cancel_hide(self) -> None:
        if self._hide_job is not None:
            self.root.after_cancel(self._hide_job)
            self._hide_job = None

    # content
    def set_text(self, text: str) -> None:
        self.entry.delete(0, "end")
        self.entry.insert(0, text)

    def get_text(self) -> str:
        return self.entry.get().strip()

    def set_segments(self, segments: list[tuple[str, str]]) -> None:
        self.status.configure(state="normal")
        self.status.delete("1.0", "end")
        for i, (text, level) in enumerate(segments):
            self.status.insert("end", ("  " if i else "") + text, level)
        chars = sum(len(t) + 2 for t, _ in segments)
        lines = -(-chars // CHARS_PER_LINE) if segments else 1
        self.status.configure(height=max(1, min(3, lines)), state="disabled")
        self.root.update_idletasks()
        self.root.geometry(f"{WIDTH}x{self.root.winfo_reqheight()}")

    def set_status(self, text: str, level: str = INFO) -> None:
        self.set_segments([(text, level)] if text else [])

    # behaviour
    def _on_key(self, event: tk.Event) -> None:
        if event.keysym not in ("Return", "Escape", "Up") and self._awaiting_confirm:
            self._awaiting_confirm = False
        self._cancel_hide()

    def _recall(self, _event: object) -> str:
        if self._last:
            self.set_text(self._last)
            self.entry.icursor("end")
        return "break"

    def _on_enter(self, _event: object) -> str:
        if self._running:
            return "break"
        if self._awaiting_confirm:
            self._awaiting_confirm = False
            self._start(self._pending_utterance, True)
            return "break"
        text = self.get_text()
        if text:
            self._start(text, False)
        return "break"

    def submit(self) -> None:
        self._on_enter(None)

    def _start(self, utterance: str, confirm: bool) -> None:
        self._running = True
        self._pending_utterance = utterance
        self._last = utterance
        self.set_status("\u2026", INFO)
        self.on_run(utterance, confirm)

    def show_result(self, result: RunResult) -> None:
        self._running = False
        self.set_segments(format_result(result))
        if result.needs_confirm and not result.ok:
            self._awaiting_confirm = True
        elif result.ok:
            self._hide_job = self.root.after(HIDE_AFTER_MS, self.hide)

    def show_error(self, message: str) -> None:
        self._running = False
        self.set_status(f"\u2717 {message}", FAIL)

    def notice(self, text: str, level: str = INFO) -> None:
        self.show()
        self.set_status(text, level)

    def mainloop(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        self.root.quit()

    def destroy(self) -> None:
        try:
            self.root.destroy()
        except tk.TclError:
            pass
