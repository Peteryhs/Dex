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


def test_spectrum_only_runs_while_listening(tk_root: Any) -> None:
    from dex.voice_spectrum import VoiceSpectrum

    badge = Badge(tk_root, "F9", spectrum=VoiceSpectrum())
    wave = badge.wave
    assert wave is not None
    try:
        badge.set_awake(True)
        assert wave._job and wave.winfo_manager()
        badge.flash("First command")
        assert wave._job and badge.live["text"] == "LISTENING"
        badge.set_awake(True, "processing")
        assert not wave._job and not wave.winfo_manager()
        assert "Transcribing" in badge.text()
        badge.set_awake(True)
        assert wave._job
        badge.set_awake(False)
        assert not wave._job and not badge.visible
        badge.set_listening(False)
        assert wave._job
        badge.set_transcribing()
        assert not wave._job
        badge.set_listening(True)
        assert wave._job
    finally:
        badge.destroy()
    assert not wave._job


def test_reduced_motion_updates_bars_without_lingering_peaks(tk_root: Any) -> None:
    from unittest.mock import patch

    from dex.voice_spectrum import BANDS, SILENCE, VoiceSpectrum

    source = VoiceSpectrum()
    badge = Badge(tk_root, "F9", spectrum=source)
    wave = badge.wave
    assert wave is not None
    try:
        with (
            patch("dex.ui.spectrum.animations_enabled", return_value=False),
            patch.object(source, "read", side_effect=[(0.7,) * BANDS, SILENCE]),
            patch.object(wave, "after", return_value="frame") as schedule,
            patch.object(wave, "after_cancel"),
        ):
            badge.set_listening(True)
            assert wave._drawn == [(7, 0)] * BANDS
            assert schedule.call_args.args[0] == 100
            schedule.call_args.args[1]()
            assert wave._drawn == [(0, 0)] * BANDS
            badge.hide()
            assert wave._job is None
    finally:
        badge.destroy()
