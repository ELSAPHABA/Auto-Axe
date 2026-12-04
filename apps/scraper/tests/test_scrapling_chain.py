"""Offline checks: ordering, refusal to bypass access controls, lease fences."""

import socket
from types import SimpleNamespace

import pytest

from autoaxe_scraper import scrapling_chain as chain
from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked


def _public(*_args, **_kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]


def test_first_success_never_launches_other_fetchers(monkeypatch):
    events = []
    monkeypatch.setattr(chain, "_sync_get", lambda *_: events.append("sync") or b"{}")
    monkeypatch.setattr(chain, "_async_get", lambda *_: pytest.fail("async must not run"))
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("stealth must not run"))
    result = chain.fetch_cnn_json(
        permit=lambda: events.append("permit"), resolve=_public, browser_egress_verified=True
    )
    assert result == b"{}"
    assert events.count("sync") == 1
    assert events.index("permit") < events.index("sync")
    assert events[-1] == "permit"


def test_transport_failure_steps_through_all_three(monkeypatch):
    events = []

    def unavailable(*_args):
        events.append("sync")
        raise OSError("offline")

    async def async_unavailable(*_args):
        events.append("async")
        raise OSError("offline")

    monkeypatch.setattr(chain, "_sync_get", unavailable)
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
    assert [event for event in events if event != "permit"] == [
        "sync",
        "async",
        "stealth",
    ]


def test_no_browser_without_egress_verification(monkeypatch):
    events = []

    def unavailable(*_args):
        events.append("sync")
        raise ConnectionError()

    async def async_unavailable(*_args):
        events.append("async")
        raise TimeoutError()

    monkeypatch.setattr(chain, "_sync_get", unavailable)
    monkeypatch.setattr(chain, "_async_get", async_unavailable)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("browser forbidden"))
    with pytest.raises(OSError, match="exhausted"):
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public)
    assert events == ["sync", "async"]


@pytest.mark.parametrize("status", [401, 403, 418, 429, 500])
def test_http_rejection_never_escalates(monkeypatch, status):
    monkeypatch.setattr(
        chain, "_sync_get", lambda *_: (_ for _ in ()).throw(ProviderHTTPError(status, None))
    )
    monkeypatch.setattr(chain, "_async_get", lambda *_: pytest.fail("must not retry"))
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("must not bypass"))
    with pytest.raises(ProviderHTTPError) as caught:
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public, browser_egress_verified=True)
    assert caught.value.status == status


def test_schema_failure_never_escalates(monkeypatch):
    monkeypatch.setattr(
        chain, "_sync_get", lambda *_: (_ for _ in ()).throw(SourceBlocked("schema"))
    )
    monkeypatch.setattr(chain, "_async_get", lambda *_: pytest.fail("must not retry"))
    with pytest.raises(SourceBlocked):
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public)


def test_async_http_access_denial_does_not_reach_stealth(monkeypatch):
    events = []
    monkeypatch.setattr(
        chain, "_sync_get", lambda *_: (_ for _ in ()).throw(TimeoutError("transient"))
    )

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

    monkeypatch.setattr(chain, "_sync_get", lambda *_: (_ for _ in ()).throw(ConnectionError()))
    monkeypatch.setattr(chain, "_async_get", lambda *_: pytest.fail("no request after revocation"))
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


def test_stream_size_abort_is_terminal_and_not_transport_retry(monkeypatch):
    def oversized(_url, **kwargs):
        callback = kwargs["content_callback"]
        assert callback(b"x" * (chain.MAX_JSON_BYTES + 1)) == chain.CURL_WRITEFUNC_ERROR
        raise ConnectionError("aborted transfer")

    monkeypatch.setattr(chain.Fetcher, "get", oversized)
    monkeypatch.setattr(chain, "_async_get", lambda *_: pytest.fail("must not retry"))
    with pytest.raises(SourceBlocked, match="size limit"):
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public)
