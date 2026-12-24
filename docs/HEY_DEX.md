# Hey Dex

Say **“Hey Dex, turn the volume down by ten percent.”** Pause briefly between turns.
Try **“another five”** and **“make that forty”**, then pause for five seconds. Only the
first command needs the wake phrase. You can also say **“Hey Dex”** on its own,
wait for the listening badge, then speak.

## Install or upgrade on Windows, including ARM64

After voice setup, Dex uses the model selected in **Hex** when available. It can
also run **Whisper base.en** locally. Wake detection remains opt-in. The speech dependencies have prebuilt wheels
for native Windows ARM64 Python 3.12, including the PortAudio microphone library.
The previous WebRTC VAD fork and C++ build step are no longer needed.

From the updated project directory, use PowerShell. If Dex is already running,
stop it with `uv run --no-sync dex stop` before upgrading. For a first installation
follow the [local quickstart](LOCAL_QUICKSTART.md) first.

```powershell
uv sync --locked --extra handsfree --inexact
uv run dex voice setup
uv run dex voice test --rounds 5
```

If you already have the Silero and Hey Dex models, restart Dex to pick up this
update. Setup verifies downloads and preserves your enrolled profile. With Hex
running and a model selected, setup skips Whisper. Use `uv run dex voice setup --hex`
to skip the Whisper download even if Hex is closed. Each test round prints what Dex heard and the
time spent verifying and transcribing it after capture. **No actions run.** Try a
single sentence, then “Hey Dex” on its own and a command after the listening prompt.
The final count measures recognized turns. Compare the displayed text to the words
you said to assess accuracy. One missed turn returns a nonzero exit code. Use
`uv run dex voice test` for one round.

If you have a mix of Python installations, check the project environment with
`uv run python -c "import platform, sys; print(platform.machine(), sys.version)"`.
For a native ARM64 setup, look for `ARM64` and Python 3.12. Use
`uv sync --python cpython-3.12-windows-aarch64-none --locked --extra handsfree --inexact`
to select the native interpreter. If this replaces an existing environment, include
`--extra ml` if you previously enabled the optional ranking model.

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

Pause Hey Dex in the tray before testing or enrolling. Test again after enabling
the speaker filter to check your match score. Enable desktop microphone access in
Windows. Dex tries the default mono microphone at 16 kHz, 48 kHz and 44.1 kHz,
then tries other inputs. It filters and converts audio to 16 kHz internally. Check
the tray log for the device and rate selected. Linux also needs PortAudio.

Open the config from the tray or use `uv run dex init` to locate it. Edit the existing
`[voice]` section, adding any missing keys. Set `speaker_only = true` if you enrolled.

```toml
[voice]
wake_enabled = true
dictation = "auto"
continuous = true
idle_s = 5
show_transcript = true
dismiss_on_click = true
follow_up_s = 12
speaker_only = false
speaker_threshold = 0.55
```

Run `uv run dex restart`, then `uv run dex doctor`. The tray tooltip and doctor report
whether Hey Dex is armed, listening, paused or unavailable. A missing model, microphone
or required profile leaves the listener unavailable. The palette still works.

## Use the model already running in Hex

Start Hex, select an installed English-capable model and try dictating in Hex.
Use `uv run dex doctor` to see the detected model and language. The setting
`dictation` controls both Hey Dex and **Ctrl+Alt+D** after voice setup.

- `"auto"` uses a running Hex with local API v2. If it is unavailable before
  transcription starts, Dex uses its installed Whisper base.en if present.
- `"hex"` requires Hex and never loads Dex's Whisper. Use this to avoid a second
  transcription model even if you close Hex. Start Hex again to resume.
- `"whisper"` always uses Dex's own model. Run `uv run dex voice setup` with
  this setting to install it. Existing Whisper files can stay on disk.

Dex checks the selection each turn. It sends in-memory WAV audio over authenticated
loopback to [Hex's local service](https://github.com/anomalyco/hex/blob/HEAD/docs/specs/local-transcription-service.md).
It splits long recordings near pauses into segments of at most 30 seconds so Hex
can reuse its dictation model. A failed transcription ends the turn. No audio is
written to a temporary file or passed through the clipboard by this integration.
Dex still needs its small keyword and silence detectors and any enrolled speaker model.

On Windows, Hex normally stores models in `%LOCALAPPDATA%\hex\models`. Older
installs may use `%APPDATA%\hex\models`. Run `hex model list --json` for
imported models too. Dex reads Hex's `local-api.json` and `settings.json` in
`%APPDATA%\hex` (or `HEX_APPLICATION_SUPPORT_DIR` when set). Keep the discovery
file private. If the default selection hasn't been saved yet, Dex asks
`hex status --json` for the live model. Make sure the Hex CLI is installed in that case.
On macOS the support folder is `~/Library/Application Support/hex`. On Linux it is
`$XDG_DATA_HOME/hex` or `~/.local/share/hex`.

Push-to-talk shares the microphone when possible and works with wake detection
off. The optional speaker filter only applies to hands-free commands. Installations
without Dex voice setup can still use the original Hex CLI shortcut.

If you update an existing installation, run `uv run dex extension build` and reinstall the
local extension to pick up the page targeting changes.

## Control the session

- An armed listener has the microphone open. During an active conversation, the
  pill shows a listening cue when the keyword detector matches. A standalone wake
  gets the full follow-up window after verification. A longer request can show
  “Transcribing…” during decoding. An unclear wake or failed speaker check gets
  brief feedback. A result can remain visible after listening ends. The listening
  indicator clears when Dex returns to standby.
- The 24-band display reacts to sound during Hey Dex and push-to-talk commands.
  It uses the same microphone stream as transcription and disappears while Dex
  processes the command. The legacy Hex CLI shortcut only shows recording status
  because Hex controls the microphone directly.
- If microphone callbacks stop, Dex clears the listening state and attempts to reopen
  the microphone, waiting longer between attempts up to one minute. After three failures
  in a row the tray offers “Retry Hey Dex”, and Dex keeps trying in the background.
  Dropped audio is discarded to prevent an incomplete command from being replayed.
- Pause between utterances. After a wake or successful action, Dex waits five
  seconds for speech. Set `idle_s` to change that delay (1–120 seconds). The
  shorter of `idle_s` and `follow_up_s` applies to Hey Dex. A command already
  in progress can finish. Set `continuous = false` for one action per wake.
  Say “open the Spotify app” to prefer an installed app or “open the Spotify web app”
  for the browser. Immediately after waking, “Spotify app” works for an exact
  desktop match. A bare “Spotify” is ignored.
- On Windows, **click outside the pill** to end follow-ups or discard a pending
  recording or transcript. Set `dismiss_on_click = false` to disable this.
  The pill briefly shows the transcription below the result. For example,
  “another five” can appear below a new volume level. Set `show_transcript = false`
  to hide that line. This setting does not disable ordinary command history.
- Tap **Ctrl+Alt+D** and speak. Dex stops after about 1.2 seconds of quiet after
  speech or cancels if no speech starts within `idle_s`. Hold and release for
  manual timing. Without Dex voice setup the legacy Hex CLI shortcut cannot
  detect silence and submits a tapped recording after `idle_s`.
- **“Stop listening”**, **“go to sleep”**, **“cancel”** or the palette hotkey during
  a conversation returns to wake detection. A confirmation or failed action normally
  ends the conversation. If a single click matches several visible controls, Dex
  waits for a fresh, explicit click command during the follow-up window. Actions already running can finish.
- On Windows, Dex releases the microphone when the display turns off or the PC sleeps, and
  reopens it about three seconds after the display turns on. “Hey Dex” does not work
  while the display is off.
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
models and verifies SHA-256 before installation. The English GigaSpeech keyword
spotter, Silero voice activity detector and quantized Whisper base.en use about
216 MiB of downloads and 160 MiB installed. The optional CAMPPlus speaker model adds
about 28 MiB. Speech recognition runs locally. The command router uses deterministic
rules. Individual actions can still go online.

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
- Silero filters silence. The lightweight keyword spotter checks the start of speech.
  A clear standalone wake uses keyword timing and any configured speaker check.
  When selected, Whisper loads on demand for commands and uncertain wakes.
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
