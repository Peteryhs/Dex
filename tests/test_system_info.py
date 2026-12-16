from types import SimpleNamespace

import psutil

from dex.adapters.system_info import SystemInfo


def test_metrics_and_combined_status(monkeypatch):
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval: 23.4)
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(percent=50, available=4 * 1024**3, total=8 * 1024**3),
    )
    monkeypatch.setattr(
        psutil, "disk_usage", lambda path: SimpleNamespace(free=20 * 1024**3, total=100 * 1024**3)
    )
    monkeypatch.setattr(
        psutil, "sensors_battery", lambda: SimpleNamespace(percent=82, power_plugged=True)
    )
    monkeypatch.setattr(psutil, "boot_time", lambda: 0)
    monkeypatch.setattr("dex.adapters.system_info.time.time", lambda: 90060)
    result = SystemInfo().system_status()
    assert result.ok
    assert "CPU 23%" in result.detail
    assert "memory 50%" in result.detail
    assert "20.0 GiB free" in result.detail
    assert "battery 82% (plugged in)" in result.detail
    assert "uptime 1d 1h 1m" in result.detail


def test_absent_battery_and_invalid_drive(monkeypatch):
    monkeypatch.setattr(psutil, "sensors_battery", lambda: None)
    assert SystemInfo().battery().detail == "battery not present"
    assert not SystemInfo().storage("../bad").ok


def test_unavailable_metrics_are_reported(monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("unavailable")

    monkeypatch.setattr(psutil, "disk_usage", fail)
    monkeypatch.setattr(psutil, "sensors_battery", fail)
    assert not SystemInfo().storage().ok
    assert not SystemInfo().battery().ok
    result = SystemInfo().system_status()
    assert result.ok and "storage unavailable" in result.detail and "CPU" in result.detail


def test_storage_only_queries_the_selected_drive(monkeypatch):
    from unittest.mock import Mock

    from dex.adapters import system_info

    disk = Mock(return_value=SimpleNamespace(free=1024**3, total=2 * 1024**3))
    monkeypatch.setattr(psutil, "disk_usage", disk)
    monkeypatch.setattr(
        system_info, "os", SimpleNamespace(name="nt", environ={"SystemDrive": "D:"})
    )
    assert SystemInfo().storage().ok
    disk.assert_called_once_with("D:\\")
    assert SystemInfo().storage("e").ok
    disk.assert_called_with("E:\\")
    assert not SystemInfo().storage("e:/documents").ok
    assert disk.call_count == 2
