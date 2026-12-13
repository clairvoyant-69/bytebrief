"""Three-tier ingestion pipeline.

Tier 1: Official Hacker News Firebase JSON API (real scores and comments).
Tier 2: RSS/Atom feeds via feedparser (real timestamps/authors; no fake scores).
Tier 3: BeautifulSoup HTML scraping as a last-resort fallback (real headlines
and canonical links only; no fabricated engagement metrics).

The automatic mode attempts Tier 1 -> Tier 2 -> Tier 3 and returns the first
source that produces a usable batch, reporting which source actually served.
Manual modes do not fabricate data and report the source actually used.
"""
from __future__ import annotations

import calendar
import concurrent.futures
import json
import logging
from typing import Any
from urllib.parse import urljoin

import feedparser
from bs4 import BeautifulSoup

from .fetcher import BlockedURLError, FetchError, SafeFetcher
from .url_security import UnsafeURLError, validate_url_for_ssrf

logger = logging.getLogger("bytebrief.ingest")

HN_TOPSTORIES_URL = "https://hacker-news.firebaseio.com/v0/topstories.json"
HN_ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{item_id}.json"

_JSON_LABEL = "tier1-json"
_RSS_LABEL = "tier2-rss"
_HTML_LABEL = "tier3-html"

TIER_LABELS = {
    _JSON_LABEL: "Tier 1: JSON API",
    _RSS_LABEL: "Tier 2: RSS",
    _HTML_LABEL: "Tier 3: HTML",
}


class IngestError(Exception):
    """Raised when a tier cannot produce stories (safe message)."""


class IngestResult:
    def __init__(self, raw_stories: list[dict], used_method: str, notes: str) -> None:
        self.raw_stories = raw_stories
        self.used_method = used_method
        self.notes = notes


def _tier1_json(
    fetcher: SafeFetcher,
    story_limit: int,
    settings: Any,
) -> list[dict[str, Any]]:
    response = fetcher.get(HN_TOPSTORIES_URL)
    if response.status_code != 200:
        raise IngestError(f"HN JSON API returned HTTP {response.status_code}.")
    try:
        ids = json.loads(response.text)
    except (ValueError, TypeError):
        raise IngestError("HN JSON API returned an invalid payload.") from None
    if not isinstance(ids, list):
        raise IngestError("HN JSON API payload shape was unexpected.")
    ids = [i for i in ids[: story_limit * 2] if str(i).isdigit()]
    if not ids:
        raise IngestError("HN JSON API returned no story ids.")

    def fetch_item(item_id: Any) -> dict[str, Any] | None:
        url = HN_ITEM_URL.format(item_id=int(item_id))
        try:
            resp = fetcher.get(url)
            if resp.status_code != 200:
                return None
            item = json.loads(resp.text)
            if not isinstance(item, dict) or item.get("deleted") or item.get("dead"):
                return None
            if item.get("type") not in ("story", "job") or not item.get("title"):
                return None
            item["id"] = item_id
            return item
        except (FetchError, ValueError, TypeError) as exc:
            logger.debug("Item %s skipped: %s", item_id, exc)
            return None

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=settings.max_workers, thread_name_prefix="hnitem"
    ) as pool:
        stories = [story for story in pool.map(fetch_item, ids) if story]
    if not stories:
        raise IngestError("HN JSON API produced no usable stories.")
    return stories


def _entry_is_http(link: str) -> bool:
    return isinstance(link, str) and link.lower().startswith(("http://", "https://"))


def _tier2_rss(
    fetcher: SafeFetcher,
    feed_urls: list[str],
    custom_feed: str | None = None,
) -> list[dict[str, Any]]:
    candidates: list[str] = []
    if custom_feed:
        try:
            candidates.append(validate_url_for_ssrf(custom_feed))
        except UnsafeURLError:
            raise IngestError("Custom feed URL failed validation.") from None
    candidates.extend(feed_urls)

    stories: list[dict[str, Any]] = []
    for feed_url in candidates:
        try:
            response = fetcher.get(feed_url)
        except (FetchError, BlockedURLError) as exc:
            logger.info("Feed %s unavailable: %s", feed_url, exc)
            continue
        if response.status_code >= 400:
            logger.info("Feed %s returned HTTP %d", feed_url, response.status_code)
            continue
        parsed = feedparser.parse(response.text)
        for entry in parsed.entries:
            if not getattr(entry, "title", None):
                continue
            link = getattr(entry, "link", "") or ""
            published = getattr(entry, "published_parsed", None) or getattr(
                entry, "updated_parsed", None
            )
            story_time = None
            if published is not None:
                try:
                    story_time = int(calendar.timegm(published))
                except (TypeError, ValueError):
                    story_time = None
            entry_id = getattr(entry, "id", None) or getattr(entry, "guid", None) or link
            stories.append(
                {
                    "id": entry_id,
                    "title": entry.title,
                    "url": link if _entry_is_http(link) else "",
                    "by": getattr(entry, "author", None),
                    "score": None,
                    "descendants": None,
                    "time": story_time,
                    "comments_count": None,
                }
            )

    if not stories:
        raise IngestError("No usable RSS entries.")
    return stories


_HTML_SELECTOR_CANDIDATES = [
    "span.titleline > a",
    "a.storylink",
    "a.titlelink",
    "h2 a",
    "h3 a",
]

_HTML_SKIP_URL_FRAGMENTS = ("javascript:", "#", "mailto:")


def _tier3_html(
    fetcher: SafeFetcher,
    source_url: str,
    base_url: str | None = None,
) -> list[dict[str, Any]]:
    try:
        source_url = validate_url_for_ssrf(source_url)
    except UnsafeURLError:
        raise IngestError("HTML source URL failed validation.") from None

    response = fetcher.get(source_url)
    if response.status_code >= 400:
        raise IngestError(f"HTML source returned HTTP {response.status_code}.")
    soup = BeautifulSoup(response.text, "lxml")

    links: list[tuple[str, str]] = []
    for selector in _HTML_SELECTOR_CANDIDATES:
        for anchor in soup.select(selector):
            title = anchor.get_text(" ", strip=True)
            href = anchor.get("href", "")
            if not title or not href or href.lower().startswith(_HTML_SKIP_URL_FRAGMENTS):
                continue
            resolved = urljoin(base_url or response.url or source_url, href).split("#")[0]
            if resolved.lower().startswith(("http://", "https://")):
                links.append((title[:300], resolved))
        if links:
            break

    if not links:
        raise IngestError("No usable headlines found in HTML source.")

    seen_urls: set[str] = set()
    stories: list[dict[str, Any]] = []
    for title, href in links:
        key = href.lower()
        if key in seen_urls:
            continue
        seen_urls.add(key)
        # Keep missing engagement fields as None rather than fabricating zeros.
        stories.append(
            {
                "id": href,
                "title": title,
                "url": href,
                "by": None,
                "score": None,
                "descendants": None,
                "time": None,
            }
        )
    return stories


MODES = ("auto", "json", "rss", "html")


def collect_raw_stories(
    fetcher: SafeFetcher,
    settings: Any,
    mode: str = "auto",
    custom_feed: str | None = None,
) -> IngestResult:
    """Run the ingestion pipeline for ``mode`` (``auto``, ``json``, ``rss``, or ``html``)."""
    mode = (mode or "auto").lower()
    if mode not in MODES:
        raise IngestError("Unsupported ingestion mode.")

    tiers = (
        ("json", _JSON_LABEL, "Tier 1 (JSON API)", lambda: _tier1_json(fetcher, settings.story_limit, settings)),
        ("rss", _RSS_LABEL, "Tier 2 (RSS)", lambda: _tier2_rss(fetcher, settings.rss_feeds, custom_feed)),
        ("html", _HTML_LABEL, "Tier 3 (HTML)", lambda: _tier3_html(fetcher, "https://news.ycombinator.com/")),
    )
    notes: list[str] = []

    for idx, (key, label, title, runner) in enumerate(tiers, start=1):
        if mode != "auto" and mode != key:
            continue
        try:
            stories = runner()
        except (IngestError, FetchError, BlockedURLError) as exc:
            notes.append(f"{label}: {exc}")
            logger.info("Tier %d failed: %s", idx, exc)
            stories = None
        if stories:
            return IngestResult(stories, label, "; ".join(notes))
        if mode == key:
            raise IngestError(f"{title} unavailable and fallback is disabled for manual mode.")

    raise IngestError("All ingestion tiers failed.")
