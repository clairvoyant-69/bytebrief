"""API tests: response shapes, worker behavior, cache, refresh protection.

Upstream network calls are mocked; no test touches a live website.
"""
import time
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import app as app_module
from bytebrief.config import Settings
from bytebrief.worker import IngestionWorker


class FakeSettings(Settings):
    def __init__(self):
        super().__init__()
        self.refresh_interval_seconds = 60.0
        self.story_limit = 30
        self.fetch_timeout_seconds = 1.0
        self.max_workers = 2
        self.cache_ttl_seconds = 60.0
        self.manual_refresh_cooldown_seconds = 0.0
        self.manual_refresh_per_minute = 60
        self.rss_feeds = ["https://feeds.example/rss.xml"]


RAW = [
    {"id": i, "title": f"Story {i} about python", "url": f"https://example.com/{i}",
     "by": "u", "score": 10 + i, "time": int(time.time()) - 600, "descendants": i}
    for i in range(1, 6)
]


@pytest.fixture()
def client():
    """FastAPI TestClient with a worker whose network layer is mocked."""
    settings = FakeSettings()
    with mock.patch("bytebrief.ingestion.collect_raw_stories") as collect:
        collect.return_value = mock.Mock(
            raw_stories=RAW, used_method="tier1-json", notes="")
        worker = IngestionWorker(settings)
        # Patch fetcher construction so no session touches the network.
        worker.fetcher = mock.Mock()
        app_module._state.clear()
        app_module._state["worker"] = worker
        app_module._state["extractor"] = mock.Mock()
        test_app = app_module._build_app(settings, start_worker=False)
        with TestClient(test_app) as tc:
            yield tc, worker, collect


def test_homepage_serves(client):
    tc, worker, collect = client
    resp = tc.get("/")
    assert resp.status_code == 200
    assert b"ByteBrief" in resp.content


def test_news_response_shape(client):
    tc, worker, collect = client
    resp = tc.get("/api/news")
    assert resp.status_code == 200
    body = resp.json()
    for key in ("status", "cached", "source_method", "last_updated",
                "cache_age_seconds", "refreshing", "metrics", "stories"):
        assert key in body
    assert body["status"] in ("ok", "error")


def test_metrics_endpoint(client):
    tc, worker, collect = client
    resp = tc.get("/api/metrics")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "metrics" in body and "source_health" in body
    # No stack traces or secrets in the response.
    assert "traceback" not in resp.text.lower()


def test_health_endpoint(client):
    tc, worker, collect = client
    resp = tc.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert "worker_operating" in body
    assert "status" in body


def test_cache_hit_no_upstream_call(client):
    tc, worker, collect = client
    # Force one refresh by driving the worker's internal refresh method.
    with mock.patch.object(worker, "_refresh_once") as refresher:
        # Simulate a completed refresh having happened (populate cache).
        from bytebrief.processor import process_raw_stories
        from bytebrief.ingestion import TIER_LABELS
        processed = process_raw_stories(RAW, TIER_LABELS["tier1-json"])
        worker.cache.finish_refresh(
            stories=processed["stories"], metrics=processed["metrics"],
            source_method=TIER_LABELS["tier1-json"], notes="")
    n_before = collect.call_count
    for _ in range(5):
        r = tc.get("/api/news")
        assert r.json()["status"] == "ok"
        assert r.json()["cached"] is True
    assert collect.call_count == n_before  # zero upstream calls for cache reads


def test_failed_refresh_preserves_stories(client):
    tc, worker, collect = client
    from bytebrief.processor import process_raw_stories
    from bytebrief.ingestion import TIER_LABELS
    processed = process_raw_stories(RAW, TIER_LABELS["tier1-json"])
    worker.cache.finish_refresh(
        stories=processed["stories"], metrics=processed["metrics"],
        source_method=TIER_LABELS["tier1-json"], notes="")
    n_stories = len(worker.cache.read()["stories"])

    # Simulate a failing refresh.
    worker.cache.request_refresh(manual=False)
    worker.cache.try_claim_refresh()
    worker.cache.fail_refresh("HN JSON API returned HTTP 503.")
    snapshot = worker.cache.read()
    assert len(snapshot["stories"]) == n_stories
    assert snapshot["stories"][0]["title"].startswith("Story")


def test_manual_refresh_no_concurrent_jobs(client):
    tc, worker, collect = client
    r1 = worker.cache.request_refresh(manual=True)
    assert r1 is True
    c1 = worker.cache.try_claim_refresh()
    c2 = worker.cache.try_claim_refresh()
    assert c1 is True
    assert c2 is False  # a second simultaneous refresh claim is rejected
    worker.cache.fail_refresh("test cleanup")


def test_cache_read_latency_benchmark(client):
    """Measure cache-read latency under controlled conditions.

    Reports the measured p95 latency of repeated in-process cache reads with
    a populated 30-story snapshot. This is a local measurement, not a deployed
    network-latency promise.
    """
    tc, worker, collect = client
    from bytebrief.processor import process_raw_stories
    from bytebrief.ingestion import TIER_LABELS
    processed = process_raw_stories(RAW * 2, TIER_LABELS["tier1-json"], None)
    worker.cache.finish_refresh(
        stories=processed["stories"], metrics=processed["metrics"],
        source_method=TIER_LABELS["tier1-json"], notes="")

    n = 5000
    samples = []
    read = worker.cache.read
    perf = time.perf_counter
    for _ in range(n):
        t0 = perf()
        snapshot = read()
        samples.append(perf() - t0)
    samples.sort()
    p50 = samples[n // 2] * 1e6   # microseconds
    p95 = samples[int(n * 0.95)] * 1e6
    print(f"\n[cached-read benchmark] snapshot={len(snapshot['stories'])} stories; "
          f"p50={p50:.1f}us p95={p95:.1f}us over {n} reads")
    # Generous correctness bound: reads are pure in-memory lock-and-reference ops.
    assert p95 < 1000  # well under 1 ms p95 in practice


def test_news_error_shape_when_empty(client):
    tc, worker, collect = client
    worker.cache = type(worker.cache)(
        manual_cooldown=0.0, manual_per_minute=60)
    worker.cache.request_refresh(manual=False)
    worker.cache.try_claim_refresh()
    worker.cache.fail_refresh("All ingestion tiers failed.")
    resp = tc.get("/api/news")
    body = resp.json()
    assert body["status"] == "error"
    assert body["stale_data_available"] is False
    assert body["message"]
