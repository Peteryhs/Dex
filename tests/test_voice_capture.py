from typing import Any

import pytest

from dex import voice_capture as capture


@pytest.mark.parametrize("rate", [16000, 44100, 48000])
def test_resampling_is_continuous_across_irregular_callbacks(rate: int) -> None:
    np = pytest.importorskip("numpy")
    samples = np.arange(rate * 2, dtype=np.int16)
    whole = capture._Resampler(rate).feed(samples.tobytes())
    converter = capture._Resampler(rate)
    pieces = b"".join(
        converter.feed(samples[i : i + 337].tobytes()) for i in range(0, len(samples), 337)
    )
    assert pieces == whole
    assert len(pieces) % capture.FRAME_BYTES == 0
    assert len(pieces) >= 16000 * 2 * 2 - capture.FRAME_BYTES * 2


def test_default_device_alternate_rate_before_other_device(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capture.time, "sleep", lambda _: None)
    calls: list[tuple[int | None, int]] = []

    class SD:
        def check_input_settings(self, **kwargs: Any) -> None:
            if kwargs["samplerate"] == 44100:
                raise ValueError("unsupported")

        def RawInputStream(self, **kwargs: Any) -> str:
            calls.append((kwargs["device"], kwargs["samplerate"]))
            if kwargs["samplerate"] == 16000:
                raise ValueError("unsupported")
            return "opened"

    assert capture._open_input(SD(), lambda *_: None) == "opened"
    assert calls[-1] == (None, 48000)


def test_resampling_filters_high_frequencies() -> None:
    np = pytest.importorskip("numpy")

    def power(hz: int) -> float:
        sine = np.sin(np.arange(48000) * (2 * np.pi * hz / 48000)) * 12000
        result = capture._Resampler(48000).feed(sine.astype("<i2").tobytes())
        return float(np.std(np.frombuffer(result, dtype="<i2")[100:]))

    assert power(11000) < 0.01 * power(1000)
