from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from dex.adapters import hardware_win
from dex.config import Config, VoiceConfig
from dex.handsfree import Conversation
from dex.storage.db import Database
from dex.types import ProcResult, RunResult
from tests.test_round3 import make_engine


@pytest.mark.parametrize(
    ("spoken", "expected"),
    [
        (
            ["lower brightness by ten", "a little higher", "five more"],
            [("brightness_step", -10), ("brightness_step", 5), ("brightness_step", 5)],
        ),
        (
            ["turn volume down", "another five", "same for the brightness", "five more"],
            [
                ("volume_step", -10),
                ("volume_step", -5),
                ("brightness_step", -5),
                ("brightness_step", -5),
            ],
        ),
        (
            [
                "set the volume to half",
                "actually make it twenty",
                "same for brightness",
                "what's it at now",
                "what about the volume",
            ],
            [
                ("volume_set", 50),
                ("volume_set", 20),
                ("brightness_set", 20),
                ("brightness_get",),
                ("volume_get",),
            ],
        ),
        (["battery", "again", "a little higher", "make it thirty"], [("battery",)]),
    ],
)
def test_conversation_through_engine(
    config: Config, db: Database, spoken: list[str], expected: list[tuple[object, ...]]
) -> None:
    engine, system, _, _, _ = make_engine(config, db)
    with asyncio.Runner() as loop:
        turn = Conversation(
            config.voice, lambda t: loop.run(engine.run(t, handsfree=True)), lambda _: None
        )
        for phrase in spoken:
            turn.accept(phrase)
    assert system.calls == expected


def test_restore_is_single_use_and_preserves_clamped_previous_level(
    config: Config, db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, system, *_ = make_engine(config, db)
    endpoint = Mock()
    endpoint.GetMasterVolumeLevelScalar.side_effect = [0.96, 1.0, 1.0, 0.96]
    endpoint.GetMute.return_value = False
    device = Mock(EndpointVolume=endpoint)
    monkeypatch.setattr(
        system, "volume_step", lambda d: hardware_win._audio(device, None, d, None, False)
    )
    monkeypatch.setattr(
        system, "volume_set", lambda n: hardware_win._audio(device, n, 0, None, False)
    )
    seen: list[str] = []
    states: list[str] = []
    with asyncio.Runner() as loop:

        def run(command: str) -> RunResult:
            seen.append(command)
            return loop.run(engine.run(command, handsfree=True))

        turn = Conversation(config.voice, run, states.append)
        for phrase in ["turn volume up by ten", "what is it set to", "put it back", "undo that"]:
            turn.accept(phrase)
    assert seen == ["turn volume up by ten", "check volume", "set volume to 96"]
    assert states[-1] == "nothing_to_restore"
    endpoint.SetMasterVolumeLevelScalar.assert_called_with(0.96, None)


@pytest.mark.parametrize("interruption", ["stop listening", "battery", "i'm done", "cancel"])
def test_restore_context_is_cleared(
    config: Config, db: Database, monkeypatch: pytest.MonkeyPatch, interruption: str
) -> None:
    engine, system, *_ = make_engine(config, db)
    change = Mock(return_value=ProcResult(True, "display", previous_level=60))
    monkeypatch.setattr(system, "brightness_set", change)
    with asyncio.Runner() as loop:
        turn = Conversation(
            config.voice, lambda t: loop.run(engine.run(t, handsfree=True)), lambda _: None
        )
        turn.accept("set brightness to half")
        assert turn.restore
        turn.accept(interruption)
        assert turn.restore is None
        turn.accept("undo that")
    change.assert_called_once_with(50)


def test_ambient_speech_cannot_activate_followups() -> None:
    turn = Conversation(VoiceConfig(), lambda _: pytest.fail("ambient speech"), lambda _: None)
    turn.accept("of cards")
    assert not turn.awake


@pytest.mark.parametrize(
    ("text", "label"),
    [
        ("what time is it", "time"),
        ("what's today's date", "date"),
        ("what's the date today", "date"),
        ("what day is it", "date"),
    ],
)
async def test_clock_uses_local_time_without_external_calls(
    config: Config, db: Database, text: str, label: str
) -> None:
    engine, system, apps, browser, _ = make_engine(config, db)
    assert engine.preview(text).steps[0].text == f"check {label}"
    outcome = await engine.run(text, handsfree=True)
    assert outcome.ok and outcome.results[0].detail
    assert not system.calls and not apps.calls and not browser.calls


def test_brightness_provides_previous_level_in_one_call(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock(return_value=Mock(returncode=0, stdout="4\n0\n"))
    monkeypatch.setattr(hardware_win.subprocess, "run", run)
    result = hardware_win.brightness(delta=-10)
    assert result.previous_level == 4 and result.detail == "brightness 0%"
    assert run.call_count == 1


def test_duplicate_click_allows_a_fresh_explicit_clarification(
    config: Config, db: Database
) -> None:
    from dex.types import AxNode
    from tests.fakes import FakeBrowser
    from tests.test_inapp import ZEN
    from tests.test_inapp import make_engine as inapp_engine

    config.browser.page_wait_s = 0.02
    page = FakeBrowser(
        {
            "": [
                AxNode("a", "Edit", "button", context="Forecast Edit"),
                AxNode("b", "Edit", "button", context="Budget Edit"),
            ]
        }
    )
    engine, ui, *_ = inapp_engine(config, db, browser=page)
    with asyncio.Runner() as loop:

        def run(t: str) -> RunResult:
            return loop.run(engine.run(t, origin=ZEN, handsfree=True))

        turn = Conversation(config.voice, run, lambda _: None)
        turn.accept("click edits")
        assert not page.non_snapshot_calls() and not ui.calls and turn.awake
        turn.accept("click edit")
        assert not page.non_snapshot_calls() and not ui.calls and turn.awake
        turn.accept("the second one")
        assert not page.non_snapshot_calls()
        turn.accept("click the Edit button next to Budget")
        assert page.non_snapshot_calls() == [("click", None, "b")]


def test_wake_calibration_prefers_matches_and_rejects_false_hits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dex import offline_voice as voice

    monkeypatch.setattr(voice, "_spotter", lambda root, paths: paths)
    observed = {2: {b"a"}, 4: {b"a", b"b"}}
    monkeypatch.setattr(voice, "_detect", lambda paths, clip: clip in observed[paths])
    samples = [(b"a", True), (b"b", True), (b"other", False)]
    assert voice.calibrate_wake(tmp_path, samples) == (4, 2)
    observed[2].add(b"b")
    assert voice.calibrate_wake(tmp_path, samples) == (2, 2)
    observed[2].add(b"other")
    assert voice.calibrate_wake(tmp_path, samples) == (4, 2)
    observed[4].add(b"other")
    with pytest.raises(ValueError, match="distinguish"):
        voice.calibrate_wake(tmp_path, samples)


def test_speech_app_names_do_not_rewrite_literal_payloads(config: Config, db: Database) -> None:
    engine, _, apps, *_ = make_engine(config, db)
    with asyncio.Runner() as loop:
        turn = Conversation(
            config.voice, lambda t: loop.run(engine.run(t, handsfree=True)), lambda _: None
        )
        turn.accept("open spottify and note pair")
        launched = [name.casefold() for action, name in apps.calls if action == "launch"]
        assert launched == ["spotify", "notepad"]
    run = Mock(return_value=None)
    turn.run = run
    for command in ["type note pad", "search for spottify", "open note pad dot com"]:
        turn.accept(command)
        run.assert_called_with(command.replace(" dot com", ".com"))
