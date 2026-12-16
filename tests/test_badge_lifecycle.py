from __future__ import annotations

from typing import Any

from dex.ui.badge import Badge


def test_voice_completion_restores_awake_cue(tk_root: Any) -> None:
    badge = Badge(tk_root, "F9")
    try:
        badge.set_awake(True)
        badge.set_listening(False)
        badge.set_transcribing()
        badge.stop_transient()
        assert badge.mode == "awake" and badge.visible
        badge.set_awake(False)
        assert badge.mode == "idle" and not badge.visible
    finally:
        badge.destroy()


def test_late_stop_and_stale_timer_do_not_dismiss_new_content(tk_root: Any) -> None:
    badge = Badge(tk_root, "F9")
    try:
        badge.set_awake(True)
        badge.flash("first", ms=10000)
        old_generation = badge._generation
        badge.flash("second", ms=10000)
        badge.stop_transient()
        badge._flash_done(old_generation)
        assert badge.mode == "flash" and badge.text() == "second"
        badge.set_listening(False)
        badge._flash_done(badge._generation - 1)
        assert badge.mode == "listening" and badge.visible
    finally:
        badge.destroy()


def test_recording_restored_after_awake_expires_during_voice(tk_root: Any) -> None:
    badge = Badge(tk_root, "F9")
    try:
        badge.update("demo", 1)
        badge.show()
        badge.set_awake(True)
        badge.set_listening(False)
        badge.set_awake(False)
        badge.update("demo", 2)
        badge.stop_transient()
        assert badge.mode == "recording" and "2 steps" in badge.text() and badge.visible
    finally:
        badge.destroy()


def test_processing_cue_survives_result_timer_and_cancel(tk_root: Any) -> None:
    badge = Badge(tk_root, "F9")
    try:
        badge.set_awake(True)
        badge.flash("opened", ms=5000)
        badge.set_awake(True, "processing")
        badge._flash_done(badge._generation)
        assert "Transcribing" in badge.text() and badge.visible
        badge.set_awake(False)
        assert not badge.visible and badge.mode == "idle"
    finally:
        badge.destroy()
