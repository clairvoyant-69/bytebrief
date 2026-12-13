"""LifecycleStore unit tests + the lifecycle API endpoint contract."""
import time
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import app as app_module
from bytebrief.lifecycle import LifecycleStore

from tests.test_api import FakeSettings, RAW


def make_story(sid, v, now):
    return {"id": sid, "velocity_score": v, "score": int(v * 10), "descendants": int(v)}


@pytest.fixture()
def store():
    return LifecycleStore(max_stories=3, max_samples=4)


def test_record_and_history(store):
    now = time.time()
    store.record([make_story("a", 1.0, now), make_story("b", 2.5, now)], now=now)
    hist = store.history("a")
    assert len(hist) == 1
    assert hist[0]["v"] == 1.0
    assert hist[0]["t"] == int(now)
    assert store.history("zzz") == []
    assert store.known_ids() == 2


def test_one_sample_per_cycle(store):
    now = time.time()
    store.record([make_story("a", 1.0, now)], now=now)
    store.record([make_story("a", 1.4, now)], now=now)  # same-second cycle
    hist = store.history("a")
    assert len(hist) == 1  # later cycle wins, earlier same-timestamp trimmed
    assert hist[0]["v"] == 1.4


def test_sample_cap(store):
    now = 1_000_000
    for i in range(30):
        store.record([make_story("a", 1.0 + i * 0.1, now + i * 60)], now=now + i * 60)
    hist = store.history("a")
    assert len(hist) == 4  # max_samples
    assert hist[-1]["v"] == pytest.approx(1.0 + 29 * 0.1)  # newest kept


def test_story_eviction(store):
    now = 2_000_000
    for i in range(5):
        store.record([make_story(f"s{i}", float(i), now + i * 60)], now=now + i * 60)
    assert store.known_ids() <= 3  # max_stories honored
    assert store.history("s0") == []  # oldest evicted
    assert store.history("s4")  # newest retained


def _tc_with_seeded_store():
    """TestClient with a worker whose lifecycle store is pre-seeded."""
    settings = FakeSettings()

    class _Store:
        def __init__(self):
            self.store = LifecycleStore(max_stories=10, max_samples=10)
            self.store.record([
                dict(s, velocity_score=1.2 * (int(s["id"]) + 1), score=s.get("score"))
                for s in RAW
            ])

        def history(self, sid):
            return self.store.history(sid)

        @property
        def cycles(self):
            return self.store.cycles

    class _Worker:
        cache = mock.Mock()
        fetcher = mock.Mock()
        _thread = None

        def __init__(self):
            self.lifecycle = _Store()

        def stop(self, timeout=0.0):
            pass

    app_module._state.clear()
    app_module._state["worker"] = _Worker()
    app_module._state["extractor"] = mock.Mock()
    return app_module._build_app(settings, start_worker=False)


def test_lifecycle_endpoint_shape():
    with TestClient(_tc_with_seeded_store()) as tc:
        resp = tc.get(f"/api/story/{RAW[0]['id']}/lifecycle")
        assert resp.status_code == 200
        body = resp.json()
        for key in ("status", "story_id", "known", "samples", "recorded_cycles"):
            assert key in body
        assert body["status"] == "ok"
        assert body["known"] is True
        assert len(body["samples"]) == 1
        assert body["samples"][0]["v"] is not None
        assert body["recorded_cycles"] >= 1

        # Unknown-but-valid id → ok + empty; malformed id → rejected
        unknown = tc.get("/api/story/999999/lifecycle")
        assert unknown.status_code == 200
        assert unknown.json()["known"] is False
        assert unknown.json()["samples"] == []

        assert tc.get("/api/story/../etc/lifecycle").status_code in (400, 404)
        assert tc.get("/api/story/<script>/lifecycle").status_code in (400, 404)


def test_worker_records_samples_after_refresh():
    """The real wiring: success in _refresh_once must feed the store."""
    settings = FakeSettings()
    with mock.patch("bytebrief.worker.collect_raw_stories") as collect:
        collect.return_value = mock.Mock(
            raw_stories=list(RAW), used_method="tier1-json", notes="")
        worker = app_module.IngestionWorker.__new__(app_module.IngestionWorker)
        worker.settings = settings
        worker.cache = mock.Mock()
        worker.fetcher = mock.Mock()
        worker.lifecycle = LifecycleStore()
        worker._refresh_once(mode="json")
    assert worker.lifecycle.history(str(RAW[0]["id"])), "worker must record samples"
