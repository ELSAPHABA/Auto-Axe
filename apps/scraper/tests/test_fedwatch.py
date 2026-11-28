from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from autoaxe_scraper import fedwatch
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.reviewed_dom import DOMContract


@pytest.fixture
def fixture():
    # Deliberately synthetic layout: not a claim about the live provider DOM.
    day = datetime.now(UTC).date() + timedelta(days=7)
    frame = "https://cmegroup-tools.quikstrike.net/User/QuikStrikeTools.aspx?fixture=1"
    contract = DOMContract(
        "cme_fedwatch",
        1,
        datetime.now(UTC) + timedelta(days=1),
        {"iframe": "#frame", "root": "#rates", "title": "h2", "current": "p", "table": "table"},
        frame,
    )
    html = (
        '<div id="rates"><h2>Target Rate - Probabilities</h2><p>375-400</p>'
        "<table><tr><th>Meeting Date</th><th>350-375</th><th>375-400</th>"
        "<th>400-425</th></tr>"
        f"<tr><td>{day}</td><td>45.0%</td><td>48.0%</td><td>7.0%</td></tr>"
        f"<tr><td>{day + timedelta(days=42)}</td><td>60%</td><td>30%</td><td>10%</td></tr>"
        "</table></div>"
    )
    return contract, html


def test_parse_fedwatch(fixture):
    contract, html = fixture
    result = fedwatch.parse_table(contract, html, today=datetime.now(UTC).date())
    assert result["value"] == "7.0"
    assert len(result["details"]["meetings"]) == 2
    assert result["source_event_at"] is None
    assert result["automated_trading_allowed"] is False


@pytest.mark.parametrize(
    "old,new",
    [
        ("7.0%", "70.0%"),
        ("7.0%", "-7.0%"),
        ("400-425", "401-426"),
        ("Target Rate - Probabilities", "Historical"),
        ("7.0%", "—"),
    ],
)
def test_bad_display(fixture, old, new):
    contract, html = fixture
    with pytest.raises(SchemaChanged):
        fedwatch.parse_table(contract, html.replace(old, new), today=datetime.now(UTC).date())


def test_fetch_fixed_frame_and_revocation(monkeypatch, fixture):
    contract, html = fixture
    calls = []

    def fake_fetch(url, ip):
        calls.append(url)
        if url == contract.frame_url:
            return html
        return f'<iframe id="frame" src="{contract.frame_url}"></iframe>'

    monkeypatch.setattr(fedwatch, "public_addresses", lambda host: ["203.0.113.1"])
    monkeypatch.setattr(fedwatch, "_fetch_pinned_html", fake_fetch)

    def deny():
        raise RuntimeError("revoked")

    with pytest.raises(RuntimeError, match="revoked"):
        fedwatch.fetch_fedwatch(contract, permit=deny)
    assert not calls
    result = fedwatch.fetch_fedwatch(contract, permit=lambda: None)
    assert result["value"] == "7.0"
    assert calls == [fedwatch.fixed_target("cme_fedwatch").url, contract.frame_url]
    monkeypatch.setattr(
        fedwatch,
        "_fetch_pinned_html",
        lambda url, ip: '<iframe id="frame" src="https://example.com/"></iframe>',
    )
    with pytest.raises(SchemaChanged, match="iframe changed"):
        fedwatch.fetch_fedwatch(contract, permit=lambda: None)


def test_worker_requires_reviewed_egress(monkeypatch, fixture):
    from autoaxe_scraper import worker

    contract, _ = fixture
    monkeypatch.delenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", raising=False)
    broker = MagicMock()
    with pytest.raises(worker.BrokerError, match="egress"):
        worker.run_once(broker, "cme_fedwatch", contract=contract)
    broker.post.assert_not_called()


def test_browser_fence_rejects_unapproved_navigation(fixture):
    from autoaxe_scraper.fedwatch_browser import Fence

    contract, _ = fixture
    assert contract.frame_url
    fence = Fence(contract.frame_url)
    route = MagicMock()
    route.request.url = "https://example.test/"
    route.request.method = "GET"
    fence.handle(route)
    route.fetch.assert_not_called()
    route.abort.assert_called_once()


def test_visible_iframe_dom_only(fixture):
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
    from playwright.sync_api import sync_playwright

    from autoaxe_scraper.fedwatch_browser import URL, read_visible

    contract, html = fixture
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium not installed")
        browser = pw.chromium.launch(headless=True, chromium_sandbox=True)
        try:
            context = browser.new_context(service_workers="block")

            def offline(route):
                if route.request.url == URL:
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=f'<iframe id="frame" src="{contract.frame_url}"></iframe>',
                    )
                elif route.request.url == contract.frame_url:
                    route.fulfill(status=200, content_type="text/html", body=html)
                else:
                    route.abort()

            context.route("**/*", offline)
            page = context.new_page()
            page.goto(URL)
            assert read_visible(page, contract)["value"] == "7.0"
            frame = page.frames[1]
            frame.locator("tr").last.evaluate("(node) => node.style.display = 'none'")
            with pytest.raises((SchemaChanged, PlaywrightTimeoutError)):
                read_visible(page, contract)
        finally:
            browser.close()


def test_scrapling_dynamic_session_offline(monkeypatch, fixture):
    from dataclasses import replace

    from playwright.sync_api import sync_playwright

    from autoaxe_scraper import fedwatch_browser as browser

    contract, html = fixture
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium not installed")
    contract = replace(contract, render_mode="dynamic")
    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    monkeypatch.setattr(browser, "public_addresses", lambda host: ["203.0.113.1"])
    requests = []

    def configure(context, fence):
        def offline(route):
            requests.append(route.request.url)
            if route.request.url == browser.URL:
                route.fulfill(
                    status=200,
                    content_type="text/html",
                    body=f'<iframe id="frame" src="{contract.frame_url}"></iframe>',
                )
            elif route.request.url == contract.frame_url:
                route.fulfill(status=200, content_type="text/html", body=html)
            else:
                route.abort()

        context.route("**/*", offline)
        context.route_web_socket("**/*", lambda ws: ws.close(code=1008, reason="offline"))

    monkeypatch.setattr(browser, "configure", configure)
    permit = MagicMock()
    result = fedwatch.fetch_fedwatch(contract, permit=permit)
    assert result["value"] == "7.0"
    assert browser.URL in requests and contract.frame_url in requests
    assert permit.call_count == 4
