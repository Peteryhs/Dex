"""Tk command palette view. Thin: all state lives in `PaletteModel`; this renders `PaletteView`.

Imported only by the daemon's UI path (tkinter is not a startup cost).
"""

from __future__ import annotations

import queue
import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any

from dex.types import Preview, RunResult
from dex.ui import dismiss, theme
from dex.ui.format import INFO, OK, WARN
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

BG, FG, COLORS = theme.BG, theme.FG, theme.COLORS
WIDTH = 720  # design pixels at 100% scaling
FADE_STEPS = (0.55, 0.8, 0.92, 1.0)
PLACEHOLDER = "What should Dex do?"
WATCH_MS = 60
DEBOUNCE_MS = 60
BLUR_CHECK_MS = 100  # lets focus settle (only used where there is no Windows watcher)
CHARS_PER_LINE = 78
MAX_ALT_ROWS = 13  # 12 step rows plus a "+N more" row
DWMWA_BORDER_COLOR = 34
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
        if root is None:
            theme.enable_dpi_awareness()
        self.root = root or tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=BG)
        if sys.platform == "win32":  # set before first shown: changing it later hides the window
            self.root.attributes("-toolwindow", True)  # not in Alt+Tab
        self._queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._hide_job: str | None = None
        self._debounce_job: str | None = None
        self._fade_job: str | None = None
        self._blur_job: str | None = None
        self._watch_job: str | None = None
        self._programmatic = False
        self._hidden_for_input = False
        self._styled = False
        self.shown = False
        self.scale = theme.scale(self.root)
        self.width = self._px(WIDTH)
        family = theme.family(self.root)
        self.fonts: dict[str, Any] = {
            "brand": (family, 9, "bold"),
            "ctx": (family, 9),
            "key": (family, 8),
            "entry": (family, 18),
            "body": (family, 11),
        }

        self.frame = tk.Frame(self.root, bg=BG, highlightthickness=1)
        self.frame.configure(highlightbackground=theme.BORDER, highlightcolor=theme.BORDER)
        self.frame.pack(fill="both", expand=True)

        self.ctx_left = tk.Label(
            self.frame, text="", font=self.fonts["ctx"], bg=BG, fg=COLORS[INFO], anchor="w"
        )
        self.search = search = tk.Frame(self.frame, bg=theme.SURFACE)
        search.pack(fill="x")
        tk.Label(
            search, text="\u276f", font=self.fonts["entry"], bg=theme.SURFACE, fg=theme.ACCENT
        ).pack(side="left", padx=(self._px(18), self._px(12)))
        self.ctx_right = tk.Label(
            search, text="", font=self.fonts["ctx"], bg=theme.SURFACE, fg=COLORS[WARN]
        )
        self.ctx_right.pack(side="right", padx=(self._px(8), self._px(16)))
        self.var = tk.StringVar()
        _KEEPALIVE.append(self.var)
        self.entry = tk.Entry(
            search, textvariable=self.var, font=self.fonts["entry"], bg=theme.SURFACE, fg=FG,
            insertbackground=theme.ACCENT, insertwidth=self._px(2), relief="flat",
            borderwidth=0, highlightthickness=0, selectbackground=theme.SELECTED,
        )  # fmt: skip
        self.entry.pack(side="left", fill="x", expand=True, ipady=self._px(15))
        self.placeholder = tk.Label(
            self.entry, text=PLACEHOLDER, font=self.fonts["entry"], bg=theme.SURFACE,
            fg=theme.MUTED, borderwidth=0, padx=0, pady=0, cursor="xterm",
        )  # fmt: skip
        self.placeholder.bind("<Button-1>", lambda e: self.entry.focus_set())

        self.tail = tk.Frame(self.frame, bg=BG, height=self._px(10))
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
        self.root.bind("<<DexWake>>", self._drain)
        self.root.bind("<Escape>", self._on_escape)
        self.root.bind("<FocusOut>", self._on_focus_out)
        self.render()

    def _alt_binder(self, index: int) -> Callable[[object], str]:
        def handler(_event: object) -> str:
            return self._pick(index)

        return handler

    # ---- widget factories
    def _px(self, value: int) -> int:
        return round(value * self.scale)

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
        bar = tk.Frame(row, bg=BG, width=self._px(3))
        tag = tk.Label(
            row, text="", font=self.fonts["key"], bg=BG, fg=COLORS[INFO], width=7, anchor="w"
        )
        dot = tk.Label(row, text="", font=font, bg=BG, fg=theme.ACCENT, width=1)
        label = tk.Label(row, text="", font=font, bg=BG, fg=FG, anchor="w")
        detail = tk.Label(row, text="", font=self.fonts["ctx"], bg=BG, fg=COLORS[INFO], anchor="w")
        bar.pack(side="left", fill="y")
        tag.pack(side="left", padx=(self._px(10), 0), pady=self._px(6))
        dot.pack(side="left")
        label.pack(side="left", padx=(self._px(4), 0))
        detail.pack(side="left", padx=(self._px(10), 0))
        for widget in (row, bar, tag, dot, label, detail):
            widget.bind("<Button-1>", self._alt_binder(index))
        return {"row": row, "bar": bar, "tag": tag, "dot": dot, "label": label, "detail": detail}

    def _flat_button(self, text: str, command: Callable[[], None]) -> tk.Label:
        label = tk.Label(
            self.fb_row, text=text, font=self.fonts["ctx"], bg=theme.SURFACE, fg=COLORS[INFO],
            cursor="hand2", padx=self._px(10), pady=self._px(2),
        )  # fmt: skip
        label.bind("<Button-1>", lambda e: command())
        label.bind("<Enter>", lambda e: label.configure(fg=FG, bg=theme.SELECTED))
        label.bind("<Leave>", lambda e: label.configure(fg=COLORS[INFO], bg=theme.SURFACE))
        return label

    # ---- cross-thread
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

    # ---- rendering
    def render(self) -> PaletteView:
        view = self.model.view()
        self.ctx_left.configure(text=view.context, fg=COLORS.get(view.context_level, FG))
        self.ctx_right.configure(text=view.notice, fg=COLORS.get(view.notice_level, FG))
        self.ctx_left.pack_forget()
        if view.mode in ("review", "choose"):
            self.ctx_left.pack(
                fill="x", padx=self._px(20), pady=(self._px(8), 0), before=self.search
            )
        if view.entry_text is not None:
            self._set_entry(view.entry_text)
        segments = view.preview
        self._fill(self.preview_box, segments, dim=view.preview_dim)
        self._fill(self.status_box, view.status)
        self.preview_box.pack_forget()
        self.alt_frame.pack_forget()
        self.status_box.pack_forget()
        self.fb_row.pack_forget()
        if segments:
            self.preview_box.pack(fill="x", padx=self._px(20), pady=(self._px(12), 0))
        if view.alts:
            self.alt_frame.pack(fill="x", padx=self._px(14), pady=(self._px(10), 0))
        for i, parts in enumerate(self.alt_rows):
            row = parts["row"]
            if i >= len(view.alts):
                row.pack_forget()
                continue
            alt = view.alts[i]
            bg = theme.SELECTED if alt.selected else BG
            row.configure(bg=bg)
            row.pack(fill="x")
            parts["bar"].configure(bg=theme.ACCENT if alt.selected else BG)
            parts["tag"].configure(text=alt.kind, bg=bg)
            parts["dot"].configure(text="\u2022" if alt.chosen else "", bg=bg)
            parts["label"].configure(text=alt.label, bg=bg, fg=COLORS.get(alt.level, FG))
            detail = alt.detail + ("   remembered" if alt.remembered else "")
            parts["detail"].configure(text=detail, bg=bg)
        if view.status:
            self.status_box.pack(fill="x", padx=self._px(20), pady=(self._px(12), 0))
        if view.feedback != "hidden":
            self.fb_row.pack(fill="x", padx=self._px(20), pady=(self._px(8), 0))
            for w in (self.btn_good, self.btn_bad, self.fb_saved):
                w.pack_forget()
            if view.feedback == "buttons":
                self.btn_bad.pack(side="right", padx=(self._px(8), 0))
                self.btn_good.pack(side="right")
            else:
                self.fb_saved.configure(text=f"Saved: {view.feedback.split(':', 1)[1]}")
                self.fb_saved.pack(side="right")
        self.tail.pack_forget()
        if segments or view.alts or view.status or view.feedback != "hidden":
            self.tail.pack(side="bottom", fill="x")
        self._sync_placeholder()
        self._resize()
        return view

    def _sync_placeholder(self) -> None:
        if self.var.get():
            self.placeholder.place_forget()
        else:
            self.placeholder.place(x=self._px(4), rely=0.5, anchor="w")

    def _fill(self, box: tk.Text, segments: list[tuple[str, str]], dim: bool = False) -> None:
        box.configure(state="normal")
        box.delete("1.0", "end")
        for text, level in segments:
            box.insert("end", text, "info" if dim else level)
        chars = sum(len(t) for t, _ in segments)
        lines = max(1, -(-chars // CHARS_PER_LINE)) if segments else 1
        box.configure(height=min(lines, 3 if box is self.status_box else 2), state="disabled")

    def _resize(self) -> None:
        self.root.update_idletasks()
        self.root.geometry(f"{self.width}x{self.root.winfo_reqheight()}")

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
                        str(parts["row"].cget("bg")) == theme.SELECTED,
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
        self._hidden_for_input = False
        self.model.on_show(
            self.model.origin_label if origin_label is None else origin_label,
            self.model.notice if notice is None else notice,
            self.model.history if history is None else history,
        )
        self.render()
        self._present()

    def _present(self) -> None:
        self.root.update_idletasks()
        height = self.root.winfo_reqheight()
        left, top, area_w, area_h = theme.work_area(self.root)
        self.width = min(self._px(WIDTH), area_w - self._px(24))
        x = left + (area_w - self.width) // 2
        y = top + max(area_h // 3 - height // 2, 0)
        self.root.geometry(f"{self.width}x{height}+{x}+{y}")
        self.shown = True
        self._cancel_fade()
        self.root.attributes("-alpha", FADE_STEPS[0])
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self._style_window()
        self._grab_focus()
        self._start_watching()
        self._fade(1)

    def _fade(self, step: int) -> None:
        self._fade_job = None
        if step < len(FADE_STEPS):
            self.root.attributes("-alpha", FADE_STEPS[step])
            self._fade_job = self.root.after(16, lambda: self._fade(step + 1))

    def _cancel_fade(self) -> None:
        if self._fade_job is not None:
            self.root.after_cancel(self._fade_job)
            self._fade_job = None

    def _style_window(self) -> None:
        """Windows 11 rounded corners and matching border; older Windows ignores both."""
        if self._styled or sys.platform != "win32":
            return
        self._styled = True
        try:
            import ctypes

            from dex.adapters import winutil

            hwnd = winutil.tk_toplevel_hwnd(self.root.winfo_id())
            pref = ctypes.c_int(DWMWCP_ROUND)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ctypes.byref(pref), ctypes.sizeof(pref)
            )
            rgb = theme.BORDER.lstrip("#")
            border = ctypes.c_int(int(rgb[4:] + rgb[2:4] + rgb[:2], 16))  # COLORREF is BGR
            if not ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, DWMWA_BORDER_COLOR, ctypes.byref(border), ctypes.sizeof(border)
            ):
                self.frame.configure(highlightthickness=0)  # DWM draws it, following the curve
        except Exception:
            pass

    def _grab_focus(self) -> None:
        if sys.platform == "win32":
            try:
                from dex.adapters import winutil

                hwnd = winutil.tk_toplevel_hwnd(self.root.winfo_id())
                if not winutil.focus_window(hwnd):
                    winutil.force_focus(hwnd)
            except Exception:
                pass
        self.root.focus_force()
        self.entry.focus_force()

    def hide(self) -> None:
        self._cancel_hide()
        self._cancel_debounce()
        self._cancel_blur()
        self._stop_watching()
        self.shown = False
        self._cancel_fade()
        self.root.withdraw()

    def _on_focus_out(self, _event: object = None) -> None:
        self._cancel_blur()
        if self.shown and self._watch_job is None:
            self._blur_job = self.root.after(BLUR_CHECK_MS, self._hide_if_unfocused)

    def _hide_if_unfocused(self) -> None:
        """Close when the user moves to another window, like a launcher. State is kept, so a
        running command, choice or workflow review is still there on the next summon."""
        self._blur_job = None
        if self.shown and not self._has_focus():
            self._dismiss()

    def _start_watching(self) -> None:
        self._stop_watching()
        try:
            from dex.adapters import winutil

            if sys.platform != "win32":
                return
            watch = dismiss.watcher(winutil.tk_toplevel_hwnd(self.root.winfo_id()))
        except Exception:
            return
        if watch is not None:
            self._watch_job = self.root.after(WATCH_MS, lambda: self._watch(watch))

    def _watch(self, watch: dismiss.Watcher) -> None:
        self._watch_job = None
        if not self.shown:
            return
        if watch.should_close():
            self._dismiss()
        else:
            self._watch_job = self.root.after(WATCH_MS, lambda: self._watch(watch))

    def _stop_watching(self) -> None:
        if self._watch_job is not None:
            self.root.after_cancel(self._watch_job)
            self._watch_job = None

    def _dismiss(self) -> None:
        if self.model.mode == "running":
            self.hide_for_input()  # stays away on success, comes back if it needs attention
        else:
            self.hide()

    def _has_focus(self) -> bool:
        try:
            return self.root.focus_displayof() is not None
        except (KeyError, tk.TclError):
            return True

    def _cancel_blur(self) -> None:
        if self._blur_job is not None:
            self.root.after_cancel(self._blur_job)
            self._blur_job = None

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
        self._sync_placeholder()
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
        self._cancel_hide()
        self._cancel_debounce()
        self._cancel_blur()
        self._stop_watching()
        self._cancel_fade()
        try:
            if self._owns_root:
                self.root.destroy()
            else:
                self.frame.destroy()
                for seq in ("<<DexWake>>", "<Escape>", "<FocusOut>"):
                    self.root.unbind(seq)
        except tk.TclError:
            pass
