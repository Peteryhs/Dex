from __future__ import annotations

from typing import Any

import pytest

from dex.config import Config
from dex.main import _format
from dex.nlp.grammar import parse_system
from dex.storage.db import Database
from dex.types import StepKind
from dex.ui.format import format_result
from tests.test_round3 import make_engine


@pytest.mark.parametrize(
    ("text", "expected", "label"),
    [
        ("how much storage do I have left?", ("storage", None), "check storage"),
        ("How much space is left on my PC?", ("storage", None), "check storage"),
        ("check disk space on D:", ("storage", "D"), "check storage on D:"),
        ("how much free space is on my C drive?", ("storage", "C"), "check storage on C:"),
        ("Hey Dex, what's my volume?", ("volume_get",), "check volume"),
        ("am I muted?", ("volume_get",), "check volume"),
        ("toggle mute", ("mute_toggle",), "toggle mute"),
        ("turn down the volume by ten", ("volume_step", -10), "volume down 10%"),
        ("how bright is my screen?", ("brightness_get",), "check brightness"),
        ("check screen brightness", ("brightness_get",), "check brightness"),
        ("what’s my brightness set to?", ("brightness_get",), "check brightness"),
        ("brightness 0%", ("brightness_set", 0), "brightness 0%"),
        ("set brightness to fifty five percent", ("brightness_set", 55), "brightness 55%"),
        ("set screen brightness to 120%", ("brightness_set", 100), "brightness 100%"),
        ("make my screen brighter", ("brightness_step", 10), "brightness up 10%"),
        ("dimmer", ("brightness_step", -10), "brightness down 10%"),
        ("lower brightness by 5%", ("brightness_step", -5), "brightness down 5%"),
        ("how much battery is left?", ("battery",), "check battery"),
        ("show me my RAM usage", ("memory",), "check memory"),
        ("cpu usage", ("cpu",), "check CPU"),
        ("how long has my laptop been on?", ("uptime",), "check uptime"),
        ("system status", ("system_status",), "check system status"),
    ],
)
async def test_utility_route(
    config: Config, db: Database, text: str, expected: tuple[Any, ...], label: str
) -> None:
    engine, system, apps, browser, _ = make_engine(config, db)
    preview = engine.preview(text)
    assert not preview.errors and [step.text for step in preview.steps] == [label]
    await engine.run(text, dry_run=True)
    assert system.calls == []
    result = await engine.run(text)
    assert result.ok and [s.kind for s in result.plan.steps] == [StepKind.SYSTEM]
    assert system.calls == [expected]
    assert apps.calls == browser.calls == []


async def test_results_reach_palette_and_terminal(config: Config, db: Database) -> None:
    engine, system, *_ = make_engine(config, db)
    result = await engine.run("check storage and battery then check volume")
    assert result.ok and system.calls == [("storage", None), ("battery",), ("volume_get",)]
    output = _format(result.to_dict())
    for text, level in format_result(result):
        assert level == "ok" and text.removeprefix("✓ ") in output
    assert (
        "storage result" in output and "battery result" in output and "volume_get result" in output
    )


@pytest.mark.parametrize(
    "text",
    [
        "open volume mixer",
        "type brightness 50",
        "search for battery replacement",
        "check storage on ../",
        "what is volume 50",
        "brightness -5",
        "mute the microphone",
        "volume knob",
        "show me my storage report.pdf",
    ],
)
def test_do_not_swallow_other_commands(text: str) -> None:
    assert parse_system(text) is None


async def test_status_is_readable_without_taking_voice_focus(config: Config, db: Database) -> None:
    from unittest.mock import Mock

    from dex.daemon import Daemon
    from dex.ui.palette_model import PaletteModel

    engine, *_ = make_engine(config, db)
    result = await engine.run("system status")
    model = PaletteModel()
    model.on_result(result)
    assert model.should_autohide_ms() == 5000
    model.on_activity()
    assert model.should_autohide_ms() is None

    daemon = Daemon(config, ui=False)
    pal, badge = Mock(), Mock()
    daemon.palette, daemon.badge = pal, badge
    daemon._voice_finished("system status", result)
    badge.flash.assert_called_once_with("✓ system_status result", "ok", 5000)
    pal.show.assert_not_called()


@pytest.mark.parametrize(
    ("command", "action"),
    [
        ("system status", "system_status"),
        ("check storage", "storage"),
        ("check volume", "volume_get"),
        ("check brightness", "brightness_get"),
        ("check battery", "battery"),
    ],
)
async def test_quick_checks_are_read_only(
    config: Config, db: Database, command: str, action: str
) -> None:
    engine, system, *_ = make_engine(config, db)
    result = await engine.run(command)
    assert result.ok and len(system.calls) == 1
    assert system.calls[0][0] == action
