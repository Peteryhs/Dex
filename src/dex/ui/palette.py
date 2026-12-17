"""Tk command palette view. Thin: all state lives in `PaletteModel`; this renders `PaletteView`.

Imported only by the daemon's UI path (tkinter is not a startup cost).
"""

from __future__ import annotations

import logging
import queue
import socket
import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any

from PIL import ImageTk

from dex.storage.db import WorkflowRecord
from dex.types import Preview, RunResult
from dex.ui import dismiss, theme
from dex.ui.app_icons import AppIconCache
from dex.ui.discovery import DiscoveryCard
from dex.ui.flight import button, launch_art, stripes
from dex.ui.format import FAIL, INFO, OK, WARN
from dex.ui.motion import Motion, animations_enabled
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
BAR_HEIGHT = 76
ART_WIDTH = 162
WIDTH = 720  # design pixels at 100% scaling
PLACEHOLDER = "Type a command or search"
WATCH_MS = 60
DEBOUNCE_MS = 60
BLUR_CHECK_MS = 100  # lets focus settle (only used where there is no Windows watcher)
ENTER_MS = 155
MORPH_MS = 125
EXIT_MS = 90
POST_MS = 40  # Windows: Tk-thread drain interval for cross-thread posts

log = logging.getLogger("dex.ui.palette")
CHARS_PER_LINE = 74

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
        on_settings: Callable[[], None] | None = None,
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
        self.root.configure(bg=BG, bd=0, highlightthickness=0)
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
        self.motion = Motion(self.root, self._owns_root and animations_enabled())
        self._opacity = 0.0
        self._height_target = 0
        self._marker_y: int | None = None
        self._marker_target: int | None = None
        self._programmatic = False
        self._hidden_for_input = False
        self._styled = False
        self.shown = False
        self._current_x = 0
        self._current_y = 0
        self._current_h = 0
        self.scale = theme.scale(self.root)
        self.width = self._px(WIDTH)
        self.on_settings = on_settings
        self.width = min(self.width, self.root.winfo_screenwidth() - self._px(24))
        px = self._px
        face = theme.family(self.root)
        self.fonts: dict[str, Any] = {
            "body": (face, -px(15)),
            "strong": (face, -px(15), "bold"),
            "input": (theme.display_family(self.root), -px(21)),
            "caption": (face, -px(13)),
            "micro": (theme.mono_family(self.root), -px(11)),
        }
        self.icons = theme.load_icons(self.root, self.scale)
        self._app_icons = AppIconCache(apps_lookup or list, size=px(18))
        self.frame = tk.Frame(self.root, bg=BG, bd=0, highlightthickness=0)
        self.frame.pack(fill="both", expand=True)
        self.sky = tk.Canvas(
            self.frame, height=px(BAR_HEIGHT), width=1, bg=BG, bd=0, highlightthickness=0
        )
        self.sky.pack(fill="x")
        self._art = ImageTk.PhotoImage(launch_art((px(ART_WIDTH), px(BAR_HEIGHT))), master=self.sky)
        self._cut = self.sky.create_image(0, 0, anchor="nw", image=self._art)
        self.gear = self._sky_button("settings", self._open_settings, 59)
        self._sky_button("close", self._on_escape, 24)
        self.search = tk.Frame(self.sky, bg=BG)
        self._art_target = px(ART_WIDTH)
        self._position_input(self._art_target)
        self.run_button = button(
            self.search,
            "Run   ",
            self._on_enter,
            primary=True,
            icon=self.icons.get("return_sm", ""),
            scale=self.scale,
            compact=True,
        )
        self.run_button.pack(side="right", padx=(px(12), 0))
        self.var = tk.StringVar(self.root)
        _KEEPALIVE.append(self.var)
        self.entry = tk.Entry(
            self.search,
            textvariable=self.var,
            font=self.fonts["input"],
            bg=BG,
            fg=FG,
            relief="flat",
            bd=0,
            highlightthickness=0,
            width=4,
            insertbackground=theme.ICE,
            insertwidth=px(2),
            selectbackground=theme.SELECTED,
            selectforeground=FG,
        )
        self.entry.pack(side="left", fill="x", expand=True)
        self.placeholder = tk.Label(
            self.entry,
            bg=BG,
            fg=theme.MUTED,
            cursor="xterm",
            font=self.fonts["input"],
            padx=0,
            pady=0,
            bd=0,
        )
        self.placeholder.bind("<Button-1>", lambda e: self.entry.focus_set())
        self.sky.tag_bind(self._cut, "<Button-1>", lambda _: self.entry.focus_set())
        self.search.bind("<Button-1>", lambda _: self.entry.focus_set())
        self.foot = tk.Frame(self.frame, bg=theme.CARD, height=px(34))
        self.foot.pack_propagate(False)
        self.foot.pack(side="bottom", fill="x")
        self.ctx_right = tk.Label(self.foot, bg=theme.CARD, font=self.fonts["caption"])
        self.ctx_left = tk.Label(self.foot, bg=theme.CARD, anchor="w", font=self.fonts["caption"])
        self.ctx_right.pack(side="right", padx=px(18))
        self.lucky = tk.Button(
            self.foot,
            text="✦  Surprise me",
            command=self._surprise,
            bg=theme.CARD,
            fg=theme.ICE,
            activeforeground=FG,
            activebackground=theme.SELECTED,
            cursor="hand2",
            bd=0,
            highlightthickness=0,
            relief="flat",
            font=self.fonts["caption"],
            padx=px(8),
            pady=px(3),
        )
        self.discovery: DiscoveryCard | None = None
        self._stripes = stripes(self.foot, self.scale)
        tk.Label(self.foot, image=self._stripes, bg=theme.CARD, bd=0).pack(
            side="left", padx=(px(18), px(6))
        )
        self.ctx_left.pack(side="left", fill="x", expand=True)
        self.tail = tk.Frame(self.frame, height=px(10), bg=BG)
        self.divider = tk.Frame(self.frame, height=1, bg=theme.BORDER_SUBTLE)
        self.preview_wrap, self.preview_box, self.preview_icon = self._readout()
        self.status_card, self.status_box, self.status_icon = self._readout()
        self.alt_frame = tk.Frame(self.frame, bg=BG)
        self.alt_rows: list[dict[str, Any]] = []
        self._visible_rows = 0
        self._bare_state: tuple[PaletteView, str] | None = None
        self.marker = tk.Frame(self.alt_frame, bg=theme.ICE, width=px(3), height=px(20))
        self.edit_bar = tk.Frame(self.frame, bg=BG)
        self.position = tk.Label(self.edit_bar, bg=BG, fg=theme.MUTED, font=self.fonts["caption"])
        self.position.pack(side="left")
        self.action = self.run_button
        for title, fn in (
            ("Undo", self._undo_step),
            ("Remove", self._on_delete),
            ("Down", lambda: self._move_step(1)),
            ("Up", lambda: self._move_step(-1)),
        ):
            button(self.edit_bar, title, fn, scale=self.scale, compact=True).pack(
                side="right", padx=(px(5), 0)
            )
        self.fb_row = tk.Frame(self.frame, bg=BG)
        self.copy_btn = button(self.fb_row, "Copy  ", self._copy, compact=True, scale=self.scale)
        self.btn_good = button(
            self.fb_row,
            "Good  ",
            lambda: self.rate("good"),
            icon=self.icons.get("thumb_up_sm", ""),
            compact=True,
            scale=self.scale,
        )
        self.btn_bad = button(
            self.fb_row,
            "Bad  ",
            lambda: self.rate("bad"),
            icon=self.icons.get("thumb_down_sm", ""),
            compact=True,
            scale=self.scale,
        )
        self.fb_saved = tk.Label(self.fb_row, bg=BG, fg=theme.ICE, font=self.fonts["caption"])
        self.entry.bind("<Control-Shift-L>", self._surprise)
        self.entry.bind("<Control-comma>", self._open_settings)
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

    def _px(self, value: int) -> int:
        return round(value * self.scale)

    def _position_input(self, edge: int) -> None:
        self._edge = edge
        left = max(self._px(18), edge + self._px(4))
        self.sky.coords(self._cut, edge - self._px(ART_WIDTH), 0)
        self.search.place(x=left, rely=0.5, anchor="w", relwidth=1, width=-left - self._px(88))

    def _fit_input(self) -> None:
        # Give the command the full row before the caret reaches its right edge.
        # Use separate thresholds so backspacing one character never toggles the art.
        text = self.var.get()
        sample = text[:96] or str(self.placeholder["text"])
        needed = int(self.root.tk.call("font", "measure", self.entry["font"], sample))
        available = self.width - self.run_button.winfo_reqwidth() - self._px(ART_WIDTH + 104)
        margin = self._px(56 if text and not self._art_target else 20)
        target = self._px(ART_WIDTH) if needed + margin <= available else 0
        if target == self._art_target and (self._edge == target or "art" in self.motion.jobs):
            return
        self._art_target = target
        start = self._edge

        def draw(progress: float) -> None:
            t = 1 - (1 - progress) ** 3
            self._position_input(round(start + (target - start) * t))

        self.motion.run("art", 155 if self.shown else 0, draw)

    def _move_marker(self, view: PaletteView) -> None:
        selected = next((i for i, row in enumerate(view.alts) if row.selected), None)
        if selected is None:
            self.motion.cancel("marker")
            self.marker.place_forget()
            self._marker_y = self._marker_target = None
            return
        heights = [row["row"].winfo_reqheight() + 2 for row in self.alt_rows[: selected + 1]]
        target = sum(heights[:-1]) + heights[-1] // 2
        if target == self._marker_target and (
            target == self._marker_y or "marker" in self.motion.jobs
        ):
            return
        self._marker_target = target
        start = self._marker_y if self._marker_y is not None else target

        def draw(progress: float) -> None:
            self._marker_y = round(target + (start - target) * (1 - progress) ** 3)
            self.marker.place(x=0, y=self._marker_y, anchor="w")

        self.motion.run("marker", 110 if self.shown and start != target else 0, draw)

    def _sky_button(self, glyph: str, command: Callable[[], object], offset: int) -> int:
        """Keep header controls on the same image plane as the panorama."""
        sky, px = self.sky, self._px
        item = sky.create_image(0, 0, image=self.icons.get(glyph + "_sm", ""))
        hit = sky.create_oval(0, 0, 0, 0, fill=BG, outline="", activefill=theme.SELECTED)
        sky.tag_raise(item)

        def place(e: tk.Event[Any]) -> None:
            x, y, r = e.width - px(offset), e.height // 2, px(15)
            sky.coords(item, x, y)
            sky.coords(hit, x - r, y - r, x + r, y + r)

        sky.bind("<Configure>", place, add="+")
        for target in (hit, item):
            sky.tag_bind(target, "<Button-1>", lambda e: command())
            sky.tag_bind(target, "<Enter>", lambda e: sky.configure(cursor="hand2"))
            sky.tag_bind(target, "<Leave>", lambda e: sky.configure(cursor=""))
        return item

    def _open_settings(self, _event: object = None) -> str:
        if self.on_settings:
            self.on_settings()
        return "break"

    def _readout(self) -> tuple[tk.Frame, tk.Text, tk.Label]:
        wrap = tk.Frame(self.frame, bg=BG)
        icon = tk.Label(wrap, bg=BG, bd=0)
        icon.pack(side="left", anchor="n", pady=self._px(2), padx=(0, self._px(13)))
        text = tk.Text(
            wrap,
            height=1,
            width=1,
            font=self.fonts["body"],
            fg=FG,
            bg=BG,
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
            wrap="word",
            cursor="arrow",
            takefocus=False,
            tabs=(self._px(112),),
            selectbackground=theme.SELECTED,
            selectforeground=FG,
        )
        text.pack(side="left", fill="x", expand=True)
        for tag, color in COLORS.items():
            text.tag_configure(tag, foreground=color)
        text.tag_configure("verb", foreground=theme.ICE)
        text.tag_configure("metric", foreground=theme.ACCENT)
        return wrap, text, icon

    def _choice(self, index: int) -> dict[str, Any]:
        px = self._px
        row = tk.Frame(self.alt_frame, bg=BG, cursor="hand2")
        parts: dict[str, Any] = {"row": row}

        def label(key: str, font: str = "caption", fg: str = theme.MUTED) -> tk.Label:
            parent = parts["title"] if key.startswith("label") else row
            item = tk.Label(
                parent, bg=BG, bd=0, padx=0, pady=0, font=self.fonts[font], fg=fg, anchor="w"
            )
            parts[key] = item
            return item

        label("icon").pack(side="left", padx=(px(10), px(12)))
        hint = label("hint", "micro")
        hint.configure(anchor="center", width=5, padx=px(4), pady=px(2), highlightthickness=1)
        hint.pack(side="right", padx=px(12), pady=px(7))
        label("dot", "body", theme.ICE).pack(side="right")
        label("detail").pack(side="right", padx=px(9))
        parts["title"] = tk.Frame(row, bg=BG)
        parts["title"].pack(side="left", fill="x", expand=True)
        for key in ("label", "label_pre", "label_hit", "label_post"):
            label(key, "body", FG)

        def tint(color: str) -> None:
            if not parts.get("selected"):
                for part in parts.values():
                    if isinstance(part, (tk.Frame, tk.Label)):
                        part.configure(bg=color)

        for widget in parts.values():
            widget.bind("<Button-1>", self._alt_binder(index))
            widget.bind("<Double-Button-1>", self._alt_double_binder(index))
            widget.bind("<Enter>", lambda e: tint(theme.CARD))
            widget.bind("<Leave>", lambda e: tint(BG))
        return parts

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
            "app_open",
            "app_focus",
            "proc_close",
            "proc_kill",
            "proc_restart",
            "agent_open",
            "agent_focus",
            "agent_send",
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
        if (
            target.split()
            and "." not in target.split()[0]
            and kind not in ("url_open", "page_goto")
        ):
            photo = self._app_icons.get(self.root, target)
            if photo is not None:
                return photo
        key = self._icon_for_command(text, kind) or default_key
        return self.icons.get(key, "")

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
        if view.entry_text is not None:
            self._set_entry(view.entry_text)
        px = self._px
        mode = view.mode
        idle = mode == "idle"
        voice = False
        hint = ""
        if mode == "review":
            hint = "Tab   Select    /    Del   Remove    /    Esc   Discard"
        elif view.discovery:
            hint = "Shift+Tab  Back   /   Tab  Shuffle   /   Ctrl+Shift+C  Copy link"
        elif view.alts:
            hint = "Tab   Next    /    Enter   Select"
        elif key := self.voice_shortcut():
            hint = key
            voice = not view.notice
        # Ordinary keystrokes often leave everything except the entry unchanged.
        bare = (
            idle
            and not (view.discovery or view.alts or view.preview or view.status)
            and view.feedback == "hidden"
        )
        show_lucky = idle and not self.model.text.strip() and not view.status
        if show_lucky and not self.lucky.winfo_manager():
            self.lucky.pack(side="right", before=self.ctx_left)
        elif not show_lucky and self.lucky.winfo_manager():
            self.lucky.pack_forget()
        if bare and self._bare_state == (view, hint):
            self._sync_placeholder(mode)
            self._fit_input()
            return view
        self._bare_state = (view, hint) if bare else None
        action = {
            "note": "Save note",
            "confirm": "Confirm",
            "choose": "Continue",
            "running": "Running",
            "listening": "Listening",
            "review": "Save",
        }.get(mode, "Run")
        if mode == "review" and self.model.review and self.model.review.confirm_replace:
            action = "Replace"
        if view.discovery:
            action = "Open"
        self.run_button.configure(
            text=action if mode == "review" else action + "   ",
            image="" if mode == "review" else self.icons.get("return_sm", ""),
            state="disabled" if mode in ("listening", "running") else "normal",
        )
        self.ctx_left.configure(text=view.context, fg=COLORS.get(view.context_level, theme.MUTED))
        self.ctx_right.configure(
            text=view.notice or hint,
            fg=COLORS.get(view.notice_level, theme.MUTED) if view.notice else theme.MUTED,
            compound="left",
            bg=theme.SURFACE if voice else theme.CARD,
            bd=0,
            padx=px(7) if voice else 0,
            highlightthickness=1 if voice else 0,
            highlightbackground=theme.BORDER,
            image=self.icons.get("voice_sm", "") if voice else "",
            font=self.fonts["caption" if view.notice else "micro"],
        )
        for widget in (
            self.divider,
            self.preview_wrap,
            self.status_card,
            self.edit_bar,
            self.alt_frame,
            self.fb_row,
            self.tail,
            self.fb_saved,
            self.copy_btn,
            self.btn_good,
            self.btn_bad,
        ):
            widget.pack_forget()
        if self.discovery and not view.discovery:
            self.discovery.pack_forget()
        if view.discovery and self.model.preview:
            if not self.discovery:
                self.discovery = DiscoveryCard(
                    self.frame, self.scale, self.fonts, self._choose_topic, self._surprise
                )
            self.discovery.display(
                view.discovery, self.model.selected_alt, len(self.model.preview.alternatives)
            )
            self.divider.pack(fill="x", padx=px(20))
            self.discovery.pack(after=self.divider, fill="x", padx=px(18), pady=px(12))
        preview = view.preview if not view.status or mode == "review" else []
        if preview or view.alts or view.status or view.feedback != "hidden" or mode == "review":
            self.divider.pack(fill="x", padx=px(20))
            self.tail.pack(side="bottom", fill="x")
        if preview:
            self._show_lines(preview, preview=True, muted=view.preview_dim)
        if view.alts:
            self.alt_frame.pack(fill="x", padx=px(10), pady=(px(10), 0))
        self._show_choices(view)
        if view.status:
            self._show_lines(view.status)
        if mode == "review" and self.model.review:
            n = len(self.model.review.draft.steps)
            current = self.model.review.selected + 1
            self.position.configure(text=f"Step {current} of {n}" if n else "No steps")
            self.edit_bar.pack(fill="x", padx=px(20), pady=(px(12), 0))
        if view.feedback != "hidden" or (idle and view.status):
            self.fb_row.pack(fill="x", padx=px(20), pady=(px(12), 0))
            if idle and view.status:
                self.copy_btn.configure(text="Copy   ", image=self.icons.get("copy_sm", ""), fg=FG)
                self.copy_btn.pack(side="left")
            if view.feedback == "buttons":
                self.btn_bad.pack(side="right", padx=(px(8), 0))
                self.btn_good.pack(side="right")
            elif view.feedback != "hidden":
                self.fb_saved.configure(text="Saved: " + view.feedback.split(":", 1)[1])
                self.fb_saved.pack(side="right")
        self._sync_placeholder(mode)
        self._fit_input()
        self._resize()
        self._move_marker(view)
        return view

    def _paint_selection(self, index: int, selected: bool) -> None:
        parts = self.alt_rows[index]
        parts["selected"] = selected
        bg = theme.SELECTED if selected else BG
        for widget in parts.values():
            if isinstance(widget, (tk.Frame, tk.Label)):
                widget.configure(bg=bg)
        parts["hint"].configure(
            text="Enter" if selected else f"Alt+{index + 1}" if index < 9 else "",
            fg=theme.ICE if selected else theme.MUTED,
            highlightbackground=theme.ACCENT if selected else theme.BORDER if index < 9 else BG,
        )

    def _selection_changed(self) -> None:
        # Only idle alternatives have fixed contents as the selection moves.
        # Workflow navigation can also scroll the rows or change a prompt.
        if self.model.mode != "idle" or not self._visible_rows:
            self.render()
            return
        view = self.model.view()
        for i, alt in enumerate(view.alts):
            if self.alt_rows[i]["selected"] != alt.selected:
                self._paint_selection(i, alt.selected)
        self._move_marker(view)

    def _show_choices(self, view: PaletteView) -> None:
        count = len(view.alts)
        for parts in self.alt_rows[count : self._visible_rows]:
            parts["row"].pack_forget()
        self._visible_rows = count
        if not count:
            return
        # Build each row once, only if that many results are actually displayed.
        if count > len(self.alt_rows):
            for i in range(len(self.alt_rows), count):
                self.alt_rows.append(self._choice(i))
            self.marker.lift()
        raw = self.model._alts() if view.mode == "idle" else []
        keyword = _query_keyword(self.model.text) if raw else ""
        for i, alt in enumerate(view.alts):
            parts = self.alt_rows[i]
            row = parts["row"]
            self._paint_selection(i, alt.selected)
            row.pack(fill="x", pady=1)
            glyph = self.icons.get(alt.kind + "_sm", self.icons.get("app_sm"))
            if i < len(raw):
                target = raw[i].value
                if alt.kind == "app":
                    glyph = self._app_icons.get(self.root, alt.label or target) or glyph
                elif alt.kind == "file":
                    glyph = self._app_icons.get_for_file(self.root, target) or glyph
            parts["icon"].configure(image=glyph or "")
            parts["dot"].configure(text="•" if alt.chosen else "")
            parts["kind"] = alt.kind
            detail = alt.detail + ("   remembered" if alt.remembered else "")
            parts["detail"].configure(text=detail if len(detail) <= 38 else detail[:35] + "…")
            parts["label"].configure(text=alt.label, fg=COLORS.get(alt.level, FG))
            for key in ("label", "label_pre", "label_hit", "label_post"):
                parts[key].pack_forget()
            split = _split_highlight(alt.label, keyword)
            if split:
                for key, value in zip(("label_pre", "label_hit", "label_post"), split, strict=True):
                    parts[key].configure(text=value, fg=theme.ICE if key == "label_hit" else FG)
                    if value:
                        parts[key].pack(side="left")
            else:
                parts["label"].pack(side="left")

    def _show_lines(
        self, segments: list[tuple[str, str]], *, preview: bool = False, muted: bool = False
    ) -> None:
        wrap, box, icon = (
            (self.preview_wrap, self.preview_box, self.preview_icon)
            if preview
            else (self.status_card, self.status_box, self.status_icon)
        )
        levels = {level for _, level in segments}
        kind = ""
        if preview and self.model.preview and self.model.preview.steps:
            kind = self.model.preview.steps[0].kind
        if FAIL in levels or WARN in levels:
            glyph = self.icons.get("fail_sm" if FAIL in levels else "warn_sm", "")
        else:
            glyph = self._resolve_icon(
                segments[0][0], kind, "history_sm" if muted else ("info_sm" if preview else "ok_sm")
            )
        icon.configure(image=glyph)
        box.configure(state="normal")
        box.delete("1.0", "end")
        for index, (text, level) in enumerate(segments):
            if index and not preview:
                box.insert("end", "\n")
            if level == "metrics":
                for j, line in enumerate(text.splitlines()):
                    name, _, value = line.partition(" ")
                    label = "CPU" if name.lower() == "cpu" else name.capitalize()
                    box.insert("end", ("\n" if j else "") + label + "\t", "metric")
                    box.insert("end", value, "text")
                continue
            if not index and text.startswith(("✓ ", "✗ ", "! ")):
                text = text[2:]
            if self.model.mode == "running" and text == "…":
                text = "Running…"
            verb, rest = _split_action_keyword(text) if not index else ("", text)
            if verb:
                box.insert("end", verb, "info" if muted else "verb")
            box.insert("end", rest, "info" if muted else ("text" if level == OK else level))
        lines = box.get("1.0", "end-1c").splitlines()
        count = sum(max(1, -(-len(line) // CHARS_PER_LINE)) for line in lines)
        box.configure(state="disabled", height=max(1, min(count, 4 if preview else 7)))
        box.yview_moveto(0)
        wrap.pack(fill="x", padx=self._px(21), pady=(self._px(10), 0))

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

    def _resize(self) -> None:
        self.root.update_idletasks()
        target_h = self.root.winfo_reqheight()
        if target_h == self._height_target and "height" in self.motion.jobs:
            return
        self._height_target = target_h
        start = self._current_h
        if start == target_h:
            self.motion.cancel("height")
            return

        def draw(progress: float) -> None:
            self._current_h = round(
                start + (target_h - start) * theme.emphasized_decelerate(progress)
            )
            self.root.geometry(f"{self.width}x{self._current_h}")

        self.motion.run("height", MORPH_MS if self.shown and start else 0, draw)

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
                        str(parts["kind"]),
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
        self.motion.cancel("visibility")
        self.motion.cancel("height")
        self.motion.enabled = self._owns_root and animations_enabled()
        self.root.update_idletasks()
        height = self.root.winfo_reqheight()
        left, top, area_w, area_h = theme.work_area(self.root)
        self.width = min(self._px(WIDTH), area_w - self._px(24))
        self._fit_input()
        x = left + (area_w - self.width) // 2
        target_y = top + max(area_h // 3 - height // 2, 0)
        fresh = self._opacity == 0
        start_y = max(top, target_y - self._px(9)) if fresh else self._current_y
        start_alpha = 0.24 if fresh else self._opacity
        self._current_x, self._current_h = x, height
        self.shown = True

        def enter(progress: float) -> None:
            t = theme.emphasized_decelerate(progress)
            # A little horizontal movement on the cutout, with the caret fixed in place.
            if fresh and self._edge == self._px(ART_WIDTH) and "art" not in self.motion.jobs:
                self.sky.coords(self._cut, -round(self._px(22) * (1 - progress) ** 3), 0)
            self._position_window(
                round(start_y + (target_y - start_y) * t), start_alpha + (1 - start_alpha) * t
            )

        self.motion.run("visibility", ENTER_MS if start_alpha < 1 else 0, enter)
        self._style_window()
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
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

    def _position_window(self, y: int, opacity: float) -> None:
        self._current_y, self._opacity = y, opacity
        self.root.attributes("-alpha", opacity)
        self.root.geometry(f"{self.width}x{self._current_h}+{self._current_x}+{y}")

    def _style_window(self) -> None:
        if not self._styled:
            theme.style_window(self.root, rounded=True)
            self._styled = True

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

    def hide(self, immediate: bool = False) -> None:
        self._cancel_focus()
        self._cancel_hide()
        self._cancel_debounce()
        self._cancel_blur()
        self._stop_watching()
        was_shown = getattr(self, "shown", False)
        self.shown = False
        if not was_shown and not immediate:
            return
        self.motion.stop()
        self.sky.coords(self._cut, self._edge - self._px(ART_WIDTH), 0)
        start_y, start_alpha = self._current_y, self._opacity

        def exit_frame(progress: float) -> None:
            if progress >= 1:
                self.root.withdraw()
                self.root.attributes("-alpha", 1.0)
                self._opacity = 0
                return
            t = theme.emphasized_accelerate(progress)
            self._position_window(round(start_y - self._px(5) * t), start_alpha * (1 - t))

        self.motion.run("visibility", 0 if immediate else EXIT_MS, exit_frame)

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
        previous = self.model.text
        seq = self.model.on_text(self.var.get())
        self._cancel_hide()
        if self.model.mode == "idle" and is_paste_like(previous, self.model.text):
            self.on_paste(self.model.text)
        if self.model.mode == "review":
            self._sync_placeholder()
            self._fit_input()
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

    def _choose_topic(self, topic: str) -> None:
        if self.model.mode == "idle":
            # A filter click is a complete query. Skip the typing debounce.
            self._cancel_hide()
            self._cancel_debounce()
            text = "surprise me" if topic == "all" else f"surprise me {topic}"
            self._set_entry(text)
            seq = self.model.on_text(text)
            if self.discovery and self.discovery.winfo_manager():
                # Keep the card's space during the asynchronous filter change.
                # Hide its previous destination until the matching preview arrives.
                self.discovery.pending()
            else:
                self.render()
            self._fire_preview(seq)
            self.entry.focus_set()

    def _surprise(self, _event: object = None) -> str:
        if self.model.mode != "idle":
            return "break"
        if self.discovery and self.discovery.winfo_manager():
            self.entry.focus_set()
            return self._move_alt(1)
        if not self.model.text.strip():
            self._choose_topic("all")
        return "break"

    def _move_alt(self, delta: int) -> str:
        self.model.move_alt(delta)
        self._selection_changed()
        return "break"

    def _clear(self) -> str:
        if self.model.mode in ("idle", "confirm"):
            self._cancel_hide()
            self.set_text("")
            self.entry.focus_set()
        return "break"

    def _copy(self) -> str:
        if self.discovery and self.discovery.winfo_manager():
            self.discovery.copy_link()
        elif self.copy_btn.winfo_manager():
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
        self._selection_changed()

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
        self.motion.stop()
        try:
            if self._owns_root:
                self.root.destroy()
            else:
                self.frame.destroy()
                for seq in ("<<DexWake>>", "<Escape>", "<FocusOut>"):
                    self.root.unbind(seq)
        except tk.TclError:
            pass
