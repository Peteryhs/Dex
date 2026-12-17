"""A segmented equalizer that samples the latest voice levels on the Tk thread."""

from __future__ import annotations

import tkinter as tk

from dex.ui import theme
from dex.ui.motion import animations_enabled
from dex.voice_spectrum import BANDS, SILENCE, VoiceSpectrum

_STEPS = 10


class SpectrumView(tk.Canvas):
    def __init__(self, parent: tk.Frame, source: VoiceSpectrum, scale: float) -> None:
        def px(n: float) -> int:
            return round(n * scale)

        width = px(5 * BANDS)
        super().__init__(
            parent, width=width, height=px(40), bg=theme.CARD, bd=0, highlightthickness=0
        )
        self.source = source
        self._job: str | None = None
        self._bars = []
        self._levels = list(SILENCE)
        self._peaks = list(SILENCE)
        # Precompute the grid at native DPI. Only the active block and peak move.
        self._rows = [px(40 - i * 4) for i in range(_STEPS + 1)]
        self._led = px(3)
        for i in range(BANDS):
            x = px(1 + 5 * i)
            color = theme.lerp_color(theme.ICE, theme.ACCENT, i / (BANDS - 1))
            self.create_rectangle(x, 0, x + self._led, px(40), fill=theme.SURFACE, outline="")
            bar = self.create_rectangle(x, 0, x + self._led, px(40), fill=color, outline="")
            peak = self.create_rectangle(x, 0, x + self._led, self._led, fill=theme.FG, outline="")
            self._bars.append((x, bar, peak))
        for top in self._rows[1:]:
            self.create_rectangle(
                0, top + self._led, width, top + px(4), fill=theme.CARD, outline=""
            )
        self.bind("<Destroy>", lambda _: self.stop())

    def start(self) -> None:
        if self._job is not None:
            return
        self.source.listen(True)
        self._smooth = animations_enabled()
        self._drawn = [(-1, -1)] * BANDS
        self._tick()

    def stop(self) -> None:
        self.source.listen(False)
        if self._job is not None:
            self.after_cancel(self._job)
            self._job = None
        self._levels = list(SILENCE)
        self._peaks = list(SILENCE)

    def _tick(self) -> None:
        values = self.source.read()
        moving = False
        for i, (x, bar, peak) in enumerate(self._bars):
            target = _STEPS * values[i]
            if self._smooth:
                # Fast attack, slower release, with a separate peak that trails the signal.
                target = max(target, self._levels[i] - 1.25)
                self._peaks[i] = max(target, self._peaks[i] - 0.55)
                moving |= self._peaks[i] > 0
            self._levels[i] = target
            h, cap = round(target), round(self._peaks[i])
            if self._drawn[i] != (h, cap):
                self._drawn[i] = (h, cap)
                self.coords(bar, x, self._rows[h], x + self._led, self._rows[0])
                y = self._rows[cap]
                self.coords(peak, x, y, x + self._led, y + self._led)
        self._job = self.after(33 if moving else 100, self._tick)
