"""Explicit installer for the pinned offline speech models."""

from __future__ import annotations

import hashlib
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path

_BASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
_KWS = (
    "kws-models",
    "sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01.tar.bz2",
    "f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a",
)
_ASR = (
    "asr-models",
    "sherpa-onnx-zipformer-small-en-2023-06-26.tar.bz2",
    "c8bff1091c26c49731cddbcd60ef18061142ea11523df1b73bf1b14451b9c15e",
)
_SPEAKER = (
    "speaker-recongition-models",
    "3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx",
    "98daf9bcf1c8abf3db374fec4c27a5eda7c58705bb3f180d057b085a72a88bb5",
)


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(asset: tuple[str, str, str], dest: Path) -> None:
    tag, name, expected = asset
    request = urllib.request.Request(
        f"{_BASE}{tag}/{name}", headers={"User-Agent": "Dex-voice-setup"}
    )
    with urllib.request.urlopen(request, timeout=60) as response, dest.open("wb") as out:
        shutil.copyfileobj(response, out)
    if _hash(dest) != expected:
        raise ValueError(f"SHA-256 mismatch for {name}")


def _extract(archive: Path, prefix: str, dest: Path) -> None:
    wanted = {
        f"{prefix}-tokens.txt",
        *(f"{prefix}-{part}.onnx" for part in ("encoder", "decoder", "joiner")),
    }
    if prefix == "kws":
        wanted.add("kws-bpe.model")
    found: set[str] = set()
    with tarfile.open(archive, "r|bz2") as tar:
        for member in tar:
            name = Path(member.name).name
            target = None
            if name == "tokens.txt":
                target = f"{prefix}-tokens.txt"
            elif prefix == "kws" and name == "bpe.model":
                target = "kws-bpe.model"
            else:
                for part in ("encoder", "decoder", "joiner"):
                    if name.startswith(part + "-") and name.endswith(".int8.onnx"):
                        target = f"{prefix}-{part}.onnx"
            if target:
                if not member.isfile() or target in found:
                    raise ValueError(f"Invalid or duplicate model member: {member.name}")
                source = tar.extractfile(member)
                if source is None:
                    raise ValueError(f"Cannot read model member: {member.name}")
                with source, (dest / target).open("wb") as out:
                    shutil.copyfileobj(source, out)
                found.add(target)
    if found != wanted:
        raise ValueError(f"Missing model files: {sorted(wanted - found)}")


def install_models(root: Path, speaker: bool = False) -> None:
    """Download and verify pinned assets, then install the required files in root."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".voice-setup-", dir=root) as temp:
        staging = Path(temp)
        for asset, prefix in ((_KWS, "kws"), (_ASR, "asr")):
            archive = staging / asset[1]
            _download(asset, archive)
            _extract(archive, prefix, staging)
            archive.unlink()
        if speaker:
            _download(_SPEAKER, staging / "speaker.onnx")
        for path in staging.iterdir():
            path.replace(root / path.name)
