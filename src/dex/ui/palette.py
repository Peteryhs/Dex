"""Tk command palette view. Thin: all state lives in `PaletteModel`; this renders `PaletteView`.

Imported only by the daemon's UI path (tkinter is not a startup cost).
"""

from __future__ import annotations

import queue
import socket
import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any

from dex.storage.db import WorkflowRecord
from dex.types import Preview, RunResult
from dex.ui.appearance import colors_for, font_family
from dex.ui.format import INFO
from dex.ui.home import PAGE_SIZE, Home, icons
from dex.ui.palette_model import (
    MAX_STEP_ROWS,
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

DEBOUNCE_MS = 60
CHARS_PER_LINE = 78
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
        workflows: Callable[[], list[WorkflowRecord]] | None = None,
        voice_shortcut: Callable[[], str] = str,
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
        self.workflows = workflows or list
        self.voice_shortcut = voice_shortcut
        self.var = tk.StringVar(master=self.root)
        _KEEPALIVE.append(self.var)
        self.var.trace_add("write", self._on_var)
        self.root.bind("<Escape>", self._on_escape)
        self.root.bind("<Motion>", lambda e: self._activity())
        self.root.bind("<Enter>", lambda e: self._activity())
        self.scale = max(
            1.0, min(self.root.winfo_fpixels("1i") / 96, self.root.winfo_screenwidth() / 760)
        )
        self.width = min(round(720 * self.scale), self.root.winfo_screenwidth() - 24)
        family = font_family(self.root)
        self.fonts = {
            k: (family, -round(size * self.scale))
            for k, size in (("ctx", 12), ("entry", 21), ("label", 13), ("body", 14))
        }
        self.images = icons(self.root, self.scale)
        self.wave = self.images[-1].subsample(2)
        self.frame: tk.Frame
        self.colors: dict[str, str] = {}
        self._sync_theme()
        self.render()

    def _sync_theme(self) -> None:
        c = colors_for(self.root)
        if c == self.colors:
            return
        if self.colors:
            self.frame.destroy()
        self.colors = c
        bg, panel = c["bg"], c["panel"]
        pad = round(18 * self.scale)
        self.frame = tk.Frame(
            self.root,
            bg=bg,
            highlightthickness=1,
            highlightcolor=c["border"],
            highlightbackground=c["border"],
        )
        self.frame.pack(fill="both", expand=True)
        header = tk.Frame(self.frame, bg=panel, padx=pad, pady=round(15 * self.scale))
        header.pack(fill="x")
        tk.Label(header, image=self.images[0], bg=panel, bd=0).pack(side="left", padx=(0, 12))
        self.close = self._button(header, "Esc", self._on_escape)
        self.close.pack(side="right")
        self.voice_hint = tk.Label(
            header,
            image=self.wave,
            compound="left",
            font=self.fonts["ctx"],
            fg=c["muted"],
            bg=panel,
        )
        self.action = self._button(header, "", self._on_enter)
        self.action.configure(bg=c["selected"], fg=c["selected_fg"], padx=13)
        self.action.unbind("<Leave>")
        self.clear = self._button(header, "Clear", self._clear)
        self.entry = tk.Entry(
            header,
            textvariable=self.var,
            font=self.fonts["entry"],
            bg=panel,
            fg=c["fg"],
            insertbackground=c["accent"],
            selectbackground=c["selected"],
            selectforeground=c["selected_fg"],
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            width=1,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.placeholder = tk.Label(
            self.entry,
            font=self.fonts["entry"],
            fg=c["muted"],
            bg=panel,
            bd=0,
            cursor="xterm",
            padx=0,
        )
        self.placeholder.bind("<Button-1>", lambda e: self.entry.focus_set())
        tk.Frame(self.frame, bg=c["border"], height=1).pack(fill="x")
        self.main = tk.Frame(self.frame, bg=bg, padx=pad, pady=10)
        self.main.pack(fill="x")
        self.home = Home(
            self.main,
            c,
            self.fonts,
            self.images,
            self.scale,
            self._pick,
            self._resize,
            self.workflows,
        )
        self.preview_box = self._text_box()
        self.alt_frame = tk.Frame(self.main, bg=bg)
        self.alt_rows = [self._alt_row(i) for i in range(MAX_STEP_ROWS)]
        self.status_box = self._text_box()
        self.status_box.configure(tabs=(round(112 * self.scale),), spacing1=3, spacing3=3)
        self.edit_bar = tk.Frame(self.main, bg=bg)
        self.position = tk.Label(self.edit_bar, font=self.fonts["ctx"], fg=c["muted"], bg=bg)
        self.position.pack(side="left")
        for title, command in (
            ("Undo", self._undo_step),
            ("Remove", self._on_delete),
            ("Move down", lambda: self._move_step(1)),
            ("Move up", lambda: self._move_step(-1)),
        ):
            self._button(self.edit_bar, title, command).pack(side="right", padx=(4, 0))
        self.fb_row = tk.Frame(self.main, bg=bg)
        self.fb_saved = tk.Label(self.fb_row, font=self.fonts["body"], bg=bg, fg=c["ok"])
        self.btn_bad = self._button(self.fb_row, "Bad", lambda: self.rate("bad"))
        self.btn_good = self._button(self.fb_row, "Good", lambda: self.rate("good"))
        self.copy_btn = self._button(self.fb_row, "Copy result", self._copy)
        tk.Frame(self.frame, bg=c["border"], height=1).pack(fill="x")
        footer = tk.Frame(self.frame, bg=bg, padx=pad, pady=7)
        footer.pack(fill="x")
        self.ctx_left = tk.Label(footer, font=self.fonts["ctx"], bg=bg, anchor="w")
        self.ctx_right = tk.Label(footer, font=self.fonts["ctx"], bg=bg)
        self.ctx_right.pack(side="right", padx=(8, 0))
        self.ctx_left.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Escape>", self._on_escape)
        self.entry.bind("<Up>", lambda e: self._history(-1))
        self.entry.bind("<Down>", lambda e: self._history(1))
        self.entry.bind("<Tab>", lambda e: self._move_alt(1))
        self.entry.bind("<Shift-Tab>", lambda e: self._move_alt(-1))
        self.entry.bind("<ISO_Left_Tab>", lambda e: self._move_alt(-1))
        self.entry.bind("<Control-Tab>", lambda e: self._navigate(1))
        self.entry.bind("<Control-Shift-Tab>", lambda e: self._navigate(-1))
        self.entry.bind("<Control-ISO_Left_Tab>", lambda e: self._navigate(-1))
        self.entry.bind("<Prior>", lambda e: self._navigate(-1, page=True))
        self.entry.bind("<Next>", lambda e: self._navigate(1, page=True))
        self.entry.bind("<Control-Up>", lambda e: self._move_step(-1))
        self.entry.bind("<Control-Down>", lambda e: self._move_step(1))
        self.entry.bind("<Control-z>", lambda e: self._undo_step())
        self.entry.bind("<Control-l>", lambda e: self._clear())
        self.entry.bind("<Control-Shift-C>", lambda e: self._copy())
        for n in range(1, 10):
            self.entry.bind(f"<Alt-Key-{n}>", self._alt_binder(n - 1))
        self.entry.bind("<Delete>", self._on_delete)
        self.entry.bind("<Control-g>", lambda e: self._key_rate("good"))
        self.entry.bind("<Control-b>", lambda e: self._key_rate("bad"))
        self.entry.bind("<Key>", lambda e: self._activity(), add="+")

    def _button(self, parent: tk.Frame, text: str, command: Callable[[], object]) -> tk.Label:
        c = self.colors
        button = tk.Label(
            parent,
            text=text,
            font=self.fonts["label"],
            bg=parent.cget("bg"),
            fg=c["accent"],
            padx=8,
            pady=5,
            cursor="hand2",
            bd=0,
        )
        button.bind("<Button-1>", lambda e: command())
        button.bind("<Enter>", lambda e: button.configure(bg=c["selected"], fg=c["selected_fg"]))
        button.bind("<Leave>", lambda e: button.configure(bg=parent.cget("bg"), fg=c["accent"]))
        return button

    def _alt_binder(self, index: int) -> Callable[[object], str]:
        def handler(_event: object) -> str:
            return self._pick(index)

        return handler

    # ---- widget factories
    def _text_box(self) -> tk.Text:
        box = tk.Text(
            self.main,
            font=self.fonts["body"],
            bg=self.colors["bg"],
            fg=self.colors["fg"],
            height=1,
            width=1,
            wrap="word",
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            state="disabled",
            cursor="arrow",
            takefocus=0,
        )
        for level, color in self.colors.items():
            box.tag_configure(level, foreground=color)
        return box

    def _alt_row(self, index: int) -> dict[str, Any]:
        row = tk.Frame(self.alt_frame)
        font = self.fonts["body"]
        tag = tk.Label(row, text="", font=font, width=5, anchor="w")
        dot = tk.Label(row, text="", font=font, width=1)
        label = tk.Label(row, text="", font=font, anchor="w")
        detail = tk.Label(row, text="", font=font, anchor="w")
        tag.pack(side="left")
        dot.pack(side="left")
        label.pack(side="left")
        detail.pack(side="left", padx=(8, 0))
        for widget in (row, tag, dot, label, detail):
            widget.bind("<Button-1>", self._alt_binder(index))
        return {"row": row, "tag": tag, "dot": dot, "label": label, "detail": detail}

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
        c = self.colors
        idle = view.mode == "idle"
        home = idle and not self.model.text.strip() and not view.status
        self.ctx_left.configure(
            text="Desktop" if view.context == "no window" else view.context,
            fg=c[view.context_level],
        )
        shortcut = "Esc to close" if home else ("Ctrl+L to clear" if idle else "")
        if view.mode in ("review", "choose"):
            shortcut = view.hint
        self.ctx_right.configure(
            text=view.notice or shortcut,
            fg=c[view.notice_level] if view.notice and view.mode == "listening" else c["muted"],
        )
        if view.entry_text is not None:
            self._set_entry(view.entry_text)
        for widget in (self.action, self.clear, self.voice_hint):
            widget.pack_forget()
        if not self.var.get():
            prompt = {
                "note": "Add a note",
                "review": "Name this workflow",
                "listening": "Listening…",
                "choose": "Choose an option",
            }
            self.placeholder.configure(text=prompt.get(view.mode, "Ask Dex or type a command"))
            self.placeholder.place(x=2, rely=0.5, anchor="w")
        else:
            self.placeholder.place_forget()
        if home:
            voice_key = self.voice_shortcut()
            if voice_key:
                self.voice_hint.configure(text=f"  {voice_key}")
                self.voice_hint.pack(side="right", before=self.entry, padx=8)
            if self.home.history != self.model.history:
                self.home.history = self.model.history.copy()
                self.home.open(self.home.tab, resize=False)
        elif view.mode not in ("running", "listening"):
            labels = {
                "confirm": "Confirm",
                "note": "Save note",
                "choose": "Continue",
                "review": "Save",
            }
            if self.model.review and self.model.review.confirm_replace:
                labels["review"] = "Replace"
            if (self.model.text.strip() or not idle) and not self.model.needs_workflow_name():
                self.action.configure(text=labels.get(view.mode, "Run"))
                self.action.pack(side="right", before=self.entry, padx=4)
            if idle or view.mode == "confirm":
                self.clear.pack(side="right", before=self.entry)

        for w in (
            self.home,
            self.preview_box,
            self.alt_frame,
            self.status_box,
            self.edit_bar,
            self.fb_row,
            self.btn_good,
            self.btn_bad,
            self.fb_saved,
            self.copy_btn,
        ):
            w.pack_forget()
        if home:
            self.home.pack(fill="x", pady=(0, 4))
        if view.preview and (not view.status or view.mode == "review"):
            preview = view.preview
            if view.preview_dim:
                summary = "  ".join(t for t, _ in preview).replace("\n", "  ·  ")
                preview = [("Last run    " + summary, INFO)]
            self._fill(self.preview_box, preview, dim=view.preview_dim)
            self.preview_box.pack(fill="x", pady=(6 if home else 0, 2))
        if view.alts:
            self.alt_frame.pack(fill="x", pady=(4, 0))
        for i, parts in enumerate(self.alt_rows):
            row = parts["row"]
            if i >= len(view.alts):
                row.pack_forget()
                continue
            alt = view.alts[i]
            bg = c["selected" if alt.selected else "bg"]
            fg = c["selected_fg" if alt.selected else "fg"]
            detail_fg = fg if alt.selected else c["muted"]
            row.configure(bg=bg, cursor="hand2")
            row.pack(fill="x", ipady=2)
            parts["tag"].configure(text=alt.kind, bg=bg, fg=detail_fg)
            parts["dot"].configure(text="•" if alt.chosen else "", bg=bg, fg=fg)
            parts["label"].configure(
                text=alt.label, bg=bg, fg=fg if alt.selected else c.get(alt.level, fg)
            )
            detail = alt.detail + ("   remembered" if alt.remembered else "")
            parts["detail"].configure(text=detail, bg=bg, fg=detail_fg)
        review = self.model.review
        if view.mode == "review" and review:
            n = len(review.draft.steps)
            self.position.configure(text=f"Step {review.selected + 1} of {n}" if n else "No steps")
            self.edit_bar.pack(fill="x", pady=(8, 0))
        if view.status:
            self._fill(self.status_box, view.status)
            self.status_box.pack(fill="x", pady=3)
        if view.feedback != "hidden" or (idle and view.status):
            self.fb_row.pack(fill="x", pady=(4, 0))
            if idle and view.status:
                self.copy_btn.configure(text="Copy result")
                self.copy_btn.pack(side="left")
            if view.feedback == "buttons":
                self.btn_bad.pack(side="right", padx=(8, 0))
                self.btn_good.pack(side="right")
            elif view.feedback != "hidden":
                self.fb_saved.configure(text=f"Saved: {view.feedback.split(':', 1)[1]}")
                self.fb_saved.pack(side="right")
        self._resize()
        return view

    def _fill(self, box: tk.Text, segments: list[tuple[str, str]], dim: bool = False) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        for i, (text, level) in enumerate(segments):
            if i and box is self.status_box:
                box.insert("end", "\n")
            if level == "metrics" and not dim:
                for j, line in enumerate(text.splitlines()):
                    if j:
                        box.insert("end", "\n")
                    name, _, value = line.partition(" ")
                    box.insert("end", name[:1].upper() + name[1:] + "\t", "accent")
                    box.insert("end", value, "info" if "unavailable" in value else "text")
            else:
                box.insert("end", text, "info" if dim else level)
        lines = str(box.get("1.0", "end-1c")).split("\n")
        count = sum(max(1, -(-len(line) // CHARS_PER_LINE)) for line in lines)
        box.configure(height=min(count, 7 if box is self.status_box else 3), state="disabled")
        box.yview_moveto(0)

    def _resize(self) -> None:
        self.root.update_idletasks()
        self.root.geometry(f"{self.width}x{self.root.winfo_reqheight()}")

    def _set_entry(self, text: str) -> None:
        self._programmatic = True
        try:
            self.var.set(text)
            self.entry.selection_clear()
            self.entry.icursor("end")
            self.entry.xview_moveto(0)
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
                        str(parts["row"].cget("bg")) == self.colors["selected"],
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
        self._sync_theme()
        if self.shown and self.model.text and not self.model.status_segments:
            # Re-summoning a visible but unfocused draft should not clear it.
            if origin_label is not None:
                self.model.origin_label = origin_label
            self.render()
            self._present()
            return
        if self.home.tab != 0:
            self.home.open(0, resize=False)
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
        x = (self.root.winfo_screenwidth() - self.width) // 2
        y = self.root.winfo_screenheight() // 3 - height // 2
        self.root.geometry(f"{self.width}x{height}+{x}+{max(y, 0)}")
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
        if self.model.mode in ("review", "choose"):
            return self._move_alt(direction)
        seq = self.model.history_prev() if direction < 0 else self.model.history_next()
        if seq is not None:
            self.render()
            self._schedule_preview(seq)
        return "break"

    def _move_alt(self, delta: int) -> str:
        self.model.move_alt(delta)
        self.render()
        return "break"

    def _navigate(self, delta: int, page: bool = False) -> str:
        if self.home.winfo_manager():
            if page:
                self.home.change_page(delta)
            else:
                self.home.open(self.home.tab + delta)
        return "break"

    def _clear(self) -> str:
        if self.model.mode in ("idle", "confirm"):
            self._cancel_hide()
            self.set_text("")
            self.entry.focus_set()
        return "break"

    def _copy(self) -> str:
        if self.copy_btn.winfo_manager():
            self._activity()
            self.root.clipboard_clear()
            self.root.clipboard_append(self.rendered_status())
            self.copy_btn.configure(text="Copied")
        return "break"

    def _move_step(self, delta: int) -> str:
        if self.model.review_move(delta):
            self.render()
        return "break"

    def _undo_step(self) -> str:
        if self.model.review_undo():
            self.render()
        return "break"

    def _pick(self, index: int) -> str:
        if self.home.winfo_manager():
            pos = self.home.page * PAGE_SIZE + index
            if 0 <= index < PAGE_SIZE and pos < len(self.home.items):
                item = self.home.items[pos]
                self.set_text(item.command)
                self.entry.focus_set()
                if self.home.tab == 0:
                    self.submit()
                elif item.selection:
                    self.entry.selection_range(*item.selection)
                    self.entry.icursor(item.selection[1])
            return "break"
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
        elif self.model.mode == "review":
            self.render()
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
        self._sync_theme()
        self.model.start_review(draft, existing_templates)
        self.render()
        self._present()

    def show_result(self, result: RunResult) -> None:
        reshow = self._hidden_for_input
        self._hidden_for_input = False
        self.model.on_result(result)
        self.render()
        if self.model.mode == "idle" and self.shown:
            self.entry.selection_range(0, "end")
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
        self._cancel_hide()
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
