from __future__ import annotations

import os
import re
import time

import psutil

from dex.types import ProcResult


def _size(value: float) -> str:
    return f"{value / (1024**3):.1f} GiB"


class SystemInfo:
    def storage(self, drive: str | None = None) -> ProcResult:
        if drive is not None:
            if not re.fullmatch(r"[a-zA-Z]:?[\\/]?", drive.strip()):
                return ProcResult(False, "invalid drive letter")
            if os.name != "nt":
                return ProcResult(False, "drive letters are only available on Windows")
            path = drive.strip()[0].upper() + ":\\"
        else:
            path = os.environ.get("SystemDrive", "C:") + "\\" if os.name == "nt" else "/"
        try:
            usage = psutil.disk_usage(path)
            return ProcResult(True, f"{path} · {_size(usage.free)} free of {_size(usage.total)}")
        except (OSError, ValueError, psutil.Error) as exc:
            return ProcResult(False, f"storage unavailable for {path}: {exc}")

    def battery(self) -> ProcResult:
        try:
            battery = psutil.sensors_battery()
            if battery is None:
                return ProcResult(True, "battery not present")
            state = "plugged in" if battery.power_plugged else "on battery"
            return ProcResult(True, f"battery {battery.percent:.0f}% ({state})")
        except (FileNotFoundError, AttributeError):
            return ProcResult(True, "battery status unavailable")
        except (OSError, ValueError, NotImplementedError, psutil.Error) as exc:
            return ProcResult(False, f"battery unavailable: {exc}")

    def memory(self) -> ProcResult:
        try:
            memory = psutil.virtual_memory()
            return ProcResult(
                True,
                f"memory {memory.percent:.0f}% used "
                f"({_size(memory.available)} available of {_size(memory.total)})",
            )
        except (OSError, ValueError, psutil.Error) as exc:
            return ProcResult(False, f"memory unavailable: {exc}")

    def cpu(self) -> ProcResult:
        try:
            return ProcResult(True, f"CPU {psutil.cpu_percent(interval=0.1):.0f}% used")
        except (OSError, ValueError, psutil.Error) as exc:
            return ProcResult(False, f"CPU unavailable: {exc}")

    def uptime(self) -> ProcResult:
        try:
            minutes = max(0, int((time.time() - psutil.boot_time()) // 60))
            days, minutes = divmod(minutes, 1440)
            hours, minutes = divmod(minutes, 60)
            return ProcResult(True, f"uptime {days}d {hours}h {minutes}m")
        except (OSError, ValueError, psutil.Error) as exc:
            return ProcResult(False, f"uptime unavailable: {exc}")

    def system_status(self) -> ProcResult:
        storage = self.storage()
        results = [self.cpu(), self.memory(), storage, self.battery(), self.uptime()]
        lines = [f"storage {r.detail}" if r is storage and r.ok else r.detail for r in results]
        return ProcResult(any(result.ok for result in results), "\n".join(lines))
