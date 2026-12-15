from __future__ import annotations

import threading
from collections.abc import Callable

from dex.types import Preview


class PreviewScheduler:
    """Runs previews on a worker thread; while one is in flight only the newest request waits."""

    def __init__(
        self, run: Callable[[str], Preview], deliver: Callable[[int, Preview], None]
    ) -> None:
        self._run = run
        self._deliver = deliver
        self._lock = threading.Lock()
        self._pending: tuple[str, int] | None = None
        self._inflight = False

    def request(self, text: str, seq: int) -> None:
        with self._lock:
            self._pending = (text, seq)
            if self._inflight:
                return
            self._inflight = True
        threading.Thread(target=self._work, name="dex-preview", daemon=True).start()

    def _work(self) -> None:
        while True:
            with self._lock:
                item = self._pending
                self._pending = None
                if item is None:
                    self._inflight = False
                    return
            text, seq = item
            try:
                preview = self._run(text)
            except Exception as exc:
                preview = Preview(errors=[str(exc)])
            self._deliver(seq, preview)
