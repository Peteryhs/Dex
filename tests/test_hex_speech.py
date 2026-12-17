from __future__ import annotations

import io
import json
import os
import threading
import wave
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from dex import offline_voice, voice_models
from dex.adapters.hex_bridge import HexBridge, HexError
from dex.adapters.hex_speech import HexSpeech
from dex.config import VoiceConfig
from dex.offline_voice import RATE, WHISPER_FILES, Transcriber

TOKEN = "hex_" + "3" * 64


def select(root: Path, model: str) -> None:
    (root / "settings.json").write_text(
        json.dumps({"transcription": {"model": model, "language": "en"}})
    )


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, bytes]]]:
    calls: list[tuple[str, bytes]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            assert self.path == "/health"
            assert self.headers["Authorization"] == "Bearer " + TOKEN
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"apiVersion":"2"}')

        def do_POST(self) -> None:
            assert self.headers["Authorization"] == "Bearer " + TOKEN
            assert self.headers["Content-Type"] == "audio/wav"
            url = urlsplit(self.path)
            assert url.path == "/transcriptions"
            query = parse_qs(url.query)
            model = query["model"][0]
            assert query == {"model": [model], "language": ["en"]}
            length = int(self.headers["Content-Length"])
            with wave.open(io.BytesIO(self.rfile.read(length))) as clip:
                assert (clip.getnchannels(), clip.getsampwidth(), clip.getframerate()) == (
                    1,
                    2,
                    RATE,
                )
                assert clip.getnframes() <= 30 * RATE
                calls.append((model, clip.readframes(clip.getnframes())))
            if model == "broken":
                self.send_response(302)
                self.send_header("Location", "/health")
                self.end_headers()
                self.wfile.write(TOKEN.encode())
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"transcript":"Open my calendar."}')

    monkeypatch.setenv("HEX_APPLICATION_SUPPORT_DIR", str(tmp_path))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    with HTTPServer(("127.0.0.1", 0), Handler) as http:
        doc = {"apiVersion": "2", "pid": os.getpid(), "port": http.server_port, "token": TOKEN}
        (tmp_path / "local-api.json").write_text(json.dumps(doc))
        select(tmp_path, "parakeet_v3")
        thread = threading.Thread(target=http.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield calls
        finally:
            http.shutdown()
            thread.join()


def test_hex_auto_and_model_change(
    service: list[tuple[str, bytes]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in WHISPER_FILES:
        (tmp_path / name).touch()
    whisper = Mock()
    monkeypatch.setattr(offline_voice, "Whisper", whisper)
    client = Transcriber(tmp_path, VoiceConfig())
    assert TOKEN not in repr(HexSpeech.discover())
    assert client.transcribe(b"ab") == "Open my calendar."
    select(tmp_path, "custom+name & test")
    assert client.transcribe(b"cd") == "Open my calendar."
    assert service == [("parakeet_v3", b"ab"), ("custom+name & test", b"cd")]
    select(tmp_path, "broken")
    with pytest.raises(HexError, match="302") as error:
        client.transcribe(b"ef")
    assert TOKEN not in str(error.value)
    whisper.assert_not_called()
    doc = tmp_path / "local-api.json"
    previous = doc.read_bytes()
    doc.unlink()
    client.transcribe(b"gh")
    whisper.assert_called_once()
    doc.write_bytes(previous)
    select(tmp_path, "parakeet_v3")
    assert client.transcribe(b"ij") == "Open my calendar."
    assert client.whisper is None


def test_chunking_preserves_pcm(service: list[tuple[str, bytes]], tmp_path: Path) -> None:
    pytest.importorskip("numpy")
    audio = b"ab" * (27 * RATE) + bytes(RATE) + b"cd" * (10 * RATE)
    client = Transcriber(tmp_path, VoiceConfig(dictation="hex"))
    assert client.transcribe(audio) == "Open my calendar. Open my calendar."
    assert b"".join(pcm for _, pcm in service) == audio
    assert 27 <= len(service[0][1]) / (RATE * 2) < 27.5


def test_first_run_status(
    service: list[tuple[str, bytes]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "settings.json").unlink()
    data = {"pid": os.getpid(), "model": {"installed": True, "id": "default", "language": "en"}}
    command = Mock(return_value=Mock(returncode=0, stdout=json.dumps(data)))
    monkeypatch.setattr(HexBridge, "_run", command)
    assert Transcriber(tmp_path, VoiceConfig()).transcribe(b"ab") == "Open my calendar."
    assert service == [("default", b"ab")]
    command.assert_called_once_with(["status", "--json"], 2)


@pytest.mark.parametrize("bad", [{"port": 0}, {"pid": -1}, {"token": "oops"}, {"apiVersion": "3"}])
def test_bad_discovery_fails_closed(
    service: list[tuple[str, bytes]], tmp_path: Path, bad: dict[str, object]
) -> None:
    discovery = tmp_path / "local-api.json"
    discovery.write_text(json.dumps(json.loads(discovery.read_text()) | bad))
    for name in WHISPER_FILES:
        (tmp_path / name).touch()
    with pytest.raises(HexError, match="Start Hex"):
        Transcriber(tmp_path, VoiceConfig(dictation="hex")).transcribe(b"ab")
    assert not service


def test_explicit_whisper_skips_discovery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(HexSpeech, "discover", Mock(side_effect=AssertionError))
    whisper = Mock()
    monkeypatch.setattr(offline_voice, "Whisper", whisper)
    Transcriber(tmp_path, VoiceConfig(dictation="whisper")).transcribe(b"a")
    whisper.return_value.transcribe.assert_called_once_with(b"a")


def test_setup_can_skip_whisper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    downloads: list[str] = []

    def download(asset: tuple[str, str, str], dest: Path) -> None:
        downloads.append(asset[1])
        dest.touch()

    monkeypatch.setattr(voice_models, "_download", download)
    monkeypatch.setattr(voice_models, "_extract", Mock())
    voice_models.install_models(tmp_path, speaker=True, whisper=False)
    assert len(downloads) == 3
    assert not any("whisper" in item for item in downloads)
