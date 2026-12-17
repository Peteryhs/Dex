"""Local acoustic models for Hey Dex. Nothing here opens a mic or downloads on import."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from dex.adapters.hex_bridge import HexError
from dex.adapters.hex_speech import HexSpeech
from dex.config import VoiceConfig

RATE = 16_000
PROFILE = "speaker.json"
KEYWORDS = Path(__file__).with_name("assets") / "hey-dex.txt"
# Whisper punctuates short addresses ("Hey, Dex!"). Never use spelling alone to wake.
_PREFIX = re.compile(
    r"^(?:hey|hay|he|a|ah)[, .!?-]*(?:dex|decks|dax|dacks|dacs|daks|dix|dicks|tex)\b"
    r"[\s,.!?;:…–—-]*",
    re.I,
)
_REPEAT = re.compile(r"\b(\w+(?: \w+){0,3}?)(?: \1){3,}\b", re.I)
WHISPER_FILES = ("whisper-encoder.onnx", "whisper-decoder.onnx", "whisper-tokens.txt")


def whisper_installed(root: Path) -> bool:
    return all((root / name).is_file() for name in WHISPER_FILES)


def dex_capture(root: Path, config: VoiceConfig) -> bool:
    """Keep the original Hex CLI shortcut for installations without Dex audio support."""
    return (
        config.wake_enabled or config.dictation == "whisper" or (root / "silero_vad.onnx").is_file()
    )


def selected_hex(config: VoiceConfig) -> HexSpeech | None:
    if config.dictation != "whisper":
        server = HexSpeech.discover()
        if server and server.ready():
            return server
    return None


def speech_label(root: Path, config: VoiceConfig) -> str:
    if not dex_capture(root, config):
        return "Hex CLI"
    if server := selected_hex(config):
        return f"Hex · {server.model} ({server.language})"
    if config.dictation == "hex" or (config.dictation == "auto" and not whisper_installed(root)):
        return "Hex unavailable · start Hex and select a downloaded model"
    return "Whisper base.en"


class Transcriber:
    """Re-read the active Hex selection each turn. Only cache a local fallback while awake."""

    def __init__(self, root: Path, config: VoiceConfig):
        self.root = root
        self.config = config
        self.whisper: Whisper | None = None

    def transcribe(self, pcm: bytes) -> str:
        if server := selected_hex(self.config):
            self.whisper = None
            return server.transcribe(pcm)
        if self.config.dictation == "hex" or (
            self.config.dictation == "auto" and not whisper_installed(self.root)
        ):
            raise HexError("Start Hex and select a downloaded model, then try again.")
        if self.whisper is None:
            self.whisper = Whisper(self.root)
        return self.whisper.transcribe(pcm)


class Whisper:
    """CPU-only Whisper base.en. Keep each input within its 30-second context."""

    def __init__(self, root: Path) -> None:
        if not whisper_installed(root):
            raise ValueError("Missing Whisper base.en. Run dex voice setup, then restart Dex.")
        import sherpa_onnx as sherpa

        encoder, decoder, tokens = (str(root / name) for name in WHISPER_FILES)
        self.model = sherpa.OfflineRecognizer.from_whisper(
            encoder=encoder,
            decoder=decoder,
            tokens=tokens,
            language="en",
            task="transcribe",
            provider="cpu",
            num_threads=2,
        )

    def transcribe(self, pcm: bytes) -> str:
        import numpy as np

        audio = _audio(pcm)
        parts = []
        while len(audio):
            end = len(audio)
            if end > 28 * RATE:
                # Split long dictation near a pause instead of cutting at a fixed syllable.
                window = audio[24 * RATE : 28 * RATE].reshape(-1, RATE // 10)
                end = 24 * RATE + int(np.argmin(np.mean(window * window, axis=1))) * (RATE // 10)
                end += RATE // 20
            chunk, audio = audio[:end], audio[end:]
            if np.max(np.abs(chunk)) < 1e-4:
                continue
            stream = self.model.create_stream()
            stream.accept_waveform(RATE, chunk)
            self.model.decode_stream(stream)
            text = " ".join(stream.result.text.split())
            # Repetition is a common decoder failure on brief or noisy utterances.
            # Reject the entire turn rather than executing a partial command.
            if not text or _REPEAT.search(re.sub(r"[^\w ]", "", text)):
                return ""
            parts.append(text)
        return " ".join(parts)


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
        keywords_score=3.0 if paths == 4 else 3.5,
        keywords_threshold=0.02 if paths == 4 else 0.035,
    )


def _detect(spotter: Any, pcm: bytes) -> bool:
    stream = WakeStream(spotter)
    return stream.feed(pcm) or stream.finish()


def _after_wake_name(text: str) -> str | None:
    """Only remove a recognizable address. Never skip an intervening negation."""
    from dex.discovery import spoken_discovery
    from dex.nlp.grammar import parse_whole_clause, starts_with_verb
    from dex.workflows.words import workflow_words

    address = _PREFIX.match(text) or re.match(
        r"^(?:hadex|8x|hey[, ]+there)\b[\s,.!?;:…–—-]*", text, re.I
    )
    if address:
        rest = text[address.end() :]
        if rest and (
            starts_with_verb(rest) or parse_whole_clause(rest) or workflow_words(rest)
            or spoken_discovery(rest)
        ):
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
        self.last_token_s: float | None = None
        self.remaining = 4 * RATE

    def reset(self) -> None:
        self.stream = None
        self.last_token_s = None
        self.remaining = 4 * RATE

    def feed(self, pcm: bytes) -> bool:
        if not self.remaining:
            return False
        if self.stream is None:
            self.stream = self.spotter.create_stream()
        pcm = pcm[: self.remaining]
        self.remaining -= len(pcm)
        self.stream.accept_waveform(RATE, _audio(pcm))
        return self._decode()

    def finish(self) -> bool:
        # Flush the last partial encoder window, particularly for a standalone wake.
        if self.stream is None:
            return False
        self.stream.accept_waveform(RATE, _audio(bytes(RATE)))
        self.stream.input_finished()
        return self._decode()

    def _decode(self) -> bool:
        while self.spotter.is_ready(self.stream):
            self.spotter.decode_stream(self.stream)
            # Reading the binding consumes the hit. Fetch the name and token
            # timestamps together, before another decode can clear the result.
            result = self.spotter.keyword_spotter.get_result(self.stream)
            if result.keyword:
                self.last_token_s = result.timestamps[-1] if result.timestamps else None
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
    def __init__(
        self, root: Path, speaker_only: bool, threshold: float, config: VoiceConfig | None = None
    ) -> None:
        self.config = config or VoiceConfig()
        if self.config.dictation == "whisper" and not whisper_installed(root):
            raise ValueError("Missing Whisper base.en. Run dex voice setup, then restart Dex.")
        self.root = root
        self.speaker = Speaker(root) if speaker_only else None
        self.center = self.speaker.load() if self.speaker else None
        self.threshold = threshold
        self.kws = _spotter(root, self.speaker.wake_paths if self.speaker else 4)
        self.asr: Transcriber | None = None
        self.diagnostic = ""
        self.transcript = ""

    def _wake(self, pcm: bytes) -> bool:
        stream = self.wake_stream()
        hit = stream.feed(pcm) or stream.finish()
        self.last_token_s = stream.last_token_s
        return hit

    def wake_stream(self) -> WakeStream:
        """Incremental keyword check over live frames, for an immediate listening cue."""
        return WakeStream(self.kws)

    def recognize(
        self,
        pcm: bytes,
        awake: bool,
        *,
        keyword: bool = False,
        last_token_s: float | None = None,
    ) -> str | None:
        """None = ignore, empty = wake only, otherwise a verified command."""
        self.diagnostic = ""
        self.transcript = ""
        if not awake and not keyword:
            self.last_token_s = None
            if not self._wake(pcm):
                self.diagnostic = "No wake detected. Start the sentence with Hey Dex."
                return None
            last_token_s = self.last_token_s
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
        tail = len(pcm) / (2 * RATE) - last_token_s if last_token_s is not None else None
        # The endpoint includes 480 ms of silence and Silero's 100 ms hangover.
        # Require at least one voiced frame after the final token timestamp.
        # Hits in trailing silence and turns with extra speech still need transcription.
        if not awake and tail is not None and 0.61 <= tail <= 0.84:
            return ""
        if self.asr is None:
            self.asr = Transcriber(self.root, self.config)
        self.transcript = self.asr.transcribe(pcm).strip()
        text = self.transcript.casefold().replace("’", "'").strip()
        if not text:
            self.diagnostic = "No clear speech. Please repeat."
            return None
        if match := _PREFIX.match(text):
            rest = text[match.end() :]
            if not rest and tail is not None and tail > 1.1 and last_token_s is not None:
                # A verified address with more voiced audio, but the decoder only
                # returned the address. Retry once on the command alone.
                start = int((last_token_s + 0.12) * RATE) * 2
                retry = self.asr.transcribe(pcm[start:]).strip()
                self.transcript = f"{self.transcript} {retry}".strip()
                rest = retry.casefold()
            if not rest.startswith("of "):
                return rest
        elif awake:
            # Never drop the first verb from a follow-up such as "type open browser".
            return text
        elif trimmed := _after_wake_name(text):
            return trimmed
        self.diagnostic = "Keyword detected, but couldn't verify Hey Dex."
        return None

    def release(self) -> None:
        self.asr = None
        self.transcript = ""
