"""Fixed-host local SEIBro egress relay: no arbitrary CONNECT destinations."""

import socket

import pytest
import seibro_connect_proxy as relay


@pytest.mark.parametrize(
    "request_line",
    [
        b"CONNECT example.com:443 HTTP/1.1",
        b"CONNECT 127.0.0.1:443 HTTP/1.1",
        b"CONNECT seibro.or.kr:80 HTTP/1.1",
        b"GET https://seibro.or.kr/ HTTP/1.1",
        b"CONNECT seibro.or.kr:443 HTTP/1.0",
    ],
)
def test_only_exact_seibro_connect_allowed(request_line):
    assert not relay.approved_target(request_line)


def test_public_seibro_connect_allowed():
    assert relay.approved_target(b"CONNECT seibro.or.kr:443 HTTP/1.1")


def test_resolve_public_skips_private_addresses(monkeypatch):
    entries = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
    ]
    monkeypatch.setattr(relay.socket, "getaddrinfo", lambda *a, **kw: entries)
    assert relay.resolve_public() == (socket.AF_INET, ("8.8.8.8", 443))


def test_resolve_public_rejects_private_only(monkeypatch):
    entries = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))]
    monkeypatch.setattr(relay.socket, "getaddrinfo", lambda *a, **kw: entries)
    with pytest.raises(OSError, match="no publicly routable"):
        relay.resolve_public()
