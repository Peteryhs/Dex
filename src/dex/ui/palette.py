"""Tk command palette. Imported only by the daemon's UI path (tkinter is not a startup cost)."""

from __future__ import annotations

import queue
import sys
import time
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from dex.types import RunResult
from dex.ui.format import FAIL, INFO, OK, WARN, format_result

BG = "#1b1d23"
ENTRY_BG = "#23262e"
FG = "#e8eaed"
COLORS = {OK: "#7fd18b", WARN: "#f0b24a", FAIL: "#f06a6a", INFO: "#9aa0aa"}
WIDTH = 640
HIDE_AFTER_MS = 2500
GOOD_HIDE_MS = 600
CHARS_PER_LINE = 68
RECENT_RUN_S = 600
NOTE_PROMPT = "What did you expect? Enter to add a note, Esc to skip"

RunCallback = Callable[[str, bool], None]
FeedbackCallback = Callable[[int, str, str], None]


def _ignore_feedback(log_id: int, rating: str, note: str) -> None:
    return None


@dataclass
class _LastRun:
    log_id: int
    segments: list[tuple[str, str]]
    ts: float
    rated: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


class Palette:
    def __init__(self, on_run: RunCallback, on_feedback: FeedbackCallback | None = None) -> None:
        self.on_run = on_run
        self.on_feedback: FeedbackCallback = on_feedback or _ignore_feedback
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG)
        self._queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._running = False
        self._awaiting_confirm = False
        self._awaiting_note = False
        self._dim_summary = False
        self._last = ""
        self._pending_utterance = ""
        self._hide_job: str | None = None
        self._last_run: _LastRun | None = None
        self._saved_text = ""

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

        self.fb_row = tk.Frame(frame, bg=BG)
        font = ("Segoe UI", 11)
        self.fb_saved = tk.Label(self.fb_row, text="", font=font, bg=BG, fg=COLORS[OK])
        self.btn_bad = self._flat_button("Bad", lambda: self.rate("bad"), font)
        self.btn_good = self._flat_button("Good", lambda: self.rate("good"), font)
        self.btn_bad.pack(side="right", padx=(10, 0))
        self.btn_good.pack(side="right")
        self.fb_saved.pack(side="right")

        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Escape>", lambda e: self.hide())
        self.entry.bind("<Up>", self._recall)
        self.entry.bind("<Key>", self._on_key, add="+")
        self.entry.bind("<Control-g>", lambda e: self._key_rate("good"))
        self.entry.bind("<Control-b>", lambda e: self._key_rate("bad"))
        self.root.bind("<<DexWake>>", self._drain)
        self.root.bind("<Escape>", lambda e: self.hide())
        self.root.bind("<Motion>", lambda e: self._cancel_hide(), add="+")
        self.root.bind("<Enter>", lambda e: self._cancel_hide(), add="+")

    def _flat_button(self, text: str, command: Callable[[], None], font: Any) -> tk.Label:
        label = tk.Label(self.fb_row, text=text, font=font, bg=BG, fg=COLORS[INFO], cursor="hand2")
        label.bind("<Button-1>", lambda e: command())
        label.bind("<Enter>", lambda e: label.configure(fg=FG))
        label.bind("<Leave>", lambda e: label.configure(fg=COLORS[INFO]))
        return label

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
        self._show_recent_run_or_clear()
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
        self._awaiting_note = False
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
        self._resize()

    def _resize(self) -> None:
        self.root.update_idletasks()
        self.root.geometry(f"{WIDTH}x{self.root.winfo_reqheight()}")

    def set_status(self, text: str, level: str = INFO) -> None:
        self.set_segments([(text, level)] if text else [])

    # feedback row
    def _show_buttons(self) -> None:
        self._saved_text = ""
        self.fb_saved.configure(text="")
        self.btn_good.pack_forget()
        self.btn_bad.pack_forget()
        self.btn_bad.pack(side="right", padx=(10, 0))
        self.btn_good.pack(side="right")
        if not self.fb_row.winfo_ismapped():
            self.fb_row.pack(fill="x", pady=(2, 0))
        self._resize()

    def _show_saved(self, text: str) -> None:
        self._saved_text = text
        self.btn_good.pack_forget()
        self.btn_bad.pack_forget()
        self.fb_saved.configure(text=text, fg=COLORS[OK])
        self.fb_row.pack(fill="x", pady=(2, 0))
        self._resize()

    def _hide_feedback_row(self) -> None:
        self._saved_text = ""
        self.fb_row.pack_forget()
        self._resize()

    @property
    def feedback_state(self) -> dict[str, Any]:
        return {
            "buttons": self.btn_good.winfo_manager() != "",
            "saved": self._saved_text,
            "row": self.fb_row.winfo_manager() != "",
            "awaiting_note": self._awaiting_note,
            "dim_summary": self._dim_summary,
            "log_id": self._last_run.log_id if self._last_run else None,
            "rated": self._last_run.rated if self._last_run else None,
        }

    def rate(self, rating: str) -> None:
        run = self._last_run
        if run is None or run.log_id <= 0 or self._running or run.rated is not None:
            return
        self._cancel_hide()
        run.rated = rating
        self._dim_summary = False
        self.on_feedback(run.log_id, rating, "")
        self._show_saved(f"Saved: {rating}")
        if rating == "good":
            self._hide_job = self.root.after(GOOD_HIDE_MS, self.hide)
            return
        self._awaiting_note = True
        self.set_text("")
        self.set_status(NOTE_PROMPT, INFO)
        self.entry.focus_set()

    def _key_rate(self, rating: str) -> str:
        if self._last_run is not None and self._last_run.rated is None and not self._awaiting_note:
            self.rate(rating)
        return "break"

    def _show_recent_run_or_clear(self) -> None:
        run = self._last_run
        fresh = run is not None and time.time() - run.ts < RECENT_RUN_S
        if run is not None and fresh and run.rated is None and run.log_id > 0 and not self._running:
            self._dim_summary = True
            self.set_segments([(text, INFO) for text, _ in run.segments])
            self._show_buttons()
            return
        self._dim_summary = False
        if not self._running:
            self.set_status("")
            self._hide_feedback_row()

    # behaviour
    def _on_key(self, event: Any) -> None:
        if event.keysym not in ("Return", "Escape", "Up") and self._awaiting_confirm:
            self._awaiting_confirm = False
        printable = bool(event.char) and event.char.isprintable() and not (event.state & 0x4)
        if printable and self._dim_summary:
            self._dim_summary = False
            self._last_run = None
            self.set_status("")
            self._hide_feedback_row()
        self._cancel_hide()

    def _recall(self, _event: object) -> str:
        if self._last:
            self.set_text(self._last)
            self.entry.icursor("end")
        return "break"

    def _on_enter(self, _event: object) -> str:
        if self._awaiting_note:
            note = self.get_text()
            run = self._last_run
            if note and run is not None:
                self.on_feedback(run.log_id, "bad", note)
            self.set_text("")
            self.hide()
            return "break"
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
        self._last_run = None
        self._dim_summary = False
        self._hide_feedback_row()
        self.set_status("\u2026", INFO)
        self.on_run(utterance, confirm)

    def show_result(self, result: RunResult) -> None:
        self._running = False
        segments = format_result(result)
        self.set_segments(segments)
        self._last_run = _LastRun(result.log_id, segments, time.time())
        if result.log_id > 0:
            self._show_buttons()
        else:
            self._hide_feedback_row()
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
