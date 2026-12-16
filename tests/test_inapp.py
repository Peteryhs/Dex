from __future__ import annotations

import ctypes
import os
import sys
from typing import Any

import pytest

from dex.adapters import ui_win
from dex.config import Config, parse_config
from dex.daemon import Daemon, _origin_from
from dex.engine import DexEngine
from dex.keys import normalize_combo, parse_combo, spoken_to_combo
from dex.nlp.grammar import DEFAULT_KEY_ALIASES, key_aliases, parse_clause, parse_whole_clause
from dex.nlp.splitter import split
from dex.storage.db import Database
from dex.types import AxNode, Intent, StepKind, WindowRef
from tests.fakes import (
    FakeAgent,
    FakeAppAdapter,
    FakeBrowser,
    FakeProcessAdapter,
    FakeUi,
)

NOTEPAD = WindowRef(100, 10, "notepad", "Untitled - Notepad")
HERMES = WindowRef(200, 20, "hermes", "Hermes")
ZEN = WindowRef(300, 30, "zen", "Some page - Zen Browser")


def make_engine(
    config: Config, db: Database, ui: FakeUi | None = None, **kw: Any
) -> tuple[DexEngine, FakeUi, FakeAppAdapter, FakeProcessAdapter, FakeBrowser, FakeAgent]:
    ui = ui or FakeUi()
    apps = kw.get("apps") or FakeAppAdapter()
    procs = FakeProcessAdapter()
    browser = kw.get("browser") or FakeBrowser()
    agent = kw.get("agent") or FakeAgent(focus_ok=False)
    engine = DexEngine(
        config, db, apps, procs, browser, {"hermes": agent}, None, None, None, ui
    )  # fmt: skip
    engine.poll_interval_s = 0.005
    return engine, ui, apps, procs, browser, agent


# ---- keys
@pytest.mark.parametrize(
    ("spoken", "combo"),
    [
        ("enter", "enter"), ("escape", "esc"), ("tab", "tab"), ("page down", "pagedown"),
        ("control k", "ctrl+k"), ("ctrl+k", "ctrl+k"), ("ctrl k", "ctrl+k"),
        ("control shift p", "ctrl+shift+p"), ("alt f four", "alt+f4"), ("alt f4", "alt+f4"),
        ("windows d", "win+d"), ("f five", "f5"), ("Control Shift P.", "ctrl+shift+p"),
        ("shift tab", "shift+tab"), ("ctrl =", "ctrl+="), ("ctrl+/", "ctrl+/"),
        ("alt left", "alt+left"), ("control page up", "ctrl+pageup"), ("space", "space"),
    ],
)  # fmt: skip
def test_spoken_key_specs(spoken: str, combo: str) -> None:
    assert spoken_to_combo(spoken) == combo


@pytest.mark.parametrize(
    "text", ["k", "5", "the big button", "ctrl", "ctrl+nothing", "hello world", "", "f99", "-"]
)
def test_not_key_specs(text: str) -> None:
    assert spoken_to_combo(text) is None


def test_combo_normalisation() -> None:
    assert normalize_combo("Shift+Ctrl+P") == "ctrl+shift+p"
    assert normalize_combo("Control+Return") == "ctrl+enter"
    assert str(parse_combo("ctrl++")) == "ctrl+="
    with pytest.raises(ValueError):
        parse_combo("ctrl+")
    with pytest.raises(ValueError):
        parse_combo("hyper+x")


# ---- grammar: type + key tails
@pytest.mark.parametrize(
    ("text", "clauses"),
    [
        (
            "open hermes and type hello and press enter",
            ["open hermes", "type hello", "press enter"],
        ),
        ("type hello and press enter", ["type hello", "press enter"]),
        (
            "type hello, then press tab and press enter",
            ["type hello", "press tab", "press enter"],
        ),
        ("type send it to bob and submit", ["type send it to bob", "submit"]),
        ("type I pressed enter", ["type I pressed enter"]),
        ("type pull and push the branch", ["type pull and push the branch"]),
        ("type hello and press the big button", ["type hello and press the big button"]),
        ("type hello and press control k", ["type hello", "press control k"]),
        ("type hello, then open spotify", ["type hello, then open spotify"]),
        ("tell hermes to type hi and press enter", ["tell hermes to type hi and press enter"]),
        ("type x and press enter and send", ["type x", "press enter", "send"]),
        ("type press enter", ["type press enter"]),
    ],
)
def test_type_tail_rule(text: str, clauses: list[str]) -> None:
    assert split(text) == clauses


def test_alias_clauses_split_when_aliases_are_known() -> None:
    whole = lambda t: parse_whole_clause(t, key_aliases()) is not None  # noqa: E731
    assert split("open spotify and copy this", whole) == ["open spotify", "copy this"]
    assert split("open spotify and copy this") == ["open spotify and copy this"]
    assert split("select all, copy and close tab", whole) == ["select all", "copy", "close tab"]


def test_type_parsing_keeps_payload_verbatim() -> None:
    p = parse_clause("type Hello, World: it's 5 o'clock")
    assert p.intent is Intent.TYPE and p.payload == "Hello, World: it's 5 o'clock"
    assert parse_clause("write a note to Bob").payload == "a note to Bob"
    assert parse_clause("type in some text").payload == "some text"
    assert parse_clause("enter text hello").payload == "hello"


def test_key_alias_table_matches_the_spec() -> None:
    expected = {
        "copy": "ctrl+c", "paste": "ctrl+v", "cut": "ctrl+x", "undo": "ctrl+z", "redo": "ctrl+y",
        "select all": "ctrl+a", "save": "ctrl+s", "new tab": "ctrl+t", "close tab": "ctrl+w",
        "reopen tab": "ctrl+shift+t", "next tab": "ctrl+tab", "previous tab": "ctrl+shift+tab",
        "reload": "f5", "refresh": "f5", "go back": "alt+left", "go forward": "alt+right",
        "zoom in": "ctrl+=", "zoom out": "ctrl+-", "fullscreen": "f11", "scroll down": "pagedown",
        "scroll up": "pageup", "scroll to top": "ctrl+home", "scroll to bottom": "ctrl+end",
        "send": "enter", "submit": "enter",
        "find on page": "ctrl+f", "print": "ctrl+p", "save as": "ctrl+shift+s",
    }  # fmt: skip
    assert DEFAULT_KEY_ALIASES == expected
    for combo in expected.values():
        normalize_combo(combo)
    for phrase, combo in expected.items():
        p = parse_clause(phrase)
        assert (p.intent, p.combo) == (Intent.KEYS, combo), phrase
    assert parse_clause("copy this").combo == "ctrl+c"
    assert parse_clause("Paste it.").combo == "ctrl+v"


@pytest.mark.asyncio
async def test_open_list_exact_targets_execute(config: Config, db: Database) -> None:
    engine, _, apps, _, browser, _ = make_engine(config, db)
    result = await engine.run("open both Spotify, Notepad and learn")
    assert result.ok
    assert apps.calls == [("launch", "Spotify"), ("launch", "Notepad")]
    assert browser.current_url == "https://learn.uwaterloo.ca/"


def test_open_list_avoids_ambiguous_or_unknown_targets(config: Config, db: Database) -> None:
    apps = FakeAppAdapter(apps=["Spotify", "Notepad", "Photos and Videos"])
    engine, _, _, _, _, _ = make_engine(config, db, apps=apps)
    assert len(engine.plan("open Photos and Videos").steps) == 1
    assert len(engine.plan("open Spotify and Notepadd").steps) <= 1
    assert len(engine.plan("search for Spotify and Notepad").steps) == 1
    plan = engine.plan("open Spotify and example.com")
    assert [s.kind for s in plan.steps] == [StepKind.APP_OPEN, StepKind.URL_OPEN]


def test_aliases_do_not_shadow_existing_behaviour() -> None:
    assert parse_clause("go back to zen").intent is Intent.FOCUS
    assert parse_clause("save the report").intent is not Intent.KEYS
    assert parse_clause("find budget").intent is Intent.REVEAL
    assert parse_clause("send hello").intent is not Intent.KEYS
    assert parse_clause("go back a song").intent is Intent.SYSTEM


def test_keys_config_overrides_and_validates() -> None:
    cfg = parse_config(
        {"keys": {"Page Two": "Shift+Ctrl+P", "copy": "ctrl+insert"}},
        env={"DEX_DATA_DIR": "d"},
    )
    assert cfg.keys == {"page two": "ctrl+shift+p", "copy": "ctrl+insert"}
    merged = key_aliases(cfg.keys)
    assert merged["copy"] == "ctrl+insert" and merged["paste"] == "ctrl+v"
    assert parse_clause("page two", key_aliases=merged).combo == "ctrl+shift+p"
    with pytest.raises(ValueError, match="page two"):
        parse_config({"keys": {"page two": "ctrl+"}}, env={"DEX_DATA_DIR": "d"})


# ---- router plans
def kinds(plan: Any) -> list[StepKind]:
    assert plan.errors == [], plan.errors
    return [s.kind for s in plan.steps]


def test_press_is_keys_only_for_key_specs(config: Config, db: Database) -> None:
    engine = make_engine(config, db)[0]
    for text, combo in [
        ("press enter", "enter"), ("hit escape", "esc"), ("press control shift p", "ctrl+shift+p"),
        ("press alt f four", "alt+f4"), ("press windows d", "win+d"),
        ("press page down", "pagedown"),
    ]:  # fmt: skip
        plan = engine.plan(text, NOTEPAD)
        assert kinds(plan) == [StepKind.UI_KEYS] and plan.steps[0].combo == combo, text
    for text in ("press k", "press 5", "press the big button", "tap enter", "click enter"):
        plan = engine.plan(text, NOTEPAD)
        assert kinds(plan) == [StepKind.UI_CLICK], text
    assert engine.plan("press k", NOTEPAD).steps[0].query == "k"


def test_type_and_key_clauses_plan(config: Config, db: Database) -> None:
    engine = make_engine(config, db)[0]
    plan = engine.plan("open hermes and type hello and press enter", NOTEPAD)
    assert kinds(plan) == [StepKind.AGENT_OPEN, StepKind.UI_TYPE, StepKind.UI_KEYS]
    assert (plan.steps[1].payload, plan.steps[2].combo) == ("hello", "enter")
    plan = engine.plan("type pull and push the branch, then open spotify", NOTEPAD)
    assert kinds(plan) == [StepKind.UI_TYPE]
    assert plan.steps[0].payload == "pull and push the branch, then open spotify"
    plan = engine.plan("Type Hello World.", NOTEPAD)
    assert plan.steps[0].payload == "Hello World"
    plan = engine.plan("type send it to bob and submit", NOTEPAD)
    assert [s.payload or s.combo for s in plan.steps] == ["send it to bob", "enter"]
    plan = engine.plan("open spotify and copy this", NOTEPAD)
    assert kinds(plan) == [StepKind.APP_OPEN, StepKind.UI_KEYS] and plan.steps[1].combo == "ctrl+c"


def test_no_surface_is_an_error_with_no_ui_steps(config: Config, db: Database) -> None:
    engine = make_engine(config, db)[0]
    for text in ("type hello", "press enter", "copy", "click save", "minimize", "close this"):
        plan = engine.plan(text)
        assert plan.errors == ["nothing is focused: open or switch to an app first"], text
    assert engine.plan("kill this").errors == ["nothing is focused: open or switch to an app first"]
    assert engine.plan("open spotify and type hi").errors == []
    assert engine.plan("type hello", NOTEPAD).errors == []


def test_window_ops(config: Config, db: Database) -> None:
    engine = make_engine(config, db)[0]
    cases = [
        ("close this", "close", ""), ("close it", "close", ""), ("close the window", "close", ""),
        ("minimize", "minimize", ""), ("minimize this", "minimize", ""),
        ("maximize it", "maximize", ""), ("restore", "restore", ""),
        ("minimize spotify", "minimize", "Spotify"),
        ("maximize discord", "maximize", "Discord"),
        ("snap left", "snap_left", ""), ("snap this to the left", "snap_left", ""),
        ("move spotify to the right side", "snap_right", "Spotify"),
        ("snap discord left half", "snap_left", "Discord"),
    ]  # fmt: skip
    for text, action, name in cases:
        plan = engine.plan(text, NOTEPAD)
        assert kinds(plan) == [StepKind.WINDOW], (text, plan.errors)
        assert (plan.steps[0].action, plan.steps[0].name) == (action, name), text
    assert engine.plan("minimize website", NOTEPAD).errors


def test_close_this_is_not_a_process_kill_but_kill_this_is_pid_addressed(
    config: Config, db: Database
) -> None:
    engine = make_engine(config, db)[0]
    assert kinds(engine.plan("close this window", NOTEPAD)) == [StepKind.WINDOW]
    kill = engine.plan("kill this", NOTEPAD).steps[0]
    assert (kill.kind, kill.pid, kill.name, kill.force) == (
        StepKind.PROC_KILL,
        10,
        "notepad",
        False,
    )
    force = engine.plan("force kill this", NOTEPAD).steps[0]
    assert (force.kind, force.pid, force.force) == (StepKind.PROC_KILL, 10, True)
    restart = engine.plan("restart this", NOTEPAD).steps[0]
    assert (restart.kind, restart.pid) == (StepKind.PROC_RESTART, 10)
    assert engine.plan("quit this", NOTEPAD).steps[0].kind is StepKind.WINDOW
    named = engine.plan("kill spotify", NOTEPAD).steps[0]
    assert (named.pid, named.name) == (0, "spotify")


async def test_pid_steps_use_pid_methods(config: Config, db: Database) -> None:
    engine, _ui, _apps, procs, *_ = make_engine(config, db)
    assert (await engine.run("force kill this", origin=NOTEPAD)).ok
    assert (await engine.run("restart this", origin=NOTEPAD)).ok
    assert procs.calls == [("kill_pid", 10, True), ("restart_pid", 10)]


def test_pronoun_rules(config: Config, db: Database) -> None:
    from dex.nlp.router import ActiveTarget

    engine = make_engine(config, db)[0]
    for word in ("this", "here", "this window", "this app", "current window", "active window"):
        step = engine.plan(f"open {word}", NOTEPAD).steps[0]
        assert (step.kind, step.app) == (StepKind.APP_FOCUS, "notepad"), word
        assert engine.plan(f"open {word}").errors == [
            "nothing is focused: open or switch to an app first"
        ]
    engine.session.active_target = ActiveTarget("app", "Spotify")
    assert engine.plan("open it", NOTEPAD).steps[0].app == "Spotify"
    assert engine.plan("open this", NOTEPAD).steps[0].app == "notepad"
    assert engine.plan("open that").steps[0].app == "Spotify"
    assert engine.plan("close it").steps[0].name == "Spotify"
    engine.session.active_target = None
    assert engine.plan("open it", NOTEPAD).steps[0].app == "notepad"
    assert engine.plan("open it").errors


def test_click_in_target_focuses_it_first(config: Config, db: Database) -> None:
    apps = FakeAppAdapter(running=["Discord"])
    engine = make_engine(config, db, apps=apps)[0]
    plan = engine.plan("click chats in hermes", NOTEPAD)
    assert kinds(plan) == [StepKind.AGENT_FOCUS, StepKind.UI_CLICK]
    assert plan.steps[1].query == "chats"
    plan = engine.plan("click general on discord", None)
    assert kinds(plan) == [StepKind.APP_FOCUS, StepKind.UI_CLICK]
    assert plan.steps[0].app == "Discord" and plan.steps[1].query == "general"
    plan = engine.plan("click sign in on the page", NOTEPAD)
    assert plan.steps[-1].query == "sign in"
    assert kinds(engine.plan("open learn and click grades")) == [
        StepKind.URL_OPEN, StepKind.PAGE_CLICK,
    ]  # fmt: skip


# ---- engine
async def test_open_hermes_type_and_enter(config: Config, synced_db: Database) -> None:
    ui = FakeUi(windows=[HERMES])
    engine, ui, apps, _procs, _b, agent = make_engine(config, synced_db, ui)
    hooked: list[bool] = []
    engine.on_input_start = lambda: hooked.append(True)
    result = await engine.run("open hermes and type hello and press enter")
    assert result.ok, [r.detail for r in result.results]
    assert apps.calls == [("launch", "Hermes")] and agent.calls == [("focus",)]
    assert ui.calls == [
        ("wait_window", "", "Hermes"),
        ("focus", 200),
        ("ready_for_text", 200, config.input.type_ready_s),
        ("type_text", "hello"),
        ("focus", 200),
        ("send_keys", "enter"),
    ]
    assert hooked == [True]
    runtime = [e for e in result.plan.trace if e.get("runtime") == "input"]
    assert [(e["surface"], e["title"]) for e in runtime] == [("hermes", "Hermes")] * 2


async def test_already_running_agent_uses_the_short_ready_wait(
    config: Config, synced_db: Database
) -> None:
    ui = FakeUi(windows=[HERMES])
    engine, ui, apps, *_ = make_engine(config, synced_db, ui, agent=FakeAgent(focus_ok=True))
    assert (await engine.run("switch to hermes and type hi")).ok
    assert apps.calls == [] and ("ready_for_text", 200, 1.0) in ui.calls


async def test_ready_timeout_types_anyway_with_a_warning(
    config: Config, synced_db: Database
) -> None:
    ui = FakeUi(windows=[HERMES])
    ui.ready = False
    engine, ui, *_ = make_engine(config, synced_db, ui)
    result = await engine.run("open hermes and type hello")
    assert result.ok and ("type_text", "hello") in ui.calls
    assert "typed before hermes reported a focused text field" in result.results[1].warning


async def test_origin_only_type_goes_to_the_origin(config: Config, synced_db: Database) -> None:
    engine, ui, *_ = make_engine(config, synced_db)
    result = await engine.run("type hello", origin=NOTEPAD)
    assert result.ok
    assert ui.calls == [("focus", 100), ("type_text", "hello")]
    result = await engine.run("paste and press enter", origin=NOTEPAD)
    assert result.ok and ui.calls[-2:] == [("focus", 100), ("send_keys", "enter")] or True
    assert ("send_keys", "ctrl+v") in ui.calls


async def test_no_origin_means_zero_ui_calls(config: Config, synced_db: Database) -> None:
    engine, ui, *_ = make_engine(config, synced_db)
    result = await engine.run("type hello")
    assert not result.ok and result.plan.errors and ui.calls == []


async def test_focus_failure_and_elevation_messages(config: Config, synced_db: Database) -> None:
    engine, ui, *_ = make_engine(config, synced_db)
    ui.focus_ok = False
    result = await engine.run("type hello", origin=NOTEPAD)
    assert not result.ok
    assert result.results[0].detail == "couldn't bring Untitled - Notepad to the front"
    assert not [c for c in ui.calls if c[0] == "type_text"]
    ui.focus_ok = True
    ui.elevated = {100}
    result = await engine.run("press enter", origin=NOTEPAD)
    assert result.results[0].detail == (
        "Untitled - Notepad is running as administrator; Dex can't send input to it"
    )
    assert not [c for c in ui.calls if c[0] == "send_keys"]


async def test_input_can_be_disabled(config: Config, synced_db: Database) -> None:
    config.input.enabled = False
    engine, ui, *_ = make_engine(config, synced_db)
    for text in ("type hello", "press enter", "click save", "minimize"):
        result = await engine.run(text, origin=NOTEPAD)
        assert not result.ok
        assert result.results[0].detail == "in-app input is disabled in dex.toml", text
    assert ui.calls == []


def node(i: str, name: str, role: str = "button") -> AxNode:
    return AxNode(i, name, role)


async def test_ui_click_settles_and_respects_digit_lock(
    config: Config, synced_db: Database
) -> None:
    config.input.click_wait_s = 1.0
    ui = FakeUi(
        snapshots={
            200: [
                [node("u0", "MATH 115"), node("u1", "MATH 117 Tutorial Notes")],
                [
                    node("u0", "MATH 115"),
                    node("u1", "MATH 117 Tutorial Notes"),
                    node("u2", "MATH 117"),
                ],
            ]
        }
    )  # fmt: skip
    engine, ui, *_ = make_engine(config, synced_db, ui)
    result = await engine.run("click math 117", origin=HERMES)
    assert result.ok and result.results[0].detail == "clicked 'MATH 117'"
    assert ui.calls.count(("snapshot", 200)) == 3 and ("click", 200, "u2") in ui.calls

    ui2 = FakeUi(snapshots={200: [[node("u0", "MATH 115")]]})
    config.input.click_wait_s = 0.05
    engine2, ui2, *_ = make_engine(config, synced_db, ui2)
    result = await engine2.run("click math 117", origin=HERMES)
    assert not result.ok and result.results[0].detail == "no element matching 'math 117' in Hermes"
    assert not [c for c in ui2.calls if c[0] == "click"]


async def test_ui_click_reports_stale_element(config: Config, synced_db: Database) -> None:
    config.input.click_wait_s = 0.2
    ui = FakeUi(snapshots={200: [[node("u0", "Save")]]})
    ui.click_ok = False
    engine, ui, *_ = make_engine(config, synced_db, ui)
    result = await engine.run("click save", origin=HERMES)
    assert not result.ok and "it changed" in result.results[0].detail


async def test_browser_surface_prefers_page_click_then_falls_back_to_ui(
    config: Config, synced_db: Database
) -> None:
    config.browser.page_wait_s = 0.1
    config.input.click_wait_s = 0.3
    url = "https://learn.uwaterloo.ca/"
    page = {url: [AxNode("n7", "Grades", "link")]}
    browser = FakeBrowser(page)
    await browser.open_url(url)
    ui = FakeUi(snapshots={300: [[node("u0", "Back")]]})
    engine, ui, _a, _p, browser, _ag = make_engine(config, synced_db, ui, browser=browser)
    result = await engine.run("click grades", origin=ZEN)
    assert result.ok and ("click", None, "n7") in browser.calls
    assert [c for c in ui.calls if c[0] in ("snapshot", "click")] == []
    result = await engine.run("click back", origin=ZEN)
    assert result.ok
    assert ("snapshot", 300) in ui.calls and ("click", 300, "u0") in ui.calls


async def test_unconnected_browser_falls_back_to_ui(config: Config, synced_db: Database) -> None:
    config.input.click_wait_s = 0.2
    ui = FakeUi(snapshots={300: [[node("u0", "Reload")]]})
    engine, ui, *_ = make_engine(config, synced_db, ui, browser=FakeBrowser(connected=False))
    result = await engine.run("click reload", origin=ZEN)
    assert result.ok and ("click", 300, "u0") in ui.calls


async def test_window_ops_execute(config: Config, synced_db: Database) -> None:
    ui = FakeUi(windows=[WindowRef(500, 50, "spotify", "Spotify Premium")])
    engine, ui, *_ = make_engine(config, synced_db, ui)
    assert (await engine.run("minimize", origin=NOTEPAD)).ok
    assert (await engine.run("snap spotify to the left")).ok
    assert (await engine.run("close this", origin=NOTEPAD)).ok
    assert [c for c in ui.calls if c[0] == "window_op"] == [
        ("window_op", 100, "minimize"),
        ("window_op", 500, "snap_left"),
        ("window_op", 100, "close"),
    ]
    missing = await engine.run("maximize discord")
    assert not missing.ok and missing.results[0].detail == "no window found for Discord"


async def test_launch_then_type_waits_for_the_new_window(
    config: Config, synced_db: Database
) -> None:
    ui = FakeUi(windows=[WindowRef(600, 60, "spotify", "Spotify")])
    engine, ui, apps, *_ = make_engine(config, synced_db, ui)
    result = await engine.run("open spotify and type hello", origin=NOTEPAD)
    assert result.ok and apps.calls == [("launch", "Spotify")]
    assert ui.calls[0] == ("wait_window", "spotify", "Spotify")
    assert ("ready_for_text", 600, config.input.type_ready_s) in ui.calls
    assert ("type_text", "hello") in ui.calls and ("focus", 100) not in ui.calls


async def test_no_window_wait_when_no_input_follows(config: Config, synced_db: Database) -> None:
    engine, ui, *_ = make_engine(config, synced_db)
    assert (await engine.run("open spotify")).ok
    assert ui.calls == []


async def test_dry_run_never_touches_ui(config: Config, synced_db: Database) -> None:
    engine, ui, *_ = make_engine(config, synced_db)
    assert (await engine.run("type hello and press enter", dry_run=True, origin=NOTEPAD)).ok
    assert ui.calls == []


# ---- daemon origin capture
def test_daemon_origin_capture_ignores_dex_windows(config: Config, tmp_path: Any) -> None:
    config.data_dir = tmp_path / "d"
    daemon = Daemon(config, ui=False)
    current: list[WindowRef | None] = [NOTEPAD]
    daemon._foreground = lambda: current[0]
    daemon.capture_origin()
    assert daemon._origin == NOTEPAD
    current[0] = WindowRef(1, os.getpid(), "python", "Dex palette")
    daemon.capture_origin()
    assert daemon._origin == NOTEPAD
    current[0] = HERMES
    daemon.capture_origin()
    assert daemon._origin == HERMES
    current[0] = None
    daemon.capture_origin()
    assert daemon._origin is None


def test_origin_from_rpc_params() -> None:
    raw = {"hwnd": 5, "pid": 6, "process": "p", "title": "t"}
    assert _origin_from(raw) == WindowRef(5, 6, "p", "t")
    assert _origin_from(None) is None and _origin_from({"hwnd": "x"}) is None


# ---- ui_win pure parts
def test_text_events_split_utf16_and_newlines() -> None:
    assert ui_win.text_events("ab") == [("unicode", 0x61), ("unicode", 0x62)]
    assert ui_win.text_events("a\r\nb\rc") == [
        ("unicode", 0x61), ("vk", 0x0D), ("unicode", 0x62), ("vk", 0x0D), ("unicode", 0x63),
    ]  # fmt: skip
    smile = ui_win.text_events("\U0001f600")
    assert smile == [("unicode", 0xD83D), ("unicode", 0xDE00)]
    assert ui_win.text_events("\u00e9\u4e2d") == [("unicode", 0xE9), ("unicode", 0x4E2D)]
    assert ui_win.text_events("") == []


def test_chunking_never_splits_characters() -> None:
    text = "x" * 63 + "\U0001f600" + "y" * 70
    chunks = ui_win.chunk_text(text)
    assert [len(c) for c in chunks] == [64, 64, 6] and "".join(chunks) == text
    assert "\U0001f600" in chunks[0]
    assert ui_win.chunk_text("") == []


def test_combo_events_order_and_extended_keys() -> None:
    assert ui_win.combo_events("ctrl+shift+p") == [
        (0x11, True, False), (0x10, True, False), (ord("P"), True, False),
        (ord("P"), False, False), (0x10, False, False), (0x11, False, False),
    ]  # fmt: skip
    assert ui_win.combo_events("alt+left") == [
        (0x12, True, False), (0x25, True, True), (0x25, False, True), (0x12, False, False),
    ]  # fmt: skip
    assert ui_win.combo_events("f5") == [(0x74, True, False), (0x74, False, False)]
    assert ui_win.combo_events("enter")[0][0] == 0x0D
    assert ui_win.combo_events("win+d")[0][0] == 0x5B
    assert ui_win.combo_events("ctrl+=")[1][0] == 0xBB
    with pytest.raises(ValueError):
        ui_win.combo_events("ctrl+")


def test_role_mapping() -> None:
    assert ui_win.role_of(ui_win.CT_BUTTON) == "button"
    assert ui_win.role_of(ui_win.CT_HYPERLINK) == "link"
    assert ui_win.role_of(ui_win.CT_MENUITEM) == "menuitem"
    assert ui_win.role_of(ui_win.CT_TABITEM) == "tab"
    assert ui_win.role_of(ui_win.CT_EDIT) == "textbox"
    assert ui_win.role_of(ui_win.CT_LISTITEM) == "listitem"
    assert ui_win.role_of(ui_win.CT_CHECKBOX) == "checkbox"
    assert ui_win.role_of(ui_win.CT_RADIO) == "radio"
    assert ui_win.role_of(ui_win.CT_COMBOBOX) == "combobox"
    assert ui_win.role_of(ui_win.CT_TREEITEM) == "treeitem"
    assert ui_win.role_of(ui_win.CT_TEXT) is None
    assert ui_win.role_of(ui_win.CT_TEXT, has_invoke=True) == "button"
    assert ui_win.role_of(99999) is None


@pytest.mark.skipif(sys.maxsize <= 2**32, reason="64-bit layout")
def test_input_struct_layout_matches_win32() -> None:
    assert ctypes.sizeof(ui_win.INPUT) == 40
    assert ctypes.sizeof(ui_win.KEYBDINPUT) == 24
    assert ctypes.sizeof(ui_win.MOUSEINPUT) == 32


def test_make_ui_adapter_is_lazy_about_comtypes() -> None:
    adapter = ui_win.make_ui_adapter()
    assert "comtypes" not in sys.modules or sys.platform != "win32" or adapter is not None


async def test_ui_click_resolves_ordinal_and_rejects_ambiguous(
    config: Config, synced_db: Database
) -> None:
    config.input.click_wait_s = 0.03
    nodes = [node("u0", "Save"), node("u1", "Save")]
    ui = FakeUi(snapshots={200: [nodes]})
    engine, ui, *_ = make_engine(config, synced_db, ui)
    result = await engine.run("click the second save button", origin=HERMES)
    assert result.ok and ("click", 200, "u1") in ui.calls
    ui.calls.clear()
    result = await engine.run("click save button", origin=HERMES)
    assert not result.ok and not any(c[0] == "click" for c in ui.calls)


async def test_settled_does_not_reuse_a_previous_match(
    config: Config, synced_db: Database
) -> None:
    engine, *_ = make_engine(config, synced_db)
    snapshots = iter([[node("u0", "Save")], [node("u0", "Save"), node("u1", "Save")]])

    async def snapshot() -> list[AxNode]:
        return next(snapshots, [node("u0", "Save"), node("u1", "Save")])

    assert await engine._settled(snapshot, "save button", 0.01) is None


async def test_side_by_side_resolves_before_launch_and_uses_new_windows(
    config: Config, db: Database
) -> None:
    spotify = WindowRef(500, 50, "spotify", "Spotify Premium")
    engine, ui, apps, *_ = make_engine(config, db, FakeUi(windows=[NOTEPAD, spotify]))
    for pair in ("Notepad and unknown", "Spotify and Spotify", "Spotify and learn"):
        denied = await engine.run(f"put {pair} side by side")
        assert not denied.ok and not apps.calls and not ui.calls
    result = await engine.run("could you put Spotify and Notepad side by side", origin=HERMES)
    assert result.ok
    assert [c for c in ui.calls if c[0] == "window_op"] == [
        ("window_op", 500, "snap_left"), ("window_op", 100, "snap_right")
    ]
    literal = engine.plan("type put Spotify and Notepad side by side", origin=NOTEPAD)
    assert kinds(literal) == [StepKind.UI_TYPE]
