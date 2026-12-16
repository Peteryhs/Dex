"""Local acoustic models for Hey Dex. Nothing here opens a mic or downloads on import."""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any

log = logging.getLogger("dex.voice")

RATE = 16_000
PROFILE = "speaker.json"
KEYWORDS = Path(__file__).with_name("assets") / "hey-dex.txt"
# The small recognizer sometimes joins the two words or spells the name phonetically.
# These are only accepted after a separate acoustic keyword hit.
_PREFIX = re.compile(
    r"^(?:hey|hay|he|a|ah) ?(?:dex|decks|dax|dacks|dacs|daks|dix|dicks)\b\s*", re.I
)


def _audio(pcm: bytes) -> Any:
    import numpy as np

    return np.frombuffer(pcm, dtype="int16").astype("float32") / 32768


def _paths(root: Path, prefix: str) -> dict[str, str]:
    paths = {n: root / f"{prefix}-{n}.onnx" for n in ("encoder", "decoder", "joiner")}
    paths["tokens"] = root / f"{prefix}-tokens.txt"
    if not all(p.is_file() for p in paths.values()):
        raise ValueError("Missing speech models. Run dex voice setup first.")
    return {k: str(v) for k, v in paths.items()}


def _spotter(root: Path, paths: int) -> Any:
    import sherpa_onnx as sherpa

    return sherpa.KeywordSpotter(
        **_paths(root, "kws"),
        keywords_file=str(KEYWORDS),
        num_threads=1,
        max_active_paths=paths,
        keywords_score=3.5,
        keywords_threshold=0.035,
    )


def _detect(spotter: Any, pcm: bytes) -> bool:
    # The segmenter already captured trailing silence. For long utterances only
    # inspect the first two seconds. There is no reason to decode a padded tail.
    stream = spotter.create_stream()
    stream.accept_waveform(RATE, _audio(pcm[: 4 * RATE]))
    stream.input_finished()
    while spotter.is_ready(stream):
        spotter.decode_stream(stream)
        if spotter.get_result(stream):
            return True
    return False


def _after_wake_name(text: str) -> str | None:
    """The spotter heard the wake phrase, so the words start with the name.

    The small recogniser often spells "Hey Dex" differently ("a text", "hey there").
    Drop up to four leading words and keep the rest when it parses as a command.
    """
    from dex.nlp.grammar import parse_whole_clause, starts_with_verb
    from dex.workflows.words import workflow_words

    words = text.split()
    for count in range(1, min(len(words), 5)):
        rest = " ".join(words[count:])
        if rest and (starts_with_verb(rest) or parse_whole_clause(rest) or workflow_words(rest)):
            return rest
    return None


class WakeStream:
    """Streaming keyword check: feed frames while speech is still arriving.

    Lets the listener light the listening badge the moment the wake phrase is heard,
    without waiting for the whole sentence and its trailing pause.
    """

    def __init__(self, spotter: Any) -> None:
        self.spotter = spotter
        self.stream: Any = None

    def reset(self) -> None:
        self.stream = None

    def feed(self, pcm: bytes) -> bool:
        if self.stream is None:
            self.stream = self.spotter.create_stream()
        self.stream.accept_waveform(RATE, _audio(pcm))
        while self.spotter.is_ready(self.stream):
            self.spotter.decode_stream(self.stream)
            if self.spotter.get_result(self.stream):
                self.stream = None
                return True
        return False


def calibrate_wake(root: Path, samples: list[tuple[bytes, bool]]) -> tuple[int, int]:
    """Prefer the smallest search that detects the most wake prompts without false hits."""
    best, hits = 2, 0
    for paths in (2, 4):
        spotter = _spotter(root, paths)
        matches = 0
        for pcm, wake in samples:
            if _detect(spotter, pcm):
                if not wake:
                    break
                matches += 1
        else:
            if matches > hits:
                best, hits = paths, matches
        del spotter
    if not hits:
        raise ValueError("Couldn't distinguish Hey Dex from other speech. Try a quieter room.")
    return best, hits


class Speaker:
    """CAMPPlus voice embeddings for local speaker filtering."""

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

    def enroll(self, samples: list[bytes], *, wake_paths: int = 2) -> None:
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
            json.dump(
                {"version": 1, "center": center.tolist(), "wake_paths": wake_paths},
                out,
                allow_nan=False,
            )
        os.replace(out.name, self.path)

    def load(self) -> Any:
        import numpy as np

        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            # Profiles created before calibration used the four-path search.
            paths = data.get("wake_paths", 4) if isinstance(data, dict) else None
            if type(paths) is not int or paths not in (2, 4):
                raise ValueError("Invalid keyword search setting")
            self.wake_paths = paths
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
        self.asr_paths = _paths(root, "asr")
        self.speaker = Speaker(root) if speaker_only else None
        self.center = self.speaker.load() if self.speaker else None
        self.threshold = threshold
        self.kws = _spotter(root, self.speaker.wake_paths if self.speaker else 2)
        self.asr: Any = None
        self.diagnostic = ""

    def _wake(self, pcm: bytes) -> bool:
        return _detect(self.kws, pcm)

    def wake_stream(self) -> WakeStream:
        """Incremental keyword check over live frames, for an immediate listening cue."""
        return WakeStream(self.kws)

    def recognize(self, pcm: bytes, awake: bool) -> str | None:
        """None = ignore, empty = wake only, otherwise a verified command."""
        self.diagnostic = ""
        if not awake and not self._wake(pcm):
            self.diagnostic = "No wake detected. Start the sentence with Hey Dex."
            return None
        if self.speaker:
            # Fail closed if the profile was removed during a session.
            if not self.speaker.path.is_file():
                raise ValueError("Voice profile removed. Run dex voice enroll.")
            try:
                vector = self.speaker.embedding(pcm)
            except ValueError:
                self.diagnostic = "Too little clear speech to check the speaker."
                return None
            score = float(vector @ self.center)
            if not score >= self.threshold:
                self.diagnostic = (
                    f"Speaker match {score:.2f} below {self.threshold:.2f}. "
                    "Try a longer command or repeat enrollment with this microphone."
                )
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
        log.info("keyword matched, transcript %r did not start with the wake phrase", text)
        if trimmed := _after_wake_name(text):
            return trimmed
        if not awake:
            if len(text.split()) <= 3:
                # The spotter heard the wake phrase and nothing longer: treat it as a
                # standalone wake ("a dex", "hey there") rather than discarding it.
                return ""
            self.diagnostic = "Keyword detected, but the transcript did not start with Hey Dex."
            return None
        return text or None

    def release(self) -> None:
        self.asr = None
