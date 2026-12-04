"""Offline regression tests of source-specific Scrapling transport ordering."""

import socket
from types import SimpleNamespace

import pytest
from scrapling.fetchers import AsyncFetcher, DynamicFetcher, Fetcher, StealthyFetcher

from autoaxe_scraper import scrapling_chain as chain
from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked


def _public(*_args, **_kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]


def test_cnn_dynamic_first_skips_regular_and_async(monkeypatch):
    events = []
    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync forbidden"))
    monkeypatch.setattr(AsyncFetcher, "get", lambda *_a, **_k: pytest.fail("async forbidden"))
    monkeypatch.setattr(chain, "_dynamic_get", lambda *_: events.append("dynamic") or b"{}")
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("stealth must not run"))
    result = chain.fetch_cnn_json(
        permit=lambda: events.append("permit"), resolve=_public, browser_egress_verified=True
    )
    assert result == b"{}"
    assert events.count("dynamic") == 1
    assert events.index("permit") < events.index("dynamic")
    assert events[-1] == "permit"


def test_cnn_dynamic_transport_failure_goes_to_stealth(monkeypatch):
    events = []

    def unavailable(*_args):
        events.append("dynamic")
        raise OSError("offline")

    monkeypatch.setattr(Fetcher, "get", lambda *_a, **_k: pytest.fail("sync forbidden"))
    monkeypatch.setattr(chain, "_dynamic_get", unavailable)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: events.append("stealth") or b"{}")
    assert (
        chain.fetch_cnn_json(
            permit=lambda: events.append("permit"),
            resolve=_public,
            browser_egress_verified=True,
        )
        == b"{}"
    )
    assert [event for event in events if event != "permit"] == ["dynamic", "stealth"]


def test_cnn_browser_followup_requires_egress_verification(monkeypatch):
    events = []

    def unavailable(*_args):
        events.append("dynamic")
        raise ConnectionError()

    monkeypatch.setattr(chain, "_dynamic_get", unavailable)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("stealth forbidden"))
    with pytest.raises(OSError, match="exhausted"):
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public)
    assert events == ["dynamic"]


@pytest.mark.parametrize("status", [401, 403, 418, 429, 500])
def test_cnn_http_rejection_is_terminal(monkeypatch, status):
    def rejected(*_args):
        raise ProviderHTTPError(status, None)

    monkeypatch.setattr(chain, "_dynamic_get", rejected)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("must not bypass"))
    with pytest.raises(ProviderHTTPError) as caught:
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public, browser_egress_verified=True)
    assert caught.value.status == status


def test_cnn_schema_failure_is_terminal(monkeypatch):
    monkeypatch.setattr(
        chain, "_dynamic_get", lambda *_: (_ for _ in ()).throw(SourceBlocked("schema"))
    )
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("must not bypass"))
    with pytest.raises(SourceBlocked):
        chain.fetch_cnn_json(permit=lambda: None, resolve=_public, browser_egress_verified=True)


def test_lease_revoked_before_cnn_stealth(monkeypatch):
    count = 0

    def permit():
        nonlocal count
        count += 1
        if count >= 3:
            raise PermissionError("revoked")

    monkeypatch.setattr(chain, "_dynamic_get", lambda *_: (_ for _ in ()).throw(ConnectionError()))
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("browser after revoke"))
    with pytest.raises(PermissionError, match="revoked"):
        chain.fetch_cnn_json(permit=permit, resolve=_public, browser_egress_verified=True)


def test_other_fixed_sources_fetcher_dynamic_stealth(monkeypatch):
    events = []

    def sync(*_args):
        events.append("sync")
        raise TimeoutError()

    def dynamic(*_args):
        events.append("dynamic")
        raise OSError()

    monkeypatch.setattr(chain, "_sync_get", sync)
    monkeypatch.setattr(chain, "_dynamic_get", dynamic)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: events.append("stealth") or b"{}")
    for source in ("pizzint", "dramexchange"):
        events.clear()
        assert (
            chain.fetch_http_document(
                source,
                permit=lambda: events.append("permit"),
                resolve=_public,
                browser_egress_verified=True,
            )
            == b"{}"
        )
        assert [item for item in events if item != "permit"] == ["sync", "dynamic", "stealth"]


def test_other_sources_stop_when_first_fetcher_succeeds(monkeypatch):
    monkeypatch.setattr(chain, "_sync_get", lambda *_: b"{}")
    monkeypatch.setattr(chain, "_dynamic_get", lambda *_: pytest.fail("no dynamic"))
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: pytest.fail("no stealth"))
    assert (
        chain.fetch_http_document(
            "pizzint", permit=lambda: None, resolve=_public, browser_egress_verified=True
        )
        == b"{}"
    )


def test_other_sources_never_fallback_after_http_418(monkeypatch):
    monkeypatch.setattr(
        chain, "_sync_get", lambda *_: (_ for _ in ()).throw(ProviderHTTPError(418, None))
    )
    monkeypatch.setattr(chain, "_dynamic_get", lambda *_: pytest.fail("must not bypass"))
    with pytest.raises(ProviderHTTPError):
        chain.fetch_http_document(
            "dramexchange", permit=lambda: None, resolve=_public, browser_egress_verified=True
        )


def test_non_fixed_and_browser_sources_refused():
    for source in ("seibro", "toss", "naver", "cme_fedwatch"):
        with pytest.raises(SourceBlocked):
            chain.fetch_http_document(source, permit=lambda: None, resolve=_public)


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


def test_html_document_validation():
    response = SimpleNamespace(
        status=200,
        url="https://www.dramexchange.com/",
        history=[],
        headers={"content-type": "text/html; charset=utf-8"},
    )
    assert (
        chain._response_bytes(response, b"<html></html>", response.url, 1_000, "html")
        == b"<html></html>"
    )
    with pytest.raises(SourceBlocked):
        chain._response_bytes(response, b"<html></html>", response.url, 1_000, "json")


def test_archive_media_validation_and_strict_reviewed_filename():
    url = "https://raw.githubusercontent.com/zuowood1234/cme-fedwatch-tracker/main/data/"
    for mime in ("text/csv", "text/plain", "application/json"):
        response = SimpleNamespace(status=200, url=url, history=[], headers={"content-type": mime})
        assert chain._response_bytes(response, b"fixture", url, 100, "archive") == b"fixture"
    for bad in (
        url + "../secrets.json",
        url + "daily/2026-12-04.json?token=secret",
        url + "daily/not_a_date.json",
        "https://untrusted.example/daily/2026-12-04.json",
        url + "file.csv",
    ):
        with pytest.raises(SourceBlocked, match="archive URL"):
            chain.fetch_reviewed_archive(bad, permit=lambda: None)


def test_archive_fetcher_dynamic_stealth_order(monkeypatch):
    url = "https://raw.githubusercontent.com/zuowood1234/cme-fedwatch-tracker/main/data/"
    url += "fedwatch_history.csv"
    order = []
    monkeypatch.setattr(chain, "public_addresses", lambda host: ("8.8.8.8",))

    def sync(*_args):
        order.append("sync")
        raise ConnectionError()

    def dynamic(*_args):
        order.append("dynamic")
        raise TimeoutError()

    monkeypatch.setattr(chain, "_sync_get", sync)
    monkeypatch.setattr(chain, "_dynamic_get", dynamic)
    monkeypatch.setattr(chain, "_stealth_get", lambda *_: order.append("stealth") or b"fixture")
    assert (
        chain.fetch_reviewed_archive(url, permit=lambda: None, browser_egress_verified=True)
        == b"fixture"
    )
    assert order == ["sync", "dynamic", "stealth"]


def test_sync_stream_size_abort_is_terminal_and_not_browser_retry(monkeypatch):
    def oversized(_url, **kwargs):
        callback = kwargs["content_callback"]
        assert callback(b"x" * (chain.MAX_JSON_BYTES + 1)) == chain.CURL_WRITEFUNC_ERROR
        raise ConnectionError("aborted transfer")

    monkeypatch.setattr(Fetcher, "get", oversized)
    monkeypatch.setattr(
        chain, "_dynamic_get", lambda *_: pytest.fail("oversized must not fallback")
    )
    with pytest.raises(SourceBlocked, match="size limit"):
        chain.fetch_http_document(
            "pizzint", permit=lambda: None, resolve=_public, browser_egress_verified=True
        )


@pytest.mark.parametrize("engine", ["dynamic", "stealth"])
def test_browser_stage_exact_url_and_no_other_resources(monkeypatch, engine):
    requests = []
    expected_url = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"

    class Route:
        def __init__(self, url, method):
            self.request = SimpleNamespace(url=url, method=method)

        def continue_(self):
            requests.append("allow")

        def abort(self, reason):
            requests.append("block:" + reason)

    class Page:
        def route(self, pattern, callback):
            assert pattern == "**/*"
            callback(Route(expected_url, "GET"))
            callback(Route("https://unexpected.invalid/", "GET"))
            callback(Route(expected_url, "POST"))

    def fetch(url, **kwargs):
        assert url == expected_url
        assert kwargs["google_search"] is False
        assert kwargs["additional_args"]["ignore_https_errors"] is False
        kwargs["page_setup"](Page())
        return SimpleNamespace(
            status=200,
            url=url,
            history=[],
            headers={"content-type": "application/json"},
            body=b"{}",
        )

    monkeypatch.setattr(DynamicFetcher if engine == "dynamic" else StealthyFetcher, "fetch", fetch)
    assert chain._browser_get(expected_url, 100, "json", stealth=engine == "stealth") == b"{}"
    assert requests == ["allow", "block:blockedbyclient", "block:blockedbyclient"]
