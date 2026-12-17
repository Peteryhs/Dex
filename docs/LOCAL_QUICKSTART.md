# Local quickstart

Windows first. macOS/Linux steps differ only where noted.

## 1. Bootstrap

```powershell
powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
```

(`scripts/bootstrap.sh` on macOS/Linux.) It creates `.venv`, installs the ML and hotkey extras, downloads the
embedding model (about 18 MB, sha256-checked), writes a `dex.toml` to your config dir if none
exists, builds `dist/dex.xpi`, copies your Zen history into Dex's database and runs `dex doctor`.

The model is optional. Without it Dex ranks lexically only.

## 2. Install the extension in Zen

The extension is unsigned.

1. Open `about:config` and set `xpinstall.signatures.required` to `false`.
2. Open `about:addons`, click the gear, choose "Install Add-on From File...", pick `dist\dex.xpi`.
3. Re-run `uv run dex extension build` and reinstall when you update the extension,
   change the port or delete `<data>\token`. Version 0.3.0 adds [navigation by link name](DEEP_LINKS.md).

## 3. Start Dex (once)

```powershell
uv run dex install
```

That is the normal path, and the only step you repeat after moving the folder. It writes a
Start Menu shortcut and a Startup shortcut (so Dex starts at login), then starts the daemon: no
console window, a tray icon, the palette on `Ctrl+Alt+Space`. After that there is nothing to
run. `uv run dex install --no-startup` skips the start-at-login shortcut (you can toggle it later
from the tray menu), and `uv run dex uninstall` removes the shortcuts.

Day to day:

- `uv run dex start` starts it without a window (it says "already running" if it is);
  `uv run dex stop` quits it; `uv run dex restart` does both. The Start Menu shortcut and
  `uv run dex start --show` open the palette on both first launch and subsequent launches.
  Login still starts Dex quietly.
- The tray icon: left click toggles the palette, right click opens the menu (start/stop
  listening, record a workflow, open the config or the log, run `doctor`, start at login, quit).
  The tooltip says "extension offline" when the browser extension isn't connected.
- Logs go to `<data>\logs\daemon.log` (the tray's "Open log").
- `uv run dex daemon` still runs it in the foreground (add `--no-ui` for no palette or
  tray, `--no-hotkeys`, `--no-tray`). Only one daemon runs: the port (default 17321) is the lock.
- Your config can live in `%APPDATA%\dex\dex.toml` or next to the project as `dex.toml`;
  `install` and `start` remember the absolute path, so it doesn't matter where they were run.

`uv run dex doctor` should now show the daemon, "extension: connected", the log and the
shortcut.

## 4. Try it without side effects

```powershell
uv run dex run "open zen, open learn, then go to math 117" --dry-run
uv run dex run "open gemini" --dry-run --json
```

Without `--dry-run`, `dex run` executes. Novel web searches need `--yes`. Exit codes: 0 ok,
1 failed, 2 usage, 3 needs confirmation. `dex run` uses the daemon when it is running.
Otherwise it runs in-process, where the extension is unavailable and the browser opens URLs
through its command line.

## 5. Palette and voice

- `Ctrl+Alt+Space` brings the palette forward and focuses the input. Press it again while
  focused to hide the palette. Enter runs, Esc hides, Up recalls the last command.
  `uv run dex palette` shows it from a terminal.
- **[Hey Dex](HEY_DEX.md)** adds opt-in hands-free listening, local speaker enrollment
  and continuous commands. The separate speech models download only during voice setup.
- **Hold-to-talk is the default.** Hold `Ctrl+Alt+D`, speak and release to run a command.
  After [voice setup](HEY_DEX.md), Dex prefers the running Hex model and can use
  local Whisper base.en. Tap the shortcut to let Dex finish after a brief pause.
  Five seconds of initial silence cancels the recording. On Windows, click outside
  the listening pill to cancel. The current window keeps focus.
- On success the result flashes on the badge for a moment. If Dex needs you (a confirmation, a
  workflow question, a failure) the palette opens with what you said so you can fix it and press
  Enter. Rate runs from the palette as usual.
- Using Hex's own shortcut while the palette is focused also works: Dex notices that the pasted
  text is Hex's latest dictation and submits it. Typing or pasting something else does nothing.
- Without Dex voice setup the legacy push-to-talk shortcut can start Hex once if needed.

Change the hotkeys in **Settings → Shortcuts** and the timing in **Settings → Voice**.

## Desktop commands

Type these in the palette, say them with hold-to-talk, or run
`uv run dex run "system status"`. These commands work offline without the browser extension.
Previewing a command or adding `--dry-run` never reads or changes a device.

| Try saying | What Dex does |
| --- | --- |
| `system status` | Summarizes CPU, memory, storage, battery and uptime. |
| `how much storage do I have left?` | Checks free and total space on the system drive. |
| `check disk space on D:` | Checks a specific Windows drive. |
| `battery level`, `am I plugged in?` | Reports charge and power connection when available. |
| `CPU usage`, `RAM usage`, `uptime` | Checks one reading at a time. |
| `what's my volume?`, `am I muted?` | Reads the default Windows playback level and mute state. |
| `set volume to 35%`, `turn down the volume by five` | Sets or adjusts playback volume. |
| `mute`, `unmute`, `toggle mute` | Repeating mute or unmute keeps the requested state. |
| `how bright is my screen?`, `set brightness to 60%`, `make my screen dimmer` | Reads or adjusts a supported built-in Windows display. |

You can chain requests, such as `check storage and battery then check volume`.
Changes default to 10 percentage points and stay between 0 and 100. Brightness needs
one active panel with a Windows WMI brightness provider. External monitors that only
support DDC/CI are unsupported. Voice results appear on the badge for five seconds.

**Upgrading an existing Windows install** — From the updated project directory, run
`uv sync --frozen` (include `--extra ml` if you use the optional model), then
`uv run dex install` to refresh the Start Menu shortcut and `uv run dex restart` to load
the updated code. Use `uv run dex install --no-startup` if you keep login startup disabled.
The Windows foreground policy can still deny focus, especially for elevated windows.

## 6. Configure

Click the gear in the launcher or press **Ctrl+,**. You can also open **Settings** or **About Dex** from the Windows tray. Run `uv run dex settings` to open the editor even when Dex is stopped.

![Voice settings](design/settings.png)

| Page | What you can change |
| --- | --- |
| Voice | Wake phrase detection, transcription, transcripts, speaker checks and timing |
| Browser & search | Browser profile, connection, timeouts, URL templates and confirmation |
| Shortcuts | Global hotkeys and named key combinations |
| Files | Search roots, excluded folders and limits |
| Behavior | Desktop input, history sync, learning and ranking |
| Apps | Executables, aliases, process names, app IDs and browser behavior |
| Sites | Addresses, aliases, contexts and named links to subpages |
| Agents | Strategies, launch arguments, windows and sessions |
| Contexts & folders | Browser containers and named folder paths |

Edits stay in memory across pages. **Ctrl+Tab** moves to the next page. **Ctrl+S** saves.
When Dex is running, **Save and restart** applies the changes by restarting Dex. With Dex stopped, **Save changes** writes the file for the next launch. **Revert** reloads the file from disk and discards pending edits. The editor checks for outside changes before writing and preserves comments and unrecognized settings. The built-in Zen and Hermes entries can be edited. Their names are fixed because Dex supplies them by default.

**About Dex** shows the active configuration path and lets you copy it. The editor follows the running daemon’s configuration. A process-level `DEX_PORT` override still takes precedence over the port saved on disk. Voice model installation and speaker enrollment are separate steps in the [voice guide](HEY_DEX.md).

### Editing TOML directly

Copy keys from `dex.example.toml`. Run `uv run dex init` to create the file at
`%APPDATA%\dex\dex.toml` (or put `dex.toml` in the folder you run from, or pass `--config`).

```toml
[sites.learn]
url = "https://learn.uwaterloo.ca/d2l/home"
aliases = ["learn", "waterloo learn"]
context = "School"          # Zen workspace or container name

[apps.spotify]
aliases = ["spotify", "music"]
process = "spotify"         # used by close / kill / restart

[agents.hermes]
aliases = ["hermes", "hermes agent"]
strategies = ["cli"]
command = ["hermes", "chat", "--query-file", "-", "-Q", "-c", "dex", "--create-if-missing"]

[contexts.School]
container = "2"             # only if the name can't be discovered
```

Run `uv run dex sync` after changing Zen workspaces or containers. Dex re-syncs on its own
after a command when the history file changed.

## Files, processes, feedback

- Files: "open resume from downloads", "open the budget spreadsheet", "open resume.pdf",
  "show me the latest screenshot", "open downloads". "find ..." / "reveal ..." shows the file
  in Explorer instead of opening it. Search is on demand over `[files] roots`; add folders
  with `[folders.<name>]` in `dex.toml`. A file request never falls back to a web search.
- Closing and killing: targets are matched by process name, then by window title
  ("kill task manager"), then by installed app name. "close x" asks its windows to close
  and never force-ends it; "kill x" ends it; "force kill x" is immediate. Elevated programs
  (Task Manager) can't be ended unless Dex itself runs elevated; the palette says so.
- The palette hides itself as soon as a command succeeds; it stays open if something fails or
  needs an answer.
- Feedback: summon the palette after a command to rate it `Good` / `Bad` (Ctrl+G / Ctrl+B). Bad asks
  what you expected; Enter saves a note, Esc skips. Summon the palette again within 10
  minutes to rate a run you have since looked at. Review with `uv run dex feedback list --bad`
  and hand `uv run dex feedback export --bad -o bad.md` to a developer: it has the plan,
  per-step results and the decision trace.

## The palette

Dex opens as a floating search bar on the monitor under your cursor and closes automatically
when you click outside, switch windows, or a command succeeds. Failures, confirmations, and
system readings stay visible longer; copy any shown result with **Ctrl+Shift+C** or **Copy result**.

Use **Ctrl+L** to clear the input. Type to see the plan before you press **Enter**.

- Under the entry is the plan, for example `open learn.uwaterloo.ca [School] › click "math 117"`.
  A trailing `?` means "my best lexical guess; the full run may do better".
- When a name is ambiguous (an app and a website, several files) the options appear as rows.
  **Tab** / **Shift+Tab** move the selection, **Alt+1..5** pick one, **Enter** runs the
  selected one. A dot marks the default; "remembered" means you picked it before.
- Dex remembers the pick once the command succeeds. `uv run dex choices list` shows what it
  has learned, `dex choices forget "gemini"` drops one, `dex choices clear --yes` drops all.
- **Up** / **Down** step through your recent commands. **Esc** hides the palette (and cancels
  dictation if you were speaking). **Ctrl+G** / **Ctrl+B** rate the last run.

## Surprise me

Click **✦ Surprise me** or press **Ctrl+Shift+L** with an empty command bar.
You can also type **I'm feeling lucky**, **surprise me with a design tool** or
**lucky space**. Pick a topic to narrow the results. The seven topics are
Space, Tools, Design, Code, Music, Maps and Learn.

- **Tab** or **Shuffle** shows another card. **Shift+Tab** returns to the previous one.
- **Enter** opens the displayed destination. Click its domain or press **Ctrl+Shift+C**
  to copy the link without opening it. **Esc** dismisses the launcher.
- Say **“Hey Dex, surprise me with some music”** to open a destination directly.
  During a follow-up window, **“another one”** keeps your filter. If you started
  with all topics, **“more like this”** narrows the next pick to the current topic.
- The CLI also opens a destination directly. Try `uv run dex run "surprise me tools" --dry-run`
  to inspect a sample without opening the browser.

Dex chooses from a [built-in list](../src/dex/discovery.py). Browsing cards works offline.
Opening one visits the displayed site. Dex keeps a local list of successful picks so
unopened sites come first, followed by the least recently opened. Skipping or copying a
card does not mark it as opened.

## Workflows

Teach Dex a routine in the browser, then replay it with a different value:

1. Say `learn workflow exam 115`. A red "recording" badge appears; do the task once in Zen
   (open the course, click Content, click the exam information link...). Only clicks and keyboard
   shortcuts are recorded, never what you type.
2. Summon the palette (or say `stop recording`). The review shows each step; `{n1}` marks the part
   that changes. Use **Up** or **Down** to select a step, **Ctrl+Up** or **Ctrl+Down** to move it,
   and **Del** to remove it. **Ctrl+Z** undoes a step edit. Rename the recording to change what
   varies. Press **Enter** to save and press it again to confirm a replacement. Press **Esc**
   twice to discard the recording.
3. Replay: `run workflow exam 117` (or `exam 117 workflow`). Dex opens the page and clicks
   "MATH 117", never "MATH 115".

If a page has changed and Dex can't find a link, it stops and asks which one you meant, then
remembers your answer for that value. `uv run dex workflows list|show|export|import|delete` manages
them. Reload the extension (`uv run dex extension build`, version 0.3.0) to enable recording.

## What Dex learns

Dex remembers which match you chose and gets more confident each time it works. A choice fades
(about 2.5% per day) if you stop using it. Rating a run Good makes Dex trust the default for
that phrase; Bad forgets it. If you run a command and within 20 seconds ask for something
different ("open spotify", then "open the music app") Dex notes it, and after seeing the same
rewording twice it starts doing the second thing for the first phrase. Closing a tab Dex opened
within 8 seconds counts against that choice.

`uv run dex learn status` shows what it has learned, `dex learn log` lists every automatic
change, and `dex learn undo <id>` reverts one. Turn it off with `[learning] enabled = false`.
Reload the Firefox extension (`dex extension build`, version 0.3.0) to enable the tab signal.

## In-app input

Dex acts on the window that had the focus when you pressed the hotkey (the origin), so
summon it from the app you want to control.

- Typing: "type hello world", "open hermes and type hello and press enter". Typing swallows
  the rest of the sentence, except a trailing "press <key>" or "send"/"submit": "type pull and
  push the branch" types all of it.
- Keys: "press control k", "press alt f four", "press page down"; whole phrases such as
  "copy", "paste", "select all", "save", "new tab", "go back", "reload", "scroll down".
  Add your own under `[keys]`.
- Clicking: "click send", "click chats in hermes" (works in native apps through UI
  Automation, and in web pages through the extension). Numbers must match: "click math 117"
  never clicks "MATH 115".
- Windows: "close this" (asks the window to close), "minimize", "maximize", "restore",
  "snap this to the left", "snap spotify right", "kill this" / "force kill this".
- Dex can't send input to programs running as administrator. Turn the whole feature off with
  `[input] enabled = false`.
- `uv run dex run "type hi" --here --dry-run` plans against the current foreground window.

## Troubleshooting

**Extension not connected.** Check `dex doctor`. The daemon must be running. The token in
`extension\config.json` must match `<data>\token`, so rebuild and reinstall the XPI if you
changed either. Zen needs `xpinstall.signatures.required = false`. A different port in
`[browser] port` also needs a rebuild.

**Without the extension.** Dex opens URLs through `zen.exe --new-tab`, ignores contexts, and
resolves "go to X" from history instead of clicking. You will see a warning.

**Hotkey taken.** Another program owns the combination. `dex doctor` (with the daemon
running) and the daemon log say which. Pick another under `[hotkeys]`.

**Context ignored.** A URL opens in the right container but Zen stays in the wrong
workspace. Enable Zen's "Switch to workspace where container is set as default"
(`zen.workspaces.force-container-workspace` in `about:config`). Also, a workspace with no
container can't be targeted: Dex warns and opens in the current space.

**Wrong app or site picked.** Add an alias in **Settings → Apps** or **Sites**. Aliases match exactly, before any
fuzzy matching.

**Close / kill does nothing.** Set `process` on the app. Dex never touches its own process or
ancestors, or system processes.

**Logs.** Agent output goes to `<data>\logs\<agent>-<time>.log`. Daemon logs go to its console.
