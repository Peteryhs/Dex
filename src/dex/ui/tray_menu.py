"""The tray's menu and tooltip as plain data (no Win32), so they can be unit-tested."""

from __future__ import annotations

from dataclasses import dataclass

IDLE_ICON = "dex.ico"
LISTENING_ICON = "dex-listening.ico"
RECORDING_ICON = "dex-recording.ico"


@dataclass(frozen=True)
class TrayStatus:
    extension_connected: bool = False
    listening: bool = False
    recording: bool = False
    startup_enabled: bool = False
    palette_hotkey: str = "Ctrl+Alt+Space"
    wake: str = "off"


@dataclass(frozen=True)
class MenuItem:
    id: str  # "" for a separator
    label: str = ""
    enabled: bool = True
    checked: bool = False
    separator: bool = False


SEPARATOR = MenuItem("", separator=True)


def tooltip(status: TrayStatus) -> str:
    parts = ["Dex"]
    if not status.extension_connected:
        parts.append("extension offline")
    if status.listening:
        parts.append("listening")
    if status.wake != "off":
        parts.append(f"Hey Dex {status.wake}")
    if status.recording:
        parts.append("recording")
    return " \u00b7 ".join(parts)


def icon_name(status: TrayStatus) -> str:
    if status.listening or status.wake == "listening":
        return LISTENING_ICON
    if status.recording:
        return RECORDING_ICON
    return IDLE_ICON


def build_menu(status: TrayStatus) -> list[MenuItem]:
    extension = "connected" if status.extension_connected else "offline"
    wake_items = []
    if status.wake != "off":
        action = {"paused": "Resume", "error": "Retry"}.get(status.wake, "Pause")
        wake_items.append(MenuItem("toggle_wake", f"{action} Hey Dex"))
    return [
        MenuItem("open_palette", f"Open palette\t{status.palette_hotkey}"),
        MenuItem("toggle_listening", "Stop listening" if status.listening else "Start listening"),
        *wake_items,
        MenuItem("record_workflow", "Record a workflow\u2026"),
        SEPARATOR,
        MenuItem("extension_status", f"Browser extension: {extension}", enabled=False),
        MenuItem("settings", "Settings…"),
        MenuItem("about", "About Dex"),
        MenuItem("open_config", "Open config file"),
        MenuItem("open_log", "Open log"),
        MenuItem("run_doctor", "Run doctor"),
        MenuItem("startup", "Start at login", checked=status.startup_enabled),
        SEPARATOR,
        MenuItem("quit", "Quit Dex"),
    ]
