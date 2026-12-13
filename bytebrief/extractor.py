"""Article body extraction feeding the AI summary pipeline.

Fetches a public article, strips scripts/styles/nav, and returns clean body
text plus metadata. Generation itself lives in ``bytebrief/summarizer.py``,
which runs the 4-tier failsafe cascade (AI -> AI failover -> extractive ->
publisher preview).

Safety: strict URL validation (SSRF/DNS checks) on the initial URL and every
redirect hop, hard timeouts, and a hard cap on bytes downloaded/parsed.
Results are cached (AI briefs longest, fallbacks briefly so they can upgrade),
and concurrent requests for the same URL collapse into a single extraction.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .fetcher import BlockedURLError, FetchError, SafeFetcher
from .summarizer import SummaryEngine, clean_text
from .url_security import UnsafeURLError, validate_url_for_ssrf

logger = logging.getLogger("bytebrief.extract")

_STRIP_SELECTORS = [
    "script", "style", "nav", "header", "footer", "aside", "form", "noscript",
    "iframe", "svg", "canvas", "button", "template",
]

_PARAGRAPH_MIN_LENGTH = 60
_MAX_PARAGRAPHS = 8
_META_SAMPLE_LIMIT = 400
_MIN_BODY_CHARS = 250  # below this the page counts as a partial (snippet) source


class Extractor:
    def __init__(self, fetcher: SafeFetcher, settings: Any, engine: SummaryEngine | None = None) -> None:
        self._fetcher = fetcher
        self._settings = settings
        self._engine = engine or SummaryEngine(settings)
        self._cache: dict[str, dict[str, Any]] = {}
        self._cache_lock = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def extract(self, url: str, title: str = "") -> dict[str, Any]:
        """Return a brief for this article.

        Never raises: returns ``{"ok": False, "message": ...}`` for URLs that
        may not be fetched, and an always-populated brief otherwise.
        """
        try:
            url = validate_url_for_ssrf(url)
        except UnsafeURLError as exc:
            return {"ok": False, "message": f"URL not allowed: {exc}"}
        if urlparse(url).path.lower().endswith((".pdf", ".zip", ".tar", ".gz", ".exe")):
            return {"ok": False, "message": "That file type is not supported for extraction."}

        cached = self._cache_get(url)
        if cached is not None:
            return cached

        # Collapse concurrent extractions for the same URL into one fetch/AI call.
        with self._lock_for(url):
            cached = self._cache_get(url)
            if cached is not None:
                return cached
            return self._extract_uncached(url, title)

    def _lock_for(self, url: str) -> threading.Lock:
        with self._locks_guard:
            lock = self._locks.get(url)
            if lock is None:
                if len(self._locks) >= 256:
                    self._locks.clear()
                lock = threading.Lock()
                self._locks[url] = lock
            return lock

    def _extract_uncached(self, url: str, title: str) -> dict[str, Any]:
        try:
            response = self._fetcher.get(
                url,
                max_bytes=self._settings.max_extract_bytes,
                timeout=self._settings.fetch_timeout_seconds,
            )
        except BlockedURLError:
            return self._preview(url, title, "Extraction blocked by site policy or URL validation.")
        except FetchError as exc:
            logger.info("Extraction fetch failed: %s", exc)
            detail = str(exc)
            if "blocked" in detail.lower():
                return self._preview(url, title, "Extraction blocked by site policy.")
            if "403" in detail or "429" in detail:
                return self._preview(url, title, "Rate limit reached at the source.")
            return self._preview(url, title, "The article could not be downloaded.")

        if response.status_code >= 400:
            logger.info("Extraction got HTTP %d", response.status_code)
            if response.status_code in (403, 429, 501, 503):
                return self._preview(
                    url,
                    title,
                    f"This site blocks automated extraction (HTTP {response.status_code}).",
                )
            if response.status_code in (404, 410):
                return self._preview(url, title, "The article page no longer exists at that URL.")
            return self._preview(url, title, "The article could not be fetched.")

        try:
            parsed = self._parse(response.text)
        except Exception:
            logger.exception("Article parse failed")
            return self._preview(url, title, "The article could not be parsed.")

        body = parsed["body"]
        brief = self._engine.generate(
            url=url,
            title=title or parsed["title"],
            body=body,
            description=parsed["description"],
            is_partial=len(body) < _MIN_BODY_CHARS,
        )
        logger.info("Brief tier=%s mode=%s body_chars=%d", brief["tier"], brief["mode"], len(body))
        payload = self._format_brief(brief)
        self._cache_put(url, payload, self._ttl_for(brief["mode"]))
        return payload

    def _parse(self, html: str) -> dict[str, Any]:
        soup = BeautifulSoup(html, "lxml")
        for node in soup.select(",".join(_STRIP_SELECTORS)):
            node.decompose()

        meta = soup.find("meta", attrs={"name": "description"}) or soup.find(
            "meta", attrs={"property": "og:description"}
        )
        description = meta["content"].strip()[:_META_SAMPLE_LIMIT] if meta and meta.get("content") else ""

        og_title = soup.find("meta", attrs={"property": "og:title"})
        title = clean_text(og_title["content"])[:300] if og_title and og_title.get("content") else ""

        paragraphs: list[str] = []
        for p in soup.find_all("p"):
            text = p.get_text(" ", strip=True)
            if len(text) >= _PARAGRAPH_MIN_LENGTH:
                paragraphs.append(text[:1000])
                if len(paragraphs) >= _MAX_PARAGRAPHS:
                    break

        return {"description": description, "title": title, "body": "\n\n".join(paragraphs).strip()}

    def _format_brief(self, brief: dict[str, Any], message: str | None = None) -> dict[str, Any]:
        summary = brief["summary"]
        return {
            "ok": True,
            "takeaways": list(brief["takeaways"]),
            "summary": summary,
            "prose": list(brief.get("prose") or ([] if not summary else [summary])),
            "summary_words": len(summary.split()) if summary else 0,
            "source_label": brief["label"],
            "tier_used": brief["tier"],
            "generation_mode": brief["mode"],
            "message": message,
            "extracted_at": int(time.time()),
        }

    def _preview(self, url: str, title: str, message: str) -> dict[str, Any]:
        brief = self._engine.generate(url=url, title=title, body="", description="", is_partial=True)
        payload = self._format_brief(brief, message)
        self._cache_put(url, payload, self._ttl_for(brief["mode"]))
        return payload

    def _ttl_for(self, mode: str) -> float:
        if mode == "ai":
            return float(self._settings.ai_cache_ttl_seconds)
        return float(self._settings.summary_cache_ttl_seconds)

    def _cache_get(self, url: str) -> dict[str, Any] | None:
        with self._cache_lock:
            entry = self._cache.get(url)
        if not entry:
            return None
        if time.monotonic() - entry["_mono"] > entry["_ttl"]:
            with self._cache_lock:
                self._cache.pop(url, None)
            return None
        return {k: v for k, v in entry.items() if not k.startswith("_")}

    def _cache_put(self, url: str, payload: dict[str, Any], ttl: float) -> None:
        with self._cache_lock:
            if len(self._cache) >= 256:
                keys = sorted(self._cache, key=lambda k: self._cache[k]["_mono"])[:128]
                for k in keys:
                    self._cache.pop(k, None)
            stored = dict(payload)
            stored["_mono"] = time.monotonic()
            stored["_ttl"] = ttl
            self._cache[url] = stored
