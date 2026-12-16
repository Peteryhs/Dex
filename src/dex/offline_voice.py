"""Local acoustic models for Hey Dex. Nothing here opens a mic or downloads on import."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

RATE = 16_000
PROFILE = "speaker.json"
KEYWORDS = Path(__file__).with_name("assets") / "hey-dex.txt"
# The small recognizer sometimes joins the two words or spells the name phonetically.
# These are only accepted after a separate acoustic keyword hit.
_PREFIX = re.compile(r"^(?:hey|hay|he) ?(?:dex|decks|dax|dacks|dacs|daks|dix|dicks)\b\s*", re.I)


def _audio(pcm: bytes) -> Any:
    import numpy as np

    return np.frombuffer(pcm, dtype="int16").astype("float32") / 32768


def _paths(root: Path, prefix: str) -> dict[str, str]:
    paths = {n: root / f"{prefix}-{n}.onnx" for n in ("encoder", "decoder", "joiner")}
    paths["tokens"] = root / f"{prefix}-tokens.txt"
    if not all(p.is_file() for p in paths.values()):
        raise ValueError("Missing speech models. Run dex voice setup first.")
    return {k: str(v) for k, v in paths.items()}


class Speaker:
    """CAMPPlus voice embeddings. A convenience filter, not replay protection."""

    def __init__(self, root: Path) -> None:
        import sherpa_onnx as sherpa

        path = root / "speaker.onnx"
        if not path.is_file():
            raise ValueError("Run dex voice setup --speaker before enrollment.")
        cfg = sherpa.SpeakerEmbeddingExtractorConfig(model=str(path), num_threads=1)
        self.extractor = sherpa.SpeakerEmbeddingExtractor(cfg)
        self.path = root / PROFILE

    def embedding(self, pcm: bytes) -> Any:
        import numpy as np

        stream = self.extractor.create_stream()
        stream.accept_waveform(RATE, _audio(pcm))
        stream.input_finished()
        if not self.extractor.is_ready(stream):
            raise ValueError("Too little speech to identify a speaker")
        vector = np.array(self.extractor.compute(stream))
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm < 1e-6:
            raise ValueError("Invalid voice sample")
        return vector / norm

    def enroll(self, samples: list[bytes]) -> None:
        import numpy as np

        if len(samples) < 3:
            raise ValueError("Record at least three samples")
        vectors = np.stack([self.embedding(s) for s in samples])
        if np.min(vectors @ vectors.T) < 0.25:
            raise ValueError("Samples sound too different. Try again in a quiet room.")
        center = vectors.mean(axis=0)
        center /= np.linalg.norm(center)
        # Restrictive permissions on POSIX, inherited per-user ACL on Windows.
        with tempfile.NamedTemporaryFile(dir=self.path.parent, mode="w", delete=False) as out:
            json.dump({"version": 1, "center": center.tolist()}, out, allow_nan=False)
        os.replace(out.name, self.path)

    def load(self) -> Any:
        import numpy as np

        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            center = np.array(data["center"], dtype=float)
            if (
                data["version"] == 1
                and center.shape == (self.extractor.dim,)
                and np.isclose(np.linalg.norm(center), 1)
            ):
                return center
        except (OSError, ValueError, TypeError, KeyError):
            pass
        raise ValueError("Missing or damaged voice profile. Run dex voice enroll.")


class OfflineVoice:
    def __init__(self, root: Path, speaker_only: bool, threshold: float) -> None:
        paths = _paths(root, "kws")
        self.asr_paths = _paths(root, "asr")
        import sherpa_onnx as sherpa

        self.speaker = Speaker(root) if speaker_only else None
        self.center = self.speaker.load() if self.speaker else None
        self.threshold = threshold
        self.kws = sherpa.KeywordSpotter(
            **paths,
            keywords_file=str(KEYWORDS),
            num_threads=1,
            keywords_score=3.5,
            keywords_threshold=0.035,
        )
        self.asr: Any = None

    def _wake(self, pcm: bytes) -> bool:
        # Only inspect the beginning of an utterance. Flush the streaming encoder.
        stream = self.kws.create_stream()
        stream.accept_waveform(RATE, _audio(pcm[: 4 * RATE] + bytes(RATE)))
        stream.input_finished()
        while self.kws.is_ready(stream):
            self.kws.decode_stream(stream)
            if self.kws.get_result(stream):
                return True
        return False

    def recognize(self, pcm: bytes, awake: bool) -> str | None:
        """None = ignore, empty = wake only, otherwise a verified command."""
        if not awake and not self._wake(pcm):
            return None
        if self.speaker:
            # Fail closed if the profile was removed during a session.
            if not self.speaker.path.is_file():
                raise ValueError("Voice profile removed. Run dex voice enroll.")
            try:
                vector = self.speaker.embedding(pcm)
            except ValueError:
                return None
            if float(vector @ self.center) < self.threshold:
                return None
        if self.asr is None:
            import sherpa_onnx as sherpa

            self.asr = sherpa.OfflineRecognizer.from_transducer(**self.asr_paths, num_threads=1)
        stream = self.asr.create_stream()
        stream.accept_waveform(RATE, _audio(pcm))
        self.asr.decode_stream(stream)
        text = " ".join(stream.result.text.casefold().split())
        if match := _PREFIX.match(text):
            return text[match.end() :]
        return text if awake and text else None

    def release(self) -> None:
        self.asr = None
