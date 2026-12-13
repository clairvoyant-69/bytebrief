"""Background ingestion worker.

Runs a dedicated daemon thread that refreshes news independently of incoming
frontend requests. Overlapping refreshes are prevented by the cache's
refresh-slot claim. Network fetches happen while NOT holding the cache lock;
only the final snapshot publish touches it.

Shutdown: a threading.Event stops the loop cleanly, and the story-fetch
thread pool is shut down (waits for in-flight items, no new work accepted).
"""
from __future__ import annotations

import logging
import threading

from .cache import NewsCache
from .config import Settings
from .fetcher import SafeFetcher
from .ingestion import TIER_LABELS, IngestError, collect_raw_stories
from .lifecycle import LifecycleStore
from .processor import process_raw_stories

logger = logging.getLogger("bytebrief.worker")


class IngestionWorker:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.cache = NewsCache(
            manual_cooldown=settings.manual_refresh_cooldown_seconds,
            manual_per_minute=settings.manual_refresh_per_minute,
        )
        self.fetcher = SafeFetcher(settings)
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._wake_event = threading.Event()
        self._pending_mode = "auto"
        self.lifecycle = LifecycleStore(
            max_stories=getattr(settings, "lifecycle_max_stories", 400),
            max_samples=getattr(settings, "lifecycle_max_samples", 96),
        )

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run, name="bytebrief-ingestion", daemon=True
        )
        self._thread.start()
        logger.info("Ingestion worker started (interval=%.1fs)", self.settings.refresh_interval_seconds)

    def stop(self, timeout: float = 10.0) -> None:
        self._stop_event.set()
        self._wake_event.set()
        thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
        logger.info("Ingestion worker stopped")

    def trigger_refresh(self, *, manual: bool = False, mode: str = "auto") -> bool:
        """Queue a refresh for ``mode``; returns False if a manual request is rate-limited."""
        accepted = self.cache.request_refresh(manual=manual)
        if accepted:
            self._pending_mode = (mode or "auto").lower()
            self._wake_event.set()
        return accepted

    def _run(self) -> None:
        self.cache.request_refresh(manual=False)
        self._wake_event.set()
        while not self._stop_event.is_set():
            self._wake_event.wait(timeout=self.settings.refresh_interval_seconds)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            self.cache.request_refresh(manual=False)
            if not self.cache.try_claim_refresh():
                continue
            try:
                mode, self._pending_mode = self._pending_mode, "auto"
                self._refresh_once(mode=mode)
            except Exception:
                logger.exception("Refresh cycle crashed")
                self.cache.fail_refresh("Unexpected error during refresh.")

    def _refresh_once(self, mode: str = "auto") -> None:
        try:
            result = collect_raw_stories(
                self.fetcher, self.settings, mode=mode,
                custom_feed=self.settings.custom_feed_url,
            )
            source_label = TIER_LABELS.get(result.used_method, "Unknown")
            processed = process_raw_stories(result.raw_stories, source_label)
            self.cache.finish_refresh(
                stories=processed["stories"],
                metrics=processed["metrics"],
                source_method=source_label,
                notes=result.notes,
            )
            try:
                self.lifecycle.record(processed["stories"])
            except Exception:
                logger.exception("Lifecycle sampling failed")
            logger.info("Refresh ok: %d stories via %s", len(processed["stories"]), result.used_method)
        except IngestError as exc:
            self.cache.fail_refresh(str(exc))
            logger.warning("Refresh failed: %s", exc)
        except Exception as exc:
            self.cache.fail_refresh(f"Refresh failed: {type(exc).__name__}")
            logger.exception("Refresh failed unexpectedly")
