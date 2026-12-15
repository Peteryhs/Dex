"""Small always-on-top "recording" badge shown while a workflow is being recorded."""

from __future__ import annotations

import sys
import tkinter as tk

from dex.ui.format import FAIL
from dex.ui.palette import BG, COLORS, FG

NO_ACTIVATE = 0x08000000
TOOL_WINDOW = 0x00000080
GWL_EXSTYLE = -20


def indicator_text(name: str, steps: int, hotkey: str) -> str:
    unit = "step" if steps == 1 else "steps"
    return f'recording "{name}" \u00b7 {steps} {unit} \u00b7 {hotkey} to finish'


class RecordingIndicator:
    def __init__(self, root: tk.Tk, hotkey_label: str) -> None:
        self.hotkey = hotkey_label
        self.name = ""
        self.steps = 0
        self.visible = False
        self.window = tk.Toplevel(root)
        self.window.withdraw()
        self.window.overrideredirect(True)
        self.window.attributes("-topmost", True)
        self.window.configure(bg=BG, highlightthickness=1, highlightbackground="#3a3f4b")
        self.dot = tk.Label(
            self.window, text="\u25cf", bg=BG, fg=COLORS[FAIL], font=("Segoe UI", 11)
        )
        self.label = tk.Label(self.window, text="", bg=BG, fg=FG, font=("Segoe UI", 10))
        self.dot.pack(side="left", padx=(10, 4), pady=6)
        self.label.pack(side="left", padx=(0, 12), pady=6)

    def text(self) -> str:
        return str(self.label.cget("text"))

    def update(self, name: str, steps: int) -> None:
        self.name, self.steps = name, steps
        self.label.configure(text=indicator_text(name, steps, self.hotkey))
        if self.visible:
            self._place()

    def _place(self) -> None:
        self.window.update_idletasks()
        width = self.window.winfo_reqwidth()
        x = (self.window.winfo_screenwidth() - width) // 2
        self.window.geometry(f"+{x}+12")

    def show(self) -> None:
        self.visible = True
        self._place()
        self.window.deiconify()
        self.window.attributes("-topmost", True)
        self._no_focus()

    def hide(self) -> None:
        self.visible = False
        self.window.withdraw()

    def _no_focus(self) -> None:
        if sys.platform != "win32":
            return
        try:
            import ctypes

            from dex.adapters import winutil

            hwnd = winutil.tk_toplevel_hwnd(self.window.winfo_id())
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | NO_ACTIVATE | TOOL_WINDOW)
        except Exception:
            pass

    def destroy(self) -> None:
        try:
            self.window.destroy()
        except tk.TclError:
            pass
