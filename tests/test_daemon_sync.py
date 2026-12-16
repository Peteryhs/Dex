import threading
from unittest.mock import Mock

import pytest

from dex.config import Config
from dex.daemon import Daemon
from dex.storage import zen_discovery
from dex.storage.db import Database


def test_sync_probe_does_not_block_caller_and_is_coalesced(monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = Daemon.__new__(Daemon)
    daemon.db = Mock()
    daemon.config = Mock()
    daemon._sync_lock = threading.Lock()
    daemon._next_sync_probe = 0.0
    daemon.config.history.min_sync_interval_s = 600
    entered = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    calls = []

    def stale(db: Database, config: Config) -> bool:
        calls.append("probe")
        entered.set()
        release.wait(2)
        return True

    def sync(db: Database, config: Config) -> bool:
        calls.append("sync")
        finished.set()
        return True

    monkeypatch.setattr(zen_discovery, "is_stale", stale)
    monkeypatch.setattr(zen_discovery, "sync", sync)
    caller = threading.Thread(target=daemon.kick_sync)
    caller.start()
    try:
        assert entered.wait(1)
        caller.join(0.2)
        assert not caller.is_alive()
        daemon.kick_sync()
        assert calls == ["probe"]
    finally:
        release.set()
        caller.join(2)
    assert finished.wait(1)
    assert calls == ["probe", "sync"]


def test_sync_worker_skips_fresh_data_and_force_bypasses_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daemon = Daemon.__new__(Daemon)
    daemon.db = Mock()
    daemon.config = Mock()
    daemon._sync_lock = threading.Lock()
    daemon._next_sync_probe = 0.0
    daemon.config.history.min_sync_interval_s = 600
    probed = threading.Event()
    synced = threading.Event()

    def stale(db: Database, config: Config) -> bool:
        probed.set()
        return False

    monkeypatch.setattr(zen_discovery, "is_stale", stale)
    monkeypatch.setattr(zen_discovery, "sync", lambda db, config: synced.set())
    daemon.kick_sync()
    assert probed.wait(1)
    with daemon._sync_lock:
        assert not synced.is_set()
    probed.clear()
    for _ in range(50):
        daemon.kick_sync()
    with daemon._sync_lock:
        assert not probed.is_set()
    daemon.kick_sync(force=True)
    assert synced.wait(1)
    assert not probed.is_set()


def test_successful_sync_cools_down_without_starting_workers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daemon = Daemon.__new__(Daemon)
    daemon.db = Mock()
    daemon.config = Mock()
    daemon.config.history.min_sync_interval_s = 600
    daemon._sync_lock = threading.Lock()
    daemon._next_sync_probe = 0.0
    now = [100.0]
    calls = []
    monkeypatch.setattr("dex.daemon.time.monotonic", lambda: now[0])
    monkeypatch.setattr(zen_discovery, "is_stale", lambda *args: True)

    def sync(db: Database, config: Config) -> bool:
        calls.append("sync")
        return True

    monkeypatch.setattr(zen_discovery, "sync", sync)
    daemon.kick_sync()
    with daemon._sync_lock:
        assert calls == ["sync"]
    thread_start = Mock(side_effect=AssertionError("unexpected worker"))
    with monkeypatch.context() as m:
        m.setattr(threading.Thread, "start", thread_start)
        for _ in range(100):
            daemon.kick_sync()
    thread_start.assert_not_called()
    daemon.kick_sync(force=True)
    with daemon._sync_lock:
        assert calls == ["sync", "sync"]
    now[0] += 600
    daemon.kick_sync()
    with daemon._sync_lock:
        assert calls == ["sync", "sync", "sync"]
