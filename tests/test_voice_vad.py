import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from dex.voice_vad import make_vad


def test_stream_frames_and_drain_completed_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    np = pytest.importorskip("numpy")
    (tmp_path / "silero_vad.onnx").touch()
    windows: list[Any] = []

    class Detector:
        def __init__(self, config: Any) -> None:
            self.queued = False

        def accept_waveform(self, samples: Any) -> None:
            windows.append(samples.copy())
            self.queued = True

        def empty(self) -> bool:
            return not self.queued

        def pop(self) -> None:
            self.queued = False

        def is_speech_detected(self) -> bool:
            return bool(windows)

    module = SimpleNamespace(
        SileroVadModelConfig=lambda **kw: kw,
        VadModelConfig=lambda **kw: kw,
        VoiceActivityDetector=Detector,
    )
    monkeypatch.setitem(sys.modules, "sherpa_onnx", module)
    vad = make_vad(tmp_path)
    frame = np.full(480, 16384, dtype="<i2").tobytes()
    assert not vad(frame)
    assert vad(frame)
    assert len(windows) == 1
    np.testing.assert_array_equal(windows[0], np.full(512, 0.5, dtype=np.float32))
    with pytest.raises(ValueError, match="30 ms"):
        vad(b"short")
