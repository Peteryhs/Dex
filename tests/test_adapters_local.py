from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from dex.adapters import os_apps, winutil
from dex.adapters.agent_bridge import CommandAgent
from dex.adapters.hex_bridge import HexBridge, HexError
from dex.adapters.os_apps import _terminate, match_processes
from dex.config import AgentConfig, AppConfig, Config


class FP:
    def __init__(self, pid: int, name: str) -> None:
        self.pid = pid
        self._name = name

    def name(self) -> str:
        return self._name


PROCS = [
    FP(100, "Spotify.exe"),
    FP(101, "spotify.exe"),
    FP(102, "Discord.exe"),
    FP(103, "chrome.exe"),
    FP(104, "explorer.exe"),
    FP(105, "svchost.exe"),
    FP(4, "System"),
    FP(0, "System Idle Process"),
    FP(200, "python.exe"),
    FP(201, "uv.exe"),
]


def cfg() -> Config:
    c = Config(data_dir=Path("."))
    c.apps["music"] = AppConfig("music", ["music", "tunes"], process="spotify")
    return c


def pids(found: list[FP]) -> list[int]:
    return sorted(p.pid for p in found)


def test_match_exact_stem_and_exe_suffix() -> None:
    assert pids(match_processes("spotify", PROCS, None, exclude=set())) == [100, 101]
    assert pids(match_processes("Spotify.exe", PROCS, None, exclude=set())) == [100, 101]
    assert pids(match_processes("DISCORD", PROCS, None, exclude=set())) == [102]


def test_match_config_process_override() -> None:
    assert pids(match_processes("tunes", PROCS, cfg(), exclude=set())) == [100, 101]
    assert pids(match_processes("music", PROCS, cfg(), exclude=set())) == [100, 101]
    assert match_processes("tunes", PROCS, None, exclude=set()) == []


def test_match_fuzzy_threshold() -> None:
    assert pids(match_processes("spotfy", PROCS, None, exclude=set())) == [100, 101]
    assert match_processes("notepad", PROCS, None, exclude=set()) == []
    assert match_processes("xyz", PROCS, None, exclude=set()) == []


def test_match_fuzzy_is_full_string_not_partial() -> None:
    procs = [
        FP(300, "zenmap.exe"),
        FP(301, "frozen.exe"),
        FP(302, "zenbar.exe"),
        FP(303, "Spotify.exe"),
    ]
    assert match_processes("zen", procs, None, exclude=set()) == []
    assert pids(match_processes("spotfy", procs, None, exclude=set())) == [303]
    assert pids(match_processes("zenmap", procs, None, exclude=set())) == [300]


def test_match_never_returns_protected_or_special_pids() -> None:
    for name in ("explorer", "svchost", "system", "System Idle Process"):
        assert match_processes(name, PROCS, None, exclude=set()) == []


def test_match_excludes_own_pid_and_ancestors() -> None:
    assert match_processes("python", PROCS, None, exclude={200}) == []
    assert pids(match_processes("python", PROCS, None, exclude=set())) == [200]
    mine = [FP(os.getpid(), "python.exe")]
    assert match_processes("python", mine) == []


def spawn_sleeper() -> subprocess.Popen[bytes]:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


@pytest.mark.parametrize("force", [False, True])
def test_terminate_real_child(force: bool) -> None:
    child = spawn_sleeper()
    try:
        res = _terminate([psutil.Process(child.pid)], force)
        assert res.ok and res.killed >= 1
        assert child.wait(timeout=5) is not None
    finally:
        if child.poll() is None:
            child.kill()


def test_terminate_takes_children_first() -> None:
    code = (
        "import subprocess, sys, time\n"
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print(c.pid, flush=True)\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert parent.stdout is not None
    grandchild = int(parent.stdout.readline())
    try:
        res = _terminate([psutil.Process(parent.pid)], True)
        assert res.ok and res.killed >= 2
        parent.wait(timeout=5)
        deadline = time.time() + 5
        # Container PID 1 may not reap an orphan immediately. A zombie has already exited.
        while psutil.pid_exists(grandchild):
            try:
                if psutil.Process(grandchild).status() == psutil.STATUS_ZOMBIE:
                    break
            except psutil.NoSuchProcess:
                break
            assert time.time() < deadline, "grandchild is still alive"
            time.sleep(0.05)
    finally:
        parent.kill()


def test_terminate_refuses_self_and_protected() -> None:
    res = _terminate([psutil.Process()], True)
    assert not res.ok
    assert psutil.Process().is_running()


def test_is_protected_rules() -> None:
    assert os_apps.is_protected(4, "anything", set())
    assert os_apps.is_protected(500, "LSASS.EXE", set())
    assert os_apps.is_protected(os.getpid(), "whatever")
    assert not os_apps.is_protected(500, "spotify.exe", set())


def test_os_apps_module_imports_without_windows_apis() -> None:
    assert hasattr(os_apps, "make_app_adapter")
    assert os_apps.make_app_adapter(Config(data_dir=Path("."))) is not None


# ---------- hex ----------
FAKE_HEX = """
import os, sys
code = int(os.environ.get("FAKE_HEX_EXIT", "0"))
sys.stdout.write(os.environ.get("FAKE_HEX_OUT", ""))
sys.stderr.write(os.environ.get("FAKE_HEX_ERR", ""))
sys.stderr.write("ARGS=" + " ".join(sys.argv[1:]) + "\\n")
sys.exit(code)
"""


@pytest.fixture
def hex_bridge(tmp_path: Path) -> HexBridge:
    script = tmp_path / "fakehex.py"
    script.write_text(FAKE_HEX, encoding="utf-8")
    return HexBridge([sys.executable, str(script)])


def test_hex_stop_returns_stripped_transcript(
    hex_bridge: HexBridge, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_HEX_OUT", "  open learn and go to math 117 \n")
    assert hex_bridge.stop() == "open learn and go to math 117"


def test_hex_exit_codes(hex_bridge: HexBridge, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_HEX_EXIT", "4")
    assert hex_bridge.stop() is None
    monkeypatch.setenv("FAKE_HEX_EXIT", "3")
    with pytest.raises(HexError, match="Hex isn't running"):
        hex_bridge.stop()
    with pytest.raises(HexError, match="Hex isn't running"):
        hex_bridge.start()
    monkeypatch.setenv("FAKE_HEX_EXIT", "1")
    monkeypatch.setenv("FAKE_HEX_ERR", "boom")
    with pytest.raises(HexError, match="boom"):
        hex_bridge.stop()
    monkeypatch.setenv("FAKE_HEX_EXIT", "0")
    monkeypatch.setenv("FAKE_HEX_OUT", "")
    assert hex_bridge.stop() is None
    hex_bridge.start()


def test_hex_missing_binary() -> None:
    with pytest.raises(HexError, match="not found"):
        HexBridge([]).start()
    assert HexBridge([]).available is False


def test_hex_passes_expected_args(hex_bridge: HexBridge, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    real = subprocess.run

    def spy(args: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        seen.append(args[2:])
        return real(args, **kw)  # type: ignore[call-overload,no-any-return]

    monkeypatch.setattr(subprocess, "run", spy)
    monkeypatch.setenv("FAKE_HEX_OUT", "x")
    hex_bridge.start()
    hex_bridge.stop()
    assert seen == [["dictation", "start"], ["dictation", "stop", "--print"]]


# ---------- agent ----------
SINK = "import sys, pathlib; pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())"
NASTY = (
    "say \"hi\" && echo $(whoami) `id` %PATH% 'q'\nline two \u00e9\u4e2d\U0001f600\r\n  trailing  "
)


def make_agent(tmp_path: Path, out: Path, strategies: list[str] | None = None) -> CommandAgent:
    acfg = AgentConfig(
        name="fake",
        command=[sys.executable, "-c", SINK, str(out)],
        strategies=strategies or ["cli"],
        cwd=str(tmp_path),
    )
    return CommandAgent("fake", acfg, tmp_path / "data")


def wait_for(path: Path, timeout: float = 10) -> bytes:
    end = time.time() + timeout
    while time.time() < end:
        if path.exists() and path.stat().st_size > 0:
            return path.read_bytes()
        time.sleep(0.05)
    raise AssertionError("child never wrote its stdin")


def test_cli_agent_delivers_payload_byte_exact(tmp_path: Path) -> None:
    out = tmp_path / "got.bin"
    res = make_agent(tmp_path, out).send(NASTY)
    assert res.ok and "sent to fake" in res.detail and "log:" in res.detail
    assert wait_for(out) == NASTY.encode("utf-8")
    assert list((tmp_path / "data" / "logs").glob("fake-*.log"))


def test_cli_agent_missing_executable(tmp_path: Path) -> None:
    acfg = AgentConfig(name="ghost", command=["definitely-not-a-real-binary-xyz", "-a"])
    res = CommandAgent("ghost", acfg, tmp_path).send("hi")
    assert not res.ok and "not found" in res.detail
    assert CommandAgent("x", AgentConfig(name="x", command=[]), tmp_path).send("hi").ok is False


def test_agent_strategy_fallback_and_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "dex.adapters.agent_bridge.shutil.which", lambda n: None if n == "tmux" else n
    )
    out = tmp_path / "got.bin"
    agent = make_agent(tmp_path, out, ["bogus", "tmux", "cli"])
    agent.cfg.command[0] = sys.executable
    assert agent.send("fallback works").ok
    assert wait_for(out) == b"fallback works"
    bad = make_agent(tmp_path, out, ["bogus"])
    res = bad.send("x")
    assert not res.ok and "unknown strategy" in res.detail


def test_agent_focus_false_when_no_window(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(winutil, "find_window", lambda *a, **k: None)
    agent = make_agent(tmp_path, tmp_path / "x")
    assert agent.focus() is False


def test_hermes_default_command_shape() -> None:
    from dex.config import Config as C

    cmd = C(data_dir=Path(".")).agents["hermes"].command
    assert cmd[:3] == ["hermes", "chat", "--query-file"]
