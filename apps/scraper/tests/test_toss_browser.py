"""Toss 2Y parser and browser boundaries; no provider requests in tests."""

import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import MagicMock

import pytest

from autoaxe_scraper import worker
from autoaxe_scraper.policy import fixed_target
from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked

browser = pytest.importorskip("autoaxe_scraper.toss_browser", exc_type=ImportError)
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def test_visible_row_and_missing_source_time():
    assert browser.parse_row("미국 국채 2년\n4.70\n+1.51%") == {
        "series_id": "UST_2Y_TOSS",
        "value": "4.70",
        "source_event_at": None,
        "quality": "manual_review_required",
        "automated_trading_allowed": False,
    }


def test_rendered_dom_selects_only_exact_two_year_row():
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium binary is not installed")
        instance = pw.chromium.launch(headless=True, chromium_sandbox=True)
        try:
            context = instance.new_context(service_workers="block")
            html = """<div>0123456789</div><div role="list"><h5>미국 채권</h5>
            <div role="listitem"><div>미국 국채 2년</div><div>4.70</div><div>+1.51%</div></div>
            <div role="listitem"><div>미국 국채 10년</div><div>5.20</div><div>-0.21%</div></div>
            </div>"""

            def offline(route):
                if route.request.url == browser.URL:
                    route.fulfill(status=200, content_type="text/html; charset=utf-8", body=html)
                else:
                    route.abort()

            context.route("**/*", offline)
            page = context.new_page()
            page.goto(browser.URL)
            assert browser.read_visible(page) == browser.parse_row("미국 국채 2년\n4.70\n+1.51%")
        finally:
            instance.close()


@pytest.mark.parametrize(
    "raw",
    [
        "미국 국채 10년\n4.70\n+1.51%",
        "미국 국채 2년\n4.70%\n+1.51%",
        "미국 국채 2년\nNaN\n+1.51%",
        "미국 국채 2년\n99.99\n+1.51%",
        "미국 국채 2년\n4.70\n+1.51%\n4.80",
    ],
)
def test_unexpected_row_is_rejected(raw):
    with pytest.raises(SourceBlocked):
        browser.parse_row(raw)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.tossinvest.com.evil.test/",
        "http://www.tossinvest.com/",
        "https://localhost/",
        "https://www.tossinvest.com:444/",
        "https://user@www.tossinvest.com/",
    ],
)
def test_browser_fence_denies_unapproved_hosts(url):
    route = MagicMock()
    route.request.url = url
    route.request.method = "GET"
    route.request.is_navigation_request.return_value = False
    route.request.resource_type = "script"
    browser.Fence().handle(route)
    route.fetch.assert_not_called()
    route.abort.assert_called_once()


def test_fence_429_stops_later_requests():
    route = MagicMock()
    route.request.url = browser.URL
    route.request.method = "GET"
    route.request.is_navigation_request.return_value = True
    route.request.resource_type = "document"
    response = route.fetch.return_value
    response.status = 429
    response.headers = {"retry-after": "900"}
    fence = browser.Fence()
    fence.handle(route)
    assert fence.error.status == 429
    assert fence.error.retry_header == "900"
    fence.handle(route)
    route.fetch.assert_called_once()
    route.fulfill.assert_not_called()


def test_blocked_assets_do_not_consume_upstream_request_budget():
    fence = browser.Fence()
    route = MagicMock()
    route.request.url = "https://www.tossinvest.com/unused.png"
    route.request.method = "GET"
    route.request.resource_type = "image"
    route.request.is_navigation_request.return_value = False
    for _ in range(301):
        fence.handle(route)
    assert fence.attempted == 301 and fence.requests == 0
    assert fence.error is None
    route.fetch.assert_not_called()


def test_retired_naver_and_missing_egress_never_claim(monkeypatch):
    broker = MagicMock()
    monkeypatch.delenv("AUTOAXE_TOSS_EGRESS_VERIFIED", raising=False)
    with pytest.raises(worker.BrokerError):
        worker.run_once(broker, "toss")
    with pytest.raises(worker.BrokerError):
        worker.run_once(broker, "naver")
    broker.post.assert_not_called()
    assert fixed_target("naver").mode == "retired"


STATIC = """<html><head><title>미국 국채 2년 - 토스증권</title></head>
<body><div role="list"><h5>미국 채권</h5><div role="listitem">
<div>미국 국채 2년</div><div>4.70</div><div>+1.51%</div>
</div></div></body></html>"""
DYNAMIC = """<html><head><title>토스증권</title>
<script src="/app.js"></script></head><body><div id="root"></div></body></html>"""


def stub_http(monkeypatch, html=STATIC, status=200, headers=None):
    def get(url, **kwargs):
        assert url == browser.URL
        assert kwargs["impersonate"] is None and not kwargs["stealthy_headers"]
        assert not kwargs["follow_redirects"] and kwargs["retries"] == 1
        assert kwargs["verify"] is True
        body = html.encode()
        assert kwargs["content_callback"](body) == len(body)
        response = MagicMock()
        response.url, response.status, response.history = url, status, []
        response.headers = {"content-type": "text/html", **(headers or {})}
        return response

    monkeypatch.setattr(browser.Fetcher, "get", get)


def test_static_success_no_browser(monkeypatch):
    stub_http(monkeypatch)
    launch = MagicMock()
    monkeypatch.setattr(browser.DynamicFetcher, "fetch", launch)
    permit = MagicMock()
    assert browser.fetch_toss_two_year(permit=permit)["value"] == "4.70"
    assert permit.call_count == 2
    launch.assert_not_called()


def test_passive_gtm_noscript_shell_requires_rendering(monkeypatch):
    frame = '<iframe src="https://www.googletagmanager.com/ns.html?id=GTM-fixture"></iframe>'
    stub_http(monkeypatch, DYNAMIC.replace("</body>", f"<noscript>{frame}</noscript></body>"))
    assert browser.fetch_static() is None
    for html in (
        DYNAMIC.replace("</body>", frame + "</body>"),
        DYNAMIC.replace(
            "</body>", '<noscript><iframe src="https://example.test/"></iframe></noscript></body>'
        ),
    ):
        stub_http(monkeypatch, html)
        with pytest.raises(SourceBlocked):
            browser.fetch_static()


def test_permission_rechecked_before_dynamic(monkeypatch):
    stub_http(monkeypatch, DYNAMIC)
    launch = MagicMock()
    monkeypatch.setattr(browser.DynamicFetcher, "fetch", launch)
    permit = MagicMock(side_effect=[None, SourceBlocked("revoked")])
    with pytest.raises(SourceBlocked, match="revoked"):
        browser.fetch_toss_two_year(permit=permit)
    launch.assert_not_called()


def test_toss_fetcher_network_error_falls_back_to_dynamic(monkeypatch):
    monkeypatch.setattr(
        browser.Fetcher,
        "get",
        lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError("network error")),
    )
    events = []
    monkeypatch.setattr(
        browser,
        "_render_toss",
        lambda *, channel, stealth: events.append(stealth) or {"value": "4.70"},
    )
    assert browser.fetch_toss_two_year(permit=lambda: None)["value"] == "4.70"
    assert events == [False]


def test_toss_dynamic_transport_error_conditionally_falls_back_to_stealth(monkeypatch):
    stub_http(monkeypatch, DYNAMIC)
    monkeypatch.setenv("AUTOAXE_TOSS_STEALTH_EGRESS_VERIFIED", "1")
    events = []

    def render(*, channel, stealth):
        events.append(stealth)
        if not stealth:
            raise OSError("temporary browser transport failure")
        return {"value": "4.70"}

    monkeypatch.setattr(browser, "_render_toss", render)
    permit = MagicMock()
    assert browser.fetch_toss_two_year(permit=permit)["value"] == "4.70"
    assert events == [False, True]
    assert permit.call_count == 4


def test_toss_schema_failure_does_not_invoke_stealth(monkeypatch):
    stub_http(monkeypatch, DYNAMIC)
    monkeypatch.setenv("AUTOAXE_TOSS_STEALTH_EGRESS_VERIFIED", "1")
    calls = []

    def render(*, channel, stealth):
        calls.append(stealth)
        raise SourceBlocked("visible schema mismatch")

    monkeypatch.setattr(browser, "_render_toss", render)
    with pytest.raises(SourceBlocked, match="schema mismatch"):
        browser.fetch_toss_two_year(permit=lambda: None)
    assert calls == [False]


@pytest.mark.parametrize("when", ["before", "after", "transport_error"])
def test_websocket_attempt_discards_quote_and_never_falls_back(monkeypatch, when):
    stub_http(monkeypatch, DYNAMIC)
    monkeypatch.setenv("AUTOAXE_TOSS_STEALTH_EGRESS_VERIFIED", "1")
    page, ws = MagicMock(), MagicMock()
    page.url = browser.URL
    candidate = MagicMock(return_value={"value": "4.70"})
    monkeypatch.setattr(browser, "read_visible", candidate)

    def dynamic(url, **kwargs):
        kwargs["page_setup"](page)
        pattern, deny = page.context.route_web_socket.call_args.args
        assert pattern == "**/*"
        if when == "before":
            deny(ws)
        kwargs["page_action"](page)
        if when != "before":
            deny(ws)
        if when == "transport_error":
            raise OSError("synthetic transport fault")
        return MagicMock(status=200, url=url, history=[])

    monkeypatch.setattr(browser.DynamicFetcher, "fetch", dynamic)
    monkeypatch.setattr(browser.StealthyFetcher, "fetch", lambda *_a, **_k: pytest.fail("stealth"))
    with pytest.raises(SourceBlocked, match="WebSocket outside reviewed scope"):
        browser.fetch_toss_two_year(permit=lambda: None)
    assert candidate.call_count == (0 if when == "before" else 1)
    assert ws.mock_calls == []


def test_websocket_fence_preserves_prior_failure_and_denies_later_requests():
    context, ws = MagicMock(), MagicMock()
    fence = browser.Fence()
    browser.configure(context, fence)
    pattern, deny = context.route_web_socket.call_args.args
    assert pattern == "**/*"
    deny(ws)
    first = fence.error
    assert isinstance(first, SourceBlocked)
    deny(ws)
    assert fence.error is first
    route = MagicMock()
    route.request.url = browser.URL
    route.request.method = "GET"
    fence.handle(route)
    route.fetch.assert_not_called()
    route.abort.assert_called_once()
    prior = ProviderHTTPError(429, "900")
    fence.error = prior
    deny(ws)
    assert fence.error is prior
    assert ws.mock_calls == []


def test_toss_stealth_requires_explicit_egress_verification(monkeypatch):
    stub_http(monkeypatch, DYNAMIC)
    monkeypatch.delenv("AUTOAXE_TOSS_STEALTH_EGRESS_VERIFIED", raising=False)
    calls = []

    def render(*, channel, stealth):
        calls.append(stealth)
        raise OSError("temporary network error")

    monkeypatch.setattr(browser, "_render_toss", render)
    with pytest.raises(OSError, match="temporary network error"):
        browser.fetch_toss_two_year(permit=lambda: None)
    assert calls == [False]


def test_toss_http_418_at_dynamic_stage_never_uses_stealth(monkeypatch):
    stub_http(monkeypatch, DYNAMIC)
    monkeypatch.setenv("AUTOAXE_TOSS_STEALTH_EGRESS_VERIFIED", "1")
    calls = []

    def render(*, channel, stealth):
        calls.append(stealth)
        raise ProviderHTTPError(418, None)

    monkeypatch.setattr(browser, "_render_toss", render)
    with pytest.raises(ProviderHTTPError) as caught:
        browser.fetch_toss_two_year(permit=lambda: None)
    assert caught.value.status == 418
    assert calls == [False]


def test_swallowed_page_action_failure_fails_closed(monkeypatch):
    stub_http(monkeypatch, DYNAMIC)
    configured = MagicMock()
    monkeypatch.setattr(browser, "configure", configured)
    page = MagicMock()
    page.url = "https://www.tossinvest.com/wrong"

    def fetch(url, **kwargs):
        kwargs["page_setup"](page)
        configured.assert_called_once()
        assert configured.call_args.args[0] is page.context
        kwargs["page_action"](page)
        return MagicMock(status=200, url=url)

    monkeypatch.setattr(browser.DynamicFetcher, "fetch", fetch)
    with pytest.raises(SourceBlocked, match="page capture failed"):
        browser.fetch_toss_two_year(permit=lambda: None)


@pytest.mark.parametrize("status", [301, 401, 403, 429, 500])
def test_http_block_never_falls_back(monkeypatch, status):
    stub_http(monkeypatch, DYNAMIC, status, {"retry-after": "900"})
    launch = MagicMock()
    monkeypatch.setattr(browser.DynamicFetcher, "fetch", launch)
    with pytest.raises(browser.ProviderHTTPError) as error:
        browser.fetch_toss_two_year(permit=lambda: None)
    assert error.value.status == status
    assert error.value.retry_header == "900"
    launch.assert_not_called()


def test_unknown_html_and_hidden_quote_fail_closed(monkeypatch):
    launch = MagicMock()
    monkeypatch.setattr(browser.DynamicFetcher, "fetch", launch)
    for html in (
        "<title>Access denied</title><script></script>",
        STATIC.replace('role="listitem"', 'role="listitem" hidden'),
    ):
        stub_http(monkeypatch, html)
        with pytest.raises(SourceBlocked):
            browser.fetch_toss_two_year(permit=lambda: None)
    launch.assert_not_called()


def test_static_callback_bounds_response(monkeypatch):
    monkeypatch.setattr(browser, "MAX_STATIC_BYTES", 8)

    def get(url, **kwargs):
        assert kwargs["content_callback"](b"12345678") == 8
        assert kwargs["content_callback"](b"9") == browser.CURL_WRITEFUNC_ERROR
        raise RuntimeError("curl aborted")

    monkeypatch.setattr(browser.Fetcher, "get", get)
    launch = MagicMock()
    monkeypatch.setattr(browser.DynamicFetcher, "fetch", launch)
    with pytest.raises(SourceBlocked, match="^Toss HTTP response budget exceeded$"):
        browser.fetch_toss_two_year(permit=lambda: None)
    launch.assert_not_called()


@pytest.mark.skipif(
    os.getenv("AUTOAXE_TEST_LOOPBACK_HTTP") != "1",
    reason="requires explicitly isolated, unmodified loopback HTTP fixture",
)
def test_actual_fetcher_loopback_stream_and_no_redirect(monkeypatch):
    # Only a local synthetic HTTP server; the production URL is fixed HTTPS.
    paths = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", "/quote")
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            raw = STATIC.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        root = f"http://127.0.0.1:{server.server_port}"
        try:
            monkeypatch.setattr(browser, "URL", root + "/quote")
            # The known fixture has no scripts or styles. Compare the exact
            # decoded response delivered to the production parser, without
            # recording injected content, changing it, or bypassing filtering.
            selector = browser.Selector

            def checked_selector(text):
                if text.encode("utf-8") != STATIC.encode("utf-8"):
                    pytest.fail(
                        "loopback HTML differs from the server fixture; "
                        "check local HTTP filtering or transport modification",
                        pytrace=False,
                    )
                return selector(text)

            with monkeypatch.context() as inspect:
                inspect.setattr(browser, "Selector", checked_selector)
                result = browser.fetch_static()
            assert result is not None, "unmodified static fixture must not require rendering"
            assert result["value"] == "4.70"
            monkeypatch.setattr(browser, "URL", root + "/redirect")
            with pytest.raises(browser.ProviderHTTPError) as error:
                browser.fetch_static()
            assert error.value.status == 302
            monkeypatch.setattr(browser, "URL", root + "/quote")
            monkeypatch.setattr(browser, "MAX_STATIC_BYTES", 8)
            launch = MagicMock()
            monkeypatch.setattr(browser.DynamicFetcher, "fetch", launch)
            with pytest.raises(SourceBlocked, match="^Toss HTTP response budget exceeded$"):
                browser.fetch_toss_two_year(permit=lambda: None)
            launch.assert_not_called()
            assert paths == ["/quote", "/redirect", "/quote"]
        finally:
            server.shutdown()
            thread.join()


def test_actual_scrapling_dynamic_fallback(monkeypatch):
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium binary is not installed")
    stub_http(monkeypatch, DYNAMIC)
    requests = []

    def offline(context, fence):
        def serve(route):
            requests.append(route.request.url)
            if route.request.url == browser.URL:
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=STATIC)
            else:
                route.abort()

        context.route("**/*", serve)
        context.route_web_socket("**/*", lambda ws: ws.close())

    monkeypatch.setattr(browser, "configure", offline)
    permit = MagicMock()
    assert browser.fetch_toss_two_year(permit=permit)["value"] == "4.70"
    assert requests == [browser.URL]
    assert permit.call_count == 3
