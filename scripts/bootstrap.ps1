#Requires -Version 5.1
# Sets up Dex on Windows: venv, dependencies, model, config, extension, history, health check.
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is not installed. See https://docs.astral.sh/uv/"
}

if (-not (Test-Path ".venv")) {
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "cpython-3.12-windows-aarch64-none" } else { "cpython-3.12-windows-x86_64-none" }
    uv venv --python $arch
}
uv sync --extra ml --extra hotkeys --inexact

uv run python scripts/fetch_model.py
uv run dex init
uv run dex extension build
uv run dex sync
uv run dex doctor
