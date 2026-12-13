"""Per-story velocity sampling for lifecycle timelines.

The ingestion worker records one sample per successful refresh cycle
(timestamp + velocity_score + score + descendants). The reader drawer
draws these samples as a velocity-curve sparkline so a story's rise,
plateau and decay become visible over time.

The store is process-local and bounded: at most ``max_stories`` stories,
at most ``max_samples`` samples each. Like the news cache, it resets when
the process restarts; it is not a durable store.
"""
from __future__ import annotations

import threading
import time
from typing import Any


class LifecycleStore:
    """Bounded ring of velocity samples per story id."""

    def __init__(self, *, max_stories: int = 400, max_samples: int = 96) -> None:
        self._lock = threading.Lock()
        self._max_stories = max(1, int(max_stories))
        self._max_samples = max(2, int(max_samples))
        self._samples: dict[str, list[dict[str, Any]]] = {}
        self._cycles = 0

    @property
    def cycles(self) -> int:
        with self._lock:
            return self._cycles

    def record(self, stories: list[dict[str, Any]], *, now: float | None = None) -> int:
        """Record one shared-timestamp sample per story for the current ingest cycle."""
        timestamp = int(time.time() if now is None else now)
        touched = 0
        with self._lock:
            self._cycles += 1
            for story in stories:
                story_id = str(story.get("id") or "")
                if not story_id:
                    continue
                velocity = story.get("velocity_score")
                sample = {
                    "t": timestamp,
                    "v": None if velocity is None else round(float(velocity), 4),
                    "s": story.get("score"),
                    "c": story.get("descendants"),
                }
                history = self._samples.get(story_id)
                if history is None:
                    # Insert first sample before eviction because eviction inspects [-1]["t"].
                    self._samples[story_id] = [sample]
                    touched += 1
                    self._evict_oldest_locked()
                    continue
                while history and history[-1]["t"] == timestamp and not history[-1].get("_keep"):
                    history.pop()
                history.append(sample)
                touched += 1
                overflow = len(history) - self._max_samples
                if overflow > 0:
                    del history[:overflow]
                    history[-1]["_keep"] = True
        return touched

    def history(self, story_id: str) -> list[dict[str, Any]]:
        """Return velocity samples for a story (oldest first)."""
        with self._lock:
            samples = self._samples.get(str(story_id))
            if not samples:
                return []
            return [{k: v for k, v in s.items() if not k.startswith("_")} for s in samples]

    def known_ids(self) -> int:
        with self._lock:
            return len(self._samples)

    def _evict_oldest_locked(self) -> None:
        if len(self._samples) <= self._max_stories or not self._samples:
            return
        oldest = min(self._samples, key=lambda sid: self._samples[sid][-1]["t"])
        self._samples.pop(oldest, None)
