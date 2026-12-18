"""Thumbnail resolver tests: tier order, parsing, caching, API surface.

All network access is stubbed; no test touches a live website.
"""
from unittest import mock

import pytest
from fastapi.testclient import TestClient

import app as app_module
from bytebrief.config import Settings
from bytebrief.fetcher import FetchResponse
from bytebrief.thumbnails import ThumbnailResolver


class FakeSettings(Settings):
    def __init__(self):
        super().__init__()
        self.fetch_timeout_seconds = 1.0
        self.thumbnail_timeout_seconds = 0.5
        self.thumbnail_concurrency = 1
        self.thumbnail_cache_ttl_seconds = 60.0
        self.thumbnail_negative_ttl_seconds = 5.0
        self.thumbnail_max_batch = 12
        self.max_extract_bytes = 64_000
        self.thumbnail_head_bytes = 64_000
        self.thumbnail_preview_api = None
        self.thumbnail_preview_api_key = None
        self.thumbnail_proxy_template = None


class StubFetcher:
    """Canned responses; records every call so tier order can be asserted."""

    def __init__(self, head: str = "", page: str = "", status: int = 200):
        self.head = head
        self.page = page
        self.status = status
        self.calls: list[tuple[str, bool]] = []

    def get(self, url, *, max_bytes=2_000_000, timeout=None, headers=None,
            head_only=False, allow_redirects=True, raise_for_status=False):
        self.calls.append((url, head_only))
        return FetchResponse(self.status, self.head if head_only else self.page, url, {})


def make_resolver(head="", page="", status=200):
    settings = FakeSettings()
    fetcher = StubFetcher(head=head, page=page, status=status)
    return ThumbnailResolver(fetcher, settings), fetcher


def test_open_graph_image_from_head():
    head = (
        '<html><head><meta property="og:image" content="/assets/hero.jpg">'
        "</head><body>huge body</body></html>"
    )
    resolver, fetcher = make_resolver(head=head)
    value = resolver.resolve("https://example.com/story/1", "AI & ML")
    resolver.close()

    assert value["tier"] == 1
    assert value["url"] == "https://example.com/assets/hero.jpg"
    assert value["fallback"]["publisher"] == "example.com"
    assert value["fallback"]["favicon"].startswith("https://www.google.com/s2/favicons")
    assert 0 <= value["fallback"]["hue"] < 360
    # Tier 1 alone answered: the full page was never requested.
    assert fetcher.calls == [("https://example.com/story/1", True)]


def test_jsonld_image_when_head_has_none():
    head = "<html><head><title>No image here</title></head>"
    page = (
        "<html><body><script type=\"application/ld+json\">"
        '{"@type": "NewsArticle", "image": {"url": "https://cdn.example.com/a.jpg"}}'
        "</script></body></html>"
    )
    resolver, _ = make_resolver(head=head, page=page)
    value = resolver.resolve("https://example.com/story/2")
    resolver.close()

    assert value["tier"] == 2
    assert value["source"] == "jsonld"
    assert value["url"] == "https://cdn.example.com/a.jpg"


def test_tracking_pixel_rejected_and_in_article_hero_used():
    head = '<html><head><meta property="og:image" content="https://example.com/pixel.gif"></head>'
    page = (
        "<html><body><article>"
        '<img src="https://example.com/hero.jpg" width="1200" height="630">'
        "</article></body></html>"
    )
    resolver, _ = make_resolver(head=head, page=page)
    value = resolver.resolve("https://example.com/story/3")
    resolver.close()

    assert value["tier"] == 2
    assert value["source"] == "hero"
    assert value["url"] == "https://example.com/hero.jpg"


def test_structured_data_preferred_over_markup_hero():
    head = "<html><head></head>"
    page = (
        "<html><body><article>"
        '<img src="https://example.com/body.jpg" width="900" height="600">'
        "</article>"
        '<script type="application/ld+json">'
        '{"@graph": [{"@type": "Article", "image": ["https://example.com/lead.jpg"]}]}'
        "</script></body></html>"
    )
    resolver, _ = make_resolver(head=head, page=page)
    value = resolver.resolve("https://example.com/story/4")
    resolver.close()

    assert value["url"] == "https://example.com/lead.jpg"


def test_fallback_is_deterministic_and_negatively_cached():
    resolver, fetcher = make_resolver(head="<html><head></head>", page="<html></html>")
    first = resolver.resolve("https://quiet.example.org/post/9")
    calls_after_first = len(fetcher.calls)
    second = resolver.resolve("https://quiet.example.org/post/9")
    resolver.close()

    assert first["tier"] == 4 and first["url"] is None
    assert first["fallback"]["publisher"] == "quiet.example.org"
    assert first["fallback"] == second["fallback"]
    assert len(fetcher.calls) == calls_after_first  # served from cache


def test_per_story_override_wins_over_tiers(tmp_path):
    settings = FakeSettings()
    path = tmp_path / "thumbnail-overrides.json"
    path.write_text('{"123": "https://cdn.example.com/pinned.jpg"}', encoding="utf-8")
    settings.thumbnail_overrides_file = str(path)
    fetcher = StubFetcher(head="<html><head></head>", page="<html></html>")
    resolver = ThumbnailResolver(fetcher, settings)

    payload = resolver.batch([
        {"id": "123", "url": "https://example.com/a", "category": "AI & ML"},
        {"id": "999", "url": "https://example.com/b", "category": "AI & ML"},
    ])
    direct = resolver.resolve("https://example.com/a")
    resolver._pool.shutdown(wait=True)  # let the queued story finish
    resolver.close()

    assert payload["thumbnails"]["123"]["tier"] == 0
    assert payload["thumbnails"]["123"]["source"] == "override"
    assert direct["url"] == "https://cdn.example.com/pinned.jpg"
    assert "999" in payload["pending"]  # untouched stories resolve normally
    # The pinned story was never fetched; only the queued one was.
    assert {url for url, _ in fetcher.calls} == {"https://example.com/b"}


def test_override_can_key_on_url_and_rejects_private_images(tmp_path):
    settings = FakeSettings()
    path = tmp_path / "pins.json"
    path.write_text(
        '{"https://example.com/b": "http://127.0.0.1/secret.png"}',
        encoding="utf-8",
    )
    settings.thumbnail_overrides_file = str(path)
    resolver, _ = make_resolver(head="<html><head></head>", page="<html></html>")
    resolver._overrides_path = str(path)
    value = resolver.resolve("https://example.com/b")
    resolver.close()

    # Not a public image: the pin is ignored and normal tiers run.
    assert value["source"] != "override"
    assert value["tier"] == 4


def test_private_url_is_never_fetched():
    resolver, fetcher = make_resolver(head="<html><head></head>")
    value = resolver.resolve("http://127.0.0.1:8000/internal")
    resolver.close()

    assert value["tier"] == 4
    assert fetcher.calls == []


def test_batch_returns_cached_and_queues_the_rest():
    head = '<html><head><meta property="og:image" content="https://example.com/a.jpg"></head>'
    resolver, _ = make_resolver(head=head)
    resolver.resolve("https://example.com/ready", "AI & ML")

    payload = resolver.batch([
        {"id": "1", "url": "https://example.com/ready", "category": "AI & ML"},
        {"id": "2", "url": "https://example.com/pending", "category": "Dev & Engineering"},
        {"id": "3", "url": "not-a-url", "category": ""},
    ])
    resolver.close()

    assert payload["status"] == "ok"
    assert payload["thumbnails"]["1"]["tier"] == 1
    assert "2" in payload["pending"]
    assert "3" not in payload["thumbnails"] and "3" not in payload["pending"]


@pytest.fixture()
def thumb_client():
    settings = FakeSettings()
    worker = mock.Mock()
    worker.fetcher = StubFetcher(head="<html><head></head>", page="<html></html>")
    resolver = ThumbnailResolver(worker.fetcher, settings)
    test_app = app_module.create_app(settings, start_worker=False)
    test_app.state.worker = worker
    test_app.state.extractor = mock.Mock()
    test_app.state.thumbnails = resolver
    with TestClient(test_app) as tc:
        yield tc, resolver
    resolver.close()


def test_batch_endpoint_contract(thumb_client):
    tc, resolver = thumb_client
    body = {"items": [{"id": "42", "url": "https://example.com/x", "category": "Tech Culture"}]}

    queued = tc.post("/api/thumbnails/batch", json=body).json()
    assert queued["status"] == "ok"
    assert queued["pending"] == ["42"]

    resolver.resolve("https://example.com/x", "Tech Culture")  # background tier run
    hydrated = tc.post("/api/thumbnails/batch", json=body).json()
    assert hydrated["thumbnails"]["42"]["tier"] in (1, 2, 3, 4)
    assert hydrated["pending"] == []


def test_batch_endpoint_validates_payload(thumb_client):
    tc, _ = thumb_client
    assert tc.post("/api/thumbnails/batch", json={}).status_code == 200
    assert tc.post("/api/thumbnails/batch", json={"items": "nope"}).status_code == 422
