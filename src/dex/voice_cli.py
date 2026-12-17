"""Explicit model setup, enrollment and non-executing microphone diagnostics."""

from __future__ import annotations

import argparse
import platform
import sys
import threading
import time
from pathlib import Path

from dex.config import Config, load_config
from dex.handsfree import FRAME_BYTES, Segmenter, microphone
from dex.offline_voice import (
    PROFILE,
    RATE,
    OfflineVoice,
    Speaker,
    calibrate_wake,
    selected_hex,
    speech_label,
)

PROMPTS = (
    "Hey Dex, what is my battery level?",
    "Hey Dex, open the browser and go to my calendar.",
    "Turn the volume down by ten percent.",
    "Hey Dex, show me the system status.",
)


def _sample(root: Path, timeout: int = 10) -> bytes:
    from dex.voice_vad import make_vad

    vad = make_vad(root)
    segments = Segmenter(timeout)
    remaining = RATE * 2 * timeout
    for chunk, gap in microphone(threading.Event()):
        if gap:
            raise RuntimeError("Microphone dropped audio. Try again.")
        for i in range(0, len(chunk), FRAME_BYTES):
            frame = chunk[i : i + FRAME_BYTES]
            pcm = segments.feed(frame, vad(frame))
            if pcm:
                return pcm
        remaining -= len(chunk)
        if remaining <= 0:
            break
    raise RuntimeError("No clear speech. Check your default microphone and try again.")


def _enroll(root: Path) -> None:
    speaker = Speaker(root)
    print("Read each line aloud after pressing Enter. Pause after each sentence.")
    print("Only a numerical voice profile is saved. Enrollment replaces your previous profile.")
    samples = []
    for i, phrase in enumerate(PROMPTS, 1):
        input(f"\n{i}/{len(PROMPTS)}  {phrase}  [Enter] ")
        print("Listening…", flush=True)
        samples.append(_sample(root))
    labeled = [
        (pcm, prompt.startswith("Hey Dex")) for pcm, prompt in zip(samples, PROMPTS, strict=True)
    ]
    paths, hits = calibrate_wake(root, labeled)
    speaker.enroll(samples, wake_paths=paths)
    print(f"Wake calibration detected {hits} of {sum(wake for _, wake in labeled)} prompts.")
    print("Profile saved. Set speaker_only = true in [voice] and restart Dex.")


def _test(config: Config, root: Path, rounds: int) -> None:
    if not 1 <= rounds <= 20:
        raise ValueError("--rounds must be between 1 and 20")
    model = OfflineVoice(
        root, config.voice.speaker_only, config.voice.speaker_threshold, config.voice
    )
    print(
        f"{platform.system()} {platform.machine()} · {speech_label(root, config.voice)}"
        " · no actions will run"
    )
    hits = 0
    for attempt in range(1, rounds + 1):
        print(f"[{attempt}/{rounds}] Say “Hey Dex” with a command.", flush=True)
        try:
            audio = _sample(root)
            start = time.monotonic()
            text = model.recognize(audio, False)
            if text is None:
                print(model.diagnostic or "No matching wake phrase or speaker detected.")
                continue
            elapsed = time.monotonic() - start
            print(f"Wake verified in {elapsed:.2f}s after capture.", text or "Say a follow-up.")
            if not text:
                print("Listening…", flush=True)
                text = model.recognize(_sample(root), True)
                if not text:
                    print(model.diagnostic or "No matching command or speaker detected.")
                    continue
            print(f"Command heard: {text}")
            hits += 1
        except RuntimeError as exc:
            print(exc)
    print(f"{hits}/{rounds} turns recognized.")
    if hits != rounds:
        raise RuntimeError("Some turns failed. Check the messages above and try again.")


def main(args: argparse.Namespace) -> int:
    from dex.launcher import daemon_status

    try:
        config = load_config(args.config)
        root = config.data_dir / "voice"
        action = args.voice_command
        if action == "setup":
            from dex.voice_models import install_models

            use_hex = (
                args.hex
                or config.voice.dictation == "hex"
                or selected_hex(config.voice) is not None
            )
            if args.hex and config.voice.dictation == "whisper":
                raise ValueError('Change [voice] dictation to "hex" or "auto" before using --hex.')
            models = "Silero and Hey Dex" if use_hex else "Whisper base.en, Silero and Hey Dex"
            print(f"Downloading and verifying {models} models…", flush=True)
            install_models(root, args.speaker, whisper=not use_hex)
            if use_hex:
                print("Skipped Whisper. Keep Hex running with a downloaded model selected.")
            print(f"Installed in {root}. Run dex voice test before enabling wake_enabled.")
        elif action == "forget":
            (root / PROFILE).unlink(missing_ok=True)
            print("Profile removed. Speaker-only listening requires a new enrollment.")
        else:
            status = daemon_status(config) or {}
            if status.get("wake", {}).get("state", "off") not in ("off", "paused", "error"):
                raise RuntimeError("Pause Hey Dex in the tray or run dex stop first.")
            if action == "enroll":
                _enroll(root)
            else:
                _test(config, root, args.rounds)
    except (KeyboardInterrupt, EOFError):
        print("Cancelled.")
        return 1
    except ImportError as exc:
        print(f"Install voice dependencies with uv sync --extra handsfree ({exc})", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Hey Dex: {exc}", file=sys.stderr)
        return 1
    return 0
