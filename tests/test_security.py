"""Security tests: SSRF URL validation, redirect handling, oversized bodies."""
from unittest import mock

import pytest

from bytebrief.url_security import (
    UnsafeURLError,
    safe_host_for_log,
    validate_url_for_ssrf,
)


@pytest.mark.parametrize("url", [
    "ftp://example.com/file",
    "file:///etc/passwd",
    "gopher://example.com",
    "javascript:alert(1)",
    "data:text/html,hello",
    "",
    "not a url at all",
    "http://",
])
def test_rejects_unsupported_schemes_and_malformed(url):
    with pytest.raises(UnsafeURLError):
        validate_url_for_ssrf(url)


def test_rejects_embedded_credentials():
    with pytest.raises(UnsafeURLError):
        validate_url_for_ssrf("http://user:pass@example.com/")


def test_accepts_public_https_url():
    assert validate_url_for_ssrf("https://example.com/article") == \
        "https://example.com/article"


@pytest.mark.parametrize("url", [
    "http://localhost/x",
    "http://127.0.0.1/x",
    "http://0.0.0.0/x",
    "http://10.1.2.3/x",
    "http://172.16.0.5/x",
    "http://172.31.255.1/x",
    "http://192.168.1.10/x",
    "http://169.254.169.254/latest/meta-data",
    "http://[::1]/x",
    "http://[fe80::1]/x",
    "http://[fc00::1]/x",
    "http://224.0.0.1/x",
    "http://example.localhost/x",
    "http://machine.internal/x",
    "http://metadata.google.internal/computeMetadata/v1/",
])
def test_blocks_local_and_private_and_metadata(url):
    with pytest.raises(UnsafeURLError):
        validate_url_for_ssrf(url)


def test_blocks_ipv4_mapped_ipv6_loopback():
    with pytest.raises(UnsafeURLError):
        validate_url_for_ssrf("http://[::ffff:127.0.0.1]/x")


def test_dns_resolution_blocks_private_hosts(monkeypatch):
    # Hostname resolving to a private IP must be blocked.
    fake = mock.Mock(return_value=[(2, 1, 6, "", ("192.168.0.9", 0))])
    monkeypatch.setattr("socket.getaddrinfo", fake)
    with pytest.raises(UnsafeURLError):
        validate_url_for_ssrf("https://rebind.example.net/x")


def test_redirect_target_revalidation():
    from bytebrief.url_security import validate_redirect_target
    with pytest.raises(UnsafeURLError):
        validate_redirect_target("http://127.0.0.1/admin")


def _fetcher():
    from bytebrief.config import Settings
    from bytebrief.fetcher import SafeFetcher
    s = Settings()
    s.max_redirect_hops = 3
    s.fetch_timeout_seconds = 1.0
    return SafeFetcher(s)


def test_fetcher_rejects_private_url_before_network():
    f = _fetcher()
    with pytest.raises(Exception) as exc:
        f.get("http://169.254.169.254/latest/meta-data/")
    assert "validation" in str(exc.value).lower() or "blocked" in str(exc.value).lower()


def test_fetcher_blocks_bad_redirect_target():
    from bytebrief.fetcher import BlockedURLError
    f = _fetcher()
    fake_response = mock.Mock()
    fake_response.is_redirect = True
    fake_response.is_permanent_redirect = True
    fake_response.headers = {"Location": "http://127.0.0.1/steal"}
    fake_response.close = mock.Mock()
    with mock.patch.object(f._session, "get", return_value=fake_response):
        with pytest.raises(BlockedURLError):
            f.get("https://example.com/redirector")


def test_fetcher_rejects_oversized_body():
    from bytebrief.fetcher import FetchError
    f = _fetcher()
    fake_response = mock.Mock()
    fake_response.is_redirect = False
    fake_response.is_permanent_redirect = False
    fake_response.status_code = 200
    fake_response.headers = {"Content-Length": "99999999"}
    fake_response.close = mock.Mock()
    with mock.patch.object(f._session, "get", return_value=fake_response):
        with pytest.raises(FetchError) as exc:
            f.get("https://example.com/huge")
    assert "too large" in str(exc.value).lower()


def test_safe_host_logging_never_returns_full_url():
    out = safe_host_for_log("https://sub.example.com/some/private/path?token=abc")
    assert "/" not in out and "token" not in out and "example.com" not in out
    assert out == "sub"
