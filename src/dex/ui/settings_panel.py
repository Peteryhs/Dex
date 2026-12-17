"""Editable settings controls for the settings window."""

from __future__ import annotations

import copy
import tkinter as tk
from collections.abc import Callable
from dataclasses import asdict
from functools import partial
from typing import Any

from PIL import Image, ImageDraw, ImageTk

from dex.config import AgentConfig, AppConfig, ContextConfig, FolderConfig, SiteConfig
from dex.ui import theme
from dex.ui.hotkey import default_hotkeys

BG, FIELD, LINE, FG, MUTED, ICE = (
    theme.BG,
    theme.SURFACE,
    theme.BORDER,
    theme.FG,
    theme.MUTED,
    theme.ICE,
)
SECTIONS = {
    "voice": ("Voice", "Choose how Dex listens and responds."),
    "browser": ("Browser & search", "Control browser connection and search behavior."),
    "shortcuts": ("Shortcuts", "Set hotkeys and spoken key commands."),
    "files": ("Files", "Choose where Dex looks for files."),
    "behavior": ("Behavior", "Tune input, history, learning and embeddings."),
    "apps": ("Apps", "Manage applications and their aliases."),
    "sites": ("Sites", "Manage websites, aliases and named links."),
    "agents": ("Agents", "Configure agent commands and sessions."),
    "contexts": ("Contexts & folders", "Organize browser contexts and named folders."),
}
_GROUPS = {
    "voice": ("voice",),
    "browser": ("browser", "urls"),
    "shortcuts": ("hotkeys", "keys"),
    "files": ("files",),
    "behavior": ("input", "history", "learning", "embeddings"),
    "apps": ("apps",),
    "sites": ("sites",),
    "agents": ("agents",),
    "contexts": ("contexts", "folders"),
}
_DYNAMIC = {
    "apps": asdict(AppConfig(name="")),
    "sites": asdict(SiteConfig(name="")),
    "agents": asdict(AgentConfig(name="")),
    "contexts": asdict(ContextConfig(name="")),
    "folders": asdict(FolderConfig(name="")),
}
for _default in _DYNAMIC.values():
    _default.pop("name", None)


_LABELS = {
    "wake_enabled": ("Listen for Hey Dex", "Keep the microphone open for hands-free commands."),
    "continuous": (
        "Follow-up commands",
        "Keep talking after an action without repeating the wake phrase.",
    ),
    "dismiss_on_click": (
        "Click away to stop",
        "End the turn when you click outside the pill on Windows.",
    ),
    "show_transcript": ("Show transcript", "Show what Dex heard below the result."),
    "speaker_only": ("Recognize my voice only", "Requires a voice profile from dex voice enroll."),
    "speaker_threshold": (
        "Match threshold",
        "Higher values are stricter. Choose a number above 0 and up to 1.",
    ),
    "follow_up_s": ("Follow-up limit", "Caps the wake window when shorter than the idle timeout."),
    "idle_s": ("Idle timeout", "Return to standby after this much silence."),
    "dictation": ("Speech model", "Auto prefers running Hex, then local Whisper."),
    "max_s": ("Recording limit", "Maximum length of a single command."),
    "hold_ms": ("Hold duration", "Shorter presses start hands-free recording."),
    "submit_hex_paste": (
        "Run Hex dictation",
        "Submit fresh Hex dictation pasted into the launcher.",
    ),
    "auto_start_hex": (
        "Start Hex automatically",
        "Applies to the legacy Hex shortcut before voice setup.",
    ),
    "exe": ("Executable path", "Leave blank to discover automatically."),
    "data_root": ("Profile directory", "Folder containing profiles.ini"),
    "profile": ("Browser profile", "Relative to the profile directory."),
    "port": ("Extension port", "The browser extension must use the same port."),
    "connect_wait_s": ("Connection timeout", "Wait for the extension after launch."),
    "page_wait_s": ("Page timeout", "Wait for a link on a newly opened page."),
    "novel_template": ("Unknown destination URL", "Use {query} where the search terms belong."),
    "search_template": ("Search URL", "Use {query} where the search terms belong."),
    "confirm_novel": ("Confirm unknown destinations", "Ask before opening an unfamiliar URL."),
    "palette": ("Open Dex", "Default is " + default_hotkeys()["palette"]),
    "voice": ("Push to talk", "Default is " + default_hotkeys()["voice"]),
    "roots": ("Search locations", "Folder names or paths searched by default."),
    "max_depth": ("Folder depth", "Maximum levels to explore."),
    "max_entries": ("Search limit", "Maximum directory entries per search."),
    "skip": ("Excluded folders", "Skip these names when looking for files."),
    "window_wait_s": ("Window timeout", "Wait for the app window to open."),
    "type_ready_s": ("Text field timeout", "Wait before typing after a launch."),
    "click_wait_s": ("Click timeout", "Wait for the requested control to appear."),
    "max_rows": ("History limit", "Maximum browser history entries to import."),
    "min_sync_interval_s": ("Sync interval", "Minimum time between background updates."),
    "idle_unload_s": ("Unload after inactivity", "Release the ranking model from memory."),
    "quick_close_s": ("Quick close interval", "Closing a new tab this soon lowers its rank."),
    "rephrase_window_s": (
        "Correction window",
        "Count a new command within this time as a correction.",
    ),
    "promote_after": (
        "Corrections to remember",
        "Number of repeated corrections before learning a choice.",
    ),
    "app_id": ("Application ID", "Windows AppUserModelID or macOS bundle ID."),
    "browser": ("Use as browser", "Combine a launch and a website request."),
    "process": ("Process name", "Used to focus, close or restart the app."),
    "context": ("Browser context", "Optional workspace or container name."),
    "container": ("Container ID", "Use this browser container for the context."),
    "url": ("Site URL", ""),
    "links": ("Named links", "Give each link a spoken name and a URL or relative path."),
    "strategies": ("Connection order", "Use cli, tmux or window_paste in order of preference."),
    "command": ("Launch command", "Enter the executable first, then one argument per row."),
    "cwd": ("Working directory", ""),
    "app": ("Desktop app", ""),
    "window": ("Window title or process", ""),
    "session": ("tmux session", ""),
    "aliases": ("Other names", ""),
    "input.enabled": (
        "Control desktop apps",
        "Allow typing, key presses, clicks and window controls.",
    ),
    "embeddings.enabled": ("Local ranking model", "Use installed embeddings to break ties."),
    "learning.enabled": (
        "Learn from corrections",
        "Remember preferences and adjust matching over time.",
    ),
}
_VOICE = {
    "Listening": ("wake_enabled", "continuous", "idle_s", "dismiss_on_click", "follow_up_s"),
    "Transcription": ("dictation", "show_transcript", "max_s"),
    "Speaker verification": ("speaker_only", "speaker_threshold"),
    "Shortcut behavior": ("hold_ms", "submit_hex_paste", "auto_start_hex"),
}
_EMPTY = {
    "keys": "Pair a phrase like “new tab” with a shortcut like Ctrl+T.",
    "sites": "Save a website and give its pages names you can say or type.",
    "contexts": "Name a browser container to open sites in a specific workspace.",
    "folders": "Give a folder a short name to find it from the launcher.",
}
_TITLES = {
    "urls": "Search and navigation",
    "keys": "Spoken shortcuts",
    "input": "Desktop control",
    "embeddings": "Match ranking",
    "history": "Browser history",
    "hotkeys": "Global shortcuts",
}


class SettingsPanel(tk.Frame):
    def __init__(
        self, parent: tk.Frame, values: dict[str, Any], on_change: Callable[[], None], scale: float
    ) -> None:
        super().__init__(parent, bg=BG)
        self.values = copy.deepcopy(values)
        self._schema = copy.deepcopy(values)
        self.on_change = on_change
        self.scale = scale
        self.font = (theme.family(parent), -round(15 * scale))
        self.small = (theme.family(parent), -round(13 * scale))
        self.section = ""
        self._editing_links: dict[int, list[list[str]]] = {}
        self._images: list[ImageTk.PhotoImage] = []
        # Dynamic entries are lists so names can be edited without losing content.
        self.dynamic: dict[str, list[dict[str, Any]]] = {}
        for group in (*_DYNAMIC, "keys"):
            self.dynamic[group] = [
                {
                    "name": key,
                    "value": value,
                    "builtin": (group, key) in {("apps", "zen"), ("agents", "hermes")},
                }
                for key, value in self.values.get(group, {}).items()
            ]

    def _p(self, n: int) -> int:
        return max(1, round(n * self.scale))

    def _label(self, parent: tk.Misc, text: str, **kwargs: Any) -> tk.Label:
        kwargs.setdefault("fg", FG)
        return tk.Label(parent, text=text, bg=BG, font=self.font, anchor="w", **kwargs)

    def _button(self, parent: tk.Misc, text: str, command: Callable[[], None]) -> tk.Button:
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=FIELD,
            fg=ICE,
            activebackground=LINE,
            activeforeground=FG,
            relief="flat",
            borderwidth=0,
            padx=self._p(10),
            pady=self._p(5),
            font=self.small,
            highlightbackground=LINE,
            highlightcolor=ICE,
            highlightthickness=1,
            cursor="hand2",
        )

    @staticmethod
    def _watch(control: tk.Widget, var: tk.Variable, callback: Callable[..., None]) -> None:
        # Tcl retains traced variables until the trace is explicitly removed.
        trace = var.trace_add("write", callback)
        control.bind("<Destroy>", lambda _: var.trace_remove("write", trace), add="+")

    def _change(self, obj: dict[str, Any], key: str, var: tk.Variable) -> None:
        obj[key] = var.get()
        self.on_change()

    def _switch_images(self) -> list[ImageTk.PhotoImage]:
        if self._images:
            return self._images
        p = self._p
        frames = []
        for active in (False, True):
            img = Image.new("RGBA", (176, 96))
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle((0, 0, 175, 95), 48, fill=ICE if active else "#344B68")
            x = 92 if active else 12
            draw.ellipse((x, 12, x + 71, 83), fill=BG if active else FG)
            frames.append(
                ImageTk.PhotoImage(
                    img.resize((p(41), p(22)), Image.Resampling.LANCZOS), master=self
                )
            )
        self._images = frames
        return frames

    def _switch(self, parent: tk.Frame, var: tk.Variable, title: str) -> tk.Checkbutton:
        p = self._p
        frames = self._switch_images()
        switch = tk.Checkbutton(
            parent,
            text=title,
            image=frames[0],
            selectimage=frames[1],
            variable=var,
            indicatoron=False,
            relief="flat",
            offrelief="flat",
            selectcolor=BG,
            activebackground=BG,
            bg=BG,
            bd=0,
            highlightthickness=1,
            highlightcolor=ICE,
            highlightbackground=BG,
            cursor="hand2",
            padx=p(3),
            pady=p(3),
        )
        switch.bind("<Return>", lambda e: switch.invoke())
        return switch

    def _row(
        self, parent: tk.Frame, obj: dict[str, Any], key: str, value: Any, caption: str = ""
    ) -> None:
        if isinstance(value, (list, dict)):
            self._collection(parent, obj, key, value)
            return
        p = self._p
        label, description = _LABELS.get(
            self.group + "." + key, _LABELS.get(key, (key.capitalize(), caption))
        )
        if self.group == "keys":
            label = "Spoken phrase" if key == "name" else "Key combination"
            description = "" if key == "name" else "For example, ctrl+shift+p"
        row = tk.Frame(parent, bg=BG)
        row.pack(fill="x", pady=(p(11), 0))
        left = tk.Frame(row, bg=BG)
        left.pack(side="left", fill="x", expand=True, padx=(0, p(10)))
        name = self._label(left, label)
        name.pack(anchor="w")
        if description:
            desc = tk.Label(
                left,
                text=description,
                bg=BG,
                fg=MUTED,
                font=self.small,
                anchor="w",
                justify="left",
                wraplength=p(270),
            )
            desc.pack(anchor="w", pady=(p(2), 0))
            left.bind("<Configure>", lambda e: desc.configure(wraplength=max(1, e.width - 4)))
        owner = row
        if isinstance(value, bool):
            var: tk.Variable = tk.BooleanVar(self, value=value)
            switch = self._switch(row, var, label)
            switch.pack(side="right")
            name.configure(cursor="hand2")
            name.bind("<Button-1>", lambda _: switch.invoke())
        elif key == "dictation":
            var = tk.StringVar(self, value=value)
            group = tk.Frame(row, bg=LINE)
            group.pack(side="right")
            for option in ("auto", "hex", "whisper"):
                pick = tk.Radiobutton(
                    group,
                    variable=var,
                    value=option,
                    text=option.capitalize(),
                    font=self.small,
                    fg=FG,
                    bg=FIELD,
                    activeforeground=FG,
                    activebackground=LINE,
                    selectcolor=theme.SELECTED,
                    relief="flat",
                    offrelief="flat",
                    bd=0,
                    highlightthickness=1,
                    highlightbackground=FIELD,
                    highlightcolor=ICE,
                    cursor="hand2",
                    indicatoron=False,
                    padx=p(10),
                    pady=p(7),
                )
                pick.pack(side="left")
        else:
            numeric = isinstance(self._schema.get(self.group, {}).get(key), (float, int))
            unit = "sec" if key.endswith("_s") else "ms" if key.endswith("_ms") else ""
            value = "" if value is None else value
            var = tk.StringVar(self, value=str(value))
            wide = key in (
                "exe",
                "url",
                "cwd",
                "novel_template",
                "search_template",
                "data_root",
                "profile",
                "path",
                "app_id",
            )
            box = tk.Frame(
                parent if wide else row, bg=FIELD, highlightthickness=1, highlightbackground=LINE
            )
            if wide:
                owner = box
                box.pack(fill="x", pady=(p(6), 0))
            else:
                box.pack(side="right")
            field = tk.Entry(
                box,
                textvariable=var,
                bg=FIELD,
                fg=FG,
                insertbackground=ICE,
                relief="flat",
                font=self.font,
                width=6 if numeric else 22,
                bd=0,
                highlightthickness=0,
                justify="right" if numeric else "left",
                selectbackground=theme.SELECTED,
            )
            field.pack(side="left", fill="x", expand=True, padx=p(10), pady=p(7))
            field.bind("<FocusIn>", lambda e: box.configure(highlightbackground=ICE))
            field.bind("<FocusOut>", lambda e: box.configure(highlightbackground=LINE))
            if unit:
                tk.Label(box, text=unit, bg=FIELD, fg=MUTED, font=self.small).pack(
                    side="left", padx=(0, p(8))
                )
        self._watch(owner, var, lambda *_: self._change(obj, key, var))
        tk.Frame(parent, bg=theme.BORDER_SUBTLE, height=1).pack(fill="x", pady=(p(11), 0))

    def _collection(self, parent: tk.Misc, obj: dict[str, Any], key: str, value: Any) -> None:
        box = tk.Frame(parent, bg=BG)
        box.pack(fill="x", pady=self._p(10))
        label, hint = _LABELS.get(key, (key.capitalize(), ""))
        self._label(box, label).pack(anchor="w")
        if hint:
            tk.Label(
                box,
                text=hint,
                bg=BG,
                fg=MUTED,
                font=self.small,
                wraplength=self._p(400),
                justify="left",
            ).pack(anchor="w", pady=(0, self._p(6)))
        entries = (
            [list(item) for item in value.items()]
            if isinstance(value, dict)
            else [[item] for item in value]
        )

        if isinstance(value, dict):
            entries = self._editing_links.setdefault(id(obj), entries)

        def redraw() -> None:
            for child in rows.winfo_children():
                child.destroy()
            for index, parts in enumerate(entries):
                line = tk.Frame(rows, bg=BG)
                line.pack(fill="x", pady=self._p(3))
                for column, part in enumerate(parts):
                    var = tk.StringVar(self, value=part)
                    field = tk.Entry(
                        line,
                        textvariable=var,
                        bg=FIELD,
                        fg=FG,
                        insertbackground=ICE,
                        relief="flat",
                        font=self.font,
                        highlightthickness=1,
                        highlightbackground=LINE,
                        highlightcolor=ICE,
                        width=10,
                    )
                    field.pack(
                        side="left", fill="x", expand=True, padx=(0, self._p(5)), ipady=self._p(5)
                    )

                    def changed(
                        *_: Any, i: int = index, j: int = column, v: tk.StringVar = var
                    ) -> None:
                        entries[i][j] = v.get()
                        sync()

                    self._watch(field, var, changed)

                def remove(i: int = index) -> None:
                    entries.pop(i)
                    sync()
                    redraw()

                self._button(line, "Remove", remove).pack(side="right")

        def sync() -> None:
            obj[key] = dict(entries) if isinstance(value, dict) else [parts[0] for parts in entries]
            self.on_change()

        def add() -> None:
            entries.append(["", ""] if isinstance(value, dict) else [""])
            sync()
            redraw()
            rows.winfo_children()[-1].winfo_children()[0].focus_set()

        rows = tk.Frame(box, bg=BG)
        rows.pack(fill="x")
        redraw()
        self._button(box, "+ Add link" if key == "links" else "+ Add item", add).pack(
            anchor="w", pady=self._p(4)
        )
        tk.Frame(parent, bg=LINE, height=1).pack(fill="x", pady=(self._p(6), 0))

    def _heading(self, text: str) -> None:
        tk.Label(
            self,
            text=_TITLES.get(text, text).upper(),
            bg=BG,
            fg=ICE,
            font=(theme.mono_family(self), -self._p(11), "bold"),
        ).pack(anchor="w", pady=(self._p(22), self._p(1)))

    def _add(self, group: str) -> None:
        template: Any = copy.deepcopy(_DYNAMIC.get(group, ""))
        self.dynamic[group].insert(0, {"name": "", "value": template})
        self.on_change()
        self.show(self.section)

    def _remove(self, group: str, entry: dict[str, Any]) -> None:
        self._editing_links.pop(id(entry["value"]), None)
        self.dynamic[group] = [item for item in self.dynamic[group] if item is not entry]
        self.on_change()
        self.show(self.section)

    def show(self, section: str) -> None:
        if section not in SECTIONS:
            raise ValueError(f"Unknown settings section: {section}")
        self.section = section
        for child in self.winfo_children():
            child.destroy()
        for group in _GROUPS[section]:
            self.group = group
            if group == "voice":
                for title, keys in _VOICE.items():
                    self._heading(title)
                    for key in keys:
                        self._row(self, self.values[group], key, self.values[group][key])
                continue
            self._heading(group)
            if group in self.dynamic:
                item_name = "shortcut" if group == "keys" else group.rstrip("s")
                if not self.dynamic[group] and group in _EMPTY:
                    tk.Label(
                        self,
                        text=_EMPTY[group],
                        bg=BG,
                        fg=MUTED,
                        font=self.small,
                        justify="left",
                        wraplength=self._p(410),
                    ).pack(anchor="w", pady=(self._p(7), 0))
                self._button(self, "+ Add " + item_name, partial(self._add, group)).pack(
                    anchor="w", pady=self._p(8)
                )
                for entry in self.dynamic[group]:
                    card = tk.Frame(self, bg=BG, highlightbackground=LINE, highlightthickness=1)
                    card.pack(fill="x", pady=self._p(8), padx=1)
                    inner = tk.Frame(card, bg=BG)
                    inner.pack(fill="x", padx=self._p(12), pady=self._p(8))
                    builtin = entry.get("builtin", False)
                    if builtin:
                        self._label(inner, entry["name"]).pack(anchor="w")
                    else:
                        self._row(inner, entry, "name", entry["name"], "Unique name")
                    val = entry["value"]
                    if isinstance(val, dict):
                        for key, value in val.items():
                            self._row(inner, val, key, value)
                    else:
                        self._row(inner, entry, "value", val, "Key combination")
                    if not builtin:
                        self._button(
                            inner,
                            "Remove " + item_name,
                            partial(self._remove, group, entry),
                        ).pack(anchor="e", pady=self._p(8))
            else:
                data = self.values.get(group, {})
                for key, value in data.items():
                    self._row(self, data, key, value)

    def collect(self) -> dict[str, Any]:
        result = copy.deepcopy(self.values)
        for group, entries in self.dynamic.items():
            output: dict[str, Any] = {}
            for entry in entries:
                name = str(entry["name"]).strip()
                if not name:
                    raise ValueError(f"{group}: each item needs a name")
                if name in output:
                    raise ValueError(f"{group}: duplicate name {name!r}")
                if group == "sites" and id(entry["value"]) in self._editing_links:
                    pairs = self._editing_links[id(entry["value"])]
                    if len(pairs) != len(dict(pairs)):
                        raise ValueError(f"Give each link in {name} a unique name.")
                output[name] = copy.deepcopy(entry["value"])
            result[group] = output
        # Use original field types to decode input, even after navigating between sections.
        return self._decode(result, self._schema)

    def _decode(self, result: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
        for group, fields in result.items():
            if group in _DYNAMIC:
                for name, item in fields.items():
                    self._decode_fields(item, _DYNAMIC[group], f"{group}.{name}")
            elif group != "keys" and isinstance(fields, dict):
                self._decode_fields(fields, schema.get(group, {}), group)
        return result

    def _decode_fields(self, fields: dict[str, Any], schema: dict[str, Any], group: str) -> None:
        for key, original in schema.items():
            if key not in fields:
                continue
            value = fields[key]
            try:
                if isinstance(original, bool):
                    fields[key] = bool(value)
                elif key.endswith("_s") and isinstance(original, (int, float)):
                    fields[key] = float(value)
                elif isinstance(original, int):
                    fields[key] = int(value)
                elif isinstance(original, float):
                    fields[key] = float(value)
                elif original is None:
                    fields[key] = value or None
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{group}: invalid {key.replace('_', ' ')}") from exc
