import io
import tarfile
from pathlib import Path

import pytest

from dex import voice_models


def archive(path: Path, entries: list[tuple[str, bytes]]) -> None:
    with tarfile.open(path, "w:bz2") as tar:
        for name, content in entries:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))


def test_extract_only_needed_files(tmp_path: Path) -> None:
    path = tmp_path / "model.tar.bz2"
    entries = [
        (f"model/{part}-x.int8.onnx", part.encode()) for part in ("encoder", "decoder", "joiner")
    ]
    entries += [("model/tokens.txt", b"tokens"), ("../../unwanted", b"bad")]
    archive(path, entries)
    voice_models._extract(path, "asr", tmp_path)
    assert (tmp_path / "asr-encoder.onnx").read_bytes() == b"encoder"
    assert not (tmp_path.parent / "unwanted").exists()


def test_missing_model_rejected(tmp_path: Path) -> None:
    path = tmp_path / "model.tar.bz2"
    archive(path, [("model/tokens.txt", b"tokens")])
    with pytest.raises(ValueError, match="Missing model files"):
        voice_models._extract(path, "asr", tmp_path)


def test_download_rejects_bad_checksum(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Response(io.BytesIO):
        pass

    monkeypatch.setattr(voice_models.urllib.request, "urlopen", lambda *a, **k: Response(b"bad"))
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        voice_models._download(("tag", "asset", "0" * 64), tmp_path / "asset")


def test_whisper_installs_only_quantized_files(tmp_path: Path) -> None:
    path = tmp_path / "model.tar.bz2"
    archive(
        path,
        [
            ("model/base.en-encoder.int8.onnx", b"encoder"),
            ("model/base.en-decoder.int8.onnx", b"decoder"),
            ("model/base.en-encoder.onnx", b"unused"),
            ("model/base.en-tokens.txt", b"tokens"),
        ],
    )
    voice_models._extract(path, "whisper", tmp_path)
    assert (tmp_path / "whisper-encoder.onnx").read_bytes() == b"encoder"
    assert (tmp_path / "whisper-decoder.onnx").read_bytes() == b"decoder"
    assert (tmp_path / "whisper-tokens.txt").read_bytes() == b"tokens"
    assert not (tmp_path / "base.en-encoder.onnx").exists()
