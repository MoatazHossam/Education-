"""Cooperative cancellation.

The pipeline calls ``token.check()`` between units of work. A cancellation can come from:
  * the in-process event (Ctrl+C in the CLI, tests),
  * the ``cancel_requested`` flag of the run in the database (dashboard / ``cia cancel``),
  * the extraction time limit.
The database is polled at most every ``poll_interval`` seconds to keep the check cheap.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from cia.core.errors import AnalysisCancelled


class CancelToken:
    def __init__(self, db_check: Callable[[], bool] | None = None, poll_interval: float = 2.0) -> None:
        self._event = threading.Event()
        self._db_check = db_check
        self._poll_interval = poll_interval
        self._last_poll = 0.0
        self.reason = ""

    def cancel(self, reason: str = "cancelled by user") -> None:
        self.reason = reason
        self._event.set()

    @property
    def cancelled(self) -> bool:
        if self._event.is_set():
            return True
        if self._db_check is not None:
            now = time.monotonic()
            if now - self._last_poll >= self._poll_interval:
                self._last_poll = now
                try:
                    if self._db_check():
                        self.cancel("cancellation requested")
                        return True
                except Exception:  # pragma: no cover - db hiccup must not crash the run
                    return False
        return False

    def check(self) -> None:
        if self.cancelled:
            raise AnalysisCancelled(self.reason or "cancelled")
