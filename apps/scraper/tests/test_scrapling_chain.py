"""Offline checks: ordering, refusal to bypass access controls, lease fences."""

import socket
from types import SimpleNamespace

import pytest
from scrapling.fetchers import Fetcher

from autoaxe_scraper import scrapling_chain as chain
from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked


def _public(*_args, **_kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]


def test_async_first_success_skips_sync_and_stealth(monkeypatch):
    events = []

    async def success(*_args):
        events.append("async")
        return b"{}"

    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync must not run"))
    monkeypatch.setattr(chain, "_async_get", success)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("stealth must not run"))
    result = chain.fetch_cnn_json(
        permit=lambda: events.append("permit"), resolve=_public, browser_egress_verified=True
    )
    assert result == b"{}"
    assert events.count("async") == 1
    assert events.index("permit") < events.index("async")
    assert events[-1] == "permit"


def test_async_transport_failure_falls_back_to_stealth(monkeypatch):
    events = []

    async def async_unavailable(*_args):
        events.append("async")
        raise OSError("offline")

    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync must not run"))
    monkeypatch.setattr(chain, "_async_get", async_unavailable)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: events.append("stealth") or b"{}")
    assert (
        chain.fetch_cnn_json(
            permit=lambda: events.append("permit"),
            resolve=_public,
            browser_egress_verified=True,
        )
        == b"{}"
    )
    assert [event for event in events if event != "permit"] == ["async", "stealth"]


def test_no_browser_without_egress_verification(monkeypatch):
    events = []

    async def async_unavailable(*_args):
        events.append("async")
        raise TimeoutError()

    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync must not run"))
    monkeypatch.setattr(chain, "_async_get", async_unavailable)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("browser forbidden"))
    with pytest.raises(OSError, match="exhausted"):
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public)
    assert events == ["async"]


@pytest.mark.parametrize("status", [401, 403, 418, 429, 500])
def test_http_rejection_never_escalates(monkeypatch, status):
    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync must not run"))

    async def denied(*_args):
        raise ProviderHTTPError(status, None)

    monkeypatch.setattr(chain, "_async_get", denied)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("must not bypass"))
    with pytest.raises(ProviderHTTPError) as caught:
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public, browser_egress_verified=True)
    assert caught.value.status == status


def test_schema_failure_never_escalates(monkeypatch):
    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync must not run"))

    async def malformed(*_args):
        raise SourceBlocked("schema")

    monkeypatch.setattr(chain, "_async_get", malformed)
    with pytest.raises(SourceBlocked):
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public)


def test_async_http_access_denial_does_not_reach_stealth(monkeypatch):
    events = []
    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync must not run"))

    async def denied(*_args):
        events.append("async")
        raise ProviderHTTPError(418, None)

    monkeypatch.setattr(chain, "_async_get", denied)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("must not bypass"))
    with pytest.raises(ProviderHTTPError) as caught:
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public, browser_egress_verified=True)
    assert caught.value.status == 418 and events == ["async"]


def test_lease_revoked_before_async_or_browser(monkeypatch):
    count = 0

    def permit():
        nonlocal count
        count += 1
        if count >= 3:
            raise PermissionError("revoked")

    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync must not run"))

    async def unavailable(*_args):
        raise ConnectionError()

    monkeypatch.setattr(chain, "_async_get", unavailable)
    monkeypatch.setattr(
        chain, "_stealth_get", lambda *_: pytest.fail("no browser after revocation")
    )
    with pytest.raises(PermissionError, match="revoked"):
        chain.fetch_cnn_json(permit=permit, resolve=_public, browser_egress_verified=True)


def test_response_contract_rejects_redirect_wrong_mime_and_excess():
    base = {"content-type": "application/json", "content-encoding": "identity"}
    for status, url, headers, history, body in [
        (302, "https://example.com", base, [], b"{}"),
        (200, "https://evil.example", base, [], b"{}"),
        (200, "https://example.com", base, [object()], b"{}"),
        (200, "https://example.com", {"content-type": "text/html"}, [], b"{}"),
        (200, "https://example.com", base, [], b"x" * 11),
    ]:
        resp = SimpleNamespace(status=status, url=url, headers=headers, history=history)
        with pytest.raises((ProviderHTTPError, SourceBlocked)):
            chain._response_bytes(resp, body, "https://example.com", 10)


def test_async_stream_size_abort_is_terminal_and_not_transport_retry(monkeypatch):
    async def oversized(_url, **kwargs):
        callback = kwargs["content_callback"]
        assert callback(b"x" * (chain.MAX_JSON_BYTES + 1)) == chain.CURL_WRITEFUNC_ERROR
        raise ConnectionError("aborted transfer")

    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync must not run"))
    monkeypatch.setattr(chain.AsyncFetcher, "get", oversized)
    monkeypatch.setattr(
        chain, "_stealth_get", lambda *_: pytest.fail("oversized must not fallback")
    )
    with pytest.raises(SourceBlocked, match="size limit"):
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public, browser_egress_verified=True)
