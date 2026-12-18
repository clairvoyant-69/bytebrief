"""HTTP fetching with the guardrails every tier needs: SSRF validation on
the URL and each redirect hop, hard timeouts, and a cap on body size."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter

from .config import Settings
from .url_security import (
    UnsafeURLError,
    safe_host_for_log,
    validate_redirect_target,
    validate_url_for_ssrf,
)

logger = logging.getLogger("bytebrief.fetcher")

_USER_AGENT = "ByteBrief/1.0 (+news aggregator; personal project)"
_MAX_BODY_BYTES = 2_000_000  # feeds and metadata; extraction asks for less
_HEAD_END_RE = re.compile(rb"</head\s*>", re.IGNORECASE)


class FetchError(Exception):
    """Safe, client-facing fetch failure (no internal details)."""


class BlockedURLError(FetchError):
    """URL rejected by SSRF validation."""


@dataclass(slots=True)
class FetchResponse:
    status_code: int
    text: str
    url: str
    headers: dict


class SafeFetcher:
    """One shared session (connection pooling) behind SSRF checks and caps.

    Ingestion, extraction and thumbnails all fetch through the same instance
    from their own threads, so the pool is sized for all of them together.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": _USER_AGENT, "Accept-Language": "en"})
        pool_size = (
            getattr(settings, "max_workers", 8)
            + getattr(settings, "thumbnail_concurrency", 4)
            + 4
        )
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=pool_size)
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)

    def get(
        self,
        url: str,
        *,
        max_bytes: int = _MAX_BODY_BYTES,
        timeout: float | None = None,
        allow_redirects: bool = True,
        headers: dict[str, str] | None = None,
        raise_for_status: bool = False,
        head_only: bool = False,
    ) -> FetchResponse:
        """GET a public URL with SSRF validation and bounded reads.

        With ``head_only=True`` the stream aborts once ``</head>`` arrives so
        article bodies and scripts are never downloaded.
        """
        if timeout is None:
            timeout = self._settings.fetch_timeout_seconds
        try:
            current = validate_url_for_ssrf(url)
        except UnsafeURLError as exc:
            logger.info("URL rejected: %s", exc)
            raise BlockedURLError(f"URL validation failed: {exc}") from None

        for _ in range(self._settings.max_redirect_hops + 1):
            try:
                response = self._session.get(
                    current,
                    timeout=(min(timeout / 2.0, 5.0), timeout),
                    allow_redirects=False,
                    headers=headers,
                    stream=True,
                )
            except requests.RequestException as exc:
                logger.info("Upstream request failed: %s", type(exc).__name__)
                raise FetchError("The upstream request failed.") from None
            if response.is_redirect or response.is_permanent_redirect:
                if not allow_redirects:
                    break
                location = response.headers.get("Location", "")
                if not location:
                    break
                next_url = urljoin(current, location)
                try:
                    current = validate_redirect_target(next_url)
                except UnsafeURLError as exc:
                    logger.info("Redirect target rejected for %s", safe_host_for_log(current))
                    raise BlockedURLError(f"Redirect blocked: {exc}") from None
                finally:
                    response.close()
                continue
            break
        else:
            raise FetchError("Too many redirects.")

        return self._materialize(
            response, max_bytes, raise_for_status, current, head_only=head_only
        )

    def get_head(
        self,
        url: str,
        *,
        max_bytes: int = 262_144,
        timeout: float | None = None,
        headers: dict[str, str] | None = None,
    ) -> FetchResponse:
        """Fetch only the document head (aborts at ``</head>``)."""
        return self.get(
            url,
            max_bytes=max_bytes,
            timeout=timeout,
            headers=headers,
            head_only=True,
        )

    def _materialize(
        self,
        response: requests.Response,
        max_bytes: int,
        raise_for_status: bool,
        final_url: str,
        *,
        head_only: bool = False,
    ) -> FetchResponse:
        # Longest possible match is "</head >"; keep that much tail overlap
        # so a tag split across chunks is still spotted.
        overlap = len(b"</head >") - 1
        try:
            content_length = response.headers.get("Content-Length")
            if (
                not head_only
                and content_length
                and content_length.isdigit()
                and int(content_length) > max_bytes
            ):
                raise FetchError("Response too large.")
            chunks: list[bytes] = []
            received = 0
            tail = b""
            for chunk in response.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                chunks.append(chunk)
                received += len(chunk)
                if head_only:
                    if _HEAD_END_RE.search(tail + chunk):
                        break
                    tail = chunk[-overlap:]
                if received > max_bytes:
                    if head_only:
                        break  # head never closed: keep what we streamed
                    raise FetchError("Response too large.")
            body = b"".join(chunks)
        finally:
            response.close()

        text = body.decode(response.encoding or "utf-8", errors="replace")
        if raise_for_status and response.status_code >= 400:
            raise FetchError(f"Upstream returned HTTP {response.status_code}.")
        return FetchResponse(response.status_code, text, final_url, dict(response.headers))

