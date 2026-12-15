from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import threading
import time
from typing import TYPE_CHECKING, Any

import psutil

from dex.adapters.agent_bridge import CommandAgent
from dex.adapters.browser import Bridge, BridgeError, ZenBrowser, load_or_create_token
from dex.adapters.files_os import OsFiles
from dex.adapters.hex_bridge import HexBridge, HexError
from dex.adapters.os_apps import PsutilProcessAdapter, make_app_adapter
from dex.adapters.system_win import make_system_adapter
from dex.config import Config
from dex.engine import DexEngine
from dex.nlp.embeddings import load_embedder
from dex.storage import zen_discovery
from dex.storage.db import Database
from dex.types import RunResult
from dex.ui.hotkey import HotkeyListener, default_hotkeys

if TYPE_CHECKING:
    from dex.ui.palette import Palette

log = logging.getLogger("dex.daemon")
HEAVY_MODULES = ("numpy", "onnxruntime", "tokenizers", "tkinter")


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
        self.palette: Palette | None = None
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
            )
            return {**result.to_dict(), "served_by": "daemon", "pid": os.getpid()}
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
            self.palette.post(self.palette.show)
            return {"shown": True}
        if method == "dex.quit":
            assert self.loop is not None
            self.loop.call_later(0.1, self.request_stop)
            return {"ok": True}
        raise BridgeError("unsupported", f"unknown method {method}")

    async def run_utterance(self, utterance: str, dry_run: bool, confirm: bool) -> RunResult:
        assert self._run_lock is not None
        async with self._run_lock:
            result = await self.engine.run(utterance, dry_run=dry_run, confirm=confirm)
        if not dry_run:
            self.kick_sync()
        return result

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
                from dex.ui.palette import Palette

                self.palette = Palette(self._palette_run, self._palette_feedback)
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
        assert self.palette is not None
        pal = self.palette
        return {
            "palette": (palette_spec, lambda: pal.post(self._toggle_palette)),
            "voice": (voice_spec, lambda: pal.post(self._voice_toggle)),
        }

    def _toggle_palette(self) -> None:
        assert self.palette is not None
        if self.palette.root.state() == "withdrawn":
            self.palette.show()
        else:
            self.palette.hide()

    def _palette_run(self, utterance: str, confirm: bool) -> None:
        assert self.loop is not None and self.palette is not None
        pal = self.palette
        fut = asyncio.run_coroutine_threadsafe(
            self.run_utterance(utterance, False, confirm), self.loop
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
            pal.show()
            pal.set_status("Starting dictation\u2026", "info")

            def start() -> None:
                try:
                    self.hex.start()
                except HexError as exc:
                    err = str(exc)
                    pal.post(lambda: pal.set_status(f"\u2717 {err}", "fail"))
                    return
                self._listening = True
                pal.post(lambda: pal.set_status("Listening\u2026 (press again to run)", "info"))

            threading.Thread(target=start, name="dex-hex-start", daemon=True).start()
            return
        self._listening = False
        pal.set_status("Transcribing\u2026", "info")

        def stop() -> None:
            try:
                text = self.hex.stop()
            except HexError as exc:
                err = str(exc)
                pal.post(lambda: pal.set_status(f"\u2717 {err}", "fail"))
                return
            if not text:
                pal.post(lambda: pal.set_status("No speech detected", "warn"))
                return

            def fill() -> None:
                pal.show()
                pal.set_text(text)
                pal.submit()

            pal.post(fill)

        threading.Thread(target=stop, name="dex-hex-stop", daemon=True).start()
