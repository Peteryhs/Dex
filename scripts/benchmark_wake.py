"""Compare local keyword CPU cost on a folder of non-wake speech. No mic or dispatch."""

from __future__ import annotations

import argparse
import statistics
import time
import wave
from collections.abc import Callable
from pathlib import Path

from dex.config import default_data_dir
from dex.handsfree import FRAME_BYTES, Segmenter
from dex.offline_voice import RATE, _audio, _detect, _spotter


def segment(path: Path, root: Path) -> bytes:
    from dex.voice_vad import make_vad

    with wave.open(str(path)) as wav:
        if (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) != (1, RATE, 2):
            raise ValueError(f"{path.name} needs 16 kHz, mono, 16-bit PCM")
        audio = bytes(RATE) + wav.readframes(10 * RATE) + bytes(40000)
    vad = make_vad(root)
    detector = Segmenter(10)
    for offset in range(0, len(audio) - FRAME_BYTES + 1, FRAME_BYTES):
        frame = audio[offset : offset + FRAME_BYTES]
        if pcm := detector.feed(frame, vad(frame)):
            return pcm
    raise ValueError(f"No short speech segment in {path.name}")


def measure(name: str, detect: Callable[[bytes], bool], clips: list[bytes]) -> None:
    times = []
    matches = 0
    for _ in range(3):
        start = time.process_time()
        matches = sum(detect(pcm) for pcm in clips)
        times.append(time.process_time() - start)
    print(
        f"{name}  {statistics.median(times):.3f} CPU seconds, {matches}/{len(clips)} keyword hits"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="WAV files, one short utterance each")
    parser.add_argument("--models", type=Path, default=default_data_dir() / "voice")
    args = parser.parse_args()
    clips = [segment(p, args.models) for p in sorted(args.folder.glob("*.wav"))]
    if not clips:
        parser.error("No WAV files found")
    original = _spotter(args.models, 2)
    current = _spotter(args.models, 4)

    def baseline(pcm: bytes) -> bool:
        # The previous spotter appended half a second of synthetic silence.
        stream = original.create_stream()
        stream.accept_waveform(RATE, _audio(pcm[: 4 * RATE] + bytes(RATE)))
        stream.input_finished()
        while original.is_ready(stream):
            original.decode_stream(stream)
            if original.get_result(stream):
                return True
        return False

    measure("Original", baseline, clips)
    measure("Current default", lambda pcm: _detect(current, pcm), clips)


if __name__ == "__main__":
    main()
