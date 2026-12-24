from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import psutil

from dex import install_win
from dex.adapters.agent_bridge import CommandAgent
from dex.adapters.browser import Bridge, BridgeError, ZenBrowser, load_or_create_token
from dex.adapters.files_os import OsFiles
from dex.adapters.hex_bridge import HexBridge
from dex.adapters.os_apps import PsutilProcessAdapter, make_app_adapter
from dex.adapters.system_win import make_system_adapter
from dex.adapters.ui_win import make_ui_adapter
from dex.config import Config, platform_config_path
from dex.engine import DexEngine
from dex.handsfree import HandsFree
from dex.logsetup import asyncio_exception_handler, log_path
from dex.manual_voice import ManualVoice
from dex.nlp.embeddings import load_embedder
from dex.offline_voice import Transcriber, dex_capture
from dex.power_win import PowerWatcher
from dex.storage import zen_discovery
from dex.storage.db import Database
from dex.types import Preview, RunResult, StepKind, WindowRef
from dex.ui import tray_win
from dex.ui.format import format_combo, format_result
from dex.ui.hotkey import HotkeyListener, default_hotkeys, key_is_down, parse_hotkey
from dex.ui.palette_model import RunRequest, origin_label
from dex.ui.preview_sched import PreviewScheduler
from dex.ui.tray_menu import TrayStatus
from dex.version import version_string
from dex.voice import (
    HOLD,
    IDLE,
    LOCKED,
    STARTING,
    TRANSCRIBING,
    VoiceSession,
    matches_hex_dictation,
)
from dex.workflows.compile import WorkflowDraft, compile_events
from dex.workflows.events import RecEvent, Recorder
from dex.workflows.sources import BrowserRecordSource, UiaRecordSource
from dex.workflows.store import export_workflow, import_workflow
from dex.workflows.store import to_dict as workflow_dict

if TYPE_CHECKING:
    from dex.ui.palette import Palette
    from dex.ui.settings import SettingsWindow

log = logging.getLogger("dex.daemon")


def _picks_from(raw: Any) -> dict[str, str] | None:
    if not isinstance(raw, dict):
        return None
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}


def _origin_from(raw: Any) -> WindowRef | None:
    if not isinstance(raw, dict):
        return None
    try:
        return WindowRef(
            int(raw["hwnd"]),
            int(raw["pid"]),
            str(raw.get("process", "")),
            str(raw.get("title", "")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _open_file(path: Any) -> None:
    """Open a file with its default app (Windows); elsewhere just log where it is."""
    try:
        if sys.platform == "win32":
            getattr(os, "startfile")(path)  # noqa: B009
        else:
            log.info("open %s", path)
    except OSError as exc:
        log.warning("couldn't open %s: %s", path, exc)


HEAVY_MODULES = ("numpy", "onnxruntime", "tokenizers", "tkinter")
HISTORY_LIMIT = 50


class Daemon:
    def __init__(
        self, config: Config, ui: bool = True, hotkeys: bool = True, tray: bool = True
    ) -> None:
        self.config = config
        self.ui = ui
        self.use_hotkeys = hotkeys
        self.use_tray = tray
        self.tray: Any = None
        self.db = Database(config.db_path)
        self.token = load_or_create_token(config.token_path)
        self.apps = make_app_adapter(config, self.db)
        self.procs = PsutilProcessAdapter(config, self.apps)
        self.embedder = load_embedder(config)
        self.bridge = Bridge(self.token, port=config.browser.port, on_client_request=self.on_client)
        browser_app = config.browser_app()
        browser_name = browser_app.name if browser_app else config.browser.name
        self.browser = ZenBrowser(config, self.bridge, focus=lambda: self.apps.focus(browser_name))
        agents = {n: CommandAgent(n, a, config.data_dir) for n, a in config.agents.items()}
        self.engine = DexEngine(
            config,
            self.db,
            self.apps,
            self.procs,
            self.browser,
            agents,
            self.embedder,
            make_system_adapter(),
            OsFiles(config),
        )
        self.hex = HexBridge()
        self.ui_adapter = make_ui_adapter()
        self._foreground: Callable[[], WindowRef | None] = self.ui_adapter.foreground
        self._origin: WindowRef | None = None
        self.engine.ui = self.ui_adapter
        self.bridge.on_event = self.engine.handle_event
        self.recorder = Recorder([BrowserRecordSource(self.bridge), UiaRecordSource()])
        self.engine.recorder = self.recorder
        self.engine.on_recording = self._on_recording_state
        self.engine.review_hook = self._review_hook
        self.recorder.on_event = self._on_rec_event
        self.recorder.on_limit = self._on_rec_limit
        self.badge: Any = None
        self.db.sweep_choices()
        self.engine.on_input_start = self._hide_palette_for_input
        self.palette: Palette | None = None
        self.settings: SettingsWindow | None = None
        self.restart_requested = False
        self.preview_sched: PreviewScheduler | None = None
        self.preview_sched = PreviewScheduler(
            lambda text: self.engine.preview(text, self._origin), self._deliver_preview
        )
        self.hotkeys: HotkeyListener | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._closing = False
        self._stop: asyncio.Event | None = None
        self._run_lock: asyncio.Lock | None = None
        self._sync_lock = threading.Lock()
        self._next_sync_probe = 0.0
        self.started_at = time.time()
        self.wake = HandsFree(
            config.data_dir / "voice",
            config.voice,
            self._handsfree_run,
            self._on_wake_state,
            self._wake_busy,
        )
        self._wake_job: str | None = None
        self._voice_revision = 0
        self.local_dictation = dex_capture(self.wake.root, config.voice)
        self.manual = ManualVoice(
            self.wake.root,
            config.voice.max_s,
            lambda: self.wake.capturing,
            lambda pcm: Transcriber(self.wake.root, config.voice).transcribe(pcm),
        )
        if self.local_dictation:
            self.wake.feed_manual = self.manual.feed
        self.voice = VoiceSession(
            self.manual if self.local_dictation else self.hex,
            config.voice,
            self._voice_vk(),
            key_is_down,
            on_state=self._on_voice_state,
            on_result=self._on_voice_result,
        )
        self.bridge.on_connection = self._on_extension_state

    # ---- status / RPC
    def status(self) -> dict[str, Any]:
        rss = psutil.Process().memory_info().rss / (1024 * 1024)
        return {
            "pid": psutil.Process().pid,
            "rss_mb": round(rss, 1),
            "port": self.bridge.port,
            "extension_connected": self.bridge.connected,
            "ui": self.palette is not None,
            "modules": {m: m in sys.modules for m in HEAVY_MODULES},
            "embedder": type(self.embedder).__name__ if self.embedder else None,
            "history_rows": self.db.history_count(),
            "last_sync": self.db.get_meta("last_sync"),
            "uptime_s": round(time.time() - self.started_at, 1),
            "wake": {
                "state": self.wake.status,
                "error": self.wake.error,
                "speaker_only": self.config.voice.speaker_only,
                "dictation": self.config.voice.dictation if self.local_dictation else "hex",
            },
            "hotkeys": {
                "backend": self.hotkeys.backend if self.hotkeys else "none",
                "registered": self.hotkeys.registered if self.hotkeys else {},
                "errors": self.hotkeys.errors if self.hotkeys else {},
            },
        }

    async def on_client(self, method: str, params: dict[str, Any]) -> Any:
        if method == "dex.run":
            result = await self.run_utterance(
                str(params.get("utterance", "")),
                bool(params.get("dry_run", False)),
                bool(params.get("confirm", False)),
                _origin_from(params.get("origin")),
                _picks_from(params.get("picks")),
            )
            return {**result.to_dict(), "served_by": "daemon", "pid": os.getpid()}
        if method == "dex.preview":
            preview = await asyncio.to_thread(
                self.engine.preview,
                str(params.get("utterance", "")),
                _origin_from(params.get("origin")),
            )
            return preview.to_dict()
        if method == "dex.choices":
            return self._choices(str(params.get("action", "list")), params.get("query"))
        if method == "dex.resume":
            result = await self.engine.resume(
                str(params.get("token", "")), int(params.get("index", -1))
            )
            return result.to_dict()
        if method == "dex.workflows":
            return self._workflows(str(params.get("action", "list")), params)
        if method == "dex.learn":
            return self._learn(str(params.get("action", "status")), params)
        if method == "dex.feedback":
            try:
                row_id = self.engine.feedback(
                    params.get("log_id"), str(params.get("rating", "")), str(params.get("note", ""))
                )
            except ValueError as exc:
                raise BridgeError("bad_params", str(exc)) from exc
            return {"id": row_id}
        if method == "dex.status":
            return self.status()
        if method == "dex.palette":
            if self.palette is None:
                raise BridgeError("unsupported", "daemon is running without a UI")
            self.capture_origin()
            self.palette.post(self._show_palette)
            return {"shown": True}
        if method == "dex.settings":
            if self.palette is None:
                raise BridgeError("unsupported", "daemon is running without a UI")
            self.palette.post(self._show_settings)
            return {"shown": True}
        if method == "dex.quit":
            assert self.loop is not None
            self.loop.call_later(0.1, self.request_stop)
            return {"ok": True}
        raise BridgeError("unsupported", f"unknown method {method}")

    async def run_utterance(
        self,
        utterance: str,
        dry_run: bool,
        confirm: bool,
        origin: WindowRef | None = None,
        picks: dict[str, str] | None = None,
    ) -> RunResult:
        assert self._run_lock is not None
        async with self._run_lock:
            result = await self.engine.run(
                utterance, dry_run=dry_run, confirm=confirm, origin=origin, picks=picks
            )
        log.info("run %r ok=%s %.0fms", utterance, result.ok, result.ms)
        if not dry_run:
            self.kick_sync()
        return result

    def _workflows(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        db = self.db
        name = str(params.get("name", ""))
        if action == "list":
            return {"workflows": [workflow_dict(w) for w in db.workflows_all()]}
        if action == "import":
            try:
                return {"id": import_workflow(db, params.get("data"))}
            except ValueError as exc:
                raise BridgeError("bad_params", str(exc)) from exc
        wf = db.workflow_find(name)
        if wf is None:
            raise BridgeError("bad_params", f"no workflow named '{name}'")
        if action == "show":
            return workflow_dict(wf)
        if action == "export":
            return {"data": export_workflow(wf)}
        if action == "delete":
            return {"deleted": db.workflow_delete(wf.id)}
        raise BridgeError("bad_params", f"unknown action {action!r}")

    def _learn(self, action: str, params: dict[str, Any]) -> dict[str, Any]:
        learner = self.engine.learner
        learner.flush_stale()
        if action == "status":
            return learner.status()
        if action == "log":
            return {"entries": learner.log(int(params.get("limit", 50)))}
        if action == "undo":
            try:
                return {
                    "message": learner.undo(int(params.get("id", 0)), bool(params.get("force")))
                }
            except ValueError as exc:
                raise BridgeError("bad_params", str(exc)) from exc
        raise BridgeError("bad_params", f"unknown action {action!r}")

    def _choices(self, action: str, query: Any) -> dict[str, Any]:
        db = self.db
        if action == "list":
            rows = db.choices_list()
            return {
                "choices": [
                    {
                        "query": r.query,
                        "kind": r.kind,
                        "value": r.value,
                        "count": r.picks,
                        "strength": round(r.strength, 3),
                        "origin": r.origin,
                        "ts": r.ts,
                    }
                    for r in rows
                ]
            }
        if action == "forget":
            if not query:
                raise BridgeError("bad_params", "forget needs a query")
            return {"deleted": db.delete_choice(" ".join(str(query).lower().split()))}
        if action == "clear":
            return {"deleted": db.choices_clear()}
        raise BridgeError("bad_params", f"unknown action {action!r}")

    # ---- origin window (what had the focus when Dex was summoned)
    def capture_origin(self) -> None:
        """Remember the foreground window; Dex's own windows never count as the origin."""
        win = self._foreground()
        if win is None or win.pid != os.getpid():
            self._origin = win

    def _hide_palette_for_input(self) -> None:
        if self.palette is not None and self.palette.shown:
            pal = self.palette
            pal.post(pal.hide_for_input)

    # ---- sync
    def kick_sync(self, force: bool = False) -> None:
        if not self._sync_lock.acquire(blocking=False):
            return
        now = time.monotonic()
        if not force and now < self._next_sync_probe:
            self._sync_lock.release()
            return

        def work() -> None:
            try:
                cooldown = max(0.0, self.config.history.min_sync_interval_s)
                # Bound probes even on machines with no browser profile. An explicit
                # sync always bypasses this short debounce.
                self._next_sync_probe = now + min(10.0, cooldown)
                if force or zen_discovery.is_stale(self.db, self.config):
                    if zen_discovery.sync(self.db, self.config):
                        self._next_sync_probe = now + cooldown
            except Exception:
                log.exception("history sync failed")
            finally:
                self._sync_lock.release()

        try:
            threading.Thread(target=work, name="dex-sync", daemon=True).start()
        except Exception:
            self._sync_lock.release()
            raise

    # ---- lifecycle
    def request_stop(self) -> None:
        self._closing = True
        self.wake.stop()
        if self.loop is not None and self._stop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._stop.set)
        if self.palette is not None:
            self.palette.post(self.palette.quit)

    async def _serve(self, started: threading.Event | None, errors: list[BaseException]) -> None:
        self._stop = asyncio.Event()
        self._run_lock = asyncio.Lock()
        self.loop = asyncio.get_running_loop()
        self.loop.set_exception_handler(asyncio_exception_handler)
        try:
            await self.bridge.start()
        except OSError as exc:
            errors.append(exc)
            if started:
                started.set()
            return
        if started:
            started.set()
        self.kick_sync()
        power = PowerWatcher(self.wake.on_power)
        if self.config.voice.wake_enabled and not self._closing:
            power.start()
            self.wake.start()
        log.info("dex daemon %s listening on 127.0.0.1:%s", version_string(), self.bridge.port)
        try:
            await self._stop.wait()
        finally:
            self._closing = True
            await asyncio.to_thread(power.stop)
            self.wake.stop()
            await self.bridge.stop()
            if self.wake.thread:
                await asyncio.to_thread(self.wake.thread.join, 1.5)

    def run(self) -> int:
        if self.ui:
            try:
                from dex.ui.badge import Badge
                from dex.ui.palette import Palette
                from dex.voice_spectrum import VoiceSpectrum

                self.palette = Palette(
                    self._palette_run,
                    self._palette_feedback,
                    self._palette_preview,
                    self._palette_cancel_listen,
                    on_settings=self._show_settings,
                    on_save_workflow=self._palette_save_workflow,
                    on_resume=self._palette_resume,
                    on_paste=self._palette_paste,
                    workflows=self.db.workflows_all,
                    apps_lookup=lambda: [(n, aid) for n, aid, _ in self.db.apps_all()],
                    voice_shortcut=lambda: (
                        format_combo(self.hotkeys.registered.get("voice", ""))
                        if self.hotkeys
                        else ""
                    ),
                )
                hotkey = format_combo(self.config.hotkeys.palette or default_hotkeys()["palette"])
                spectrum = VoiceSpectrum() if self.local_dictation else None
                self.badge = Badge(self.palette.root, hotkey, spectrum=spectrum)
                if spectrum:
                    self.manual.on_audio = self.wake.on_audio = spectrum.feed
                if self.config.voice.dismiss_on_click:
                    self.badge.on_dismiss = self._dismiss_voice
            except Exception as exc:
                log.warning("UI unavailable (%s); running without it", exc)
                self.ui = False
        if not self.ui:
            return self._run_headless()
        return self._run_ui()

    def _run_headless(self) -> int:
        errors: list[BaseException] = []
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGTERM, lambda *_: self.request_stop())
        try:
            asyncio.run(self._serve(None, errors))
        except KeyboardInterrupt:
            pass
        return self._finish(errors)

    def _run_ui(self) -> int:
        assert self.palette is not None
        errors: list[BaseException] = []
        started = threading.Event()
        thread = threading.Thread(
            target=lambda: asyncio.run(self._serve(started, errors)), name="dex-loop", daemon=True
        )
        thread.start()
        started.wait(10)
        if errors:
            self.palette.destroy()
            return self._finish(errors)
        if self.use_hotkeys:
            self.hotkeys = HotkeyListener(self._hotkey_bindings())
            self.hotkeys.start()
            log.info("hotkeys registered: %s", self.hotkeys.registered or "none")
            for name, err in self.hotkeys.errors.items():
                log.warning("hotkey %s unavailable: %s", name, err)
        else:
            log.info("hotkeys disabled (--no-hotkeys)")
        self._start_tray()
        signal.signal(signal.SIGTERM, lambda *_: self.request_stop())
        # Tk's mainloop blocks in C, so on Windows this only runs once the next Tk event
        # arrives; `dex quit` is the reliable way to stop a UI daemon.
        signal.signal(signal.SIGINT, lambda *_: self.request_stop())
        try:
            self.palette.mainloop()
        except KeyboardInterrupt:
            pass
        self.request_stop()
        if self.hotkeys is not None:
            self.hotkeys.stop()
        if self.tray is not None:
            self.tray.stop()
        thread.join(5)
        if self.settings is not None:
            self.settings.destroy()
        if self.badge is not None:
            self.badge.destroy()
        self.palette.destroy()
        log.info("dex daemon stopped")
        return 0

    def _start_tray(self) -> None:
        if not self.use_tray:
            log.info("tray disabled (--no-tray)")
            return
        if not tray_win.available():
            log.info("no tray on this OS")
            return
        try:
            tray = tray_win.Tray(self._tray_command, self._tray_status, install_win.assets_dir())
            if tray.start():
                self.tray = tray
        except Exception:
            log.exception("tray failed to start")

    def _finish(self, errors: list[BaseException]) -> int:
        if errors:
            print(
                f"dex daemon: can't listen on 127.0.0.1:{self.config.browser.port} "
                f"({errors[0]}); is another daemon already running?",
                file=sys.stderr,
            )
            return 1
        return 0

    def _show_settings(self, section: str = "voice") -> None:
        if self.palette is None:
            return
        if self.recorder.active:
            if self.badge:
                self.badge.flash("Finish recording before opening Settings", "warn", 2500)
            return
        if self.palette.shown and self.palette.model.mode in (
            "review",
            "choose",
            "running",
            "confirm",
        ):
            if self.badge:
                self.badge.flash("Finish this command before opening Settings", "warn", 2500)
            return
        self.wake.interrupt()
        self.voice.cancel()
        if self.palette.shown:
            self.palette.hide(immediate=True)
        if self.settings is None:
            from dex.ui.settings import SettingsWindow

            self.settings = SettingsWindow(self.palette.root, self.config, on_restart=self._restart)
        self.settings.show(section)

    def _restart(self) -> None:
        if self.recorder.active:
            return
        self.restart_requested = True
        self.request_stop()

    # ---- palette glue
    def _hotkey_bindings(self) -> dict[str, tuple[str, Any]]:
        defaults = default_hotkeys()
        palette_spec = self.config.hotkeys.palette or defaults["palette"]
        voice_spec = self.config.hotkeys.voice or defaults["voice"]
        return {
            "palette": (palette_spec, self._on_palette_hotkey),
            "voice": (voice_spec, self._on_voice_hotkey),
        }

    def _on_palette_hotkey(self) -> None:
        if self.settings and self.settings.shown:
            return
        assert self.palette is not None
        was_awake = self.wake.status == "listening"
        self.wake.interrupt()
        if was_awake:
            return
        if self.voice.listening:
            self.voice.cancel()  # the palette hotkey while listening cancels the dictation
            return
        self.capture_origin()  # before the palette takes the focus
        self.palette.post(self._toggle_palette)

    def _on_voice_hotkey(self) -> None:
        if self.settings and self.settings.shown:
            return
        self.wake.interrupt()
        if self.voice.state == IDLE:
            self.capture_origin()  # before anything can take the focus
        self.voice.press()

    # ---- workflow recording
    def _templates(self) -> set[str]:
        return {w.template for w in self.db.workflows_all()}

    def _on_recording_state(self, state: str, name: str) -> None:
        pal, ind = self.palette, self.badge
        if pal is None or ind is None:
            return
        if state == "start":

            def begin() -> None:
                pal.hide()
                ind.update(name, 0)
                ind.show()

            pal.post(begin)
        else:
            pal.post(ind.hide)

    def _on_rec_event(self, event: RecEvent) -> None:
        pal, ind = self.palette, self.badge
        if pal is None or ind is None:
            return
        name = self.recorder.name
        steps = len(compile_events(name, self.recorder.events).steps)
        pal.post(lambda: ind.update(name, steps))

    def _on_rec_limit(self) -> None:
        if self.palette is not None:
            self.palette.post(self._finish_recording_ui)

    def _finish_recording_ui(self) -> None:
        """Summoning the palette while recording stops the recorder and opens the review."""
        assert self.loop is not None and self.palette is not None
        pal = self.palette
        fut = asyncio.run_coroutine_threadsafe(self.engine.finish_recording(), self.loop)

        def done(f: Any) -> None:
            exc = f.exception()
            draft = None if exc is not None else f.result()
            pal.post(lambda: self._open_review(draft, str(exc) if exc else ""))

        fut.add_done_callback(done)

    def _open_review(self, draft: WorkflowDraft | None, error: str = "") -> None:
        pal = self.palette
        if pal is None:
            return
        if draft is None or not draft.steps:
            self._plain_show()
            pal.notice_text(error or "Nothing was recorded", "warn")
            return
        pal.show_review(draft, self._templates())

    def _review_hook(self, draft: WorkflowDraft) -> bool:
        pal = self.palette
        if pal is None:
            return False
        pal.post(lambda: self._open_review(draft))
        return True

    def _palette_save_workflow(self, draft: WorkflowDraft) -> None:
        self.engine.save_workflow(draft)

    def _palette_resume(self, token: str, index: int) -> None:
        assert self.loop is not None and self.palette is not None
        pal = self.palette
        fut = asyncio.run_coroutine_threadsafe(self.engine.resume(token, index), self.loop)

        def done(f: Any) -> None:
            if index < 0:
                return
            exc = f.exception()
            if exc is not None:
                msg = str(exc)
                pal.post(lambda: pal.show_error(msg))
                return
            result = f.result()
            pal.post(lambda: pal.show_result(result))

        fut.add_done_callback(done)

    def _plain_show(self) -> None:
        assert self.palette is not None
        notice = "" if self.bridge.connected else "browser extension offline"
        self.palette.show(
            origin_label(self._origin), notice, self.db.recent_utterances(HISTORY_LIMIT)
        )

    def _show_palette(self) -> None:
        if self.settings and self.settings.shown:
            return
        assert self.palette is not None
        if self.recorder.active:
            self._finish_recording_ui()
            return
        notice = "" if self.bridge.connected else "browser extension offline"
        self.palette.show(
            origin_label(self._origin), notice, self.db.recent_utterances(HISTORY_LIMIT)
        )

    def _toggle_palette(self) -> None:
        assert self.palette is not None
        if self.palette.shown and self.palette.root.focus_displayof() is not None:
            self.palette.hide()
        else:
            self._show_palette()

    def _palette_preview(self, text: str, seq: int) -> None:
        assert self.preview_sched is not None
        self.preview_sched.request(text, seq)

    def _deliver_preview(self, seq: int, preview: Preview) -> None:
        pal = self.palette
        if pal is not None:
            pal.post(lambda: pal.on_preview_result(seq, preview))

    def _palette_cancel_listen(self) -> None:
        self.voice.cancel()

    # ---- opt-in offline listener
    def _dismiss_voice(self) -> None:
        self.wake.interrupt()
        self.voice.cancel()

    def _show_transcript(self, text: str) -> None:
        if self.config.voice.show_transcript and self.badge and text:
            self.badge.show_transcript(text)

    def _wake_busy(self) -> bool:
        return (
            self.voice.state != IDLE
            or self.recorder.active
            or bool(self.settings and self.settings.shown)
            or bool(self.palette and self.palette.shown)
        )

    def _on_wake_state(self, state: str) -> None:
        pal, badge = self.palette, self.badge
        log.info("Hey Dex: %s", state)
        if self._closing or pal is None or badge is None:
            return

        epoch = self.wake.epoch
        transcript, error = self.wake.transcript, self.wake.error

        def watchdog() -> None:
            self._wake_job = None
            if self._closing or self.wake.status != "listening":
                return
            remaining = self.wake.valid_until - time.monotonic()
            if remaining > 0:
                self._wake_job = pal.root.after(max(1, int(1000 * remaining)), watchdog)
            else:
                # Don't leave a stale listening cue if capture or a decoder stalls.
                self.wake.interrupt()

        def update() -> None:
            if self._closing:
                return
            # Tk may deliver several queued events together. Render the live state,
            # never reopen the pill on behalf of a session which already ended.
            live = self.wake.status
            awake = live == "listening"
            badge.set_awake(awake, self.wake.phase)
            if awake:
                if self._wake_job is None:
                    self._wake_job = pal.root.after(5000, watchdog)
            elif self._wake_job is not None:
                pal.root.after_cancel(self._wake_job)
                self._wake_job = None
            if epoch != self.wake.epoch:
                return
            if state == "nothing_to_restore" and awake:
                badge.flash("No recent volume or brightness change to undo", "warn", 2000)
                self._show_transcript(transcript)
            elif state == "unrecognized" and awake:
                badge.flash("Try a command like “open browser”", "warn", 2400)
                self._show_transcript(transcript)
            elif state == "transcription_error" and not awake and not self._wake_busy():
                badge.flash(error, "warn", 3200)
            elif state == "wake_rejected" and not awake and not self._wake_busy():
                badge.flash("Wake phrase unclear · try “Hey Dex” again", "warn", 1500)
            elif state == "speaker_rejected" and not self._wake_busy():
                badge.flash("Voice didn’t match · try a longer phrase", "warn", 1800)
            elif state == "error" and live == "error":
                badge.flash(f"Hey Dex unavailable · {self.wake.error}", "fail", 5000)
            if self.tray:
                self.tray.refresh()

        pal.post(update)

    def _handsfree_run(self, text: str) -> RunResult | None:
        """Wait for the previous action before resolving the next foreground window."""
        loop, pal, epoch = self.loop, self.palette, self.wake.epoch
        transcript = self.wake.transcript or text
        if loop is None or loop.is_closed():
            return None

        async def execute() -> RunResult | None:
            assert self._run_lock is not None
            async with self._run_lock:
                if self._wake_busy() or self.wake.stop_event.is_set() or self.wake.epoch != epoch:
                    return None
                self.capture_origin()
                result = await self.engine.run(text, origin=self._origin, handsfree=True)
            self.kick_sync()
            return result

        try:
            future = asyncio.run_coroutine_threadsafe(execute(), loop)
            try:
                result = future.result(timeout=30)
            except TimeoutError:
                future.cancel()
                raise
        except Exception:
            log.exception("Hey Dex command failed")
            if pal is not None and self.badge is not None:
                pal.post(lambda: self.badge.flash("Command failed", "fail", 2000))
            return None
        if result is None:
            log.info("wake run skipped (busy or interrupted)")
            return None
        log.info("wake run ok=%s %.0fms", result.ok, result.ms)

        def finish() -> None:
            if self._closing or self.wake.stop_event.is_set() or self.wake.epoch != epoch:
                return
            if result.needs_confirm or result.needs_choice or result.ok:
                self._voice_finished(text, result, transcript)
            elif self.badge is not None:
                summary = "  ".join(t for t, _ in format_result(result)) or "Try again"
                self.badge.flash(summary, "warn", 2400)
                self._show_transcript(transcript)

        if pal is not None:
            pal.post(finish)
        return result

    # ---- voice (hold-to-talk; no palette while listening, so the origin keeps the focus)
    def _voice_vk(self) -> int | None:
        if sys.platform != "win32":
            return None
        spec = self.config.hotkeys.voice or default_hotkeys()["voice"]
        try:
            return parse_hotkey(spec)[1]
        except ValueError:
            return None

    def _on_voice_state(self, state: str) -> None:
        log.info("voice: %s", state)
        pal, badge = self.palette, self.badge
        if pal is None or badge is None:
            return

        self._voice_revision += 1
        revision = self._voice_revision

        def apply() -> None:
            if revision != self._voice_revision or self._closing:
                return
            if state in (STARTING, HOLD):
                badge.set_listening(locked=False)
            elif state == LOCKED:
                badge.set_listening(locked=True)
            elif state == TRANSCRIBING:
                badge.set_transcribing()
            elif badge.mode in ("listening", "transcribing"):
                badge.stop_transient()
            if self.tray is not None:
                self.tray.refresh()

        pal.post(apply)

    def _on_voice_result(self, text: str | None, error: str | None) -> None:
        pal, badge = self.palette, self.badge
        if error is not None:
            log.warning("voice: %s", error)
            if pal is not None and badge is not None:
                pal.post(lambda: badge.flash(error, "fail", 3000))
            return
        if not text:
            if pal is not None and badge is not None:
                pal.post(lambda: badge.flash("no speech heard", "warn", 1200))
            return
        log.info("voice: speech recognized")
        self._run_voice(text)

    def _run_voice(self, text: str) -> None:
        """Run a transcript straight away; the palette opens only if it needs the user."""
        pal = self.palette
        if self.loop is None or (self.settings and self.settings.shown):
            return
        fut = asyncio.run_coroutine_threadsafe(
            self.run_utterance(text, False, False, self._origin), self.loop
        )

        def done(f: Any) -> None:
            exc = f.exception()
            if pal is None:
                return
            if exc is not None:
                msg = str(exc)
                log.error("voice run failed: %s", msg)
                pal.post(lambda: self._voice_open_palette(text, None, msg))
                return
            result = f.result()
            pal.post(lambda: self._voice_finished(text, result))

        fut.add_done_callback(done)

    def _voice_finished(self, text: str, result: RunResult, transcript: str | None = None) -> None:
        pal, badge = self.palette, self.badge
        assert pal is not None
        clean = (
            result.ok
            and not result.needs_confirm
            and result.needs_choice is None
            and not result.plan.errors
        )
        if clean and badge is not None:
            pal.record_result(result)
            summary = "  ".join(t for t, _ in format_result(result)) or "done"
            # Leave answers up long enough to read, without taking focus.
            reading = any(step.kind is StepKind.SYSTEM for step in result.plan.steps)
            badge.flash(summary, "ok", 5000 if reading else 2500)
            self._show_transcript(transcript or text)
            return
        self._voice_open_palette(text, result, "")

    def _voice_open_palette(self, text: str, result: RunResult | None, error: str) -> None:
        pal = self.palette
        assert pal is not None
        self._plain_show()
        pal.set_text(text)
        if result is not None:
            pal.show_result(result)
        elif error:
            pal.show_error(error)

    def _palette_paste(self, text: str) -> None:
        """Hex's own dictation shortcut pastes into the focused entry: submit it if it is that."""
        if not self.config.voice.submit_hex_paste or not self.hex.available:
            return
        pal = self.palette

        def check() -> None:
            last = self.hex.last_dictation()
            if pal is not None and matches_hex_dictation(text, last):
                log.info("voice: submitting Hex's own paste")
                pal.post(lambda: self._submit_if_unchanged(text))

        threading.Thread(target=check, name="dex-hex-paste", daemon=True).start()

    def _submit_if_unchanged(self, text: str) -> None:
        pal = self.palette
        if pal is not None and pal.get_text().strip() == text.strip():
            pal.submit()

    # ---- tray
    def _tray_status(self) -> TrayStatus:
        hotkey = self.config.hotkeys.palette or default_hotkeys()["palette"]
        return TrayStatus(
            extension_connected=self.bridge.connected,
            listening=self.voice.listening,
            recording=self.recorder.active,
            startup_enabled=install_win.startup_enabled(),
            wake=self.wake.status,
            palette_hotkey=format_combo(hotkey),
        )

    def _tray_command(self, command: str) -> None:
        """Runs on the Tk thread."""
        log.info("tray: %s", command)
        pal = self.palette
        if command in ("toggle_palette", "open_palette"):
            self.capture_origin()
            if command == "toggle_palette" and pal is not None and pal.shown:
                pal.hide()
            else:
                self._show_palette()
        elif command == "toggle_listening":
            self._on_voice_hotkey()
        elif command == "toggle_wake" and self.config.voice.wake_enabled:
            if self.wake.status in ("paused", "error"):
                self.wake.start()
            else:
                self.wake.stop()
        elif (
            command == "record_workflow"
            and pal is not None
            and not (self.settings and self.settings.shown)
        ):
            self.capture_origin()
            self._plain_show()
            pal.set_text("learn workflow ")
        elif command == "settings":
            self._show_settings()
        elif command == "about":
            self._show_settings("about")
        elif command == "open_config":
            path = self.config.source or platform_config_path()
            _open_file(path)
        elif command == "open_log":
            _open_file(log_path(self.config))
        elif command == "run_doctor":
            threading.Thread(target=self._write_doctor, name="dex-doctor", daemon=True).start()
        elif command == "startup":
            enable = not install_win.startup_enabled()
            try:
                install_win.set_startup(enable, self.config.source)
            except Exception:
                log.exception("couldn't change the startup shortcut")
        elif command == "quit":
            self.request_stop()

    def _write_doctor(self) -> None:
        from dex.doctor import run_doctor

        out = log_path(self.config).with_name("doctor.txt")
        try:
            lines, _code = run_doctor(self.config)
            out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception as exc:
            out.write_text(f"doctor failed: {exc}\n", encoding="utf-8")
        _open_file(out)

    def _on_extension_state(self, connected: bool) -> None:
        pal, tray = self.palette, self.tray
        if pal is not None and tray is not None:
            pal.post(tray.refresh)

    def _palette_run(self, req: RunRequest) -> None:
        assert self.loop is not None and self.palette is not None
        pal = self.palette
        fut = asyncio.run_coroutine_threadsafe(
            self.run_utterance(req.utterance, False, req.confirm, self._origin, req.picks or None),
            self.loop,
        )

        def done(f: Any) -> None:
            try:
                result = f.result()
            except Exception as exc:
                msg = str(exc)
                pal.post(lambda: pal.show_error(msg))
                return
            pal.post(lambda: pal.show_result(result))

        fut.add_done_callback(done)

    def _palette_feedback(self, log_id: int, rating: str, note: str) -> None:
        assert self.loop is not None and self.palette is not None
        pal = self.palette

        async def save() -> int:
            return self.engine.feedback(log_id, rating, note)

        fut = asyncio.run_coroutine_threadsafe(save(), self.loop)

        def done(f: Any) -> None:
            exc = f.exception()
            if exc is not None:
                msg = str(exc)
                pal.post(lambda: pal.show_error(f"couldn't save feedback: {msg}"))

        fut.add_done_callback(done)
