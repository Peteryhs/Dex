from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from dex.adapters import os_apps
from dex.config import Config


def test_app_discovery_without_database_is_cached_and_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr(os_apps.time, "monotonic", lambda: now[0])
    run = Mock(
        return_value=SimpleNamespace(returncode=0, stdout='[{"Name":"Editor","AppID":"editor"}]')
    )
    monkeypatch.setattr(os_apps.subprocess, "run", run)
    apps = os_apps.WindowsApps(Config(data_dir=Path(".")))
    assert apps.list_apps()[0].name == "Editor"
    assert apps.list_apps()[0].name == "Editor"
    assert run.call_count == 1
    now[0] += os_apps.APPS_TTL_S
    apps.list_apps()
    assert run.call_count == 2


def test_failed_discovery_retries_after_one_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [100.0]
    monkeypatch.setattr(os_apps.time, "monotonic", lambda: now[0])
    run = Mock(return_value=SimpleNamespace(returncode=1, stdout=""))
    monkeypatch.setattr(os_apps.subprocess, "run", run)
    apps = os_apps.WindowsApps(Config(data_dir=Path(".")))
    assert apps.list_apps() == []
    assert apps.list_apps() == []
    assert run.call_count == 1
    now[0] += 60
    assert apps.list_apps() == []
    assert run.call_count == 2
    apps.refresh()
    assert run.call_count == 3


def test_preview_process_snapshot_does_not_change_execution_freshness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [100.0]
    monkeypatch.setattr(os_apps.time, "monotonic", lambda: now[0])
    apps = os_apps.WindowsApps(Config(data_dir=Path(".")))
    scan = Mock(side_effect=[["1"], ["2"], ["3"]])
    monkeypatch.setattr(apps, "_compute_running", scan)
    assert apps.preview_running_names() == ["1"]
    now[0] += 3
    assert apps.preview_running_names() == ["1"]
    assert apps.running_names() == ["2"]
    now[0] += 10
    assert apps.preview_running_names() == ["3"]
