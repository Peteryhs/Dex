from unittest.mock import Mock

import pytest

from dex import voice_spectrum as spectrum
from dex.voice_capture import FRAME_BYTES, RATE


def test_frequencies_and_volume() -> None:
    np = pytest.importorskip("numpy")
    samples = np.arange(FRAME_BYTES // 2) / RATE

    def tone(hz: int, amplitude: int) -> bytes:
        return (amplitude * np.sin(2 * np.pi * hz * samples)).astype("<i2").tobytes()

    low = spectrum.band_levels(tone(250, 8000))
    high = spectrum.band_levels(tone(4000, 8000))
    combined = spectrum.band_levels(tone(250, 8000) + tone(4000, 8000))
    assert len(low) == len(high) == 24
    assert low.index(max(low)) < high.index(max(high))
    assert max(combined[:10]) > 0.8 and max(combined[15:]) > 0.8
    assert 0 < max(spectrum.band_levels(tone(250, 800))) < max(low) <= 1
    assert spectrum.band_levels(bytes(FRAME_BYTES)) == spectrum.SILENCE
    assert spectrum.band_levels(b"") == spectrum.SILENCE


def test_no_idle_work_or_stale_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Mock(return_value=1.0)
    levels = (0.8,) * spectrum.BANDS
    analyze = Mock(return_value=levels)
    monkeypatch.setattr(spectrum, "band_levels", analyze)
    monkeypatch.setattr(spectrum, "time", Mock(monotonic=clock))
    source = spectrum.VoiceSpectrum()
    source.feed(b"armed")
    analyze.assert_not_called()
    source.listen(True)
    source.feed(b"active")
    assert source.read() == levels
    clock.return_value = 1.25
    assert source.read() == spectrum.SILENCE

    def switch_during_analysis(pcm: bytes) -> tuple[float, ...]:
        source.listen(False)
        source.listen(True)
        return levels

    analyze.side_effect = switch_during_analysis
    source.feed(b"previous turn")
    assert source.read() == spectrum.SILENCE


def test_meter_failure_does_not_abort_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    analyze = Mock(side_effect=ImportError)
    monkeypatch.setattr(spectrum, "band_levels", analyze)
    source = spectrum.VoiceSpectrum()
    source.listen(True)
    source.feed(b"one")
    source.feed(b"two")
    assert source.read() == spectrum.SILENCE
    analyze.assert_called_once()
