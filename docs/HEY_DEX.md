# Hey Dex

Say **“Hey Dex, turn the volume down by ten percent.”** Pause briefly between turns.
Try **“another five”**, **“make that forty”**, then **“stop listening.”** Only the
first command needs the wake phrase. You can also say **“Hey Dex”** on its own,
wait for the listening badge, then speak.

## Enable hands-free voice

The microphone listener is off by default. Start with the normal
[Windows setup](LOCAL_QUICKSTART.md). From the project directory in PowerShell, run

```powershell
uv sync --extra handsfree --inexact
uv run dex voice setup
uv run dex voice test
```

For the optional speaker filter, use `uv run dex voice setup --speaker` in place of the
setup command above, then run `uv run dex voice enroll`. Read each of the four prompts
after pressing Enter. Use your normal voice and the microphone you'll use day to day.
Enrollment tests two keyword search settings on the three “Hey Dex” prompts and
checks for accidental activation on the remaining sentence. It saves the setting
that detects the most wake prompts without triggering on that sentence. A failed
enrollment leaves your previous profile in place. If the result is only one out of
three, try a quieter room and repeat enrollment.

**Upgrading from the first Hey Dex build?** Existing profiles still work with their
original search setting. Pause Hey Dex, run `uv run dex voice enroll` again to calibrate
the wake detector, then restart. Calibration applies when speaker-only mode is enabled.

The test prints text without running any action. With the listener paused, test again
after setting `speaker_only = true` to check your profile. If a phrase fails, the test
reports which step failed, including the similarity score for a speaker mismatch. Use the default
microphone and allow desktop microphone access in Windows. The audio input must support
16 kHz, mono, 16-bit PCM. Linux also needs PortAudio. The Windows x64 Python 3.12
environment is the primary target. Availability of audio wheels varies on other platforms.
On Windows ARM64, `webrtcvad-wheels` compiles from a pinned fork that adds the MSVC ARM64
case to its typedefs; the first sync builds it locally.

Open the config from the tray or use `uv run dex init` to locate it. Edit the existing
`[voice]` section, adding any missing keys. Set `speaker_only = true` if you enrolled.

```toml
[voice]
wake_enabled = true
continuous = true
follow_up_s = 12
speaker_only = false
speaker_threshold = 0.55
```

Run `uv run dex restart`, then `uv run dex doctor`. The tray tooltip and doctor report
whether Hey Dex is armed, listening, paused or unavailable. A missing model, microphone
or required profile leaves the listener unavailable. The palette and Hex shortcut still work.
If you update an existing installation, run `uv run dex extension build` and reinstall the
local extension to pick up the page targeting changes.

## Control the session

- An armed listener has the microphone open. During an active conversation, the
  non-activating badge shows the listening cue as soon as the wake phrase is heard,
  then briefly displays results.
- Pause between utterances. Each successful action renews the window for
  `follow_up_s` seconds (1–120). Set `continuous = false` for one action per wake.
  Use explicit commands such as “open Spotify”. Bare names are ignored.
- **“Stop listening”**, **“go to sleep”**, **“cancel”** or the palette hotkey during
  a conversation returns to wake detection. A confirmation or failed action normally
  ends the conversation. If a single click matches several visible controls, Dex
  waits for a fresh, explicit click command during the follow-up window. Actions already running can finish.
- **Pause Hey Dex** in the tray releases the microphone until you resume or restart.
  Set `wake_enabled = false` and restart for a persistent opt-out. A visible palette,
  workflow recording or manual Hex dictation suppresses hands-free commands.
- Before running a chain, Dex opens the palette for confirmation if any step needs
  a web-search confirmation, closes or restarts an app, locks the screen, runs a workflow,
  starts recording, sends to an agent, uses selected destructive or submission shortcuts,
  or explicitly targets controls such as Delete or Send. Press Enter to run or Esc to cancel.
  This check is a precaution. Other commands, including typing and clicks, can act immediately.

## Commands to try

| Say | Result |
| --- | --- |
| “Open Spotify, Notepad and Calculator” | Opens or focuses exact app matches in order. A known full name containing “and” takes precedence. |
| “Put Spotify and Notepad side by side” | Opens or focuses two distinct known apps and snaps their windows left and right on Windows. |
| “Click the second Save button” | Chooses the second visible button with that label in accessibility order. |
| “Click the last link” | Targets the last visible named link in the current snapshot. |
| “Lower the brightness by ten” → “again” → “turn it up by five” | Keeps the adjustment tied to brightness. |
| “Click the Edit button next to Budget” | Matches the button and visible text in the same browser row, list item or article. |
| “Set the volume to twenty and brightness to half” | Sets volume to 20% and brightness to 50%. |
| “Make the screen a little dimmer” | Lowers brightness by five percentage points. |
| “Set volume to thirty” → “actually make it twenty” → “what's it at now?” → “put it back” | Reads 20%, then restores 30% if Windows supplied the previous level. |
| “Same for brightness” → “a little higher” | Copies the last volume setting or adjustment to brightness, then raises brightness by five points. |
| “What time is it?” or “What day is it?” | Displays local time or date on the badge. |
| “Find on page”, “print”, “save as” | Sends the corresponding shortcut to the foreground window. |

The palette and manual dictation share the deterministic command grammar. Conversational
level adjustments such as “another five” are specific to a hands-free session. “Again” only repeats
a relative volume or brightness adjustment. “Undo that” and “put it back” restore
one previous hardware reading after a single successful level change. A read-back of
the same setting preserves undo. Changing tasks, ending the session or using undo
clears it. A spoken undo without a saved level will never send Ctrl+Z to another app. Page and desktop controls
are read on demand through the extension and Windows UI Automation. There is no screenshot
polling. Some apps expose incomplete accessibility labels.

For a page with repeated Edit buttons, say “click Edit”. If Dex reports multiple
matches, say “click the second Edit button” or “click Edit next to Budget”. The latter
requires the updated extension. It checks nearby visible text on demand and rejects
ambiguous or changed rows. Context is limited to 200 characters and 200 visited nodes
per container. Desktop controls support positions and labels. Row context is browser-only.

## Storage, accuracy and power

Setup fetches versioned [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx/releases)
models and verifies SHA-256 before installation. The English GigaSpeech keyword spotter
and Zipformer Small transducer use about 124 MiB of downloads and 32 MiB installed.
The optional CAMPPlus speaker model adds about 28 MiB. The listener runs locally without
a generative language model or a speech service. Individual actions can still go online.

- Dex buffers audio in memory. Enrollment saves a numerical voice profile and keyword search setting in
  `<data>/voice/speaker.json` (normally `%LOCALAPPDATA%\dex\voice\speaker.json`).
  Treat that file as personal data. Executed transcripts and results use Dex's existing
  local command history. Wake-only and rejected audio are not added to that history.
- The filter compares each wake and follow-up with your enrolled voice. Higher thresholds
  reject more samples. Very short commands, other voices, room noise and playback can cause
  errors. Use this filter for convenience only. It cannot authenticate you or block replayed
  recordings. It does not restrict the manual shortcut, palette or API. Pause the listener before retraining
  or testing. Run `uv run dex voice forget` to delete the profile. If speaker-only mode is
  enabled, enroll again or explicitly turn that setting off before restarting.
- WebRTC voice activity detection filters silence. The keyword spotter checks the start
  of speech, then Dex loads the larger transcriber on demand after a keyword match.
  The first turn can take longer. The listener releases the transcriber between sessions.
  Sustained noise can keep speech detection busy. Very long speech or dropped frames can
  cause a command to be discarded. Always-on capture uses power. Pause it on battery if
  the manual hotkey is sufficient.

## Reproduce the checks

```powershell
uv run python scripts/benchmark_url_fallback.py
uv run pytest -q
node --test tests/extension/
```

The [scenario report](SCENARIOS.md) covers voice, idle work and screen targeting.
The URL benchmark compares the original full-row lookup with the cached labels and ID lookup
on 5,000 synthetic history rows. It checks the ranked IDs for all 30 queries and reports
warm latency, first-call Python allocation peak and retained allocations. These figures
measure one lookup path. For device-level power comparisons, record idle CPU, wakeups and
battery drain under the same playback, brightness and microphone conditions with the
listener disabled, armed in silence, then in use.
