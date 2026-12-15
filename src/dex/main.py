from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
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
    from dex.daemon import Daemon

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s: %(message)s")
    return Daemon(load_config(args.config), ui=not args.no_ui).run()


def _cmd_palette(args: argparse.Namespace) -> int:
    from dex.client import DaemonError, DaemonUnavailable, call_daemon

    try:
        call_daemon(load_config(args.config), "dex.palette")
    except (DaemonUnavailable, DaemonError) as exc:
        print(f"couldn't show the palette: {exc}", file=sys.stderr)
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
        text = feedback_cli.export_markdown(rows)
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
            print(f"{r.query!r:32} -> {r.value}  (x{r.count})")
    return EXIT_OK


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
    daemon.add_argument("--no-ui", action="store_true")
    daemon.set_defaults(func=_cmd_daemon)
    sub.add_parser("palette", help="ask the daemon to show the palette").set_defaults(
        func=_cmd_palette
    )
    sub.add_parser("quit", help="stop the running daemon").set_defaults(func=_cmd_quit)
    sub.add_parser("doctor", help="check the installation").set_defaults(func=_cmd_doctor)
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
