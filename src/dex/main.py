from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from dex.config import Config, find_config_path, load_config, platform_config_path
from dex.env import scrub_environ

if TYPE_CHECKING:
    from dex.engine import DexEngine
    from dex.storage.db import Database
    from dex.types import WindowRef

EXIT_OK, EXIT_FAILED, EXIT_USAGE, EXIT_CONFIRM = 0, 1, 2, 3


def build_engine(config: Config, db: Database) -> DexEngine:
    """In-process engine with real adapters; the browser extension is unavailable here."""
    from dex.adapters.agent_bridge import CommandAgent
    from dex.adapters.browser import Bridge, ZenBrowser
    from dex.adapters.files_os import OsFiles
    from dex.adapters.os_apps import PsutilProcessAdapter, make_app_adapter
    from dex.adapters.system_win import make_system_adapter
    from dex.adapters.ui_win import make_ui_adapter
    from dex.engine import DexEngine
    from dex.nlp.embeddings import load_embedder

    apps = make_app_adapter(config, db)
    procs = PsutilProcessAdapter(config, apps)
    browser = ZenBrowser(config, Bridge(""), expect_extension=False)
    agents = {n: CommandAgent(n, a, config.data_dir) for n, a in config.agents.items()}
    return DexEngine(
        config,
        db,
        apps,
        procs,
        browser,
        agents,
        load_embedder(config),
        make_system_adapter(),
        OsFiles(config),
        make_ui_adapter(),
    )


def _format(result: dict[str, Any]) -> str:
    plan = result["plan"]
    lines = [f"> {plan['normalized']}"]
    for err in plan["errors"]:
        lines.append(f"  error: {err}")
    results = result.get("results", [])
    from dex.ui.format import describe, step_from_dict

    for i, step in enumerate(plan["steps"]):
        extra = " [needs confirm]" if step.get("needs_confirm") else ""
        status = ""
        if i < len(results):
            status = "  ok" if results[i]["ok"] else f"  FAILED: {results[i]['detail']}"
        lines.append(f"  {i + 1}. {describe(step_from_dict(step))}{extra}{status}")
        if step["kind"] == "system" and i < len(results) and results[i]["ok"]:
            if detail := results[i].get("detail"):
                lines.extend(f"     {line}" for line in detail.splitlines())
        for w in step.get("warnings", []):
            lines.append(f"     warning: {w}")
        if i < len(results) and results[i].get("warning"):
            lines.append(f"     warning: {results[i]['warning']}")
    if result.get("needs_confirm") and not result["ok"]:
        lines.append("  needs confirmation: re-run with --yes")
    return "\n".join(lines)


class Runner:
    """Runs utterances via a daemon when reachable, else with a lazily built in-process engine."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self._engine: DexEngine | None = None
        self._noted = False

    def run(
        self,
        utterance: str,
        dry_run: bool,
        confirm: bool,
        origin: WindowRef | None = None,
    ) -> dict[str, Any]:
        from dex.client import DaemonUnavailable, call_daemon

        try:
            res: dict[str, Any] = call_daemon(
                self.config,
                "dex.run",
                {
                    "utterance": utterance,
                    "dry_run": dry_run,
                    "confirm": confirm,
                    "origin": origin.to_dict() if origin else None,
                },
            )
            res.setdefault("served_by", "daemon")
            return res
        except DaemonUnavailable:
            pass
        if not self._noted:
            print("note: daemon not running; browser features are degraded", file=sys.stderr)
            self._noted = True
        if self._engine is None:
            from dex.storage.db import Database

            self._engine = build_engine(self.config, Database(self.config.db_path))
        result = asyncio.run(
            self._engine.run(utterance, dry_run=dry_run, confirm=confirm, origin=origin)
        )
        out = result.to_dict()
        out["served_by"] = "in-process"
        out["pid"] = os.getpid()
        return out


def _exit_code(result: dict[str, Any]) -> int:
    if result["ok"]:
        return EXIT_OK
    return EXIT_CONFIRM if result.get("needs_confirm") else EXIT_FAILED


def _cmd_run(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    origin = None
    if args.here:
        from dex.adapters.ui_win import make_ui_adapter

        origin = make_ui_adapter().foreground()
    result = Runner(config).run(args.utterance, args.dry_run, args.yes, origin)
    print(json.dumps(result, indent=2) if args.json else _format(result))
    return _exit_code(result)


def _cmd_repl(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    runner = Runner(config)
    print("dex repl. :q to quit, :dry to toggle dry-run, :yes to toggle auto-confirm.")
    dry = confirm = False
    while True:
        try:
            line = input("dex> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return EXIT_OK
        if not line:
            continue
        if line in (":q", ":quit"):
            return EXIT_OK
        if line == ":dry":
            dry = not dry
            print(f"dry-run {'on' if dry else 'off'}")
            continue
        if line == ":yes":
            confirm = not confirm
            print(f"auto-confirm {'on' if confirm else 'off'}")
            continue
        print(_format(runner.run(line, dry, confirm)))


def _cmd_sync(args: argparse.Namespace) -> int:
    from dex.storage import zen_discovery
    from dex.storage.db import Database

    config = load_config(args.config)
    db = Database(config.db_path)
    if zen_discovery.sync(db, config):
        print(f"synced {db.history_count()} history rows into {config.db_path}")
        return EXIT_OK
    print("no Zen/Firefox profile with places.sqlite found", file=sys.stderr)
    return EXIT_FAILED


def _cmd_daemon(args: argparse.Namespace) -> int:
    from dex.client import DaemonError, DaemonUnavailable, call_daemon
    from dex.daemon import Daemon
    from dex.launcher import daemon_status
    from dex.logsetup import setup_daemon_logging

    config = load_config(args.config)
    if daemon_status(config) is not None:  # single instance: wake the one that is running
        try:
            call_daemon(config, "dex.palette")
        except (DaemonUnavailable, DaemonError):
            pass
        print("dex is already running; asked it to show the palette")
        return EXIT_OK
    path = setup_daemon_logging(config)
    logging.getLogger("dex").info("starting daemon (log %s, config %s)", path, config.source)
    daemon = Daemon(config, ui=not args.no_ui, hotkeys=not args.no_hotkeys, tray=not args.no_tray)
    result = daemon.run()
    if daemon.restart_requested and result == 0:
        from dex.launcher import spawn_daemon

        spawn_daemon(config.source, _passthrough(args))
    return result


def _passthrough(args: argparse.Namespace) -> list[str]:
    return [
        f"--{n.replace('_', '-')}" for n in ("no_ui", "no_hotkeys", "no_tray") if getattr(args, n)
    ]


def _resolved_config_path(args: argparse.Namespace) -> Path | None:
    found = find_config_path(args.config)
    return found.resolve() if found is not None and found.is_file() else None


def _cmd_start(args: argparse.Namespace) -> int:
    from dex.client import DaemonError, DaemonUnavailable, call_daemon
    from dex.launcher import start_daemon
    from dex.logsetup import log_path

    config = load_config(args.config)
    outcome, status = start_daemon(config, _resolved_config_path(args), _passthrough(args))
    if outcome == "failed":
        from dex.launcher import daemon_command

        print(f"dex didn't start within 10 s; see {log_path(config)}", file=sys.stderr)
        print("command: " + " ".join(daemon_command(_resolved_config_path(args))), file=sys.stderr)
        return EXIT_FAILED
    pid = status["pid"] if status else "?"
    if outcome == "already":
        print(f"dex is already running (pid {pid})")
    else:
        print(f"dex started (pid {pid}, port {config.browser.port}); log {log_path(config)}")
    if args.show:
        # A foreground launcher can grant the background daemon activation rights.
        if sys.platform == "win32" and isinstance(pid, int):
            import ctypes

            ctypes.WinDLL("user32").AllowSetForegroundWindow(pid)
        try:
            call_daemon(config, "dex.palette")
        except (DaemonUnavailable, DaemonError) as exc:
            print(f"couldn't show the palette: {exc}", file=sys.stderr)
            return EXIT_FAILED
    return EXIT_OK


def _cmd_restart(args: argparse.Namespace) -> int:
    from dex.launcher import stop_daemon

    stop_daemon(load_config(args.config))
    args.show = False
    return _cmd_start(args)


def _cmd_install(args: argparse.Namespace) -> int:
    from pathlib import Path

    if sys.platform != "win32":
        print(
            "dex install creates Windows shortcuts. Elsewhere, autostart it yourself with:\n"
            f"  {sys.executable} -m dex.main daemon"
        )
        return EXIT_OK
    from dex import install_win

    existing = find_config_path(args.config)
    if existing is None or not existing.is_file():
        code = _cmd_init(args)
        if code != EXIT_OK:
            return code
        existing = platform_config_path()
    directory = Path(args.dir) if args.dir else None
    try:
        made = install_win.create_shortcuts(
            existing.resolve(), startup=not args.no_startup, directory=directory
        )
    except Exception as exc:
        print(f"couldn't create the shortcuts: {exc}", file=sys.stderr)
        return EXIT_FAILED
    for path in made:
        print(f"created {path}")
    if args.no_start:
        return EXIT_OK
    args.show = False
    args.no_ui = args.no_hotkeys = args.no_tray = False
    return _cmd_start(args)


def _cmd_uninstall(args: argparse.Namespace) -> int:
    from pathlib import Path

    if sys.platform != "win32":
        print("nothing to remove on this OS")
        return EXIT_OK
    from dex import install_win

    removed = install_win.remove_shortcuts(Path(args.dir) if args.dir else None)
    for path in removed:
        print(f"removed {path}")
    if not removed:
        print("no Dex shortcuts found")
    return EXIT_OK


def _cmd_palette(args: argparse.Namespace) -> int:
    from dex.client import DaemonError, DaemonUnavailable, call_daemon

    try:
        call_daemon(load_config(args.config), "dex.palette")
    except (DaemonUnavailable, DaemonError) as exc:
        print(f"couldn't show the palette: {exc}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


def _cmd_settings(args: argparse.Namespace) -> int:
    from dex.client import DaemonError, DaemonUnavailable, call_daemon

    try:
        call_daemon(load_config(args.config), "dex.settings")
    except DaemonUnavailable:
        # A first-time setup must be possible before starting background services.
        from dex.ui.settings import standalone

        return standalone(load_config(args.config))
    except DaemonError as exc:
        print(f"couldn't show settings: {exc}", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


def _cmd_quit(args: argparse.Namespace) -> int:
    from dex.client import DaemonError, DaemonUnavailable, call_daemon

    try:
        call_daemon(load_config(args.config), "dex.quit")
    except DaemonUnavailable:
        print("daemon is not running")
        return EXIT_OK
    except DaemonError as exc:
        print(f"couldn't stop the daemon: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print("daemon stopping")
    return EXIT_OK


def _feedback_db(args: argparse.Namespace) -> Database:
    from dex.storage.db import Database

    return Database(load_config(args.config).db_path)


def _cmd_feedback(args: argparse.Namespace) -> int:
    from dex import feedback_cli

    action = args.fb_command
    if action == "add":
        return _feedback_add(args)
    db = _feedback_db(args)
    if action == "clear":
        if not args.yes:
            print("this deletes all saved feedback; re-run with --yes", file=sys.stderr)
            return EXIT_USAGE
        print(f"deleted {db.feedback_clear()} feedback entr(ies)")
        return EXIT_OK
    rating = "bad" if args.bad and not args.good else "good" if args.good and not args.bad else None
    try:
        since = feedback_cli.parse_since(args.since) if args.since else None
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    rows = db.feedback_list(rating, since, args.limit if action == "list" else 10000)
    if action == "export":
        signals: dict[int, list[dict[str, Any]]] = {}
        for r in rows:
            signals[r["log_id"]] = [
                {"kind": s["kind"], "data": json.loads(s["data_json"] or "{}")}
                for s in reversed(db.signals(log_id=r["log_id"]))
            ]
        text = feedback_cli.export_markdown(rows, signals)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(text)
            print(f"wrote {len(rows)} entr(ies) to {args.output}")
        else:
            print(text)
        return EXIT_OK
    if args.json:
        print(json.dumps([feedback_cli.row_to_dict(r) for r in rows], indent=2))
    else:
        print(feedback_cli.format_list(rows))
    return EXIT_OK


def _feedback_add(args: argparse.Namespace) -> int:
    from dex.client import DaemonError, DaemonUnavailable, call_daemon
    from dex.version import version_string

    config = load_config(args.config)
    try:
        res = call_daemon(config, "dex.feedback", {"rating": args.rating, "note": args.note})
        print(f"saved {args.rating} feedback #{res['id']} (via daemon)")
        return EXIT_OK
    except DaemonUnavailable:
        pass
    except DaemonError as exc:
        print(f"couldn't save feedback: {exc.message}", file=sys.stderr)
        return EXIT_FAILED
    from dex.storage.db import Database

    db = Database(config.db_path)
    log_id = db.latest_log_id()
    if log_id is None:
        print("nothing to rate yet: no runs logged", file=sys.stderr)
        return EXIT_FAILED
    row_id = db.save_feedback(log_id, args.rating, args.note, version_string())
    from dex.learning import Learner

    Learner(db, config.learning).on_rating(log_id, args.rating)
    print(f"saved {args.rating} feedback #{row_id} for run {log_id}")
    return EXIT_OK


def _cmd_choices(args: argparse.Namespace) -> int:
    from dex.storage.db import Database

    db = Database(load_config(args.config).db_path)
    action = args.ch_command
    if action == "clear":
        if not args.yes:
            print("this forgets every remembered choice; re-run with --yes", file=sys.stderr)
            return EXIT_USAGE
        print(f"forgot {db.choices_clear()} choice(s)")
        return EXIT_OK
    if action == "forget":
        query = " ".join(args.query.lower().split())
        n = db.delete_choice(query)
        print(f"forgot {n} choice(s) for {query!r}" if n else f"no choice stored for {query!r}")
        return EXIT_OK if n else EXIT_FAILED
    rows = db.choices_list()
    if args.json:
        print(json.dumps([vars(r) for r in rows], indent=2))
    elif not rows:
        print("no remembered choices")
    else:
        for r in rows:
            print(f"{r.query!r:32} -> {r.value}  (strength {r.strength:.2f}, x{r.picks})")
    return EXIT_OK


def _cmd_workflows(args: argparse.Namespace) -> int:
    from dex.storage.db import Database
    from dex.workflows.store import describe_slots, export_workflow, import_workflow
    from dex.workflows.store import to_dict as workflow_dict

    db = Database(load_config(args.config).db_path)
    action = args.wf_command
    if action == "list":
        rows = db.workflows_all()
        if getattr(args, "json", False):
            print(json.dumps([workflow_dict(w) for w in rows], indent=2))
        elif not rows:
            print("no workflows yet: say 'learn workflow <name>' and do it once in the browser")
        for w in rows if not getattr(args, "json", False) else []:
            print(f"{w.name!r:28} template {w.template!r}  {len(w.steps)} steps, used {w.uses}x")
        return EXIT_OK
    if action == "import":
        try:
            with open(args.file, encoding="utf-8") as fh:
                wid = import_workflow(db, json.load(fh))
        except (OSError, ValueError) as exc:
            print(f"couldn't import: {exc}", file=sys.stderr)
            return EXIT_FAILED
        print(f"imported workflow #{wid}")
        return EXIT_OK
    wf = db.workflow_find(args.name)
    if wf is None:
        print(f"no workflow named {args.name!r}", file=sys.stderr)
        return EXIT_FAILED
    if action == "show":
        from dex.workflows.compile import WfStep, describe_wf_step

        print(f"{wf.name}  (template {wf.template!r}, used {wf.uses}x)")
        print(f"slots: {describe_slots(wf)}")
        for i, raw in enumerate(wf.steps, start=1):
            step = WfStep(
                raw["kind"], raw.get("text", ""), raw.get("descriptor", {}),
                bool(raw.get("expect_nav")), list(raw.get("flags", [])),
            )  # fmt: skip
            note = f"   ({'; '.join(step.flags)})" if step.flags else ""
            nav = "  [waits for navigation]" if step.expect_nav else ""
            print(f"  {i}. {describe_wf_step(step)}{nav}{note}")
        return EXIT_OK
    if action == "export":
        text = json.dumps(export_workflow(wf), indent=2)
        if args.output:
            with open(args.output, "w", encoding="utf-8") as fh:
                fh.write(text)
            print(f"wrote {args.output}")
        else:
            print(text)
        return EXIT_OK
    if not args.yes:
        print("this deletes the workflow; re-run with --yes", file=sys.stderr)
        return EXIT_USAGE
    db.workflow_delete(wf.id)
    print(f"deleted workflow {wf.name!r}")
    return EXIT_OK


def _cmd_learn(args: argparse.Namespace) -> int:
    from dex.client import DaemonError, DaemonUnavailable, call_daemon
    from dex.learning import Learner
    from dex.storage.db import Database

    config = load_config(args.config)
    action = args.learn_command
    params: dict[str, Any] = {"action": action}
    if action == "log":
        params["limit"] = args.limit
    if action == "undo":
        params.update(id=args.id, force=args.force)
    result: dict[str, Any] | None = None
    try:  # the daemon owns the live (in-memory) state; fall back to the database
        result = call_daemon(config, "dex.learn", params)
    except DaemonUnavailable:
        pass
    except DaemonError as exc:
        print(exc.message, file=sys.stderr)
        return EXIT_FAILED
    if result is None:
        learner = Learner(Database(config.db_path), config.learning)
        try:
            if action == "status":
                result = learner.status()
            elif action == "log":
                result = {"entries": learner.log(args.limit)}
            else:
                result = {"message": learner.undo(args.id, args.force)}
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_FAILED
    if action == "undo":
        print(result["message"])
    elif args.json:
        print(json.dumps(result, indent=2))
    elif action == "log":
        entries = result["entries"]
        if not entries:
            print("no learning changes yet")
        for e in entries:
            stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(e["ts"]))
            print(
                f"#{e['id']:<4} {stamp} {e['action']:<9} {e['query']!r} -> {e['value']}"
                f"  {e['before']:.2f} -> {e['after']:.2f}  ({e['reason']})"
            )
    else:
        _print_learn_status(result)
    return EXIT_OK


def _print_learn_status(status: dict[str, Any]) -> None:
    print(f"learning: {'on' if status['enabled'] else 'off'}")
    print("choices:")
    if not status["choices"]:
        print("  (none)")
    for c in status["choices"]:
        print(
            f"  {c['query']!r} -> {c['value']}  strength {c['strength']:.2f}, "
            f"{c['picks']} pick(s), {c['age_days']} day(s) old, from {c['origin']}"
        )
    print("pending rephrase pairs (seen once):")
    if not status["pending_pairs"]:
        print("  (none)")
    for p in status["pending_pairs"]:
        print(f"  {p['query']!r} -> {p['value']}  seen {p['seen']}x")
    for label in ("signals_7d", "signals_30d"):
        counts = ", ".join(f"{k} {n}" for k, n in sorted(status[label].items())) or "none"
        print(f"{label.replace('signals_', 'signals, last ')}: {counts}")


def _cmd_voice(args: argparse.Namespace) -> int:
    from dex import voice_cli

    return voice_cli.main(args)


def _cmd_doctor(args: argparse.Namespace) -> int:
    from dex.doctor import run_doctor

    try:
        config = load_config(args.config)
    except Exception as exc:
        print(f"FAIL config: {exc}")
        return EXIT_FAILED
    lines, code = run_doctor(config)
    print("\n".join(lines))
    return code


def _cmd_extension_build(args: argparse.Namespace) -> int:
    from dex import extension_build

    out = extension_build.build(load_config(args.config))
    print(f"wrote {out}")
    return EXIT_OK


def _cmd_init(args: argparse.Namespace) -> int:
    from dex.extension_build import project_root

    existing = find_config_path(args.config)
    if existing is not None and existing.is_file():
        print(f"config already exists: {existing}")
        return EXIT_OK
    dest = platform_config_path()
    example = project_root() / "dex.example.toml"
    if not example.is_file():
        print(f"missing {example}", file=sys.stderr)
        return EXIT_FAILED
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(example, dest)
    print(f"wrote {dest}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dex")
    parser.add_argument("--config", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="plan and execute an utterance")
    run.add_argument("utterance")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--yes", action="store_true", help="confirm novel-URL opens")
    run.add_argument("--json", action="store_true")
    run.add_argument("--here", action="store_true", help="use the current foreground window")
    run.set_defaults(func=_cmd_run)

    sub.add_parser("repl", help="interactive prompt").set_defaults(func=_cmd_repl)
    sub.add_parser("sync", help="copy browser history into the Dex database").set_defaults(
        func=_cmd_sync
    )
    daemon = sub.add_parser("daemon", help="run the background daemon")
    for name in ("--no-ui", "--no-hotkeys", "--no-tray"):
        daemon.add_argument(name, action="store_true")
    # shortcuts and `dex start` run `dex.main daemon --config <path>`
    daemon.add_argument("--config", default=argparse.SUPPRESS)
    daemon.set_defaults(func=_cmd_daemon)
    start = sub.add_parser("start", help="start the daemon in the background (no window)")
    start.add_argument("--show", action="store_true", help="open the palette on launch")
    for name in ("--no-ui", "--no-hotkeys", "--no-tray"):
        start.add_argument(name, action="store_true")
    start.set_defaults(func=_cmd_start)
    restart = sub.add_parser("restart", help="stop the daemon and start it again")
    for name in ("--no-ui", "--no-hotkeys", "--no-tray"):
        restart.add_argument(name, action="store_true")
    restart.set_defaults(func=_cmd_restart)
    install = sub.add_parser("install", help="create Start Menu / Startup shortcuts and start Dex")
    install.add_argument("--no-startup", action="store_true", help="skip the start-at-login one")
    install.add_argument("--no-start", action="store_true", help="don't start the daemon now")
    install.add_argument("--dir", default=None, help="write the shortcuts here instead")
    install.set_defaults(func=_cmd_install)
    uninstall = sub.add_parser("uninstall", help="remove the shortcuts")
    uninstall.add_argument("--dir", default=None)
    uninstall.set_defaults(func=_cmd_uninstall)
    sub.add_parser("palette", help="ask the daemon to show the palette").set_defaults(
        func=_cmd_palette
    )
    sub.add_parser("settings", help="open Dex settings").set_defaults(func=_cmd_settings)
    sub.add_parser("quit", help="stop the running daemon").set_defaults(func=_cmd_quit)
    sub.add_parser("stop", help="stop the running daemon (alias of quit)").set_defaults(
        func=_cmd_quit
    )
    sub.add_parser("doctor", help="check the installation").set_defaults(func=_cmd_doctor)
    voice = sub.add_parser("voice", help="set up and test offline Hey Dex")
    voice.set_defaults(func=_cmd_voice)
    voice_sub = voice.add_subparsers(dest="voice_command", required=True)
    setup = voice_sub.add_parser("setup", help="download verified English speech models")
    setup.add_argument(
        "--hex", action="store_true", help="use running Hex and skip the Whisper download"
    )
    setup.add_argument("--speaker", action="store_true", help="also install speaker verification")
    voice_sub.add_parser("enroll", help="create or replace a speaker profile")
    voice_sub.add_parser("forget", help="delete the local speaker profile")
    test = voice_sub.add_parser("test", help="test the wake phrase without running actions")
    test.add_argument("--rounds", type=int, default=1, help="repeat the microphone check (1–20)")
    ext = sub.add_parser("extension", help="browser extension tools")
    ext_sub = ext.add_subparsers(dest="ext_command", required=True)
    ext_sub.add_parser("build", help="write config.json and dist/dex.xpi").set_defaults(
        func=_cmd_extension_build
    )
    fb = sub.add_parser("feedback", help="review Good/Bad ratings saved from the palette")
    fb_sub = fb.add_subparsers(dest="fb_command", required=True)
    for name, helptext in (("list", "show saved feedback"), ("export", "write a Markdown report")):
        sp = fb_sub.add_parser(name, help=helptext)
        sp.add_argument("--bad", action="store_true")
        sp.add_argument("--good", action="store_true")
        sp.add_argument("--since", default=None, help="e.g. 7d, 12h, 30m")
        if name == "list":
            sp.add_argument("--limit", type=int, default=50)
            sp.add_argument("--json", action="store_true")
        else:
            sp.add_argument("-o", "--output", default=None)
        sp.set_defaults(func=_cmd_feedback)
    add = fb_sub.add_parser("add", help="rate the most recent run")
    add.add_argument("rating", choices=["good", "bad"])
    add.add_argument("--note", default="")
    add.set_defaults(func=_cmd_feedback)
    clear = fb_sub.add_parser("clear", help="delete all feedback")
    clear.add_argument("--yes", action="store_true")
    clear.set_defaults(func=_cmd_feedback)
    ch = sub.add_parser("choices", help="remembered picks for ambiguous targets")
    ch_sub = ch.add_subparsers(dest="ch_command", required=True)
    ch_list = ch_sub.add_parser("list", help="show remembered choices")
    ch_list.add_argument("--json", action="store_true")
    ch_list.set_defaults(func=_cmd_choices)
    ch_forget = ch_sub.add_parser("forget", help="forget the choice for one query")
    ch_forget.add_argument("query")
    ch_forget.set_defaults(func=_cmd_choices)
    ch_clear = ch_sub.add_parser("clear", help="forget every choice")
    ch_clear.add_argument("--yes", action="store_true")
    ch_clear.set_defaults(func=_cmd_choices)
    wfp = sub.add_parser("workflows", help="learned workflows (record once, replay with slots)")
    wf_sub = wfp.add_subparsers(dest="wf_command", required=True)
    wf_list = wf_sub.add_parser("list", help="stored workflows")
    wf_list.add_argument("--json", action="store_true")
    wf_list.set_defaults(func=_cmd_workflows)
    wf_show = wf_sub.add_parser("show", help="steps and slots of one workflow")
    wf_show.add_argument("name")
    wf_show.set_defaults(func=_cmd_workflows)
    wf_delete = wf_sub.add_parser("delete", help="delete a workflow")
    wf_delete.add_argument("name")
    wf_delete.add_argument("--yes", action="store_true")
    wf_delete.set_defaults(func=_cmd_workflows)
    wf_export = wf_sub.add_parser("export", help="write a workflow as JSON")
    wf_export.add_argument("name")
    wf_export.add_argument("-o", "--output", default=None)
    wf_export.set_defaults(func=_cmd_workflows)
    wf_import = wf_sub.add_parser("import", help="load a workflow exported with `export`")
    wf_import.add_argument("file")
    wf_import.set_defaults(func=_cmd_workflows)
    ln = sub.add_parser("learn", help="what Dex has learned from use")
    ln_sub = ln.add_subparsers(dest="learn_command", required=True)
    ln_status = ln_sub.add_parser("status", help="choices, pending pairs and signal counts")
    ln_status.add_argument("--json", action="store_true")
    ln_status.set_defaults(func=_cmd_learn)
    ln_log = ln_sub.add_parser("log", help="automatic changes to choices")
    ln_log.add_argument("--limit", type=int, default=50)
    ln_log.add_argument("--json", action="store_true")
    ln_log.set_defaults(func=_cmd_learn)
    ln_undo = ln_sub.add_parser("undo", help="restore the choice an entry changed")
    ln_undo.add_argument("id", type=int)
    ln_undo.add_argument("--force", action="store_true")
    ln_undo.set_defaults(func=_cmd_learn)
    sub.add_parser("init", help="create a dex.toml from the example").set_defaults(func=_cmd_init)
    return parser


def main(argv: list[str] | None = None) -> int:
    scrub_environ()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code not in (0, None) else EXIT_OK
    code: int = args.func(args)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
