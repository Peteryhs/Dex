# Dex

Offline desktop command router. One sentence in, a deterministic plan out, executed through
OS, browser and agent adapters. No LLM; an optional small embedding model only breaks ties.

- Setup and daily use: [docs/LOCAL_QUICKSTART.md](docs/LOCAL_QUICKSTART.md)
- Design and spec: [docs/DESIGN.md](docs/DESIGN.md)
- Config reference: [dex.example.toml](dex.example.toml)

```powershell
powershell -ExecutionPolicy Bypass -File scripts\bootstrap.ps1
uv run dex run "open gemini" --dry-run
```

Tests: `uv run pytest -q` and `node --test tests/extension/`.
