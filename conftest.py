"""Keep the test suite hermetic: no test should depend on live DNS.

URL validation resolves hostnames, so point every lookup at a public IP.
Tests that exercise DNS-based blocking patch getaddrinfo themselves.
"""

import socket

import pytest


@pytest.fixture(autouse=True)
def public_dns(monkeypatch):
    def fake_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
