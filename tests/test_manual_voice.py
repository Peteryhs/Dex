import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from dex import manual_voice
from dex.adapters.hex_bridge import HexError


def test_shared_transcribes_original_audio(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    frame = b"\1\0" * (manual_voice.FRAME_BYTES // 2)
    monkeypatch.setattr(manual_voice, "make_vad", lambda root: lambda data: True)
    import dex.offline_voice

    class Whisper:
        def __init__(self, root: Path) -> None:
            pass

        def transcribe(self, pcm: bytes) -> str:
            assert pcm == frame
            return "Hello, world!"

    monkeypatch.setattr(dex.offline_voice, "Whisper", Whisper, raising=False)
    voice = manual_voice.ManualVoice(tmp_path, 10, shared=lambda: True)
    metered: list[bytes] = []
    voice.on_audio = metered.append
    voice.start()
    voice.feed(frame, False)
    assert voice.stop() == "Hello, world!"
    voice.feed(frame, False)
    assert metered == [frame]


def test_silence_gap_and_cancel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(manual_voice, "make_vad", lambda root: lambda data: False)
    voice = manual_voice.ManualVoice(tmp_path, 1, shared=lambda: True)
    voice.start()
    voice.feed(bytes(manual_voice.FRAME_BYTES), False)
    assert voice.stop() is None
    voice.start()
    voice.feed(b"abc", True)
    with pytest.raises(HexError, match="interrupted"):
        voice.stop()
    voice.start()
    voice.feed(b"abc", False)
    voice.cancel()
    assert voice.stop() is None


def test_own_capture_closes_on_cancel(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    entered = threading.Event()
    closed = threading.Event()

    def microphone(stop: threading.Event) -> Iterator[tuple[bytes, bool]]:
        entered.set()
        stop.wait(2)
        closed.set()
        yield b"", False

    monkeypatch.setattr(manual_voice, "microphone", microphone)
    voice = manual_voice.ManualVoice(tmp_path, 1)
    voice.start()
    assert entered.wait(1)
    voice.cancel()
    assert closed.is_set()


def test_tap_includes_speech_before_release_and_stops_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    frame = b"s" * manual_voice.FRAME_BYTES
    silence = bytes(len(frame))
    monkeypatch.setattr(manual_voice, "make_vad", lambda root: lambda data: data == frame)
    events: list[str] = []
    voice = manual_voice.ManualVoice(tmp_path, 10, lambda: True, lambda _: "Open my calendar.")
    voice.start()
    voice.feed(frame * 3, False)
    voice.lock_recording(events.append)
    voice.feed(silence * 39, False)
    assert events == ["speech"]
    voice.feed(silence * 20, False)
    assert events == ["speech", "stop"]
    assert voice.stop() == "Open my calendar."
