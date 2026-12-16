"""Streaming, offline Silero speech detection for 16 kHz microphone frames."""

from collections.abc import Callable
from pathlib import Path


def make_vad(root: Path) -> Callable[[bytes], bool]:
    """Return a stateful detector accepting 30 ms mono PCM16 frames."""
    import numpy as np
    import sherpa_onnx as sherpa

    model = root / "silero_vad.onnx"
    if not model.is_file():
        raise ValueError("Missing voice activity model. Run dex voice setup first.")
    config = sherpa.VadModelConfig(
        silero_vad=sherpa.SileroVadModelConfig(
            model=str(model), min_speech_duration=0.032, min_silence_duration=0.1
        ),
        sample_rate=16000,
        num_threads=1,
    )
    detector = sherpa.VoiceActivityDetector(config)
    pending = np.empty(0, dtype=np.float32)

    def is_speech(frame: bytes) -> bool:
        nonlocal pending
        if len(frame) != 960:
            raise ValueError("Expected a 30 ms mono PCM16 frame at 16 kHz")
        samples = np.frombuffer(frame, dtype="<i2").astype(np.float32) / 32768.0
        pending = np.concatenate((pending, samples))
        while len(pending) >= 512:
            detector.accept_waveform(pending[:512])
            pending = pending[512:]
            while not detector.empty():
                detector.pop()
        return bool(detector.is_speech_detected())

    return is_speech
