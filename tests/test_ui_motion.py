from __future__ import annotations

import ctypes
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest


def test_windows_animation_preference(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("tkinter")
    from dex.ui import motion

    preference = 0

    def query(code: int, unused: int, result: Any, flags: int) -> int:
        assert code == 0x1042
        ctypes.cast(result, ctypes.POINTER(ctypes.c_int))[0] = preference
        return 1

    monkeypatch.setattr(motion, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(
        ctypes,
        "windll",
        SimpleNamespace(user32=SimpleNamespace(SystemParametersInfoW=query)),
        raising=False,
    )
    assert not motion.animations_enabled()
    preference = 1
    assert motion.animations_enabled()


def test_motion_has_no_timer_when_disabled_or_finished(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("tkinter")
    from dex.ui import motion

    root = Mock()
    clock = [1.0]
    monkeypatch.setattr(motion, "monotonic", lambda: clock[0])
    frames: list[float] = []
    transitions = motion.Motion(root, enabled=False)
    transitions.run("visibility", 160, frames.append)
    assert frames == [1.0]
    root.after.assert_not_called()
    transitions.enabled = True
    transitions.run("visibility", 160, frames.append)
    assert frames[-1] == 0
    clock[0] += 0.4
    root.after.call_args.args[1]()
    assert frames == [1.0, 0.0, 1.0]
    assert not transitions.jobs
    root.after.assert_called_once()
