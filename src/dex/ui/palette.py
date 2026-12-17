"""Tk command palette view. Thin: all state lives in `PaletteModel`; this renders `PaletteView`.

Imported only by the daemon's UI path (tkinter is not a startup cost).
"""

from __future__ import annotations

import logging
import queue
import socket
import sys
import time
import tkinter as tk
from collections.abc import Callable
from typing import Any

from dex.storage.db import WorkflowRecord
from dex.types import Preview, RunResult
from dex.ui import dismiss, theme
from dex.ui.app_icons import AppIconCache
from dex.ui.format import FAIL, INFO, OK, WARN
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

BG, FG, COLORS = theme.BG, theme.FG, theme.COLORS
HOVER_ROW = "#162238"
WIDTH = 720  # design pixels at 100% scaling
PLACEHOLDER = "What should Dex do?"
WATCH_MS = 60
DEBOUNCE_MS = 60
BLUR_CHECK_MS = 100  # lets focus settle (only used where there is no Windows watcher)
ENTER_MS = 180
MORPH_MS = 150
EXIT_MS = 95
HOVER_MS = 90
ANIM_TICK_MS = 16
POST_MS = 40  # Windows: Tk-thread drain interval for cross-thread posts

log = logging.getLogger("dex.ui.palette")
CHARS_PER_LINE = 74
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


_ACTION_VERBS = (
    "force kill",
    "force-killed",
    "search the web for",
    "record workflow",
    "run workflow",
    "toggle mute",
    "open folder",
    "switch to",
    "sent to",
    "go to",
    "restarted",
    "focused",
    "opened",
    "closed",
    "clicked",
    "restart",
    "brightness",
    "volume",
    "unmute",
    "focus",
    "close",
    "check",
    "click",
    "press",
    "open",
    "kill",
    "type",
    "show",
    "tell",
    "snap",
    "lock",
    "mute",
)
_QUERY_VERBS = (
    "force kill",
    "switch to",
    "go to",
    "open",
    "focus",
    "close",
    "kill",
    "restart",
    "find",
    "reveal",
    "show",
    "run",
)


def _split_action_keyword(text: str) -> tuple[str, str]:
    """Return `(CapitalizedVerb, rest)` if `text` starts with a known Dex action verb."""
    low = text.lower()
    for phrase in _ACTION_VERBS:
        if low == phrase or low.startswith(phrase + " "):
            head = phrase[0].upper() + phrase[1:]
            return head, text[len(phrase) :]
    return "", text


def _query_keyword(utterance: str) -> str:
    """Extract the target search term from the user's input for row highlighting."""
    text = " ".join(utterance.strip().split())
    low = text.lower()
    for verb in _QUERY_VERBS:
        if low.startswith(verb + " "):
            return text[len(verb) + 1 :].strip()
    return text


def _split_highlight(label: str, keyword: str) -> tuple[str, str, str] | None:
    """Find the best case-insensitive match of `keyword` in `label` as `(pre, hit, post)`."""
    needle = keyword.strip()
    if len(needle) < 2:
        return None
    low_label = label.lower()
    idx = low_label.find(needle.lower())
    if idx >= 0:
        end = idx + len(needle)
        return label[:idx], label[idx:end], label[end:]
    tokens = sorted((t for t in needle.split() if len(t) >= 2), key=len, reverse=True)
    for tok in tokens:
        idx = low_label.find(tok.lower())
        if idx >= 0:
            end = idx + len(tok)
            return label[:idx], label[idx:end], label[end:]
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
        apps_lookup: Callable[[], list[tuple[str, str]]] | None = None,
    ) -> None:
        self.on_run = on_run
        self.on_feedback: FeedbackCallback = on_feedback or _ignore
        self.on_preview: PreviewCallback = on_preview or _ignore
        self.on_cancel_listen: Callable[[], None] = on_cancel_listen or _noop
        self.on_save_workflow: Callable[[WorkflowDraft], None] = on_save_workflow or _ignore
        self.on_resume: Callable[[str, int], None] = on_resume or _ignore
        self.on_paste: Callable[[str], None] = on_paste or _ignore
        self.model = PaletteModel()
        self.colors = COLORS
        self.workflows = workflows or list
        self.voice_shortcut = voice_shortcut
        self._owns_root = root is None
        if root is None:
            theme.enable_dpi_awareness()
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
        if sys.platform == "win32":  # set before first shown: changing it later hides the window
            self.root.attributes("-toolwindow", True)  # not in Alt+Tab
        self._wake: tuple[socket.socket, socket.socket] | None = None
        self._pump_job: str | None = None
        self._queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        if hasattr(self.root.tk, "createfilehandler"):
            # Unix Tcl builds may not marshal cross-thread Tk calls. Wake
            # the event loop through a readable descriptor, without polling.
            reader, writer = socket.socketpair()
            writer.setblocking(False)
            self._wake = reader, writer
            self.root.tk.createfilehandler(reader, tk.READABLE, self._drain)
        elif sys.platform == "win32":
            # Windows Tk has neither createfilehandler nor thread-safe calls. Posting
            # to a message-only window ran the Tk work inside DispatchMessage, i.e.
            # nested in Tcl's event dispatch, which clobbers _tkinter's tcl_tstate and
            # aborts the next Tcl callback (PyEval_RestoreThread, NULL thread state).
            # A Tk timer drains the queue on the Tk thread instead.
            self._pump_job = self.root.after(POST_MS, self._pump)
        self._hide_job: str | None = None
        self._focus_job: str | None = None
        self._debounce_job: str | None = None
        self._blur_job: str | None = None
        self._watch_job: str | None = None
        self._enter_job: str | None = None
        self._morph_job: str | None = None
        self._exit_job: str | None = None
        self._programmatic = False
        self._hidden_for_input = False
        self._styled = False
        self.shown = False
        self._current_x = 0
        self._current_y = 0
        self._current_h = 0
        self.scale = theme.scale(self.root)
        self.width = self._px(WIDTH)
        family = theme.family(self.root)
        mono = theme.mono_family(self.root)
        self.fonts: dict[str, Any] = {
            "brand": (family, 9, "bold"),
            "ctx": (family, 9),
            "key": (mono, 8),
            "mono": (mono, 10),
            "label": (family, 10),
            "entry": (theme.display_family(self.root), 17),
            "body": (family, 11),
            "body_semi": theme.font_semibold(self.root, 11),
        }
        self.icons = theme.load_icons(self.root, self.scale)
        self._app_icons = AppIconCache(
            apps_lookup or list, size=24 if self.scale >= 1.35 else 18
        )

        self.frame = tk.Frame(self.root, bg=BG, highlightthickness=1)
        self.frame.configure(highlightbackground=theme.BORDER, highlightcolor=theme.BORDER)
        self.frame.pack(fill="both", expand=True)

        self.ctx_left = tk.Label(
            self.frame, text="", font=self.fonts["ctx"], bg=BG, fg=COLORS[INFO], anchor="w"
        )
        self.search = search = tk.Frame(self.frame, bg=theme.SURFACE)
        search.pack(fill="x")
        if "dex" in self.icons:
            tk.Label(
                search, image=self.icons["dex"], bg=theme.SURFACE, bd=0
            ).pack(side="left", padx=(self._px(16), self._px(12)))
        else:
            tk.Label(
                search, text="\u276f", font=self.fonts["entry"], bg=theme.SURFACE, fg=theme.ACCENT
            ).pack(side="left", padx=(self._px(18), self._px(12)))
        self.ctx_right = tk.Label(
            search, text="", font=self.fonts["ctx"], bg=theme.SURFACE, fg=COLORS[WARN]
        )
        self.voice_hint_wrap = tk.Frame(
            search,
            bg=theme.BG,
            highlightthickness=1,
            highlightbackground=theme.BORDER_SUBTLE,
        )
        self.voice_hint = tk.Label(
            self.voice_hint_wrap,
            image=self.icons.get("voice_sm", ""),
            compound="left",
            font=self.fonts["key"],
            bg=theme.BG,
            fg=theme.MUTED,
            padx=self._px(8),
            pady=self._px(3),
        )
        self.voice_hint.pack()
        self.var = tk.StringVar(master=self.root)
        _KEEPALIVE.append(self.var)
        self.entry = tk.Entry(
            search, textvariable=self.var, font=self.fonts["entry"], bg=theme.SURFACE, fg=FG,
            insertbackground=theme.ACCENT, insertwidth=self._px(2), relief="flat",
            borderwidth=0, highlightthickness=0, selectbackground=theme.SELECTED, width=1,
        )  # fmt: skip
        self.entry.pack(
            side="left", fill="x", expand=True, ipady=self._px(14), padx=(0, self._px(8))
        )
        self.placeholder = tk.Label(
            self.entry, text=PLACEHOLDER, font=self.fonts["entry"], bg=theme.SURFACE,
            fg=theme.MUTED, borderwidth=0, padx=0, pady=0, cursor="xterm",
        )  # fmt: skip
        self.placeholder.bind("<Button-1>", lambda e: self.entry.focus_set())

        self.divider = tk.Frame(self.frame, bg=theme.BORDER_SUBTLE, height=1)
        self.tail = tk.Frame(self.frame, bg=BG, height=self._px(12))

        self.preview_wrap = tk.Frame(self.frame, bg=BG)
        self.preview_icon = tk.Label(self.preview_wrap, bg=BG, bd=0)
        self.preview_icon.pack(side="left", anchor="center", padx=(0, self._px(10)))
        self.preview_badge = tk.Label(
            self.preview_wrap,
            text="Last run",
            font=self.fonts["key"],
            bg=theme.CARD,
            fg=theme.MUTED,
        )
        self.preview_box = self._text_box(self.preview_wrap, BG)
        self.preview_box.pack(side="left", anchor="center", fill="x", expand=True)

        self.alt_frame = tk.Frame(self.frame, bg=BG)
        self.alt_rows: list[dict[str, Any]] = [self._alt_row(i) for i in range(MAX_STEP_ROWS)]

        self.status_card = tk.Frame(
            self.frame,
            bg=theme.CARD,
            highlightthickness=1,
            highlightbackground=theme.BORDER_SUBTLE,
        )
        self.status_icon = tk.Label(self.status_card, bg=theme.CARD, bd=0)
        self.status_icon.pack(
            side="left", anchor="center", padx=(self._px(14), self._px(10)), pady=self._px(11)
        )
        self.status_box = self._text_box(self.status_card, theme.CARD)
        self.status_box.configure(tabs=(self._px(104),))
        self.status_box.pack(
            side="left", anchor="center", fill="x", expand=True,
            padx=(0, self._px(14)), pady=self._px(11),
        )

        self.edit_bar = tk.Frame(self.frame, bg=BG)
        self.position = tk.Label(self.edit_bar, font=self.fonts["ctx"], fg=theme.MUTED, bg=BG)
        self.position.pack(side="left")
        self.action = self._flat_button(self.edit_bar, "Save", self._on_enter)
        self.action.configure(bg=theme.SELECTED, fg=FG)
        self.action.pack(side="right", padx=(self._px(6), 0))
        for title, command in (
            ("Undo", self._undo_step),
            ("Remove", self._on_delete),
            ("Move down", lambda: self._move_step(1)),
            ("Move up", lambda: self._move_step(-1)),
        ):
            self._flat_button(self.edit_bar, title, command).pack(
                side="right", padx=(self._px(4), 0)
            )

        self.fb_row = tk.Frame(self.frame, bg=BG)
        self.copy_btn = self._flat_button(
            self.fb_row, " Copy result", self._copy, icon_key="copy_sm"
        )
        self.btn_good = self._flat_button(
            self.fb_row, " Good", lambda: self.rate("good"), icon_key="thumb_up_sm"
        )
        self.btn_bad = self._flat_button(
            self.fb_row, " Bad", lambda: self.rate("bad"), icon_key="thumb_down_sm"
        )
        self.fb_saved = tk.Label(
            self.fb_row, text="", font=self.fonts["body_semi"], bg=BG, fg=COLORS[OK]
        )

        self.var.trace_add("write", self._on_var)
        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Escape>", self._on_escape)
        self.entry.bind("<Up>", lambda e: self._history(-1))
        self.entry.bind("<Down>", lambda e: self._history(1))
        self.entry.bind("<Tab>", lambda e: self._move_alt(1))
        self.entry.bind("<Shift-Tab>", lambda e: self._move_alt(-1))
        self.entry.bind("<ISO_Left_Tab>", lambda e: self._move_alt(-1))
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
        self.root.bind("<<DexWake>>", self._drain_wake)
        self.root.bind("<Escape>", self._on_escape)
        self.root.bind("<FocusOut>", self._on_focus_out)
        self.render()

    def _alt_binder(self, index: int) -> Callable[[object], str]:
        def handler(_event: object) -> str:
            self._pick(index)
            return "break"

        return handler

    def _alt_double_binder(self, index: int) -> Callable[[object], str]:
        def handler(_event: object) -> str:
            self._pick(index)
            self._on_enter()
            return "break"

        return handler

    # ---- widget factories
    def _px(self, value: int) -> int:
        return round(value * self.scale)

    def _text_box(self, parent: tk.Frame, bg: str) -> tk.Text:
        box = tk.Text(
            parent, font=self.fonts["body"], bg=bg, fg=FG, height=1, width=1, wrap="word",
            relief="flat", borderwidth=0, highlightthickness=0, padx=0, pady=0,
            state="disabled", cursor="arrow", takefocus=0,
        )  # fmt: skip
        for level, color in COLORS.items():
            box.tag_configure(level, foreground=color)
        box.tag_configure("semi_ok", foreground=COLORS[OK], font=self.fonts["body_semi"])
        box.tag_configure("semi_fail", foreground=COLORS[FAIL], font=self.fonts["body_semi"])
        box.tag_configure("semi_warn", foreground=COLORS[WARN], font=self.fonts["body_semi"])
        box.tag_configure("semi_text", foreground=FG, font=self.fonts["body_semi"])
        box.tag_configure("semi_accent", foreground=theme.ACCENT, font=self.fonts["body_semi"])
        box.tag_configure("metric_val", foreground=FG, font=self.fonts["mono"])
        box.tag_configure("metric_muted", foreground=theme.MUTED, font=self.fonts["mono"])
        return box

    def _icon_for_command(self, text: str, kind: str = "") -> str:
        low = text.lower()
        if any(k in low for k in ("storage", "gib free", "gb free", "disk")):
            return "storage_sm"
        if any(k in low for k in ("volume", "mute", "unmute", "muted")):
            return "volume_sm"
        if any(k in low for k in ("brightness", "brighter", "dimmer")):
            return "brightness_sm"
        if any(k in low for k in ("battery", "plugged")):
            return "battery_sm"
        if any(k in low for k in ("memory", "ram ", "cpu")):
            return "memory_sm"
        if "uptime" in low:
            return "clock_sm"
        if "system status" in low or "system_status" in low:
            return "system_sm"
        if kind in (
            "app_open", "app_focus", "proc_close", "proc_kill", "proc_restart",
            "agent_open", "agent_focus", "agent_send",
        ):
            return "app_sm"
        if kind in ("url_open", "page_goto", "page_click"):
            return "site_sm"
        if kind in ("file_open", "file_reveal", "folder_open"):
            return "file_sm"
        for verb in ("opened ", "focused ", "closed ", "restarted ", "force-killed ", "sent to "):
            if verb in low:
                rest = low.split(verb, 1)[1].split()[0] if low.split(verb, 1)[1].strip() else ""
                return "site_sm" if "." in rest else "app_sm"
        return ""

    def _resolve_icon(
        self, text: str, kind: str = "", default_key: str = ""
    ) -> tk.PhotoImage | str:
        low = text.lower()
        target = ""
        for verb in (
            "open ",
            "focus ",
            "opened ",
            "focused ",
            "close ",
            "closed ",
            "kill ",
            "force-killed ",
            "restart ",
            "restarted ",
            "tell ",
            "sent to ",
            "switch to ",
        ):
            idx = low.find(verb)
            if idx >= 0:
                tail = text[idx + len(verb) :].strip()
                # Strip trailing `[Context]` or `: "..."` if present.
                target = tail.split(" [", 1)[0].split(":", 1)[0].strip()
                break
        if target and "." not in target.split()[0] and kind not in ("url_open", "page_goto"):
            photo = self._app_icons.get(self.root, target)
            if photo is not None:
                return photo
        key = self._icon_for_command(text, kind) or default_key
        return self.icons.get(key, "")

    def _alt_row(self, index: int) -> dict[str, Any]:
        row = tk.Frame(self.alt_frame, bg=BG, cursor="hand2")
        font = self.fonts["body"]
        bar = tk.Frame(row, bg=BG, width=self._px(3), cursor="hand2")
        icon = tk.Label(row, bg=BG, bd=0, cursor="hand2")
        tag = tk.Label(
            row, text="", font=self.fonts["key"], bg=BG, fg=COLORS[INFO],
            width=7, anchor="w", cursor="hand2",
        )
        dot = tk.Label(row, text="", font=font, bg=BG, fg=theme.ACCENT, width=1, cursor="hand2")
        label_wrap = tk.Frame(row, bg=BG, cursor="hand2")
        label = tk.Label(
            label_wrap, text="", font=font, bg=BG, fg=FG, anchor="w",
            padx=0, pady=0, bd=0, cursor="hand2",
        )
        label_pre = tk.Label(
            label_wrap, text="", font=font, bg=BG, fg=FG, padx=0, pady=0, bd=0, cursor="hand2"
        )
        label_hit = tk.Label(
            label_wrap, text="", font=self.fonts["body_semi"], bg=BG, fg=theme.ACCENT,
            padx=0, pady=0, bd=0, cursor="hand2",
        )
        label_post = tk.Label(
            label_wrap, text="", font=font, bg=BG, fg=FG, padx=0, pady=0, bd=0, cursor="hand2"
        )
        detail = tk.Label(
            row, text="", font=self.fonts["ctx"], bg=BG, fg=COLORS[INFO], anchor="w", cursor="hand2"
        )
        hint = tk.Label(
            row, text="", font=self.fonts["key"], bg=BG, fg=theme.MUTED, anchor="e", cursor="hand2"
        )
        bar.pack(side="left", fill="y")
        icon.pack(side="left", padx=(self._px(10), 0))
        tag.pack(side="left", padx=(self._px(6), 0), pady=self._px(7))
        dot.pack(side="left")
        label_wrap.pack(side="left", padx=(self._px(4), 0))
        label.pack(side="left")
        detail.pack(side="left", padx=(self._px(10), 0))
        hint.pack(side="right", padx=(self._px(8), self._px(14)))
        parts: dict[str, Any] = {
            "row": row, "bar": bar, "icon": icon, "tag": tag, "dot": dot,
            "label_wrap": label_wrap, "label": label,
            "label_pre": label_pre, "label_hit": label_hit, "label_post": label_post,
            "detail": detail, "hint": hint, "selected": False,
        }
        widgets = (
            row, bar, icon, tag, dot, label_wrap,
            label, label_pre, label_hit, label_post, detail, hint,
        )

        def set_hover(active: bool) -> None:
            if parts["selected"]:
                return
            c = HOVER_ROW if active else BG
            for w in widgets:
                w.configure(bg=c)

        for widget in widgets:
            widget.bind("<Button-1>", self._alt_binder(index))
            widget.bind("<Double-Button-1>", self._alt_double_binder(index))
            widget.bind("<Enter>", lambda _e: set_hover(True))
            widget.bind("<Leave>", lambda _e: set_hover(False))
        return parts

    def _flat_button(
        self,
        parent: tk.Frame,
        text: str,
        command: Callable[[], object],
        base_bg: str = theme.SURFACE,
        hover_bg: str = theme.SELECTED,
        icon_key: str | None = None,
    ) -> tk.Label:
        icon = self.icons.get(icon_key, "") if icon_key else ""
        label = tk.Label(
            parent,
            text=text,
            image=icon,
            compound="left",
            font=self.fonts["label"],
            bg=base_bg,
            fg=COLORS[INFO],
            cursor="hand2",
            padx=self._px(10),
            pady=self._px(4),
            highlightthickness=1,
            highlightbackground=theme.BORDER_SUBTLE,
        )
        hover_job: list[str | None] = [None]
        hovered = [False]

        def animate_hover(target_in: bool) -> None:
            if hovered[0] == target_in:
                return
            hovered[0] = target_in
            if hover_job[0] is not None:
                try:
                    label.after_cancel(hover_job[0])
                except tk.TclError:
                    pass
                hover_job[0] = None
            start_bg = str(label.cget("bg"))
            end_bg = hover_bg if target_in else base_bg
            label.configure(
                fg=FG if target_in else COLORS[INFO],
                highlightbackground=theme.BORDER if target_in else theme.BORDER_SUBTLE,
            )
            if not self._owns_root:
                label.configure(bg=end_bg)
                return
            t0 = time.monotonic()

            def step() -> None:
                hover_job[0] = None
                frac = min(1.0, (time.monotonic() - t0) / (HOVER_MS / 1000.0))
                eased = theme.emphasized_decelerate(frac)
                try:
                    label.configure(bg=theme.lerp_color(start_bg, end_bg, eased))
                    if frac < 1.0:
                        hover_job[0] = label.after(ANIM_TICK_MS, step)
                except tk.TclError:
                    pass

            step()

        label.bind("<Button-1>", lambda e: command())
        label.bind("<Enter>", lambda e: animate_hover(True))
        label.bind("<Leave>", lambda e: animate_hover(False))
        return label

    # ---- cross-thread
    def post(self, fn: Callable[[], None]) -> None:
        self._queue.put(fn)
        if self._pump_job is not None:
            return  # the Tk-thread pump picks it up within POST_MS
        wake = self._wake
        if wake is not None:
            try:
                wake[1].send(b"x")
            except OSError:
                pass
            return
        try:
            self.root.event_generate("<<DexWake>>", when="tail")
        except tk.TclError:
            pass

    def _pump(self) -> None:
        """Drain cross-thread posts on the Tk thread (Windows timer)."""
        self._pump_job = None
        self._drain_wake()
        try:
            self._pump_job = self.root.after(POST_MS, self._pump)
        except tk.TclError:
            pass

    def _drain(self, reader: socket.socket, _mask: int) -> None:
        reader.recv(4096)
        self._drain_wake()

    def _drain_wake(self, _event: object = None) -> None:
        while True:
            try:
                fn = self._queue.get_nowait()
            except queue.Empty:
                return
            fn()

    # ---- rendering
    def render(self) -> PaletteView:
        view = self.model.view()
        idle = view.mode == "idle"
        empty = not self.model.text.strip()
        self.ctx_left.configure(text=view.context, fg=COLORS.get(view.context_level, FG))
        self.ctx_right.configure(text=view.notice, fg=COLORS.get(view.notice_level, FG))
        self.ctx_left.pack_forget()
        if view.mode in ("review", "choose"):
            self.ctx_left.pack(
                fill="x", padx=self._px(20), pady=(self._px(8), 0), before=self.search
            )
        if view.entry_text is not None:
            self._set_entry(view.entry_text)

        self.ctx_right.pack_forget()
        self.voice_hint_wrap.pack_forget()
        if view.notice:
            self.ctx_right.pack(
                side="right", padx=(self._px(8), self._px(18)), before=self.entry
            )
        elif idle and empty and not view.status:
            voice_key = self.voice_shortcut()
            if voice_key:
                self.voice_hint.configure(text=f" {voice_key}")
                self.voice_hint_wrap.pack(
                    side="right",
                    padx=(self._px(8), self._px(16)),
                    pady=self._px(10),
                    before=self.entry,
                )

        segments = view.preview if (not view.status or view.mode == "review") else []
        preview_steps = (
            self.model.preview.steps
            if (self.model.preview and self.model.preview_text == self.model.text)
            else []
        )
        if (
            not view.preview_dim
            and preview_steps
            and preview_steps[0].kind in ("agent_open", "agent_focus")
            and len(segments) == 1
        ):
            verb, sep, rest = segments[0][0].partition(" ")
            if sep and rest and rest[0].islower():
                segments = [(f"{verb} {rest[0].upper() + rest[1:]}", segments[0][1])]
        p_lines = self._fill(self.preview_box, segments, dim=view.preview_dim)
        self._fill_status(view.status)

        for w in (
            self.divider,
            self.preview_wrap,
            self.alt_frame,
            self.edit_bar,
            self.status_card,
            self.fb_row,
            self.tail,
        ):
            w.pack_forget()
        for btn in (self.copy_btn, self.btn_good, self.btn_bad, self.fb_saved, self.preview_badge):
            btn.pack_forget()

        has_body = bool(
            segments or view.alts or view.status
            or view.feedback != "hidden" or view.mode == "review"
        )
        if has_body:
            self.divider.pack(fill="x")

        if segments:
            if view.preview_dim:
                first = segments[0][0]
                if first.startswith("\u2717 "):
                    p_icon: tk.PhotoImage | str = self.icons.get("fail_sm", "")
                elif first.startswith("! "):
                    p_icon = self.icons.get("warn_sm", "")
                else:
                    p_icon = self._resolve_icon(first, default_key="ok_sm")
                p_bg = theme.CARD
                self.preview_wrap.configure(
                    bg=p_bg,
                    highlightthickness=1,
                    highlightbackground=theme.BORDER_SUBTLE,
                    padx=self._px(14),
                    pady=self._px(10),
                )
                self.preview_badge.pack(
                    side="right", anchor="center", padx=(self._px(10), 0), before=self.preview_box
                )
            else:
                step_kind = preview_steps[0].kind if preview_steps else ""
                step_text = preview_steps[0].text if preview_steps else segments[0][0]
                p_icon = self._resolve_icon(step_text, step_kind, "info_sm")
                p_bg = BG
                self.preview_wrap.configure(bg=p_bg, highlightthickness=0, padx=0, pady=0)
            if p_lines <= 1:
                self.preview_icon.pack_configure(anchor="center", pady=0)
                self.preview_box.pack_configure(anchor="center")
            else:
                self.preview_icon.pack_configure(anchor="n", pady=(self._px(3), 0))
                self.preview_box.pack_configure(anchor="n")
            self.preview_icon.configure(image=p_icon, bg=p_bg)
            self.preview_box.configure(bg=p_bg)
            self.preview_wrap.pack(fill="x", padx=self._px(16), pady=(self._px(12), 0))

        raw_alts = self.model._alts() if view.mode == "idle" else []
        keyword = _query_keyword(self.model.text) if view.mode == "idle" else ""
        if view.alts:
            self.alt_frame.pack(fill="x", padx=self._px(14), pady=(self._px(10), 0))
        for i, parts in enumerate(self.alt_rows):
            row = parts["row"]
            if i >= len(view.alts):
                row.pack_forget()
                continue
            alt = view.alts[i]
            raw_val = raw_alts[i].value if i < len(raw_alts) else alt.label
            bg = theme.SELECTED if alt.selected else BG
            parts["selected"] = alt.selected
            row.configure(bg=bg)
            row.pack(fill="x")
            parts["bar"].configure(bg=theme.ACCENT if alt.selected else BG)
            alt_icon: tk.PhotoImage | str = self.icons.get(f"{alt.kind}_sm", "")
            if alt.kind == "app":
                alt_icon = (
                    self._app_icons.get(self.root, alt.label or raw_val)
                    or self._app_icons.get(self.root, raw_val)
                    or alt_icon
                )
            elif alt.kind == "file":
                alt_icon = self._app_icons.get_for_file(self.root, raw_val) or alt_icon
            parts["icon"].configure(image=alt_icon, bg=bg)
            parts["tag"].configure(text=alt.kind, bg=bg)
            parts["dot"].configure(text="\u2022" if alt.chosen else "", bg=bg)
            parts["label_wrap"].configure(bg=bg)
            label_fg = COLORS.get(alt.level, FG)
            label_font = self.fonts["body_semi" if alt.selected else "body"]
            parts["label"].configure(text=alt.label, bg=bg, fg=label_fg, font=label_font)
            for lw in (parts["label"], parts["label_pre"], parts["label_hit"], parts["label_post"]):
                lw.pack_forget()
            split = _split_highlight(alt.label, keyword) if view.mode == "idle" else None
            if split is not None:
                pre, hit, post = split
                if pre:
                    parts["label_pre"].configure(text=pre, bg=bg, fg=label_fg, font=label_font)
                    parts["label_pre"].pack(side="left")
                parts["label_hit"].configure(text=hit, bg=bg, fg=theme.ACCENT)
                parts["label_hit"].pack(side="left")
                if post:
                    parts["label_post"].configure(text=post, bg=bg, fg=label_fg, font=label_font)
                    parts["label_post"].pack(side="left")
            else:
                parts["label"].pack(side="left")
            detail = alt.detail + ("   remembered" if alt.remembered else "")
            parts["detail"].configure(text=detail, bg=bg)
            if view.mode == "review":
                hint_txt, hint_fg = "", theme.MUTED
            elif alt.selected:
                hint_txt, hint_fg = "\u21b5", theme.ACCENT
            elif i < 9:
                hint_txt, hint_fg = f"Alt+{i + 1}", theme.MUTED
            else:
                hint_txt, hint_fg = "", theme.MUTED
            parts["hint"].configure(text=hint_txt, fg=hint_fg, bg=bg)

        review = self.model.review
        if view.mode == "review" and review:
            n = len(review.draft.steps)
            self.position.configure(text=f"Step {review.selected + 1} of {n}" if n else "No steps")
            self.action.configure(text="Replace" if review.confirm_replace else "Save")
            self.edit_bar.pack(fill="x", padx=self._px(18), pady=(self._px(10), 0))

        if view.status:
            self.status_card.pack(fill="x", padx=self._px(16), pady=(self._px(12), 0))

        if view.feedback != "hidden" or (idle and view.status):
            self.fb_row.pack(fill="x", padx=self._px(16), pady=(self._px(10), 0))
            if idle and view.status:
                self.copy_btn.configure(
                    text=" Copy result",
                    image=self.icons.get("copy_sm", ""),
                    fg=COLORS[INFO],
                )
                self.copy_btn.pack(side="left")
            if view.feedback == "buttons":
                self.btn_bad.pack(side="right", padx=(self._px(8), 0))
                self.btn_good.pack(side="right")
            elif view.feedback != "hidden":
                self.fb_saved.configure(text=f"Saved: {view.feedback.split(':', 1)[1]}")
                self.fb_saved.pack(side="right")

        if has_body:
            self.tail.pack(side="bottom", fill="x")
        self._sync_placeholder(view.mode)
        self._resize()
        return view

    def _sync_placeholder(self, mode: str | None = None) -> None:
        if self.var.get():
            self.placeholder.place_forget()
        else:
            prompts = {
                "note": "Add a note",
                "review": "Name this workflow",
                "listening": "Listening\u2026",
                "choose": "Choose an option",
            }
            text = prompts.get(mode or self.model.mode, PLACEHOLDER)
            self.placeholder.configure(text=text)
            self.placeholder.place(x=self._px(4), rely=0.5, anchor="w")

    def _fill(self, box: tk.Text, segments: list[tuple[str, str]], dim: bool = False) -> int:
        box.configure(state="normal")
        box.delete("1.0", "end")
        for i, (text, level) in enumerate(segments):
            strip_prefix = dim and i == 0 and text.startswith(("\u2713 ", "\u2717 ", "! "))
            clean = text[2:] if strip_prefix else text
            is_action = i == 0 and (dim or level == "text") and not clean.startswith("template:")
            verb, rest = _split_action_keyword(clean) if is_action else ("", clean)
            if verb:
                box.insert("end", verb, "semi_accent")
                box.insert("end", rest, "semi_text" if dim else "text")
            elif dim and i == 0 and text.startswith(("\u2713 ", "\u2717 ", "! ")):
                box.insert("end", clean, "semi_text")
            else:
                box.insert("end", text, "info" if dim else level)
        lines = str(box.get("1.0", "end-1c")).split("\n")
        count = sum(max(1, -(-len(line) // CHARS_PER_LINE)) for line in lines)
        h = min(count, 3)
        box.configure(height=h, state="disabled")
        box.yview_moveto(0)
        return h

    def _fill_status(self, segments: list[tuple[str, str]]) -> None:
        box = self.status_box
        box.configure(state="normal")
        box.delete("1.0", "end")
        if not segments:
            box.configure(height=1, state="disabled")
            return

        levels = [lvl for _, lvl in segments]
        combined = " ".join(t for t, _ in segments)
        if "metrics" in levels:
            status_icon: tk.PhotoImage | str = self.icons.get("system_sm", "")
        elif FAIL in levels:
            status_icon = self.icons.get("fail_sm", "")
        elif WARN in levels:
            status_icon = self.icons.get("warn_sm", "")
        elif OK in levels:
            status_icon = self._resolve_icon(f"{self.model.text} {combined}", default_key="ok_sm")
        else:
            status_icon = self.icons.get("info_sm", "")

        self.status_icon.configure(image=status_icon)

        for i, (text, level) in enumerate(segments):
            if i:
                box.insert("end", "\n")
            if level == "metrics":
                for j, line in enumerate(text.splitlines()):
                    if j:
                        box.insert("end", "\n")
                    name, _, value = line.partition(" ")
                    label = "CPU" if name.lower() == "cpu" else name[:1].upper() + name[1:]
                    box.insert("end", label + "\t", "semi_accent")
                    val_tag = "metric_muted" if "unavailable" in value else "metric_val"
                    box.insert("end", value, val_tag)
            else:
                display = (
                    "Running\u2026"
                    if (self.model.mode == "running" and text == "\u2026")
                    else text
                )
                if i == 0 and display.startswith(("\u2713 ", "\u2717 ", "! ")):
                    display = display[2:]
                verb, rest = (
                    _split_action_keyword(display)
                    if (i == 0 and level == OK)
                    else ("", display)
                )
                if verb:
                    box.insert("end", verb, "semi_accent")
                    box.insert("end", rest, "semi_text")
                else:
                    tag = {
                        OK: "semi_text",
                        FAIL: "semi_fail",
                        WARN: "semi_warn",
                    }.get(level, level)
                    box.insert("end", display, tag)

        lines = str(box.get("1.0", "end-1c")).split("\n")
        count = sum(max(1, -(-len(line) // CHARS_PER_LINE)) for line in lines)
        h = min(count, 7)
        multi = h > 1 or "metrics" in levels
        sp = self._px(3) if multi else 0
        box.configure(height=h, spacing1=sp, spacing3=sp, state="disabled")
        if multi:
            self.status_icon.pack_configure(anchor="n", pady=(self._px(14), 0))
            box.pack_configure(anchor="n", pady=self._px(10))
        else:
            self.status_icon.pack_configure(anchor="center", pady=self._px(11))
            box.pack_configure(anchor="center", pady=self._px(11))
        box.yview_moveto(0)

    def _resize(self) -> None:
        self.root.update_idletasks()
        target_h = self.root.winfo_reqheight()
        self._cancel_morph()
        if (
            self.shown
            and self._owns_root
            and self._current_h > 0
            and self._current_h != target_h
            and self._enter_job is None
            and self._exit_job is None
        ):
            start_h = self._current_h
            t0 = time.monotonic()

            def step() -> None:
                self._morph_job = None
                if not self.shown:
                    return
                frac = min(1.0, (time.monotonic() - t0) / (MORPH_MS / 1000.0))
                h = round(start_h + (target_h - start_h) * theme.emphasized_decelerate(frac))
                self._current_h = h
                self.root.geometry(f"{self.width}x{h}")
                if frac < 1.0:
                    self._morph_job = self.root.after(ANIM_TICK_MS, step)

            step()
            return
        self._current_h = target_h
        self.root.geometry(f"{self.width}x{target_h}")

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
                        str(parts["row"].cget("bg")) == theme.SELECTED,
                    )
                )
        return out

    def rendered_preview(self) -> str:
        if not self.preview_wrap.winfo_manager():
            return ""
        raw = "".join(text for text, _ in self.model.view().preview).strip()
        return raw or str(self.preview_box.get("1.0", "end")).strip()

    def rendered_status(self) -> str:
        if not self.status_card.winfo_manager():
            return ""
        raw = "\n".join(text for text, _ in self.model.view().status).strip()
        return raw or str(self.status_box.get("1.0", "end")).strip()

    # ---- visibility
    def show(
        self,
        origin_label: str | None = None,
        notice: str | None = None,
        history: list[str] | None = None,
    ) -> None:
        self._cancel_hide()
        self._cancel_exit()
        self._hidden_for_input = False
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
        self._cancel_enter()
        self._cancel_morph()
        self._cancel_exit()
        self.root.update_idletasks()
        height = self.root.winfo_reqheight()
        left, top, area_w, area_h = theme.work_area(self.root)
        self.width = min(self._px(WIDTH), area_w - self._px(24))
        x = left + (area_w - self.width) // 2
        target_y = top + max(area_h // 3 - height // 2, 0)
        start_y = max(top, target_y - self._px(14))
        self._current_x, self._current_y, self._current_h = x, target_y, height
        self.shown = True

        if self._owns_root:
            self.root.attributes("-alpha", 0.15)
            self.root.geometry(f"{self.width}x{height}+{x}+{start_y}")
        else:
            self.root.attributes("-alpha", 1.0)
            self.root.geometry(f"{self.width}x{height}+{x}+{target_y}")

        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self._style_window()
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
        self._start_watching()

        if self._owns_root:
            t0 = time.monotonic()

            def step() -> None:
                self._enter_job = None
                if not self.shown:
                    return
                frac = min(1.0, (time.monotonic() - t0) / (ENTER_MS / 1000.0))
                eased = theme.emphasized_decelerate(frac)
                y = round(start_y + (target_y - start_y) * eased)
                self.root.attributes("-alpha", 0.15 + 0.85 * eased)
                self.root.geometry(f"{self.width}x{self._current_h}+{x}+{y}")
                if frac < 1.0:
                    self._enter_job = self.root.after(ANIM_TICK_MS, step)

            step()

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
        job = getattr(self, "_focus_job", None)
        if job is not None:
            self.root.after_cancel(job)
            self._focus_job = None

    def _cancel_enter(self) -> None:
        job = getattr(self, "_enter_job", None)
        if job is not None:
            self.root.after_cancel(job)
            self._enter_job = None

    def _cancel_morph(self) -> None:
        job = getattr(self, "_morph_job", None)
        if job is not None:
            self.root.after_cancel(job)
            self._morph_job = None

    def _cancel_exit(self) -> None:
        job = getattr(self, "_exit_job", None)
        if job is not None:
            self.root.after_cancel(job)
            self._exit_job = None

    def hide(self, immediate: bool = False) -> None:
        self._cancel_focus()
        self._cancel_hide()
        self._cancel_debounce()
        self._cancel_blur()
        self._stop_watching()
        self._cancel_enter()
        self._cancel_morph()
        self._cancel_exit()
        self.shown = False
        if immediate or not getattr(self, "_owns_root", False):
            self.root.withdraw()
            return
        t0 = time.monotonic()
        start_y = getattr(self, "_current_y", 0)
        x = getattr(self, "_current_x", 0)
        h = getattr(self, "_current_h", self.root.winfo_reqheight())
        drift = self._px(6)

        def step() -> None:
            self._exit_job = None
            if self.shown:
                return
            frac = min(1.0, (time.monotonic() - t0) / (EXIT_MS / 1000.0))
            eased = theme.emphasized_accelerate(frac)
            self.root.attributes("-alpha", max(0.0, 1.0 - eased))
            self.root.geometry(f"{self.width}x{h}+{x}+{round(start_y + drift * eased)}")
            if frac < 1.0:
                self._exit_job = self.root.after(ANIM_TICK_MS, step)
            else:
                self.root.withdraw()
                self.root.attributes("-alpha", 1.0)

        step()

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
        job = getattr(self, "_watch_job", None)
        if job is not None:
            self.root.after_cancel(job)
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
        job = getattr(self, "_blur_job", None)
        if job is not None:
            self.root.after_cancel(job)
            self._blur_job = None

    def hide_for_input(self) -> None:
        """Get out of the way so the target window can receive typed input."""
        self._hidden_for_input = True
        self.hide(immediate=True)

    def _cancel_hide(self) -> None:
        job = getattr(self, "_hide_job", None)
        if job is not None:
            self.root.after_cancel(job)
            self._hide_job = None

    def _cancel_debounce(self) -> None:
        job = getattr(self, "_debounce_job", None)
        if job is not None:
            self.root.after_cancel(job)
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
        if self.model.mode in ("review", "choose") or (
            self.model.mode == "idle" and self.model.view().alts
        ):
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
            self.copy_btn.configure(
                text=" Copied",
                image=self.icons.get("ok_sm", ""),
                fg=COLORS[OK],
            )
        return "break"

    def _move_step(self, delta: int) -> str:
        if self.model.review_move(delta):
            self.render()
        return "break"

    def _undo_step(self) -> str:
        if self.model.review_undo():
            self.render()
        return "break"

    def _pick(self, index: int) -> None:
        self.model.pick_alt(index)
        self.render()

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
        self._cancel_exit()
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
        if self._pump_job is not None:
            try:
                self.root.after_cancel(self._pump_job)
            except tk.TclError:
                pass
            self._pump_job = None
        self._queue.put(lambda: None)  # release any queued closures holding Tk objects
        while not self._queue.empty():
            self._queue.get_nowait()
        if self._wake is not None and hasattr(self.root.tk, "deletefilehandler"):
            reader, writer = self._wake
            self.root.tk.deletefilehandler(reader)
            reader.close()
            writer.close()
            self._wake = None
        self._cancel_focus()
        self._cancel_hide()
        self._cancel_debounce()
        self._cancel_blur()
        self._stop_watching()
        self._cancel_enter()
        self._cancel_morph()
        self._cancel_exit()
        try:
            if self._owns_root:
                self.root.destroy()
            else:
                self.frame.destroy()
                for seq in ("<<DexWake>>", "<Escape>", "<FocusOut>"):
                    self.root.unbind(seq)
        except tk.TclError:
            pass
