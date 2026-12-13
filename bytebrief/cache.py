"""Thread-safe, process-local in-memory snapshot cache.

All mutations publish a complete, atomic snapshot under a short-held lock.
Readers grab a reference to the immutable snapshot without iterating under
the lock, keeping cache reads fast. Network I/O never happens while the lock
is held.

- Monotonic time tracks cache age and scheduling.
- Unix timestamps track when refreshes happened and when stories were collected.
- The cache resets when the process restarts; it is not a durable store.
"""
from __future__ import annotations

import threading
import time
from typing import Any


class NewsCache:
    def __init__(self, *, manual_cooldown: float = 10.0, manual_per_minute: int = 4) -> None:
        self._lock = threading.RLock()
        self._snapshot: dict[str, Any] = self._empty_snapshot()
        self._refreshing = False
        self._refresh_requested = False

        self.last_attempt: float | None = None
        self._last_success_mono: float | None = None
        self._last_error: str | None = None

        self._manual_cooldown = manual_cooldown
        self._manual_per_minute = manual_per_minute
        self._manual_refresh_times: list[float] = []

    @staticmethod
    def _empty_snapshot() -> dict[str, Any]:
        return {
            "stories": [],
            "metrics": {},
            "source_method": None,
            "last_updated": None,
            "notes": "",
            "error": None,
        }

    def read(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot

    def cache_age_seconds(self) -> float | None:
        with self._lock:
            if self._last_success_mono is None:
                return None
            return round(max(time.monotonic() - self._last_success_mono, 0.0), 1)

    def request_refresh(self, *, manual: bool) -> bool:
        """Queue a refresh without claiming the active slot; rate-limits manual calls."""
        with self._lock:
            if manual:
                now_mono = time.monotonic()
                if (
                    self._manual_refresh_times
                    and now_mono - self._manual_refresh_times[-1] < self._manual_cooldown
                ):
                    return False
                self._manual_refresh_times = [
                    t for t in self._manual_refresh_times if now_mono - t < 60.0
                ]
                if len(self._manual_refresh_times) >= self._manual_per_minute:
                    return False
                self._manual_refresh_times.append(now_mono)
            self._refresh_requested = True
            return True

    def try_claim_refresh(self) -> bool:
        """Atomically transition requested -> running so refreshes never overlap."""
        with self._lock:
            if self._refreshing or not self._refresh_requested:
                return False
            self._refresh_requested = False
            self._refreshing = True
            self.last_attempt = time.time()
            return True

    def finish_refresh(
        self,
        *,
        stories: list[dict],
        metrics: dict,
        source_method: str,
        notes: str = "",
    ) -> None:
        with self._lock:
            self._snapshot = {
                "stories": stories,
                "metrics": metrics,
                "source_method": source_method,
                "last_updated": int(time.time()),
                "notes": notes,
                "error": None,
            }
            self._last_success_mono = time.monotonic()
            self._refreshing = False
            self._last_error = None

    def fail_refresh(self, error_message: str) -> None:
        """Record a failed refresh while keeping the last good snapshot intact."""
        with self._lock:
            self._refreshing = False
            self._last_error = (error_message or "Refresh failed.")[:500]

    def cancel_refresh(self) -> None:
        with self._lock:
            self._refreshing = False

    @property
    def refresh_in_progress(self) -> bool:
        with self._lock:
            return self._refreshing or self._refresh_requested

    @property
    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error
