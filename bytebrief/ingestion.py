"""Where stories come from, in order of preference:

1. The Hacker News Firebase API (real scores and comment counts)
2. RSS/Atom feeds (no scores, so those fields stay None)
3. Scraping the HN front page (headlines and links only)

Auto mode falls through the tiers until one produces stories; a manual
mode runs just that tier. Missing metrics are never made up.
"""
from __future__ import annotations

import calendar
import concurrent.futures
import json
import logging
from dataclasses import dataclass
from functools import partial
from typing import Any
from urllib.parse import urljoin

import feedparser
from bs4 import BeautifulSoup

from .fetcher import FetchError, SafeFetcher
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


@dataclass
class IngestResult:
    raw_stories: list[dict]
    used_method: str
    notes: str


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


def _fetch_feed(fetcher: SafeFetcher, feed_url: str) -> list[dict[str, Any]]:
    try:
        response = fetcher.get(feed_url)
    except FetchError as exc:
        logger.info("Feed %s unavailable: %s", feed_url, exc)
        return []
    if response.status_code >= 400:
        logger.info("Feed %s returned HTTP %d", feed_url, response.status_code)
        return []

    stories = []
    for entry in feedparser.parse(response.text).entries:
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
                pass
        stories.append(
            {
                "id": getattr(entry, "id", None) or getattr(entry, "guid", None) or link,
                "title": entry.title,
                "url": link if _entry_is_http(link) else "",
                "by": getattr(entry, "author", None),
                "score": None,
                "descendants": None,
                "time": story_time,
                "comments_count": None,
            }
        )
    return stories


def _tier2_rss(
    fetcher: SafeFetcher,
    feed_urls: list[str],
    custom_feed: str | None = None,
    max_workers: int = 4,
) -> list[dict[str, Any]]:
    candidates: list[str] = []
    if custom_feed:
        try:
            candidates.append(validate_url_for_ssrf(custom_feed))
        except UnsafeURLError:
            raise IngestError("Custom feed URL failed validation.") from None
    candidates.extend(feed_urls)

    # Feeds are independent; fetch them together but keep their order.
    with concurrent.futures.ThreadPoolExecutor(
        max_workers=min(max_workers, len(candidates)) or 1,
        thread_name_prefix="rssfeed",
    ) as pool:
        per_feed = pool.map(partial(_fetch_feed, fetcher), candidates)
    stories = [story for feed_stories in per_feed for story in feed_stories]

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
    """Run one tier (manual mode) or fall through them in order (auto)."""
    mode = (mode or "auto").lower()
    if mode not in MODES:
        raise IngestError("Unsupported ingestion mode.")

    tiers = [
        ("json", _JSON_LABEL, "Tier 1 (JSON API)",
         partial(_tier1_json, fetcher, settings.story_limit, settings)),
        ("rss", _RSS_LABEL, "Tier 2 (RSS)",
         partial(_tier2_rss, fetcher, settings.rss_feeds, custom_feed,
                 settings.max_workers)),
        ("html", _HTML_LABEL, "Tier 3 (HTML)",
         partial(_tier3_html, fetcher, "https://news.ycombinator.com/")),
    ]
    notes: list[str] = []
    for key, label, title, run_tier in tiers:
        if mode not in ("auto", key):
            continue
        try:
            stories = run_tier()
        except (IngestError, FetchError) as exc:
            notes.append(f"{label}: {exc}")
            logger.info("%s failed: %s", title, exc)
            stories = None
        if stories:
            return IngestResult(stories, label, "; ".join(notes))
        if mode == key:
            raise IngestError(
                f"{title} unavailable and fallback is disabled for manual mode."
            )

    raise IngestError("All ingestion tiers failed.")
