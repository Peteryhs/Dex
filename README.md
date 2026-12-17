# Dex

Dex plans desktop commands locally and runs them through OS, browser and agent adapters.
It uses no generative LLM. An optional small embedding model breaks ties. Public GitHub
file lookups can access the network when you run a command.

![Dex launcher with app, site and file matches](docs/design/launcher.png)

Open **Settings** from the gear, press **Ctrl+,** in the launcher, or run `uv run dex settings`.
**About Dex** shows the version and active configuration path.

- [Flight design kit and screenshots](docs/design/README.md)
- Setup and daily use: [docs/LOCAL_QUICKSTART.md](docs/LOCAL_QUICKSTART.md)
- [Go straight to a website section or GitHub file](docs/DEEP_LINKS.md)
- Design and spec: [docs/DESIGN.md](docs/DESIGN.md)
- Config reference: [dex.example.toml](dex.example.toml)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1   # once: venv, model, extension
uv run dex install                                              # once: shortcuts, tray, start
```

After that Dex starts at login and lives in the tray: `Ctrl+Alt+Space` for the palette, hold
`Ctrl+Alt+D` to talk. `dex start` / `dex stop` / `dex restart` control it by hand.

```powershell
uv run dex run "open gemini" --dry-run
```

Open Dex from the Start Menu to type immediately. Try **system status**, **how much space
is left on my C drive?**, **what's my volume?** or **lower brightness by ten percent**.
See [the palette and desktop commands](docs/LOCAL_QUICKSTART.md#desktop-commands).

Click **✦ Surprise me** in the empty launcher or type **I’m feeling lucky**. Dex
suggests one of 35 interactive sites, from a synth lab to a 3D tour of the solar system.
Press **Tab** to shuffle, **Shift+Tab** to go back or **Enter** to open the card.
[Explore by topic or voice](docs/LOCAL_QUICKSTART.md#surprise-me).

![Surprise me in the Dex launcher](docs/design/discovery.png)

Try **Zen Browser GitHub license** to open the license file directly, or
**github Peteryhs/Dex file src/dex/main.py** for a specific path.

Say **open the Spotify app** to prefer an installed desktop app or **open the Spotify
web app** to use the browser. **Open the GitHub app** can find GitHub Desktop.

**[Set up Hey Dex](docs/HEY_DEX.md)** for local Hex or Whisper transcription, optional
voice activation, speaker enrollment and follow-up commands. On Windows ARM64 use
native Python 3.12. Rerun `uv run dex voice setup` when upgrading from Zipformer. Try “Hey Dex, lower the brightness
by ten”, then “another five”. Dex shows what it heard and returns to standby after
five quiet seconds or a click outside the pill on Windows.

Try **put Spotify and Notepad side by side**, **open Spotify and Calculator**, or
**click the Edit button next to Budget**. Dex reads accessible control labels on demand.
See the [tested scenarios and measurements](docs/SCENARIOS.md).

Tests: `uv run pytest -q` and `node --test tests/extension/`.
