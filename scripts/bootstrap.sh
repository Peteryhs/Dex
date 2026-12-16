#!/usr/bin/env bash
# Sets up Dex on macOS/Linux: venv, dependencies, model, config, extension, history, health check.
set -euo pipefail
cd "$(dirname "$0")/.."

command -v uv >/dev/null || { echo "uv is not installed. See https://docs.astral.sh/uv/" >&2; exit 1; }

[ -d .venv ] || uv venv --python 3.12
uv sync --extra ml --extra hotkeys --inexact

uv run python scripts/fetch_model.py
uv run dex init
uv run dex extension build
uv run dex sync
uv run dex doctor
