from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from dex import voice_cli
from dex.config import Config, VoiceConfig, parse_config
from dex.handsfree import FRAME_BYTES, Conversation, HandsFree, Segmenter, follow_up
from dex.main import main
from dex.nlp.system import parse_system
from dex.offline_voice import PROFILE, OfflineVoice, Speaker
from dex.storage.db import Database
from dex.types import AxNode, Plan, RunResult, Step, StepKind
from dex.ui.palette_model import PaletteModel, RunRequest
from dex.ui.tray_menu import TrayStatus, build_menu, tooltip
from tests.fakes import FakeBrowser, FakeUi, StubEmbedder
from tests.test_inapp import NOTEPAD, ZEN, make_engine

VOICE = b"v" * FRAME_BYTES
SILENCE = bytes(FRAME_BYTES)
UTTERANCE = (VOICE * 12 + SILENCE * 16, False)


def result(text: str) -> RunResult:
    action, value = parse_system(text) or ("media", 0)
    step = Step(StepKind.SYSTEM, action=action, value=value)
    return RunResult(Plan(text, text, [step]), ok=True)


def test_wake_is_opt_in_and_limits_are_validated() -> None:
    assert not parse_config({}).voice.wake_enabled
    for item in [{"wake_enabled": "false"}, {"follow_up_s": 0}, {"speaker_threshold": -1}]:
        with pytest.raises(ValueError):
            parse_config({"voice": item})
    assert "Hey Dex" in tooltip(TrayStatus(wake="armed"))
    for state, action in [("listening", "Pause"), ("paused", "Resume"), ("error", "Retry")]:
        items = build_menu(TrayStatus(wake=state))
        assert any(item.label == action + " Hey Dex" for item in items)


def test_follow_up_window_is_renewed_only_on_success() -> None:
    now = [1.0]
    ran: list[str] = []
    states: list[str] = []

    def run(text: str) -> RunResult:
        ran.append(text)
        return result(text)

    turn = Conversation(VoiceConfig(follow_up_s=5), run, states.append, lambda: now[0])
    turn.accept("")
    assert turn.awake and not ran
    turn.accept("Turned the volume down by ten per cent")
    now[0] = 4
    turn.accept("another five")
    turn.accept("again")
    turn.accept("make that forty")
    assert ran == [
        "turn the volume down by ten per cent",
        "volume down 5",
        "volume down 5",
        "set volume to 40",
    ]
    now[0] = 8
    turn.expire()
    assert turn.awake
    turn.accept("Just talking to a friend")
    now[0] = 9
    turn.expire()
    assert not turn.awake and turn.last is None and len(ran) == 4
    assert states == ["listening", "unrecognized", "armed"]
    assert follow_up("again", Step(StepKind.PROC_KILL)) == "again"


@pytest.mark.parametrize("stop", ["stop listening", "go to sleep", "cancel", "that's all"])
def test_stop_is_not_a_command(stop: str) -> None:
    turn = Conversation(VoiceConfig(), lambda _: pytest.fail("ran stop"), lambda _: None)
    turn.accept("")
    turn.accept(stop)
    assert not turn.awake


def test_once_and_confirmation_end_conversation() -> None:
    turn = Conversation(VoiceConfig(continuous=False), result, lambda _: None)
    turn.accept("")
    assert turn.awake
    turn.accept("battery")
    assert not turn.awake
    turn.config.continuous = True
    turn.run = lambda text: RunResult(Plan(text, text), needs_confirm=True)
    turn.accept("close this window")
    assert not turn.awake


def test_segments_have_bounded_pre_roll_and_drop_overlong_audio() -> None:
    seg = Segmenter(2)
    for _ in range(200):
        assert seg.feed(SILENCE, False) is None
    for _ in range(12):
        seg.feed(VOICE, True)
    out = [seg.feed(SILENCE, False) for _ in range(16)]
    assert out[-1] == SILENCE * 8 + VOICE * 12 + SILENCE * 16
    for _ in range(500):
        assert not seg.feed(VOICE, True)
        assert len(seg.frames) <= seg.limit
    for _ in range(20):
        assert not seg.feed(SILENCE, False)
    assert not seg.dropping


def test_no_decode_in_silence_and_no_dispatch_after_interruption(tmp_path: Path) -> None:
    states: list[str] = []
    calls: list[bool] = []
    ran: list[str] = []

    def run(text: str) -> RunResult:
        ran.append(text)
        return result(text)

    listener = HandsFree(tmp_path, VoiceConfig(), run, states.append, lambda: False)

    def recognize(pcm: bytes, awake: bool) -> str | None:
        calls.append(awake)
        if len(calls) == 5:
            listener.interrupt()
        return [None, "", "battery", None, "open browser"][len(calls) - 1]

    model: Any = SimpleNamespace(recognize=recognize, release=lambda: None)
    blocks = [(SILENCE * 64, False), *([UTTERANCE] * 5), (SILENCE, False)]
    listener.consume(model, lambda frame: frame == VOICE, iter(blocks))
    assert calls == [False, False, True, True, True]
    assert ran == ["battery"]
    assert states == ["armed", "listening", "armed"]


def test_dropped_frames_do_not_join_unrelated_speech(tmp_path: Path) -> None:
    listener = HandsFree(tmp_path, VoiceConfig(), result, lambda _: None, lambda: False)
    model: Any = SimpleNamespace(
        recognize=lambda *_: pytest.fail("decoded broken audio"), release=lambda: None
    )
    blocks = [(VOICE * 20, False), (VOICE, True), UTTERANCE]
    listener.consume(model, lambda f: f == VOICE, iter(blocks))


def test_early_wake_shows_listening_before_the_command_is_recognized(tmp_path: Path) -> None:
    states: list[str] = []
    heard: list[tuple[str, bool]] = []
    ran: list[str] = []

    def recognize(pcm: bytes, awake: bool) -> str | None:
        heard.append(("what time is it", awake))
        return "what time is it"

    class Spotter:
        def __init__(self) -> None:
            self.frames = 0

        def feed(self, frame: bytes) -> bool:
            self.frames += 1
            return self.frames == 4  # the wake phrase matched mid-sentence

        def reset(self) -> None:
            self.frames = 0

    def run(text: str) -> RunResult:
        ran.append(text)
        return result(text)

    listener = HandsFree(tmp_path, VoiceConfig(), run, states.append, lambda: False)
    model: Any = SimpleNamespace(
        recognize=recognize, release=lambda: None, wake_stream=lambda: Spotter()
    )
    metered: list[bytes] = []
    listener.on_audio = metered.append
    listener.consume(model, lambda frame: frame == VOICE, iter([UTTERANCE, (SILENCE, False)]))
    assert metered == [SILENCE]  # no microphone data before wake
    assert states == ["armed", "listening"]
    assert heard == [("what time is it", True)]
    assert ran == ["what time is it"]


def test_provisional_wake_that_is_not_a_command_returns_to_armed() -> None:
    states: list[str] = []
    conv = Conversation(VoiceConfig(), result, states.append)
    conv.wake()
    assert conv.awake and states == ["listening"]
    conv.accept("hey decks of cards")
    assert not conv.awake and states == ["listening", "armed"]
    conv.wake()
    conv.accept("open browser")
    assert conv.awake and not conv.provisional


def test_misspelled_wake_name_is_trimmed_after_a_keyword_hit() -> None:
    from dex.offline_voice import _after_wake_name

    assert _after_wake_name("a dex what time is it") == "what time is it"
    assert _after_wake_name("hey there open browser") == "open browser"
    assert _after_wake_name("hey there") is None
    ran: list[str] = []
    def run(text: str) -> RunResult:
        ran.append(text)
        return result(text)

    conv = Conversation(VoiceConfig(), run, lambda _: None)
    conv.wake()
    conv.accept("a dex what time is it")
    assert ran == ["what time is it"] and conv.awake


def test_listener_falls_back_when_the_default_input_will_not_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dex import handsfree as hf

    monkeypatch.setattr(hf.time, "sleep", lambda _s: None)
    tried: list[int | None] = []

    class FakeSD:
        default = SimpleNamespace(device=(0, 1))

        def query_devices(self) -> list[dict[str, Any]]:
            return [
                {"name": "Headset (BT)", "max_input_channels": 1, "hostapi": 0},
                {"name": "Speakers", "max_input_channels": 0, "hostapi": 0},
                {"name": "Microphone Array", "max_input_channels": 2, "hostapi": 0},
                {"name": "Raw Ks", "max_input_channels": 1, "hostapi": 1},
            ]

        def query_hostapis(self) -> list[dict[str, Any]]:
            return [{"name": "MME"}, {"name": "Windows WDM-KS"}]

        def RawInputStream(self, **kwargs: Any) -> str:
            tried.append(kwargs["device"])
            if kwargs["device"] in (None, 0):
                raise RuntimeError("MME error 6")
            return "stream"

    assert hf._open_input(FakeSD(), lambda *_: None) == "stream"
    assert tried == [None, None, None, 2]


def test_missing_models_report_failure_without_breaking_daemon(tmp_path: Path) -> None:
    states: list[str] = []
    listener = HandsFree(tmp_path, VoiceConfig(), result, states.append, lambda: False)
    listener.start()
    assert listener.thread
    listener.thread.join(5)
    assert states == ["starting", "error"]
    assert listener.error


def test_profile_integrity_local_storage_and_forget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    np = pytest.importorskip("numpy")
    monkeypatch.setenv("DEX_DATA_DIR", str(tmp_path))
    root = tmp_path / "voice"
    root.mkdir()
    spk = Speaker.__new__(Speaker)
    spk.path = root / PROFILE
    spk.extractor = SimpleNamespace(dim=2)
    with pytest.raises(ValueError):
        spk.load()
    spk.path.write_text(json.dumps({"version": 1, "center": [1e20, 0]}))
    with pytest.raises(ValueError):
        spk.load()
    monkeypatch.setattr(spk, "embedding", lambda _: np.array([1.0, 0.0]))
    spk.enroll([b"audio"] * 4)
    assert list(spk.load()) == [1, 0]
    assert "audio" not in spk.path.read_text()
    assert main(["voice", "forget"]) == 0
    assert not spk.path.exists()


@pytest.mark.parametrize("awake", [True, False])
def test_impostor_never_reaches_recognizer(awake: bool, tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    model: Any = OfflineVoice.__new__(OfflineVoice)
    model._wake = lambda _: True
    profile = tmp_path / PROFILE
    profile.touch()
    model.speaker = SimpleNamespace(path=profile, embedding=lambda _: np.array([0.0, 1.0]))
    model.threshold = 0.55
    model.center = np.array([1.0, 0.0])
    assert model.recognize(b"wrong speaker", awake) is None
    profile.unlink()
    with pytest.raises(ValueError, match="removed"):
        model.recognize(b"removed", awake)


def test_mic_test_refuses_to_talk_to_an_active_daemon(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("dex.launcher.daemon_status", lambda _: {"wake": {"state": "armed"}})
    monkeypatch.setattr(voice_cli, "_sample", lambda: pytest.fail("opened microphone"))
    assert main(["voice", "test"]) == 1


async def test_confirmation_preflights_chain_and_preserves_voice_request(
    config: Config,
    db: Database,
) -> None:
    engine, ui, apps, *_ = make_engine(config, db)
    text = "open notepad and type hello then press enter"
    outcome = await engine.run(text, origin=NOTEPAD, handsfree=True)
    assert outcome.needs_confirm and not outcome.results and not apps.calls and not ui.calls
    palette = PaletteModel()
    palette.on_text(text)
    palette.on_result(outcome)
    assert palette.submit() == RunRequest(text, True, {})


async def test_ambiguous_page_does_not_click_browser_chrome(config: Config, db: Database) -> None:
    config.browser.page_wait_s = 0.01
    page = FakeBrowser({"": [AxNode("a", "Save", "button"), AxNode("b", "Save", "button")]})
    ui = FakeUi(snapshots={300: [[AxNode("x", "Save", "button")]]})
    engine, *_ = make_engine(config, db, ui=ui, browser=page)
    engine.session.last_tab_id = 42
    outcome = await engine.run("click the save button", origin=ZEN)
    assert not outcome.ok and ("snapshot", None) in page.calls
    assert not ui.calls and not any(c[0] == "click" for c in page.calls)


async def test_stable_snapshots_are_ranked_once(config: Config, db: Database) -> None:
    engine, *_ = make_engine(config, db)
    emb = StubEmbedder()
    engine.embedder = emb

    async def snapshot() -> list[AxNode]:
        return [AxNode("1", "Banana")]

    assert await engine._settled(snapshot, "dashboard", 0.04) is None
    assert emb.calls == 1


def test_chained_spoken_readings_and_contextual_screen_level() -> None:
    runs: list[str] = []

    def run(text: str) -> RunResult:
        runs.append(text)
        return result(text)

    turn = Conversation(VoiceConfig(), run, lambda _: None)
    turn.accept("system status and battery")
    turn.accept("lower brightness by twenty")
    turn.accept("turn it up by five")
    assert runs == [
        "system status and battery",
        "lower brightness by twenty",
        "brightness up by five",
    ]


async def test_handsfree_does_not_auto_submit(config: Config, db: Database) -> None:
    engine, ui, *_ = make_engine(config, db)
    outcome = await engine.run("click the submit button", handsfree=True, origin=NOTEPAD)
    assert outcome.needs_confirm and not ui.calls
