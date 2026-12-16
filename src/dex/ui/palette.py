"""Tk command palette view. Thin: all state lives in `PaletteModel`; this renders `PaletteView`.

Imported only by the daemon's UI path (tkinter is not a startup cost).
"""

from __future__ import annotations

import queue
import socket
import sys
import tkinter as tk
from collections.abc import Callable
from tkinter import font as tkfont
from typing import Any

from dex.types import Preview, RunResult
from dex.ui.format import FAIL, INFO, OK, WARN
from dex.ui.palette_model import (
    FeedbackRequest,
    NoteRequest,
    PaletteModel,
    PaletteView,
    ResumeRequest,
    RunRequest,
    SaveWorkflowRequest,
)
from dex.voice import is_paste_like
from dex.workflows.compile import WorkflowDraft

BG = "#1b1d23"
ENTRY_BG = "#23262e"
FG = "#e8eaed"
COLORS = {OK: "#7fd18b", WARN: "#f0b24a", FAIL: "#f06a6a", INFO: "#9aa0aa", "text": FG}
WIDTH = 680
DEBOUNCE_MS = 60
CHARS_PER_LINE = 78
MAX_ALT_ROWS = 13  # 12 step rows plus a "+N more" row
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_ROUND = 2

# tk.Variable.__del__ talks to Tcl, which blocks when the collector runs on a thread that is not
# the Tk thread; entry variables are therefore kept alive for the life of the process.
_KEEPALIVE: list[tk.Variable] = []

RunCallback = Callable[[RunRequest], None]
FeedbackCallback = Callable[[int, str, str], None]
PreviewCallback = Callable[[str, int], None]


def _ignore(*_args: object) -> None:
    return None


def _noop() -> None:
    return None


class Palette:
    def __init__(
        self,
        on_run: RunCallback,
        on_feedback: FeedbackCallback | None = None,
        on_preview: PreviewCallback | None = None,
        on_cancel_listen: Callable[[], None] | None = None,
        root: tk.Tk | None = None,
        on_save_workflow: Callable[[WorkflowDraft], None] | None = None,
        on_resume: Callable[[str, int], None] | None = None,
        on_paste: Callable[[str], None] | None = None,
    ) -> None:
        self.on_run = on_run
        self.on_feedback: FeedbackCallback = on_feedback or _ignore
        self.on_preview: PreviewCallback = on_preview or _ignore
        self.on_cancel_listen: Callable[[], None] = on_cancel_listen or _noop
        self.on_save_workflow: Callable[[WorkflowDraft], None] = on_save_workflow or _ignore
        self.on_resume: Callable[[str, int], None] = on_resume or _ignore
        self.on_paste: Callable[[str], None] = on_paste or _ignore
        self.model = PaletteModel()
        self._owns_root = root is None
        self.root = root or tk.Tk()
        self.root.withdraw()
        if self.root.tk.call("tk", "windowingsystem") == "x11":
            # X11 window managers ignore override-redirect windows for activation.
            self.root.title("Dex")
            self.root.attributes("-type", "dialog")
            self.root.protocol("WM_DELETE_WINDOW", self.hide)
        else:
            self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG)
        self._wake: tuple[socket.socket, socket.socket] | None = None
        self._queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        if hasattr(self.root.tk, "createfilehandler"):
            # Unix Tcl builds may not marshal cross-thread Tk calls. Wake
            # the event loop through a readable descriptor, without polling.
            reader, writer = socket.socketpair()
            writer.setblocking(False)
            self._wake = reader, writer
            self.root.tk.createfilehandler(reader, tk.READABLE, self._drain)
        self._hide_job: str | None = None
        self._focus_job: str | None = None
        self._debounce_job: str | None = None
        self._programmatic = False
        self._hidden_for_input = False
        self._rounded = False
        self.shown = False
        families = set(tkfont.families(self.root))
        family = "Segoe UI Variable Text" if "Segoe UI Variable Text" in families else "Segoe UI"
        self.fonts = {
            "ctx": (family, 9),
            "entry": (family, 20),
            "body": (family, 11),
        }

        self.frame = tk.Frame(self.root, bg=BG, padx=16, pady=12, highlightthickness=1)
        self.frame.configure(highlightbackground="#3a3f4b", highlightcolor="#3a3f4b")
        self.frame.pack(fill="both", expand=True)

        ctx = tk.Frame(self.frame, bg=BG)
        ctx.pack(fill="x")
        self.ctx_left = tk.Label(ctx, text="", font=self.fonts["ctx"], bg=BG, fg=COLORS[INFO])
        self.ctx_left.pack(side="left")
        self.ctx_right = tk.Label(ctx, text="", font=self.fonts["ctx"], bg=BG, fg=COLORS[WARN])
        self.ctx_right.pack(side="right")

        self.var = tk.StringVar()
        _KEEPALIVE.append(self.var)
        self.entry = tk.Entry(
            self.frame, textvariable=self.var, font=self.fonts["entry"], bg=ENTRY_BG, fg=FG,
            insertbackground=FG, relief="flat", borderwidth=0, highlightthickness=0,
        )  # fmt: skip
        self.entry.pack(fill="x", ipady=8, pady=(4, 0))

        self.preview_box = self._text_box()
        self.alt_frame = tk.Frame(self.frame, bg=BG)
        self.alt_rows: list[dict[str, Any]] = [self._alt_row(i) for i in range(MAX_ALT_ROWS)]
        self.status_box = self._text_box()
        self.fb_row = tk.Frame(self.frame, bg=BG)
        self.fb_saved = tk.Label(
            self.fb_row, text="", font=self.fonts["body"], bg=BG, fg=COLORS[OK]
        )
        self.btn_bad = self._flat_button("Bad", lambda: self.rate("bad"))
        self.btn_good = self._flat_button("Good", lambda: self.rate("good"))

        self.var.trace_add("write", self._on_var)
        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Escape>", self._on_escape)
        self.entry.bind("<Up>", lambda e: self._history(-1))
        self.entry.bind("<Down>", lambda e: self._history(1))
        self.entry.bind("<Tab>", lambda e: self._move_alt(1))
        self.entry.bind("<Shift-Tab>", lambda e: self._move_alt(-1))
        self.entry.bind("<ISO_Left_Tab>", lambda e: self._move_alt(-1))
        for n in range(1, 10):  # Alt+1..9; Tab reaches the rest
            self.entry.bind(f"<Alt-Key-{n}>", self._alt_binder(n - 1))
        self.entry.bind("<Delete>", self._on_delete)
        self.entry.bind("<Control-g>", lambda e: self._key_rate("good"))
        self.entry.bind("<Control-b>", lambda e: self._key_rate("bad"))
        self.entry.bind("<Key>", lambda e: self._activity(), add="+")
        self.root.bind("<Escape>", self._on_escape)
        self.root.bind("<Motion>", lambda e: self._activity())
        self.root.bind("<Enter>", lambda e: self._activity())
        self.render()

    def _alt_binder(self, index: int) -> Callable[[object], str]:
        def handler(_event: object) -> str:
            return self._pick(index)

        return handler

    # ---- widget factories
    def _text_box(self) -> tk.Text:
        box = tk.Text(
            self.frame, font=self.fonts["body"], bg=BG, fg=FG, height=1, width=1, wrap="word",
            relief="flat", borderwidth=0, highlightthickness=0, state="disabled",
            cursor="arrow", takefocus=0,
        )  # fmt: skip
        for level, color in COLORS.items():
            box.tag_configure(level, foreground=color)
        return box

    def _alt_row(self, index: int) -> dict[str, Any]:
        row = tk.Frame(self.alt_frame, bg=BG)
        font = self.fonts["body"]
        tag = tk.Label(row, text="", font=font, bg=BG, fg=COLORS[INFO], width=5, anchor="w")
        dot = tk.Label(row, text="", font=font, bg=BG, fg=COLORS[OK], width=1)
        label = tk.Label(row, text="", font=font, bg=BG, fg=FG, anchor="w")
        detail = tk.Label(row, text="", font=font, bg=BG, fg=COLORS[INFO], anchor="w")
        tag.pack(side="left")
        dot.pack(side="left")
        label.pack(side="left")
        detail.pack(side="left", padx=(8, 0))
        for widget in (row, tag, dot, label, detail):
            widget.bind("<Button-1>", self._alt_binder(index))
        return {"row": row, "tag": tag, "dot": dot, "label": label, "detail": detail}

    def _flat_button(self, text: str, command: Callable[[], None]) -> tk.Label:
        label = tk.Label(
            self.fb_row, text=text, font=self.fonts["body"], bg=BG, fg=COLORS[INFO], cursor="hand2"
        )
        label.bind("<Button-1>", lambda e: command())
        label.bind("<Enter>", lambda e: label.configure(fg=FG))
        label.bind("<Leave>", lambda e: label.configure(fg=COLORS[INFO]))
        return label

    # ---- cross-thread
    def post(self, fn: Callable[[], None]) -> None:
        wake = self._wake
        if wake is not None:
            self._queue.put(fn)
            try:
                wake[1].send(b"x")
            except OSError:
                pass  # wake-up already pending or sockets closed during shutdown
            return
        # Tk on Windows can schedule timers even on a withdrawn root.
        try:
            self.root.after(0, fn)
        except (tk.TclError, RuntimeError):
            pass  # the UI has already shut down

    def _drain(self, reader: socket.socket, _mask: int) -> None:
        reader.recv(4096)
        while True:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                return
            self.root.after(0, fn)

    # ---- rendering
    def render(self) -> PaletteView:
        view = self.model.view()
        self.ctx_left.configure(text=view.context, fg=COLORS.get(view.context_level, FG))
        self.ctx_right.configure(text=view.notice, fg=COLORS.get(view.notice_level, FG))
        if view.entry_text is not None:
            self._set_entry(view.entry_text)
        segments = view.preview or ([(view.hint, INFO)] if view.hint else [])
        self._fill(self.preview_box, segments, dim=view.preview_dim)
        self._fill(self.status_box, view.status)
        self.preview_box.pack_forget()
        self.alt_frame.pack_forget()
        self.status_box.pack_forget()
        self.fb_row.pack_forget()
        if segments:
            self.preview_box.pack(fill="x", pady=(8, 0))
        if view.alts:
            self.alt_frame.pack(fill="x", pady=(4, 0))
        for i, parts in enumerate(self.alt_rows):
            row = parts["row"]
            if i >= len(view.alts):
                row.pack_forget()
                continue
            alt = view.alts[i]
            bg = ENTRY_BG if alt.selected else BG
            row.configure(bg=bg)
            row.pack(fill="x")
            parts["tag"].configure(text=alt.kind, bg=bg)
            parts["dot"].configure(text="\u2022" if alt.chosen else "", bg=bg)
            parts["label"].configure(text=alt.label, bg=bg, fg=COLORS.get(alt.level, FG))
            detail = alt.detail + ("   remembered" if alt.remembered else "")
            parts["detail"].configure(text=detail, bg=bg)
        if view.status:
            self.status_box.pack(fill="x", pady=(8, 0))
        if view.feedback != "hidden":
            self.fb_row.pack(fill="x", pady=(2, 0))
            for w in (self.btn_good, self.btn_bad, self.fb_saved):
                w.pack_forget()
            if view.feedback == "buttons":
                self.btn_bad.pack(side="right", padx=(10, 0))
                self.btn_good.pack(side="right")
            else:
                self.fb_saved.configure(text=f"Saved: {view.feedback.split(':', 1)[1]}")
                self.fb_saved.pack(side="right")
        self._resize()
        return view

    def _fill(self, box: tk.Text, segments: list[tuple[str, str]], dim: bool = False) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        for i, (text, level) in enumerate(segments):
            if i and box is self.status_box:
                box.insert("end", "  ")
            box.insert("end", text, "info" if dim else level)
        chars = sum(len(t) for t, _ in segments)
        lines = max(1, -(-chars // CHARS_PER_LINE)) if segments else 1
        box.configure(height=min(lines, 3 if box is self.status_box else 2), state="disabled")

    def _resize(self) -> None:
        self.root.update_idletasks()
        self.root.geometry(f"{WIDTH}x{self.root.winfo_reqheight()}")

    def _set_entry(self, text: str) -> None:
        self._programmatic = True
        try:
            self.var.set(text)
            self.entry.icursor("end")
        finally:
            self._programmatic = False

    # test/inspection helpers
    def rendered_alts(self) -> list[tuple[str, str, str, bool]]:
        out = []
        for parts in self.alt_rows:
            if parts["row"].winfo_manager():
                out.append(
                    (
                        str(parts["tag"].cget("text")),
                        str(parts["label"].cget("text")),
                        str(parts["detail"].cget("text")),
                        str(parts["row"].cget("bg")) == ENTRY_BG,
                    )
                )
        return out

    def rendered_preview(self) -> str:
        return (
            str(self.preview_box.get("1.0", "end")).strip()
            if self.preview_box.winfo_manager()
            else ""
        )

    def rendered_status(self) -> str:
        return (
            str(self.status_box.get("1.0", "end")).strip()
            if self.status_box.winfo_manager()
            else ""
        )

    # ---- visibility
    def show(
        self,
        origin_label: str | None = None,
        notice: str | None = None,
        history: list[str] | None = None,
    ) -> None:
        self._cancel_hide()
        if self.shown and self.model.text and not self.model.status_segments:
            # Re-summoning a visible but unfocused draft should not clear it.
            if origin_label is not None:
                self.model.origin_label = origin_label
            self.render()
            self._present()
            return
        self.model.on_show(
            self.model.origin_label if origin_label is None else origin_label,
            self.model.notice if notice is None else notice,
            self.model.history if history is None else history,
        )
        self.render()
        self._present()

    def _present(self) -> None:
        self._cancel_focus()
        self.root.update_idletasks()
        height = self.root.winfo_reqheight()
        x = (self.root.winfo_screenwidth() - WIDTH) // 2
        y = self.root.winfo_screenheight() // 3 - height // 2
        self.root.geometry(f"{WIDTH}x{height}+{x}+{max(y, 0)}")
        self.shown = True
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self._round_corners()
        # Tk may not have mapped an override-redirect window yet. Try now and
        # once more after mapping, but only while the original foreground is unchanged.
        foreground = 0
        if sys.platform == "win32":
            try:
                from dex.adapters import winutil

                foreground = winutil.foreground_hwnd()
            except Exception:
                pass
        self._grab_focus()
        if sys.platform == "win32":
            self._focus_job = self.root.after(75, self._retry_focus, foreground)

    def _round_corners(self) -> None:
        if self._rounded or sys.platform != "win32":
            return
        self._rounded = True
        try:
            import ctypes

            from dex.adapters import winutil

            hwnd = winutil.tk_toplevel_hwnd(self.root.winfo_id())
            pref = ctypes.c_int(DWMWCP_ROUND)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
            )
        except Exception:
            pass

    def _grab_focus(self) -> None:
        if sys.platform == "win32":
            try:
                from dex.adapters import winutil

                winutil.focus_window(winutil.tk_toplevel_hwnd(self.root.winfo_id()))
            except Exception:
                pass
        self.root.focus_force()
        self.entry.focus_force()

    def _retry_focus(self, original_hwnd: int) -> None:
        self._focus_job = None
        if not self.shown or self.model.mode == "listening":
            return
        try:
            from dex.adapters import winutil

            foreground = winutil.foreground_hwnd()
            hwnd = winutil.tk_toplevel_hwnd(self.root.winfo_id())
            if foreground not in (0, original_hwnd, hwnd):
                return
            if foreground != hwnd or self.root.focus_get() != self.entry:
                self._grab_focus()
        except Exception:
            pass

    def _cancel_focus(self) -> None:
        if self._focus_job is not None:
            self.root.after_cancel(self._focus_job)
            self._focus_job = None

    def hide(self) -> None:
        self._cancel_focus()
        self._cancel_hide()
        self._cancel_debounce()
        self.shown = False
        self.root.withdraw()

    def hide_for_input(self) -> None:
        """Get out of the way so the target window can receive typed input."""
        self._hidden_for_input = True
        self.hide()

    def _cancel_hide(self) -> None:
        if self._hide_job is not None:
            self.root.after_cancel(self._hide_job)
            self._hide_job = None

    def _cancel_debounce(self) -> None:
        if self._debounce_job is not None:
            self.root.after_cancel(self._debounce_job)
            self._debounce_job = None

    def _arm_hide(self) -> None:
        self._cancel_hide()
        ms = self.model.should_autohide_ms()
        if ms is not None:
            self._hide_job = self.root.after(ms, self.hide)

    def _activity(self) -> None:
        self.model.on_activity()
        self._cancel_hide()

    # ---- input handlers
    def _on_var(self, *_args: object) -> None:
        if self._programmatic:
            return
        previous = self.model.text
        seq = self.model.on_text(self.var.get())
        self._cancel_hide()
        if self.model.mode == "idle" and is_paste_like(previous, self.model.text):
            self.on_paste(self.model.text)
        if self.model.mode == "review":
            self._cancel_debounce()
            self._debounce_job = self.root.after(DEBOUNCE_MS, self._recompile)
            return
        self.render()
        self._schedule_preview(seq)

    def _recompile(self) -> None:
        self._debounce_job = None
        self.render()

    def _on_delete(self, _event: object = None) -> str | None:
        if self.model.mode != "review":
            return None
        self.model.review_delete()
        self.render()
        return "break"

    def _schedule_preview(self, seq: int) -> None:
        self._cancel_debounce()
        if self.model.wants_preview():
            self._debounce_job = self.root.after(DEBOUNCE_MS, lambda: self._fire_preview(seq))

    def _fire_preview(self, seq: int) -> None:
        self._debounce_job = None
        if seq == self.model.seq and self.model.wants_preview():
            self.on_preview(self.model.text, seq)

    def on_preview_result(self, seq: int, preview: Preview) -> None:
        if self.model.on_preview(seq, preview):
            self.render()

    def _history(self, direction: int) -> str:
        seq = self.model.history_prev() if direction < 0 else self.model.history_next()
        if seq is not None:
            self.render()
            self._schedule_preview(seq)
        return "break"

    def _move_alt(self, delta: int) -> str:
        self.model.move_alt(delta)
        self.render()
        return "break"

    def _pick(self, index: int) -> str:
        self.model.pick_alt(index)
        self.render()
        return "break"

    def _on_enter(self, _event: object = None) -> str:
        req = self.model.submit()
        self._cancel_debounce()
        if isinstance(req, RunRequest):
            self._cancel_hide()
            self.render()
            self.on_run(req)
        elif isinstance(req, SaveWorkflowRequest):
            self.on_save_workflow(req.draft)
            self.model.on_saved(req.draft.name)
            self.render()
            self._arm_hide()
        elif isinstance(req, ResumeRequest):
            self.render()
            self.on_resume(req.token, req.index)
        elif isinstance(req, NoteRequest):
            if req.note and req.log_id:
                self.on_feedback(req.log_id, "bad", req.note)
            self.hide()
        return "break"

    def submit(self) -> None:
        self._on_enter(None)

    def _on_escape(self, _event: object = None) -> str:
        token = self.model.choose.choice.resume_token if self.model.choose else ""
        action = self.model.on_escape()
        if action == "stay":
            self.render()
            return "break"
        if action == "cancel_listen":
            self.on_cancel_listen()
        elif action == "abandon_choice":
            self.on_resume(token, -1)
        self.hide()
        return "break"

    def _key_rate(self, rating: str) -> str:
        self.rate(rating)
        return "break"

    def rate(self, rating: str) -> None:
        req: FeedbackRequest | None = self.model.rate(rating)
        if req is None:
            return
        self.on_feedback(req.log_id, req.rating, req.note)
        self.render()
        self._arm_hide()
        if req.rating == "bad":
            self.entry.focus_set()

    # ---- results from the daemon
    def show_review(self, draft: WorkflowDraft, existing_templates: set[str]) -> None:
        """Open the palette in review mode for a just-recorded workflow."""
        self._cancel_hide()
        self.model.start_review(draft, existing_templates)
        self.render()
        self._present()

    def show_result(self, result: RunResult) -> None:
        reshow = self._hidden_for_input
        self._hidden_for_input = False
        self.model.on_result(result)
        self.render()
        if reshow and not result.ok:
            self._present()  # input failed or needs attention: bring the result back
        if not reshow:
            self._arm_hide()

    def record_result(self, result: RunResult) -> None:
        """Remember a run shown elsewhere (the badge); the next summon offers to rate it."""
        self._hidden_for_input = False
        self.model.on_result(result)

    def show_error(self, message: str) -> None:
        self.model.on_error(message)
        self.render()

    def set_listening(self, on: bool) -> None:
        self.model.set_listening(on)
        self.render()

    def set_text(self, text: str) -> None:
        self._set_entry(text)
        seq = self.model.on_text(text)
        self.render()
        self._schedule_preview(seq)

    def get_text(self) -> str:
        return self.model.text

    def notice_text(self, text: str, level: str = INFO) -> None:
        self.show()
        self.model.status_segments = [(text, level)]
        self.model._showing_result = True
        self.render()

    def mainloop(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        self.root.quit()

    def destroy(self) -> None:
        if self._wake is not None and hasattr(self.root.tk, "deletefilehandler"):
            reader, writer = self._wake
            self.root.tk.deletefilehandler(reader)
            reader.close()
            writer.close()
            self._wake = None
        self._cancel_focus()
        self._cancel_hide()
        self._cancel_debounce()
        try:
            if self._owns_root:
                self.root.destroy()
            else:
                self.frame.destroy()
                for seq in ("<Escape>", "<Motion>", "<Enter>"):
                    self.root.unbind(seq)
        except tk.TclError:
            pass
