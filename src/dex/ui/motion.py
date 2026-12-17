"""Short, interruptible transitions on the Tk thread. No timer while idle."""

from __future__ import annotations

import sys
import tkinter as tk
from collections.abc import Callable
from time import monotonic


def animations_enabled() -> bool:
    if sys.platform != "win32":
        return True
    import ctypes

    # SPI_GETCLIENTAREAANIMATION reflects Windows' Animation effects setting.
    enabled = ctypes.c_int()
    try:
        ok = ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0)
    except (OSError, AttributeError):
        return False
    return bool(ok and enabled.value)


class Motion:
    def __init__(self, root: tk.Misc, enabled: bool) -> None:
        self.root = root
        self.enabled = enabled
        self.jobs: dict[str, str] = {}

    def cancel(self, name: str) -> None:
        job = self.jobs.pop(name, None)
        if job is not None:
            self.root.after_cancel(job)

    def stop(self) -> None:
        for name in tuple(self.jobs):
            self.cancel(name)

    def run(self, name: str, ms: int, draw: Callable[[float], None]) -> None:
        """Replace a transition, dropping late frames instead of queueing them."""
        self.cancel(name)
        if not self.enabled or ms <= 0:
            draw(1.0)
            return
        start = monotonic()

        def step() -> None:
            self.jobs.pop(name, None)
            progress = min(1.0, (monotonic() - start) * 1000 / ms)
            draw(progress)
            if progress < 1.0:
                self.jobs[name] = self.root.after(16, step)

        step()
