# Dex scenario checks

These checks compare the second round of changes with the first Hey Dex build
(`3eab783`). Follow [setup](HEY_DEX.md) to try them. Use a test page and settings
you can safely change. You can pause the listener from the tray.

| Situation | What to try | Expected behavior |
| --- | --- | --- |
| Browser profile is slow or unavailable | Open the palette repeatedly, then run a command. | The caller returns while the background worker checks history. Requests share a worker. |
| Quiet room | Arm the listener and leave it alone. | No speech recognition in silence. The microphone remains active. |
| Similar words in conversation | Say “Hey decks of cards”, then “check volume”. | An unrecognized first utterance should leave Dex in standby. |
| Another person speaks | Enroll, enable speaker-only mode and take turns during a session. | Dex checks every utterance. A rejected sample neither runs a command nor extends the session. |
| Recover a previous value | Start at 96% volume. Say “turn volume up by ten”, “what's it at now?”, then “put it back”. | Windows caps volume at 100%. Undo restores the measured 96%. |
| Apply the same value elsewhere | “Set volume to thirty”, “same for brightness”, “a little higher”. | Volume ends at 30% and brightness at 35% on supported displays. |
| Repeated web controls | Say “click Edit” on a page with two Edit buttons. Then say “click Edit next to Budget”. | The first command asks for clarification. The second checks the current rows and clicks only a unique match. |
| Changing page | Rename or replace a matched row before the click. | The extension rejects the stale control. |
| End a session | Say “stop listening”, then “turn the volume down”. | The follow-up is ignored until a fresh wake. Pause from the tray to release the microphone. |

## Measurements

- **History work.** In a blocked profile probe test, the original caller was still
  waiting after 200 ms. The new caller returned while the probe was blocked.
  After a successful sync, 100 requests during cooldown launched zero workers.
  Unchanged or absent profiles are checked at most once per ten seconds, or sooner
  if the configured cooldown is shorter. Explicit sync bypasses the cooldown.
- **Repeated controls.** With BGE Micro v2 and 500 synthetic buttons repeating
  Edit, Archive, Rename, Remove and Share, a ranking pass for “organize this” dropped
  from 99.29 ms to 4.62 ms (median of five warm runs). The model processed six texts
  including the query, down from 501. The top hit and accepted set matched. Some
  lower positions changed because duplicate names now share one embedding.
  This measures ranking only. A direct click still checks for ambiguity.
- **Wake detection.** Replaying the same 48 wake and 64 control clips from two
  synthetic Piper voices through the listener changed activations from 39 to 48
  and false activations from two to zero. These clips were also used for tuning.
  On four separate Flite voices, the default detected 4 of 12 wakes, down from 6,
  with zero activations on 24 controls in both builds. Enrollment therefore compares
  two search settings per speaker. Calibration found a viable setting for five of
  six synthetic voices. The sixth failed calibration. These small samples cannot
  establish accuracy for real speakers or microphones.
- **CPU cost.** On the 64 Piper controls, the local keyword stage took 1.892 CPU
  seconds in the previous implementation and 1.413 in the current default
  (three-pass median). Four clips passed the first keyword check, and none opened
  a session after the remaining checks. This excludes transcription and model loading.
  Device battery drain was not measured.

The audio replay used real speech models with simulated operating system adapters.
Windows audio, screen controls and real power consumption still need a device check.
Synthetic audio, local profiles and model weights are excluded from the package.

## Repeat the checks

Run the following from the repository after setup. The optional wake benchmark takes
a directory of short 16 kHz, mono, 16-bit PCM WAV clips with one non-wake sentence
per file. It uses the installed keyword model, never opens a microphone and never
dispatches commands. Its hit count is for the initial keyword filter alone.

```powershell
uv run pytest -q tests/test_voice_scenarios.py tests/test_daemon_sync.py tests/test_ax_ranker.py
node --test tests/extension/
uv run python scripts/benchmark_wake.py C:\path\to\control-clips
```
