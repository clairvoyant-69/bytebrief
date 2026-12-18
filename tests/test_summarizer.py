"""Summary pipeline tests: tier order, payload validation, response contract.

No test touches the network or a real AI provider: HTTP is injected and the
only URLs used are public IP literals, which skip DNS resolution.
"""
import json
from types import SimpleNamespace

import pytest

from bytebrief.extractor import Extractor
from bytebrief.fetcher import FetchError
from bytebrief.summarizer import (
    SummaryEngine,
    extractive_brief,
    metadata_brief,
    parse_payload,
)

URL = "https://93.184.216.34/article"

BODY = (
    "Engineers shipped a new compiler backend that halves build times for large "
    "monorepos while keeping binary output identical to the previous release. "
    "The backend relies on incremental caching across module boundaries, which "
    "cuts redundant parsing when only a handful of files changed in a branch. "
    "Benchmarks published with the release show a median build of 41 seconds "
    "where the old toolchain needed 96 seconds on the same repository snapshot. "
    "Migration is opt-in: projects select the backend with a single flag and can "
    "revert without changing their source or lockfiles. "
    "The maintainers caution that plugins built against the old interface need "
    "recompiling before the flag can be enabled in continuous integration."
)

LONG_SUMMARY = (
    "A new compiler backend halves monorepo build times by caching work across "
    "module boundaries, and migration remains opt-in behind a single flag."
)


class FakeSettings:
    """Minimal settings object; every field the pipeline reads is present."""

    ai_enabled = True
    ai_base_url = "https://api.primary/v1"
    ai_api_key = "test-key"
    ai_model = "test-model"
    ai_timeout_seconds = 6.0
    ai_fallback_base_url = ""
    ai_fallback_api_key = ""
    ai_fallback_model = ""
    ai_fallback_timeout_seconds = 8.0
    ai_max_body_chars = 12_000
    ai_min_body_chars = 450
    ai_cache_ttl_seconds = 2_592_000.0
    summary_cache_ttl_seconds = 7_200.0
    max_extract_bytes = 512_000
    fetch_timeout_seconds = 1.0


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


def chat_reply(summary=LONG_SUMMARY, takeaways=None):
    """Build an OpenAI-style chat-completions response body."""
    content = json.dumps({
        "summary": summary,
        "keyTakeaways": takeaways or [
            "Build times fall from 96 to 41 seconds on the benchmark repo",
            "Incremental caching skips parsing for unchanged modules",
            "Migration stays opt-in behind a single compiler flag",
        ],
    })
    return {"choices": [{"message": {"content": content}}]}


def settings_without_ai():
    settings = FakeSettings()
    settings.ai_api_key = ""
    return settings


def test_parse_payload_accepts_fenced_json_and_strips_bullets():
    raw = "```json\n" + json.dumps({
        "summary": LONG_SUMMARY,
        "keyTakeaways": [
            "- first bullet about builds and caches",
            "2) second bullet about the opt-in flag",
            "• third bullet about plugin recompilation",
            "fourth bullet about benchmarks",
            "fifth bullet about migration",
            "sixth bullet should be dropped",
        ],
    }) + "\n```"
    summary, takeaways = parse_payload(raw)
    assert summary == LONG_SUMMARY
    assert len(takeaways) == 5  # capped at MAX_TAKEAWAYS
    assert takeaways[0].startswith("first bullet")
    assert takeaways[1].startswith("second bullet")


def test_parse_payload_rejects_missing_summary():
    with pytest.raises(ValueError):
        parse_payload(json.dumps({"keyTakeaways": ["a bullet long enough"]}))


def test_parse_payload_rejects_too_few_takeaways():
    with pytest.raises(ValueError):
        parse_payload(
            json.dumps({"summary": LONG_SUMMARY, "keyTakeaways": ["only one point here"]})
        )


def test_parse_payload_rejects_non_json():
    with pytest.raises(ValueError):
        parse_payload("I am not JSON at all")


def test_tier_one_used_when_primary_provider_answers():
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        return FakeResponse(payload=chat_reply())

    brief = SummaryEngine(FakeSettings(), post=post).generate(
        url=URL, title="Faster builds", body=BODY
    )
    assert brief["tier"] == 1
    assert brief["mode"] == "ai"
    assert brief["label"] == "ai summary"
    assert len(brief["takeaways"]) == 3
    assert calls == ["https://api.primary/v1/chat/completions"]


def test_fails_over_to_secondary_provider():
    settings = FakeSettings()
    settings.ai_fallback_base_url = "https://api.secondary/v1"
    settings.ai_fallback_api_key = "second-key"
    settings.ai_fallback_model = "second-model"
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        if "primary" in url:
            return FakeResponse(status_code=500, text="upstream boom")
        return FakeResponse(payload=chat_reply())

    brief = SummaryEngine(settings, post=post).generate(url=URL, body=BODY)
    assert brief["tier"] == 2
    assert brief["mode"] == "ai"
    assert calls == [
        "https://api.primary/v1/chat/completions",
        "https://api.secondary/v1/chat/completions",
    ]


def test_malformed_ai_payload_falls_through_to_extractive():
    calls = []

    def post(url, **kwargs):
        calls.append(url)
        return FakeResponse(payload={"choices": [{"message": {"content": "not json"}}]})

    brief = SummaryEngine(FakeSettings(), post=post).generate(url=URL, body=BODY)
    assert brief["tier"] == 3
    assert brief["mode"] == "extractive"
    assert len(calls) == 1  # no configured failover provider


def test_no_provider_configured_uses_extractive_without_http():
    calls = []

    def post(*args, **kwargs):  # pragma: no cover - must never run
        calls.append(args)
        return FakeResponse(payload=chat_reply())

    brief = SummaryEngine(settings_without_ai(), post=post).generate(url=URL, body=BODY)
    assert brief["tier"] == 3
    assert brief["mode"] == "extractive"
    assert brief["takeaways"]
    assert calls == []


def test_short_body_skips_ai_entirely():
    calls = []

    def post(*args, **kwargs):  # pragma: no cover - must never run
        calls.append(args)
        return FakeResponse(payload=chat_reply())

    brief = SummaryEngine(FakeSettings(), post=post).generate(
        url=URL, body="A very short teaser sentence that is under the AI gate length."
    )
    assert brief["tier"] == 3
    assert calls == []


def test_empty_article_yields_publisher_preview():
    brief = SummaryEngine(FakeSettings()).generate(url=URL, title="Some story")
    assert brief["tier"] == 4
    assert brief["mode"] == "metadata"
    assert any("Source domain" in point for point in brief["takeaways"])


def test_extractive_brief_covers_the_whole_article():
    brief = extractive_brief(BODY)
    summary, takeaways = brief["summary"], brief["takeaways"]
    assert summary.startswith("Engineers shipped")
    # Four sentences drawn from different slices of the piece, not one lead pair.
    assert summary.count(".") >= 3
    # A sentence from the closing part of the article made it in, not just the lead.
    assert "Benchmarks" in summary or "maintainers" in summary
    assert 3 <= len(takeaways) <= 4
    assert len({t.lower()[:40] for t in takeaways}) == len(takeaways)
    # The summary is offered as several points, one per slice of the article.
    assert 3 <= len(brief["points"]) <= 4
    assert " ".join(brief["points"]).startswith("Engineers shipped")


def test_metadata_brief_is_never_empty():
    brief = metadata_brief(url="https://www.example.com/x", title="Headline", description="")
    assert brief["summary"]
    assert "Source domain: example.com" in brief["takeaways"]


HTML = """
<html><head>
  <meta name="description" content="Short teaser about a compiler release.">
  <meta property="og:title" content="Faster builds">
</head><body>
  <nav>menu menu</nav>
  <p>Engineers shipped a new compiler backend that halves build times for large
     monorepos while keeping the binary output identical to the last release.</p>
  <p>The backend relies on incremental caching across module boundaries, cutting
     redundant parsing when only a handful of files changed on a branch.</p>
  <p>Benchmarks published with the release show a median build of 41 seconds
     where the old toolchain needed 96 seconds on the same repository snapshot.</p>
  <p>Migration is opt-in: projects select the backend with a single flag and can
     revert without touching their source or lockfiles.</p>
</body></html>
"""


class FakeFetcher:
    def __init__(self, html=HTML, status_code=200):
        self.calls = 0
        self._html = html
        self._status = status_code

    def get(self, url, max_bytes=0, timeout=0):
        self.calls += 1
        return SimpleNamespace(status_code=self._status, text=self._html)


class BlockedFetcher:
    def get(self, url, max_bytes=0, timeout=0):
        raise FetchError("Extraction blocked by site policy.")


def test_extractor_returns_frontend_contract_and_caches():
    fetcher = FakeFetcher()
    extractor = Extractor(fetcher, settings_without_ai())
    first = extractor.extract(URL, "Faster builds")
    assert first["ok"] is True
    for key in ("takeaways", "summary", "prose", "summary_words",
                "source_label", "generation_mode", "tier_used"):
        assert key in first
    assert first["prose"]
    assert all(isinstance(p, str) and p.strip() for p in first["prose"])
    assert first["summary_words"] == len(first["summary"].split())
    assert first["generation_mode"] in ("ai", "extractive")
    second = extractor.extract(URL, "Faster builds")
    assert second == first
    assert fetcher.calls == 1  # served from cache, no second fetch


def test_extractor_blocked_fetch_still_fills_the_panel():
    extractor = Extractor(BlockedFetcher(), settings_without_ai())
    result = extractor.extract(URL, "Blocked story")
    assert result["ok"] is True
    assert result["generation_mode"] == "metadata"
    assert result["tier_used"] == 4
    assert result["summary"]
    assert result["takeaways"]
    assert result["message"]
