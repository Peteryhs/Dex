from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from dex import voice_cli
from dex.config import Config, VoiceConfig, parse_config
from dex.handsfree import FRAME_BYTES, Conversation, HandsFree
from dex.offline_voice import RATE, OfflineVoice, Whisper
from dex.voice_capture import MicrophoneLost

VOICE = b"v" * FRAME_BYTES
SILENCE = bytes(FRAME_BYTES)
CLIP = (VOICE * 12 + SILENCE * 16, False)


def stub(*texts: str) -> OfflineVoice:
    voice = OfflineVoice.__new__(OfflineVoice)
    voice.speaker = None
    voice.asr = Mock(transcribe=Mock(side_effect=texts))
    return voice


@pytest.mark.parametrize("text", ["Hey, Dex.", "Hey Decks!", "Hey, Dax?", "Hey Dex…"])
def test_standalone_keyword(text: str) -> None:
    model = stub(text)
    assert model.recognize(b"clip", False, keyword=True) == ""


def test_verified_wake_and_followup_have_distinct_rules() -> None:
    voice = stub("Hey, Dex! Open Spotify.", "Type open browser", "Stop listening.")
    assert voice.recognize(b"clip", False, keyword=True) == "open spotify."
    assert voice.recognize(b"clip", True) == "type open browser"
    assert voice.recognize(b"clip", True) == "stop listening."


@pytest.mark.parametrize(
    "text", ["Hey desk, open Calculator.", "Hey decks of cards.", "Don't open the browser", ""]
)
def test_phonetic_distractors_do_not_start_a_session(text: str) -> None:
    assert stub(text).recognize(b"clip", False, keyword=True) is None


def test_no_keyword_no_decode(monkeypatch: pytest.MonkeyPatch) -> None:
    voice = stub()
    monkeypatch.setattr(voice, "_wake", lambda pcm: False)
    assert voice.recognize(b"anything", False) is None
    assert "No wake" in voice.diagnostic


def test_timeout_starts_after_standalone_wake_is_verified() -> None:
    states: list[str] = []
    clock = [1.0]
    session = Conversation(VoiceConfig(follow_up_s=2), Mock(), states.append, lambda: clock[0])
    session.wake()
    clock[0] = 4
    session.accept("")
    session.expire()
    assert session.awake and not session.provisional
    clock[0] = 5
    session.accept("")
    clock[0] = 6
    session.expire()
    assert session.awake
    clock[0] = 7
    session.expire()
    assert states == ["listening", "armed"]


def test_end_of_stream_wake_and_speaker_rejection_close_cleanly(tmp_path: Path) -> None:
    states: list[str] = []
    run = Mock()
    listener = HandsFree(tmp_path, VoiceConfig(), run, states.append, lambda: False)
    stream = Mock(feed=Mock(return_value=False), finish=Mock(return_value=True))
    voice: Any = SimpleNamespace(
        wake_stream=lambda: stream,
        recognize=lambda *_: None,
        diagnostic="Speaker match 0.2 below 0.55",
        release=lambda: None,
    )
    listener.consume(voice, lambda f: f == VOICE, iter([CLIP]))
    assert states == ["armed", "listening", "armed", "speaker_rejected"]
    assert listener.status == "armed"
    run.assert_not_called()
    stream.finish.assert_called_once()
    stream.reset.assert_called_once()


@pytest.mark.parametrize("frames", [2, 60])
def test_discarded_segments_clear_early_hit(tmp_path: Path, frames: int) -> None:
    states: list[str] = []
    listener = HandsFree(tmp_path, VoiceConfig(max_s=1), Mock(), states.append, lambda: False)
    stream = Mock(feed=Mock(return_value=True))
    model: Any = SimpleNamespace(
        wake_stream=lambda: stream, recognize=Mock(side_effect=AssertionError), release=lambda: None
    )
    listener.consume(model, lambda f: f == VOICE, iter([(VOICE * frames + SILENCE * 32, False)]))
    assert states == ["armed", "listening", "armed"]
    assert stream.reset.called


def test_listener_recovers_after_disconnection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    states: list[str] = []
    listener = HandsFree(tmp_path, VoiceConfig(), Mock(), states.append, lambda: False)
    monkeypatch.setattr(listener.stop_event, "wait", lambda _: False)
    monkeypatch.setattr("dex.handsfree.make_vad", lambda root: lambda _: False)
    monkeypatch.setattr(
        "dex.handsfree.OfflineVoice", lambda *_: SimpleNamespace(release=lambda: None)
    )

    def broken() -> Any:
        yield SILENCE, False
        raise MicrophoneLost("lost input")

    microphone = Mock(side_effect=[broken(), iter([(SILENCE, False)])])
    monkeypatch.setattr("dex.handsfree.microphone", microphone)
    listener._listen()
    assert states == ["armed", "starting", "armed", "paused"]
    assert not listener.capturing


def test_whisper_bounds_audio_and_rejects_decoder_loops() -> None:
    pytest.importorskip("numpy")
    whisper = Whisper.__new__(Whisper)
    stream = Mock()
    stream.result.text = "hello"
    whisper.model = Mock(create_stream=Mock(return_value=stream))
    assert whisper.transcribe(bytes(RATE * 2)) == ""
    whisper.model.decode_stream.assert_not_called()
    assert whisper.transcribe(b"ab" * (RATE * 35)) == "hello hello"
    lengths = [len(args[0][1]) for args in stream.accept_waveform.call_args_list]
    assert max(lengths) <= 28 * RATE and sum(lengths) == 35 * RATE
    stream.result.text = "Open open open open open open"
    assert whisper.transcribe(VOICE * 10) == ""


def test_voice_check_reports_partial_misses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    model: Any = SimpleNamespace(
        recognize=Mock(side_effect=[None, "", "open browser"]), diagnostic="Miss"
    )
    monkeypatch.setattr(voice_cli, "OfflineVoice", lambda *_: model)
    monkeypatch.setattr(voice_cli, "_sample", lambda root: b"audio")
    with pytest.raises(RuntimeError, match="Some turns failed"):
        voice_cli._test(Config(), tmp_path, 2)
    output = capsys.readouterr().out
    assert "1/2 turns recognized" in output and "open browser" in output


def test_voice_config() -> None:
    assert parse_config({"voice": {"dictation": "whisper"}}).voice.dictation == "whisper"
    with pytest.raises(ValueError, match="dictation"):
        parse_config({"voice": {"dictation": "misspelt"}})


def test_acoustic_wake_only_does_not_need_whisper_to_spell_name() -> None:
    voice = stub()
    audio = bytes(int(1.4 * RATE) * 2)
    assert voice.recognize(audio, False, keyword=True, last_token_s=0.7) == ""
    assert voice.asr is not None
    assert isinstance(voice.asr.transcribe, Mock)
    voice.asr.transcribe.assert_not_called()


def test_retry_omitted_command_only_after_verified_address() -> None:
    voice = stub("Hey, Dex!", "Open browser.")
    audio = bytes(int(2.2 * RATE) * 2)
    assert voice.recognize(audio, False, keyword=True, last_token_s=0.7) == "open browser."


def test_hit_in_trailing_silence_still_checks_whisper() -> None:
    voice = stub("Hey desk.")
    assert voice.recognize(bytes(RATE * 3), False, keyword=True, last_token_s=0.92) is None


def test_hex_failure_rearms_for_next_wake(tmp_path: Path) -> None:
    from dex.adapters.hex_bridge import HexError

    run = Mock(return_value=None)
    states: list[str] = []
    listener = HandsFree(tmp_path, VoiceConfig(), run, states.append, lambda: False)
    model: Any = SimpleNamespace(
        wake_stream=lambda: Mock(feed=Mock(return_value=True)),
        recognize=Mock(side_effect=[HexError("Hex is restarting"), "open browser"]),
        release=Mock(),
    )
    listener.consume(model, lambda frame: frame == VOICE, iter([CLIP, CLIP]))
    assert states == ["armed", "listening", "armed", "transcription_error", "listening", "armed"]
    assert listener.error == ""
    run.assert_called_once_with("open browser")


def test_idle_caps_existing_follow_up_without_cutting_shorter_windows() -> None:
    now = [0.0]
    config = parse_config({"voice": {"follow_up_s": 12}}).voice
    session = Conversation(config, Mock(), Mock(), lambda: now[0])
    session.accept("")
    now[0] = 4.9
    session.accept("just a conversation")
    session.expire()
    assert session.awake
    now[0] = 5.0
    session.expire()
    assert not session.awake
    for invalid in (
        {"idle_s": 0},
        {"idle_s": True},
        {"idle_s": 121},
        {"dismiss_on_click": 1},
        {"show_transcript": "yes"},
    ):
        with pytest.raises(ValueError):
            parse_config({"voice": invalid})


def test_transcript_keeps_case_and_punctuation_and_clears() -> None:
    voice = stub("Hey Dex, open the Spotify app.", "Another five.")
    assert voice.recognize(VOICE, False, keyword=True) == "open the spotify app."
    assert voice.transcript == "Hey Dex, open the Spotify app."
    assert voice.recognize(VOICE, True) == "another five."
    assert voice.transcript == "Another five."
    voice.release()
    assert voice.transcript == ""
