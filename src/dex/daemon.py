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

from dex.adapters.agent_bridge import CommandAgent
from dex.adapters.browser import Bridge, BridgeError, ZenBrowser, load_or_create_token
from dex.adapters.files_os import OsFiles
from dex.adapters.hex_bridge import HexBridge, HexError
from dex.adapters.os_apps import PsutilProcessAdapter, make_app_adapter
from dex.adapters.system_win import make_system_adapter
from dex.adapters.ui_win import make_ui_adapter
from dex.config import Config
from dex.engine import DexEngine
from dex.nlp.embeddings import load_embedder
from dex.storage import zen_discovery
from dex.storage.db import Database
from dex.types import Preview, RunResult, WindowRef
from dex.ui.format import format_combo
from dex.ui.hotkey import HotkeyListener, default_hotkeys
from dex.ui.palette_model import RunRequest, origin_label
from dex.ui.preview_sched import PreviewScheduler
from dex.workflows.compile import WorkflowDraft, compile_events
from dex.workflows.events import RecEvent, Recorder
from dex.workflows.sources import BrowserRecordSource, UiaRecordSource
from dex.workflows.store import export_workflow, import_workflow
from dex.workflows.store import to_dict as workflow_dict

if TYPE_CHECKING:
    from dex.ui.palette import Palette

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


HEAVY_MODULES = ("numpy", "onnxruntime", "tokenizers", "tkinter")
HISTORY_LIMIT = 50


class Daemon:
    def __init__(self, config: Config, ui: bool = True) -> None:
        self.config = config
        self.ui = ui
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
        self.indicator: Any = None
        self.db.sweep_choices()
        self.engine.on_input_start = self._hide_palette_for_input
        self.palette: Palette | None = None
        self.preview_sched: PreviewScheduler | None = None
        self.preview_sched = PreviewScheduler(
            lambda text: self.engine.preview(text, self._origin), self._deliver_preview
        )
        self.hotkeys: HotkeyListener | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self._stop: asyncio.Event | None = None
        self._run_lock: asyncio.Lock | None = None
        self._sync_lock = threading.Lock()
        self._listening = False
        self.started_at = time.time()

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
        if self.palette is not None:
            pal = self.palette
            pal.post(pal.hide_for_input)

    # ---- sync
    def kick_sync(self, force: bool = False) -> None:
        if not force and not zen_discovery.is_stale(self.db, self.config):
            return
        if not self._sync_lock.acquire(blocking=False):
            return

        def work() -> None:
            try:
                zen_discovery.sync(self.db, self.config)
            except Exception:
                log.exception("history sync failed")
            finally:
                self._sync_lock.release()

        threading.Thread(target=work, name="dex-sync", daemon=True).start()

    # ---- lifecycle
    def request_stop(self) -> None:
        if self.loop is not None and self._stop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._stop.set)
        if self.palette is not None:
            self.palette.post(self.palette.quit)

    async def _serve(self, started: threading.Event | None, errors: list[BaseException]) -> None:
        self._stop = asyncio.Event()
        self._run_lock = asyncio.Lock()
        self.loop = asyncio.get_running_loop()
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
        log.info("dex daemon listening on 127.0.0.1:%s", self.bridge.port)
        try:
            await self._stop.wait()
        finally:
            await self.bridge.stop()

    def run(self) -> int:
        if self.ui:
            try:
                from dex.ui.indicator import RecordingIndicator
                from dex.ui.palette import Palette

                self.palette = Palette(
                    self._palette_run,
                    self._palette_feedback,
                    self._palette_preview,
                    self._palette_cancel_listen,
                    on_save_workflow=self._palette_save_workflow,
                    on_resume=self._palette_resume,
                )
                hotkey = format_combo(self.config.hotkeys.palette or default_hotkeys()["palette"])
                self.indicator = RecordingIndicator(self.palette.root, hotkey)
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
        self.hotkeys = HotkeyListener(self._hotkey_bindings())
        self.hotkeys.start()
        for name, err in self.hotkeys.errors.items():
            log.warning("hotkey %s unavailable: %s", name, err)
        signal.signal(signal.SIGTERM, lambda *_: self.request_stop())
        # Tk's mainloop blocks in C, so on Windows this only runs once the next Tk event
        # arrives; `dex quit` is the reliable way to stop a UI daemon.
        signal.signal(signal.SIGINT, lambda *_: self.request_stop())
        try:
            self.palette.mainloop()
        except KeyboardInterrupt:
            pass
        self.request_stop()
        self.hotkeys.stop()
        thread.join(5)
        self.palette.destroy()
        return 0

    def _finish(self, errors: list[BaseException]) -> int:
        if errors:
            print(
                f"dex daemon: can't listen on 127.0.0.1:{self.config.browser.port} "
                f"({errors[0]}); is another daemon already running?",
                file=sys.stderr,
            )
            return 1
        return 0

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
        assert self.palette is not None
        self.capture_origin()  # before the palette takes the focus
        self.palette.post(self._toggle_palette)

    def _on_voice_hotkey(self) -> None:
        assert self.palette is not None
        if not self._listening:
            self.capture_origin()
        self.palette.post(self._voice_toggle)

    # ---- workflow recording
    def _templates(self) -> set[str]:
        return {w.template for w in self.db.workflows_all()}

    def _on_recording_state(self, state: str, name: str) -> None:
        pal, ind = self.palette, self.indicator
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
        pal, ind = self.palette, self.indicator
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
        if self.palette.root.state() == "withdrawn":
            self._show_palette()
        else:
            self.palette.hide()

    def _palette_preview(self, text: str, seq: int) -> None:
        assert self.preview_sched is not None
        self.preview_sched.request(text, seq)

    def _deliver_preview(self, seq: int, preview: Preview) -> None:
        pal = self.palette
        if pal is not None:
            pal.post(lambda: pal.on_preview_result(seq, preview))

    def _palette_cancel_listen(self) -> None:
        if not self._listening:
            return
        self._listening = False

        def cancel() -> None:
            try:
                self.hex.cancel()
            except HexError as exc:
                log.warning("couldn't cancel dictation: %s", exc)

        threading.Thread(target=cancel, name="dex-hex-cancel", daemon=True).start()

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

    def _voice_toggle(self) -> None:
        assert self.palette is not None
        pal = self.palette
        if not self._listening:
            self._show_palette()
            pal.notice_text("Starting dictation\u2026", "info")

            def start() -> None:
                try:
                    self.hex.start()
                except HexError as exc:
                    err = str(exc)
                    pal.post(lambda: pal.show_error(err))
                    return
                self._listening = True
                pal.post(lambda: pal.set_listening(True))

            threading.Thread(target=start, name="dex-hex-start", daemon=True).start()
            return
        self._listening = False
        pal.set_listening(False)
        pal.notice_text("Transcribing\u2026", "info")

        def stop() -> None:
            try:
                text = self.hex.stop()
            except HexError as exc:
                err = str(exc)
                pal.post(lambda: pal.show_error(err))
                return
            if not text:
                pal.post(lambda: pal.notice_text("No speech detected", "warn"))
                return

            def fill() -> None:
                self._show_palette()
                pal.set_text(text)
                pal.submit()

            pal.post(fill)

        threading.Thread(target=stop, name="dex-hex-stop", daemon=True).start()
