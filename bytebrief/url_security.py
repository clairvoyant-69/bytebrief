"""SSRF guard for outbound fetches.

Only public http(s) destinations pass: hostnames are resolved and every
returned address is checked against the private/reserved ranges below.
Callers must revalidate each redirect hop (SafeFetcher does).
"""
from __future__ import annotations

import ipaddress
import logging
import socket
from urllib.parse import urlparse

logger = logging.getLogger("bytebrief.url_security")


class UnsafeURLError(ValueError):
    """Raised when a URL fails SSRF validation."""


_METADATA_HOST_LOOKALIKES = {
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
    "instance-data.ec2.internal",
    "metadata.azure.internal",
    "metadata.oraclecloud.com",
}

_BLOCKED_HOSTNAMES = {"localhost"}
_LOCAL_SUFFIXES = (".localhost", ".local", ".internal", ".home", ".lan", ".localdomain")

_BLOCKED_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.88.99.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),   # multicast
    ipaddress.ip_network("240.0.0.0/4"),   # reserved
    ipaddress.ip_network("255.255.255.255/32"),
    ipaddress.ip_network("::/128"),        # unspecified
    ipaddress.ip_network("::1/128"),       # loopback
    ipaddress.ip_network("::ffff:0:0/96"),  # IPv4-mapped (checked after unpack)
    ipaddress.ip_network("fc00::/7"),      # unique local
    ipaddress.ip_network("fe80::/10"),     # link-local
    ipaddress.ip_network("ff00::/8"),      # multicast
)
# Split by family so each check only walks the networks that can match.
_BLOCKED_V4 = tuple(n for n in _BLOCKED_NETWORKS if n.version == 4)
_BLOCKED_V6 = tuple(n for n in _BLOCKED_NETWORKS if n.version == 6)


def _ip_is_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # Unpack IPv4-mapped IPv6 addresses so ::ffff:169.254.169.254 is caught.
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    networks = _BLOCKED_V4 if ip.version == 4 else _BLOCKED_V6
    if any(ip in network for network in networks):
        return True
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def _hostname_is_blocked(hostname: str) -> bool:
    host = hostname.strip().lower().rstrip(".")
    return (
        not host
        or host in _METADATA_HOST_LOOKALIKES
        or host in _BLOCKED_HOSTNAMES
        or host.startswith("localhost.")
        or host.endswith(_LOCAL_SUFFIXES)
    )


def validate_url_for_ssrf(url: str, resolve_dns: bool = True) -> str:
    """Validate a URL for outbound fetching. Returns the validated URL.

    Raises:
        UnsafeURLError: for schemes outside http/https, blocked hostnames,
            unresolvable hostnames, or any resolved address inside a blocked
            network range.
    """
    if not isinstance(url, str):
        raise UnsafeURLError("Invalid URL.")
    url = url.strip()
    if not url or len(url) > 2048:
        raise UnsafeURLError("Invalid or overly long URL.")

    try:
        parsed = urlparse(url)
    except ValueError:
        raise UnsafeURLError("Malformed URL.") from None

    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise UnsafeURLError("Only HTTP and HTTPS URLs are supported.")
    if not parsed.hostname:
        raise UnsafeURLError("Missing host in URL.")
    # Reject embedded credentials outright — a common parser-differential SSRF vector.
    if parsed.username or parsed.password:
        raise UnsafeURLError("URLs with embedded credentials are not allowed.")

    hostname = parsed.hostname.strip().lower().rstrip(".")
    if _hostname_is_blocked(hostname):
        raise UnsafeURLError("Blocked destination host.")

    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if _ip_is_blocked(literal_ip):
            raise UnsafeURLError("Blocked destination network.")
        return url

    if not resolve_dns:
        return url

    try:
        infos = socket.getaddrinfo(hostname, None, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
    except socket.gaierror:
        logger.warning("DNS resolution failed for host %r", hostname.split(".", 1)[0])
        raise UnsafeURLError("URL host could not be resolved.") from None

    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    if not addresses:
        raise UnsafeURLError("URL host could not be resolved.")

    for ip_text in addresses:
        try:
            ip = ipaddress.ip_address(ip_text)
        except ValueError:
            raise UnsafeURLError("Blocked destination network.") from None
        if _ip_is_blocked(ip):
            logger.warning("Blocked SSRF destination host %r", hostname.split(".", 1)[0])
            raise UnsafeURLError("Blocked destination network.")
    return url


def safe_host_for_log(url: str) -> str:
    """Return only the first DNS label so logs never expose full URLs or subdomains."""
    try:
        host = urlparse(url).hostname or "unknown"
    except ValueError:
        return "unknown"
    return host.split(".", 1)[0]


def validate_redirect_target(url: str) -> str:
    return validate_url_for_ssrf(url, resolve_dns=True)
