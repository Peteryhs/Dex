# Dex

Offline desktop command router. One sentence in, a deterministic plan out, executed through
OS, browser and agent adapters. No LLM; an optional small embedding model only breaks ties.

- Setup and daily use: [docs/LOCAL_QUICKSTART.md](docs/LOCAL_QUICKSTART.md)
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
Use **Ctrl+Tab** to switch between [quick actions, recent commands and workflows](docs/LOCAL_QUICKSTART.md#the-palette).
See [desktop commands and upgrade steps](docs/LOCAL_QUICKSTART.md#desktop-commands).

Tests: `uv run pytest -q` and `node --test tests/extension/`.
