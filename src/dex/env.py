from __future__ import annotations

import os
from collections.abc import Mapping

DROP_EXACT = {"ELECTRON_RUN_AS_NODE", "ELECTRON_NO_ATTACH_CONSOLE", "CHROME_CRASHPAD_PIPE_NAME"}
DROP_PREFIXES = ("VSCODE_",)


def clean_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Environment for launching user apps: without variables that make Electron apps exit."""
    source = os.environ if base is None else base
    return {
        k: v for k, v in source.items() if k not in DROP_EXACT and not k.startswith(DROP_PREFIXES)
    }


def scrub_environ() -> None:
    for key in list(os.environ):
        if key in DROP_EXACT or key.startswith(DROP_PREFIXES):
            del os.environ[key]
