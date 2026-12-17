"""A latest-only spectrum for the voice pill. No Tk or extra capture stream."""

from __future__ import annotations

import logging
import time
from functools import lru_cache
from typing import Any

from dex.voice_capture import BLOCK, FRAME_BYTES

# Edges in 31.25 Hz bins of a 512-point FFT at 16 kHz. Keep individual
# low harmonics, then group progressively wider bands up to 7.5 kHz.
_EDGES = (
    2,
    3,
    4,
    5,
    6,
    7,
    9,
    11,
    13,
    16,
    19,
    23,
    28,
    34,
    41,
    50,
    60,
    73,
    88,
    106,
    128,
    154,
    185,
    211,
    240,
)
BANDS = len(_EDGES) - 1
SILENCE = (0.0,) * BANDS


@lru_cache(maxsize=1)
def _window() -> Any:
    import numpy as np

    window = np.hanning(FRAME_BYTES // 2)
    return (window * (2 / (32768 * window.sum()))).astype(np.float32)


def band_levels(pcm: bytes) -> tuple[float, ...]:
    """Peak amplitude per band across a block of 30 ms mono PCM frames."""
    import numpy as np

    frames = min(BLOCK, len(pcm) // FRAME_BYTES)
    if not frames:
        return SILENCE
    # Skip excess whole frames if the audio driver delivered a larger block.
    skip = max(0, len(pcm) // FRAME_BYTES - frames) * FRAME_BYTES
    samples = np.frombuffer(pcm, dtype="<i2", count=frames * FRAME_BYTES // 2, offset=skip)
    windowed = samples.reshape(frames, -1) * _window()
    peaks = np.abs(np.fft.rfft(windowed, n=512)).max(axis=0)
    bands = np.maximum.reduceat(peaks, _EDGES)[:-1]
    # A fixed dB scale keeps silence quiet rather than normalizing room noise.
    db = 20 * np.log10(np.maximum(bands, 1e-6))
    return tuple(np.clip((db + 64) / 54, 0, 1).tolist())


class VoiceSpectrum:
    """Worker publishes amplitudes, Tk samples them. Never retain microphone data."""

    def __init__(self) -> None:
        self._session: object | None = None
        self._latest: tuple[object, float, tuple[float, ...]] | None = None
        self._failed = False

    def listen(self, active: bool) -> None:
        if active and self._session is None:
            self._session = object()
        elif not active:
            self._session = None
            self._latest = None

    def feed(self, pcm: bytes) -> None:
        session = self._session
        if session is None or self._failed:
            return
        try:
            levels = band_levels(pcm)
        except Exception:
            # Display failures must never stop recognition or dictation.
            self._failed = True
            logging.getLogger(__name__).exception("Voice spectrum unavailable")
            return
        self._latest = (session, time.monotonic(), levels)

    def read(self) -> tuple[float, ...]:
        snapshot = self._latest
        if snapshot is None or snapshot[0] is not self._session:
            return SILENCE
        # A disconnected device or a stalled decoder must not freeze a peak.
        return snapshot[2] if time.monotonic() - snapshot[1] < 0.24 else SILENCE
