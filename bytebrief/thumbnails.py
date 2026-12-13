"""Tiered, failsafe article thumbnail resolution.

The upstream news API carries no image URLs, so thumbnails are resolved here in
strict tier order, returning as soon as one valid, reachable image is found:

  Tier 1  <head> meta: ``og:image``, ``og:image:secure_url``, ``twitter:image``.
          The request is streamed and aborted as soon as ``</head>`` arrives, so
          article bodies and scripts are never downloaded.
  Tier 2  Structured data (JSON-LD ``Article``/``NewsArticle`` ``image``) and,
          failing that, the first large in-article ``<img>``.
  Tier 3  The publisher's own RSS/Atom feed declared by the article page
          (``media:content``, ``media:thumbnail``, image enclosures), or an
          optional link-preview API configured through the environment.
  Tier 4  A deterministic branded fallback descriptor (publisher favicon,
          domain/category-derived hue, publisher name, category). The frontend
          draws its own editorial art from this, so a card never shows a
          broken-image icon.

Design notes
------------
* Non-blocking: :meth:`ThumbnailResolver.batch` never scrapes. It returns what is
  cached and queues the rest on a small thread pool; the client polls again.
* Two-way cache: resolved URLs for 7 days, failures for 6 hours, keyed by a
  normalized hash of the article URL, bounded in size.
* SSRF: every article URL goes through :func:`validate_url_for_ssrf`, and every
  image URL is rejected if it is not public http(s). All fetching goes through
  :class:`SafeFetcher` (bounded timeouts, byte caps, revalidated redirects).
* No new dependencies: ``requests``/``feedparser``/``beautifulsoup4`` are
  already part of the project.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Iterable
from urllib.parse import quote, urljoin, urlparse

import feedparser
from bs4 import BeautifulSoup

from .fetcher import BlockedURLError, FetchError, FetchResponse, SafeFetcher
from .url_security import UnsafeURLError, validate_url_for_ssrf

logger = logging.getLogger("bytebrief.thumbnails")

# A realistic browser identity: many publishers serve og:image only to browsers.
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_HEADERS = {
    "User-Agent": _BROWSER_UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_ARTICLE_TYPES = {
    "article", "newsarticle", "blogposting", "reportagenewsarticle",
    "analysisnewsarticle", "techarticle", "posting",
}

# Known tracking pixels / spacers that would otherwise win an og:image slot.
_PIXEL_HINTS = (
    "1x1.", "pixel.gif", "pixel.png", "spacer.gif", "blank.gif",
    "transparent.gif", "transparent.png", "tracker.gif", "/beacon",
    "doubleclick.net", "facebook.com/tr",
)
# Filenames that never make a useful hero image.
_WEAK_NAME_HINTS = (
    "avatar", "icon-", "favicon", "sprite", "emoji", "placeholder",
    "spinner", "badge-", "logo-default",
)

_MAX_IMAGE_URL_LENGTH = 2048
_CACHE_LIMIT = 800


def _overrides_path(settings: Any) -> str | None:
    configured = str(getattr(settings, "thumbnail_overrides_file", "") or "").strip()
    if not configured:
        return None
    if os.path.isabs(configured):
        return configured
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(root, configured)


def _parse_overrides(raw: Any) -> dict[str, str]:
    mapping: dict[str, str] = {}
    if not isinstance(raw, dict):
        return mapping
    for key, value in raw.items():
        image = value.get("url") if isinstance(value, dict) else value
        if isinstance(key, str) and isinstance(image, str) and image.strip():
            mapping[key.strip()] = image.strip()
    return mapping


def _normalize_key(url: str) -> str:
    try:
        parsed = urlparse((url or "").strip())
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    norm = f"{parsed.scheme.lower()}://{parsed.hostname.lower()}{parsed.path or '/'}"
    if parsed.query:
        norm += "?" + parsed.query
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def _has_hint(text: str, hints: tuple[str, ...]) -> bool:
    low = text.lower()
    return any(hint in low for hint in hints)


def _abs_image(raw: Any, base: str) -> str | None:
    """Normalize a candidate to an absolute, public http(s) image URL."""
    if not isinstance(raw, str):
        return None
    raw = raw.strip().strip("\"'")
    if not raw or len(raw) > _MAX_IMAGE_URL_LENGTH:
        return None
    if raw.lower().startswith(("data:", "blob:", "javascript:")):
        return None
    if raw.startswith("//"):
        raw = "https:" + raw
    try:
        absolute = urljoin(base or "", raw)
        parsed = urlparse(absolute)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    path = (parsed.path or "").lower()
    if path.endswith(".svg") or _has_hint(absolute, _PIXEL_HINTS):
        return None
    # Reject site favicons so Tier 4 renders branded art instead.
    if path.endswith(("favicon.ico", "favicon.png", "favicon.svg")):
        return None
    try:
        validate_url_for_ssrf(absolute, resolve_dns=False)
    except UnsafeURLError:
        return None
    return absolute


def _walk_json(node: Any) -> Iterable[dict]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk_json(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk_json(value)


def _first_image(value: Any, base: str) -> str | None:
    if isinstance(value, str):
        return _abs_image(value, base)
    if isinstance(value, list):
        for item in value:
            found = _first_image(item, base)
            if found:
                return found
        return None
    if isinstance(value, dict):
        for key in ("url", "contentUrl", "thumbnailUrl", "@id"):
            found = _first_image(value.get(key), base)
            if found:
                return found
    return None


def _srcset_best(srcset: str) -> str | None:
    best, best_width = None, -1
    for part in (srcset or "").split(","):
        bits = part.strip().split()
        if not bits:
            continue
        width = 0
        if len(bits) > 1 and bits[1].endswith("w"):
            try:
                width = int(bits[1][:-1])
            except ValueError:
                width = 0
        if width >= best_width:
            best, best_width = bits[0], width
    return best


def _img_from_tag(img, base: str) -> str | None:
    src = img.get("src") or img.get("data-src") or img.get("data-lazy-src") or img.get("data-original")
    if not src and img.get("srcset"):
        src = _srcset_best(img.get("srcset"))
    if not src:
        return None

    dims = [
        int(val)
        for attr in ("width", "height")
        if (val := str(img.get(attr) or "").strip()).isdigit()
    ]
    if dims and max(dims) < 300:
        return None

    candidate = _abs_image(src, base)
    if not candidate:
        return None
    hints = " ".join(str(img.get(attr) or "") for attr in ("class", "alt", "id"))
    if _has_hint(hints, _WEAK_NAME_HINTS) or _has_hint(urlparse(candidate).path, _WEAK_NAME_HINTS):
        return None
    return candidate


def _same_article(candidate: str, article: str) -> bool:
    if not candidate:
        return False
    parsed_cand, parsed_art = urlparse(candidate), urlparse(article)
    if (parsed_cand.hostname or "").lower().removeprefix("www.") != (
        parsed_art.hostname or ""
    ).lower().removeprefix("www."):
        return False
    path_a = (parsed_cand.path or "/").rstrip("/")
    path_b = (parsed_art.path or "/").rstrip("/")
    if path_a == path_b:
        return True
    if len(path_a) < 8:
        return False
    return path_b.startswith(path_a) or path_a.startswith(path_b)


def _entry_image(entry: dict, base: str) -> str | None:
    for key in ("media_content", "media_thumbnail"):
        for media in entry.get(key) or []:
            found = _abs_image((media or {}).get("url"), base)
            if found:
                return found
    for enclosure in entry.get("enclosures") or []:
        if "image" in str(enclosure.get("type") or "").lower():
            found = _abs_image(enclosure.get("href") or enclosure.get("url"), base)
            if found:
                return found
    summary = entry.get("summary") or entry.get("description") or ""
    if summary:
        soup = BeautifulSoup(summary, "lxml")
        for img in soup.find_all("img"):
            found = _img_from_tag(img, base)
            if found:
                return found
    return None


def _from_head(html: str, base: str) -> str | None:
    soup = BeautifulSoup(html, "lxml")
    found: dict[str, str] = {}
    for meta in soup.find_all("meta"):
        key = str(meta.get("property") or meta.get("name") or meta.get("itemprop") or "").strip().lower()
        if not key or key in found:
            continue
        candidate = _abs_image(meta.get("content"), base)
        if candidate:
            found[key] = candidate
    for key in (
        "og:image:secure_url", "og:image", "og:image:url",
        "twitter:image", "twitter:image:src", "image",
    ):
        if key in found:
            return found[key]
    link = soup.find("link", attrs={"rel": "image_src"})
    if link and link.get("href"):
        return _abs_image(link.get("href"), base)
    return None


def _from_structured(html: str, base: str) -> tuple[str | None, str | None]:
    soup = BeautifulSoup(html, "lxml")
    for script in soup.find_all("script"):
        if "ld+json" not in str(script.get("type") or "").lower():
            continue
        try:
            payload = json.loads(script.string or script.get_text() or "")
        except (ValueError, TypeError):
            continue
        for node in _walk_json(payload):
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            if not any(str(t).lower() in _ARTICLE_TYPES for t in types if t):
                continue
            candidate = _first_image(node.get("image"), base) or _first_image(
                node.get("thumbnailUrl"), base
            )
            if candidate:
                return candidate, "jsonld"

    for scope in ("article", "main"):
        for container in soup.find_all(scope):
            for img in container.find_all("img"):
                candidate = _img_from_tag(img, base)
                if candidate:
                    return candidate, "hero"
    return None, None


class ThumbnailResolver:
    """Resolve, cache and serve article thumbnails without blocking the feed."""

    def __init__(self, fetcher: SafeFetcher, settings: Any) -> None:
        self._fetcher = fetcher
        self._settings = settings
        self._lock = threading.Lock()
        self._cache: dict[str, dict[str, Any]] = {}
        self._inflight: set[str] = set()
        self._preview_times: list[float] = []
        self._closed = False
        self._overrides_path = _overrides_path(settings)
        self._overrides: dict[str, str] = {}
        self._overrides_mtime: float | None = None
        self._overrides_checked = 0.0
        self._inline_overrides = _parse_overrides(
            getattr(settings, "thumbnail_overrides_inline", None)
        )
        self._pool = ThreadPoolExecutor(
            max_workers=int(getattr(settings, "thumbnail_concurrency", 4)),
            thread_name_prefix="bytebrief-thumbs",
        )

    def batch(self, items: Iterable[dict]) -> dict[str, Any]:
        """Return cached thumbnails immediately and queue missing ones in the background."""
        limit = int(getattr(self._settings, "thumbnail_max_batch", 12))
        thumbnails: dict[str, dict] = {}
        pending: list[str] = []
        for story in list(items)[:limit]:
            story_id = str(story.get("id") or "").strip()[:64]
            url = str(story.get("url") or "").strip()
            cache_key = _normalize_key(url)
            if not story_id or not cache_key:
                continue
            category = str(story.get("category") or "")[:64]
            override, pin = self._override_for(story_id, url)
            if override:
                value = self._value(override, 0, "override", url, category)
                self._store(cache_key, value, positive=True, pin=pin)
                thumbnails[story_id] = value
                continue
            cached = self._cached(cache_key)
            if cached is not None and not self._pin_still_valid(cache_key):
                self._drop(cache_key)
                cached = None
            if cached is not None:
                thumbnails[story_id] = cached
                continue
            pending.append(story_id)
            self._enqueue(url, category)
        return {
            "status": "ok",
            "thumbnails": thumbnails,
            "pending": pending,
            "generated_at": int(time.time()),
        }

    def resolve(self, url: str, category: str = "") -> dict[str, Any]:
        """Cache-first thumbnail resolution for one article."""
        key = _normalize_key(url)
        if not key:
            return self._fallback_payload(url, category)
        override, pin = self._override_for("", url)
        if override:
            value = self._value(override, 0, "override", url, category)
            self._store(key, value, positive=True, pin=pin)
            return value
        cached = self._cached(key)
        if cached is not None and not self._pin_still_valid(key):
            self._drop(key)
            cached = None
        if cached is not None:
            return cached
        value = self._resolve_uncached(url, category)
        self._store(key, value, positive=value.get("url") is not None)
        return value

    def close(self) -> None:
        self._closed = True
        self._pool.shutdown(wait=False)

    def _enqueue(self, url: str, category: str) -> None:
        key = _normalize_key(url)
        with self._lock:
            if self._closed or key in self._inflight or key in self._cache:
                return
            self._inflight.add(key)
        try:
            self._pool.submit(self._run, key, url, category)
        except RuntimeError:
            with self._lock:
                self._inflight.discard(key)

    def _run(self, key: str, url: str, category: str) -> None:
        try:
            self.resolve(url, category)
        except Exception:
            logger.debug("Thumbnail resolution failed", exc_info=True)
            self._store(key, self._fallback_payload(url, category), positive=False)
        finally:
            with self._lock:
                self._inflight.discard(key)

    def _resolve_uncached(self, url: str, category: str) -> dict[str, Any]:
        try:
            safe_url = validate_url_for_ssrf(url)
        except UnsafeURLError:
            return self._fallback_payload(url, category)

        head = self._fetch(safe_url, head_only=True)
        if head is not None:
            image = _from_head(head.text, head.url)
            if image:
                return self._value(image, 1, "og", url, category)

        page = self._fetch(safe_url, head_only=False)
        if page is not None:
            image, source = _from_structured(page.text, page.url)
            if image:
                return self._value(image, 2, source or "structured", url, category)

        feed_source = head.text if head is not None else (page.text if page is not None else None)
        if feed_source:
            image = self._from_feed(feed_source, safe_url)
            if image:
                return self._value(image, 3, "rss", url, category)

        image = self._from_preview(safe_url)
        if image:
            return self._value(image, 3, "preview", url, category)

        return self._fallback_payload(url, category)

    def _fetch(self, url: str, *, head_only: bool) -> FetchResponse | None:
        timeout = float(getattr(self._settings, "thumbnail_timeout_seconds", 3.5))
        max_bytes = (
            int(getattr(self._settings, "thumbnail_head_bytes", 262_144))
            if head_only
            else int(getattr(self._settings, "max_extract_bytes", 512_000))
        )
        try:
            response = self._fetcher.get(
                url,
                max_bytes=max_bytes,
                timeout=timeout,
                headers=_HEADERS,
                head_only=head_only,
            )
        except (BlockedURLError, FetchError):
            return None
        except Exception:
            logger.debug("Thumbnail fetch failed", exc_info=True)
            return None
        return None if response.status_code >= 400 else response

    def _from_feed(self, html: str, article_url: str) -> str | None:
        soup = BeautifulSoup(html, "lxml")
        feeds: list[str] = []
        for link in soup.find_all("link"):
            rel = " ".join(link.get("rel") or []).lower()
            kind = str(link.get("type") or "").lower()
            if "alternate" not in rel or ("rss" not in kind and "atom" not in kind):
                continue
            href = link.get("href")
            if href and (candidate := _abs_image(href, article_url)):
                feeds.append(candidate)
        if not feeds:
            return None

        max_bytes = int(getattr(self._settings, "max_extract_bytes", 512_000))
        timeout = float(getattr(self._settings, "thumbnail_timeout_seconds", 3.5))
        for feed_url in feeds[:2]:
            try:
                response = self._fetcher.get(
                    feed_url, max_bytes=max_bytes, timeout=timeout, headers=_HEADERS
                )
            except Exception:
                continue
            if response.status_code >= 400:
                continue
            parsed = feedparser.parse(response.text)
            for entry in (parsed.entries or [])[:40]:
                if not _same_article(str(entry.get("link") or ""), article_url):
                    continue
                if image := _entry_image(entry, article_url):
                    return image
        return None

    def _from_preview(self, url: str) -> str | None:
        template = getattr(self._settings, "thumbnail_preview_api", None)
        if not template or "{url}" not in template or not self._preview_allowed():
            return None

        endpoint = template.replace("{url}", quote(url, safe=""))
        headers = {**_HEADERS, "Accept": "application/json"}
        if api_key := getattr(self._settings, "thumbnail_preview_api_key", None):
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            response = self._fetcher.get(
                endpoint,
                max_bytes=131_072,
                timeout=float(getattr(self._settings, "thumbnail_timeout_seconds", 3.5)),
                headers=headers,
            )
        except Exception:
            return None
        if response.status_code >= 400:
            return None
        try:
            payload = json.loads(response.text)
        except ValueError:
            return None
        nested = payload.get("data") or {}
        for candidate in (nested.get("image"), payload.get("image"), nested.get("logo")):
            if found := _first_image(candidate, url):
                return found
        return None

    def _preview_allowed(self) -> bool:
        budget = int(getattr(self._settings, "thumbnail_preview_per_minute", 6))
        now = time.monotonic()
        with self._lock:
            self._preview_times = [t for t in self._preview_times if now - t < 60.0]
            if len(self._preview_times) >= budget:
                return False
            self._preview_times.append(now)
            return True

    def _load_overrides(self) -> None:
        now = time.monotonic()
        if now - self._overrides_checked < 1.0:
            return
        self._overrides_checked = now
        path = self._overrides_path
        if not path:
            return
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            if self._overrides:
                self._overrides = {}
                self._overrides_mtime = None
            return
        if mtime == self._overrides_mtime:
            return
        try:
            with open(path, encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, ValueError):
            logger.warning("Thumbnail override file is unreadable or invalid JSON")
            return
        self._overrides = _parse_overrides(raw)
        self._overrides_mtime = mtime
        logger.info("Loaded %d thumbnail override(s)", len(self._overrides))

    def _override_for(self, story_id: str, url: str) -> tuple[str | None, str | None]:
        self._load_overrides()
        wanted = [story_id, url, _normalize_key(url)]
        for source in (self._inline_overrides, self._overrides):
            for key in wanted:
                if not key or not (raw := source.get(str(key))):
                    continue
                if image := _abs_image(raw, url):
                    return image, str(key)
                logger.info("Ignored non-public thumbnail override for %s", str(key)[:12])
        return None, None

    def _pin_still_valid(self, cache_key: str) -> bool:
        with self._lock:
            entry = self._cache.get(cache_key)
        pin = (entry or {}).get("_pin")
        if not pin:
            return True
        self._load_overrides()
        return pin in self._overrides or pin in self._inline_overrides

    def _value(self, image: str, tier: int, source: str, url: str, category: str) -> dict[str, Any]:
        return {
            "url": self._maybe_proxy(image),
            "tier": tier,
            "source": source,
            "fallback": self._fallback_descriptor(url, category),
            "resolved_at": int(time.time()),
        }

    def _fallback_payload(self, url: str, category: str, *, reason: str = "") -> dict[str, Any]:
        payload = {
            "url": None,
            "tier": 4,
            "source": "fallback",
            "fallback": self._fallback_descriptor(url, category),
            "resolved_at": int(time.time()),
        }
        if reason:
            payload["reason"] = reason
        return payload

    def _fallback_descriptor(self, url: str, category: str) -> dict[str, Any]:
        try:
            host = (urlparse(url).hostname or "").lower()
        except ValueError:
            host = ""
        publisher = host.removeprefix("www.")
        seed = f"{publisher}|{category}".encode("utf-8")
        return {
            "favicon": (
                f"https://www.google.com/s2/favicons?sz=64&domain={quote(publisher)}"
                if publisher
                else None
            ),
            "hue": int(hashlib.sha256(seed).hexdigest(), 16) % 360,
            "publisher": publisher or None,
            "category": (category or "")[:40] or None,
        }

    def _maybe_proxy(self, image: str) -> str:
        template = getattr(self._settings, "thumbnail_proxy_template", None)
        if not template or "{url}" not in template:
            return image
        return template.replace("{url}", quote(image, safe=""))

    def _cached(self, key: str) -> dict[str, Any] | None:
        if not key:
            return None
        with self._lock:
            entry = self._cache.get(key)
        if entry is None:
            return None
        if entry["expires"] <= time.monotonic():
            with self._lock:
                self._cache.pop(key, None)
            return None
        return {k: v for k, v in entry.items() if not k.startswith("_")}

    def _drop(self, key: str) -> None:
        with self._lock:
            self._cache.pop(key, None)

    def _store(
        self, key: str, value: dict[str, Any], *, positive: bool, pin: str | None = None
    ) -> None:
        if not key:
            return
        ttl = float(
            getattr(self._settings, "thumbnail_cache_ttl_seconds", 604_800.0)
            if positive
            else getattr(self._settings, "thumbnail_negative_ttl_seconds", 21_600.0)
        )
        now = time.monotonic()
        with self._lock:
            if len(self._cache) >= _CACHE_LIMIT:
                expired = [k for k, v in self._cache.items() if v["expires"] <= now]
                for k in expired[: _CACHE_LIMIT // 2]:
                    self._cache.pop(k, None)
                if len(self._cache) >= _CACHE_LIMIT:
                    oldest = sorted(self._cache, key=lambda k: self._cache[k]["expires"])
                    for k in oldest[: _CACHE_LIMIT // 4]:
                        self._cache.pop(k, None)
            self._cache[key] = {"expires": now + max(ttl, 1.0), **value, "_pin": pin}
