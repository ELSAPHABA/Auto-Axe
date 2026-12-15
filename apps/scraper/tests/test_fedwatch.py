import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from autoaxe_scraper import fedwatch
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.reviewed_dom import DOMContract, load_contract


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


def test_direct_iframe_fetch_disabled(fixture):
    contract, _ = fixture
    permit = MagicMock()
    with pytest.raises(SchemaChanged, match="direct iframe requests disabled"):
        fedwatch.fetch_fedwatch(contract, permit=permit)
    permit.assert_not_called()


def reviewed_fixture(fixture):
    contract, html = fixture
    # Deliberately invented values/labels; the guide only establishes that
    # futures prices are listed and the probabilities view is a separate tab.
    contract = replace(
        contract,
        render_mode="dynamic",
        selectors={**contract.selectors, "probabilities_tab": "#probabilities"},
        futures_price_header="Fixture Futures Price",
        meeting_date_format="day_month_year",
    )
    day = datetime.now(UTC).date() + timedelta(days=7)
    for date in (day, day + timedelta(days=42)):
        html = html.replace(date.isoformat(), date.strftime("%d %b %Y"))
    html = html.replace("<th>375-400</th>", "<th>Fixture Futures Price</th><th>375-400</th>")
    html = html.replace("<td>48.0%</td>", "<td>96.25</td><td>48.0%</td>")
    html = html.replace("<td>30%</td>", "<td>96.5</td><td>30%</td>")
    return contract, html


def test_reviewed_extra_column_and_date(fixture):
    contract, html = reviewed_fixture(fixture)
    result = fedwatch.parse_table(contract, html, today=datetime.now(UTC).date())
    assert result["value"] == "7.0"
    assert len(result["details"]["meetings"][0]["probabilities"]) == 3
    assert "96.25" not in str(result)
    with pytest.raises(SchemaChanged):
        fedwatch.parse_table(
            contract,
            html.replace("Fixture Futures Price", "Unknown"),
            today=datetime.now(UTC).date(),
        )
    with pytest.raises(SchemaChanged):
        fedwatch.parse_table(
            replace(contract, futures_price_header=None), html, today=datetime.now(UTC).date()
        )


def test_manifest_requires_reviewed_tab_and_browser(monkeypatch, tmp_path, fixture):
    from autoaxe_scraper.policy import fixed_target

    contract, _ = reviewed_fixture(fixture)
    path = tmp_path / "contract.json"
    data = {
        "version": 1,
        "source_id": contract.source_id,
        "source_url": fixed_target(contract.source_id).url,
        "permission_version": 1,
        "expires_at": contract.expires_at.isoformat(),
        "evidence_ref": "synthetic test only",
        "selectors": contract.selectors,
        "frame_url": contract.frame_url,
        "render_mode": "dynamic",
        "futures_price_header": contract.futures_price_header,
        "meeting_date_format": contract.meeting_date_format,
    }
    monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT", str(path))

    def write(payload):
        raw = json.dumps(payload).encode()
        path.write_bytes(raw)
        monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256", hashlib.sha256(raw).hexdigest())

    write(data)
    assert load_contract(contract.source_id) == replace(
        contract, parent_url=fixed_target(contract.source_id).url
    )
    write({**data, "version": 2, "postback_target": "fixture$probabilities"})
    assert load_contract(contract.source_id).postback_target == "fixture$probabilities"
    v3 = {
        **data,
        "version": 3,
        "postback_target": "fixture$probabilities",
        "session_path": "/User/QuikStrikeView.aspx",
    }
    assert load_contract(contract.source_id).session_path is None
    write(v3)
    assert load_contract(contract.source_id).session_path == "/User/QuikStrikeView.aspx"
    for invalid in (
        None,
        "/User/QuikStrikeTools.aspx",
        "/User/Other.aspx",
        "https://example.test/",
    ):
        write({**v3, "session_path": invalid})
        with pytest.raises(SchemaChanged):
            load_contract(contract.source_id)
    write({k: v for k, v in v3.items() if k != "session_path"})
    with pytest.raises(SchemaChanged):
        load_contract(contract.source_id)
    write({**data, "version": 2})
    with pytest.raises(SchemaChanged):
        load_contract(contract.source_id)
    write({**data, "version": 2, "postback_target": "arbitrary javascript()"})
    with pytest.raises(SchemaChanged):
        load_contract(contract.source_id)
    v5 = {
        **data,
        "version": 5,
        "session_path": "/User/QuikStrikeView.aspx",
        "meeting_targets": ["fixture$meetingA", "fixture$meetingB"],
        "selectors": {
            "iframe": "#frame",
            "root": "#rates",
            "table": "table",
            "meeting_tabs": "a.meeting",
            "meeting_date": "#date",
        },
        "meeting_date_format": "numeric_dmy",
        "futures_price_header": None,
        "current_probability_header": "NOW *",
    }
    write(v5)
    grouped = load_contract(contract.source_id)
    assert grouped.grouped_current_view
    assert grouped.meeting_targets == ("fixture$meetingA", "fixture$meetingB")
    for changed in (
        {"current_probability_header": "Now"},
        {"meeting_date_format": "iso"},
        {"meeting_targets": ["fixture$meetingA", "fixture$meetingA"]},
        {"version": 4},
    ):
        write({**v5, **changed})
        with pytest.raises(SchemaChanged):
            load_contract(contract.source_id)
    write({**data, "render_mode": "static"})
    with pytest.raises(SchemaChanged, match="normal browser"):
        load_contract(contract.source_id)
    write(
        {
            **data,
            "selectors": {k: v for k, v in contract.selectors.items() if k != "probabilities_tab"},
        }
    )
    with pytest.raises(SchemaChanged):
        load_contract(contract.source_id)


def test_worker_requires_reviewed_egress(monkeypatch, fixture):
    from autoaxe_scraper import worker

    contract, _ = fixture
    monkeypatch.delenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", raising=False)
    broker = MagicMock()
    with pytest.raises(worker.BrokerError, match="egress"):
        worker.run_once(broker, "cme_fedwatch", contract=contract)
    broker.post.assert_not_called()
    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    monkeypatch.setenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED", "1")
    with pytest.raises(worker.BrokerError, match="reviewed FedWatch browser"):
        worker.run_once(broker, "cme_fedwatch", contract=contract)
    broker.post.assert_not_called()


def test_browser_fence_rejects_unexpected_navigation(fixture):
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


@pytest.mark.parametrize("when", ["before", "after", "transport_error", "teardown"])
def test_websocket_attempt_discards_capture_including_teardown(monkeypatch, fixture, when):
    from autoaxe_scraper import fedwatch_browser as browser
    from autoaxe_scraper.transport import SourceBlocked

    contract, _ = reviewed_fixture(fixture)
    context, page, ws = MagicMock(), MagicMock(), MagicMock()
    page.context = context
    candidate = MagicMock(return_value={"value": "7.0"})
    monkeypatch.setattr(browser, "read_visible", candidate)
    monkeypatch.setattr(browser, "public_addresses", lambda _host: ["203.0.113.1"])
    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    monkeypatch.setenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED", "1")

    def deny():
        pattern, handler = context.route_web_socket.call_args.args
        assert pattern == "**/*"
        handler(ws)

    class Session:
        def __init__(self, **kwargs):
            self.context = context

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            if when == "teardown":
                deny()

        def fetch(self, url, *, page_setup, page_action):
            page_setup(page)
            if when == "before":
                deny()
            page_action(page)
            if when in ("after", "transport_error"):
                deny()
            if when == "transport_error":
                raise OSError("synthetic transport fault")
            return MagicMock(status=200, url=url)

    monkeypatch.setattr(browser, "DynamicSession", Session)
    with pytest.raises(SourceBlocked, match="WebSocket outside reviewed scope"):
        browser.fetch_rendered(contract, permit=lambda: None)
    assert candidate.call_count == (0 if when == "before" else 1)
    assert ws.mock_calls == []


def test_websocket_fence_preserves_prior_failure_and_denies_later_requests(fixture):
    from autoaxe_scraper import fedwatch_browser as browser
    from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked

    contract, _ = fixture
    context, ws = MagicMock(), MagicMock()
    fence = browser.Fence(contract.frame_url)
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


@pytest.mark.parametrize("key", ["insid", "qsid", "QSId", "%71sid"])
def test_manifest_cannot_pin_session_identifier(fixture, key):
    contract, _ = fixture
    with pytest.raises(SchemaChanged, match="session-specific"):
        fedwatch.frame_url(f"{contract.frame_url}&{key}=synthetic")


@pytest.mark.parametrize(
    "suffix,accepted",
    [
        ("&insid=123&qsid=11111111-2222-3333-4444-555555555555", True),
        ("&insid=123&qsid=11111111-2222-3333-4444-555555555555&extra=1", False),
        ("&insid=123&insid=456&qsid=11111111-2222-3333-4444-555555555555", False),
        ("&insid=123&qsid=invalid", False),
        ("&qsid=11111111-2222-3333-4444-555555555555", False),
    ],
)
def test_session_url_matches(fixture, suffix, accepted):
    contract, _ = fixture
    assert fedwatch.session_url_matches(contract.frame_url, contract.frame_url + suffix) is accepted


def test_session_v2_does_not_support_observed_view_path(fixture):
    # Session 36 observed a different document path in the public UI.
    # Do not mistake same-path synthetic success for live compatibility.
    contract, _ = fixture
    assert contract.frame_url
    changed = contract.frame_url.replace("QuikStrikeTools.aspx", "QuikStrikeView.aspx")
    changed += "&insid=123&qsid=11111111-2222-3333-4444-555555555555"
    assert not fedwatch.session_url_matches(contract.frame_url, changed)
    path = "/User/QuikStrikeView.aspx"
    assert fedwatch.session_url_matches(contract.frame_url, changed, path)
    assert not fedwatch.session_url_matches(contract.frame_url, changed + "&other=1", path)
    assert not fedwatch.session_url_matches(
        contract.frame_url, changed.replace("QuikStrikeView.aspx", "Other.aspx"), path
    )
    assert not fedwatch.session_url_matches(
        contract.frame_url, changed.replace("cmegroup-tools.quikstrike.net", "example.test"), path
    )


def test_price_header_cannot_hide_target_band():
    with pytest.raises(SchemaChanged, match="cannot be a target range"):
        fedwatch.parse_display(
            "Target Rate - Probabilities",
            "375-400",
            ["Meeting Date", "375-400", "400-425"],
            [["2026-12-09", "90%", "10%"]],
            today=datetime(2026, 11, 28, tzinfo=UTC).date(),
            futures_price_header="375-400",
        )


@pytest.mark.parametrize(
    "case",
    [
        "unarmed",
        "foreign_frame",
        "wrong_target",
        "duplicate_target",
        "nonempty_argument",
        "wrong_media",
        "redirect",
        "repeated",
        "oversize",
    ],
)
def test_reviewed_postback_fails_closed(fixture, case):
    from autoaxe_scraper.fedwatch_browser import URL, Fence

    contract, _ = fixture
    assert contract.frame_url
    fence = Fence(contract.frame_url, "fixture$probabilities")
    fence.parent_frame = MagicMock()
    fence.parent_frame.url = URL
    fence.entry_frame = MagicMock()
    fence.entry_loaded = True
    session = contract.frame_url + "&insid=123&qsid=11111111-2222-3333-4444-555555555555"
    fence.session_url = session
    fence.entry_frame.url = session
    fence.entry_frame.parent_frame = fence.parent_frame
    if case != "unarmed":
        fence.arm_postback(session)
    route = MagicMock()
    req = route.request
    req.url = session
    req.method = "POST"
    req.redirected_from = None
    req.is_navigation_request.return_value = True
    req.resource_type = "document"
    req.frame = fence.entry_frame
    req.headers = {"content-type": "application/x-www-form-urlencoded"}
    req.post_data_buffer = b"__EVENTTARGET=fixture%24probabilities&__EVENTARGUMENT="
    if case == "foreign_frame":
        req.frame = MagicMock()
        req.frame.parent_frame = fence.parent_frame
        req.frame.url = session
    elif case == "wrong_target":
        req.post_data_buffer = b"__EVENTTARGET=fixture%24other&__EVENTARGUMENT="
    elif case == "duplicate_target":
        req.post_data_buffer += b"&__EVENTTARGET=fixture%24probabilities"
    elif case == "nonempty_argument":
        req.post_data_buffer += b"unexpected"
    elif case == "wrong_media":
        req.headers = {"content-type": "application/json"}
    elif case == "redirect":
        req.redirected_from = MagicMock()
    elif case == "repeated":
        fence.postback_complete = True
    elif case == "oversize":
        req.post_data_buffer += b"&extra=" + b"x" * (512 * 1024)
    fence.handle(route)
    assert fence.error is not None
    route.fetch.assert_not_called()
    route.abort.assert_called_once()


@pytest.mark.parametrize("session_path", [None, "/User/QuikStrikeView.aspx"])
def test_reviewed_flow_real_browser_offline(monkeypatch, fixture, session_path):
    """Exercise the actual fence and normal browser form, no provider requests."""
    from playwright.sync_api import sync_playwright

    from autoaxe_scraper import fedwatch_browser as browser

    contract, html = reviewed_fixture(fixture)
    contract = replace(contract, postback_target="fixture$probabilities", session_path=session_path)
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium not installed")
    assert contract.frame_url
    entry = contract.frame_url
    session = entry + "&insid=123&qsid=11111111-2222-3333-4444-555555555555"
    if session_path is not None:
        session = session.replace("/User/QuikStrikeTools.aspx", session_path)
    initial = "<script>setTimeout(()=>location.assign(" + json.dumps(session) + "), 100)</script>"
    current = (
        '<form method="post"><input type="hidden" name="__EVENTTARGET" id="target">'
        '<input type="hidden" name="__EVENTARGUMENT" id="arg" value="">'
        "<a id=\"probabilities\" href=\"javascript:__doPostBack('fixture$probabilities','')\">"
        "Probabilities</a></form>"
        '<script>function __doPostBack(t,a){document.getElementById("target").value=t;'
        'document.getElementById("arg").value=a;document.forms[0].submit()}</script>'
    )
    calls = []
    fence_state = []

    class OfflineRoute:
        def __init__(self, route):
            self.route = route
            self.request = route.request

        def fetch(self, **kwargs):
            assert kwargs == {"timeout": 4000, "max_redirects": 0, "max_retries": 0}
            key = (self.request.method, self.request.url)
            calls.append(key)
            bodies = {
                ("GET", browser.URL): f'<iframe id="frame" src="{entry}"></iframe>',
                ("GET", entry): initial,
                ("GET", session): current,
                ("POST", session): html,
            }
            body = bodies.get(key)
            response = MagicMock()
            response.status = 200 if body is not None else 404
            response.headers = {}
            response.body.return_value = (body or "").encode()
            return response

        def fulfill(self, *, response):
            self.route.fulfill(
                status=response.status, content_type="text/html", body=response.body()
            )

        def abort(self, reason):
            self.route.abort(reason)

    def configure(context, fence):
        fence_state.append(fence)
        context.route("**/*", lambda route: fence.handle(OfflineRoute(route)))
        context.route_web_socket("**/*", lambda ws: ws.close(code=1008, reason="offline"))

    monkeypatch.setattr(browser, "configure", configure)
    monkeypatch.setattr(browser, "public_addresses", lambda host: ["203.0.113.1"])
    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    monkeypatch.setenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED", "1")
    permit = MagicMock()
    result = fedwatch.fetch_fedwatch(contract, permit=permit)
    assert result["value"] == "7.0"
    assert fence_state[0].postback_complete
    assert calls == [("GET", browser.URL), ("GET", entry), ("GET", session), ("POST", session)]
    assert permit.call_count == 5


@pytest.mark.parametrize(
    "method, suffix, reason",
    [
        ("GET", "&insid=fixture&qsid=fixture", "navigation requires review"),
        ("POST", "", "method requires review"),
    ],
)
def test_unreviewed_browser_flow_aborts_entire_capture(fixture, method, suffix, reason):
    from autoaxe_scraper.fedwatch_browser import Fence

    contract, _ = fixture
    assert contract.frame_url
    fence = Fence(contract.frame_url)
    route = MagicMock()
    route.request.url = contract.frame_url + suffix
    route.request.method = method
    route.request.resource_type = "document"
    route.request.is_navigation_request.return_value = True
    fence.handle(route)
    assert fence.error is not None and reason in str(fence.error)
    route.fetch.assert_not_called()
    route.abort.assert_called_once()
    # A subsequent valid GET must not mask the incompatible flow.
    route.request.url = contract.frame_url
    route.request.method = "GET"
    fence.handle(route)
    route.fetch.assert_not_called()


@pytest.mark.parametrize("status", [302, 403, 429])
def test_browser_fence_stops_on_iframe_denial(fixture, status):
    from autoaxe_scraper.fedwatch_browser import Fence

    contract, _ = fixture
    assert contract.frame_url
    fence = Fence(contract.frame_url)
    route = MagicMock()
    route.request.url = contract.frame_url
    route.request.method = "GET"
    route.request.resource_type = "document"
    route.request.is_navigation_request.return_value = True
    route.fetch.return_value.status = status
    route.fetch.return_value.headers = {"retry-after": "900"} if status == 429 else {}
    fence.handle(route)
    assert fence.error is not None and fence.error.status == status
    route.fetch.assert_called_once_with(timeout=4000, max_redirects=0, max_retries=0)
    route.fulfill.assert_not_called()
    fence.handle(route)
    route.fetch.assert_called_once()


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
    from playwright.sync_api import sync_playwright

    from autoaxe_scraper import fedwatch_browser as browser

    contract, html = reviewed_fixture(fixture)
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium not installed")
    html = (
        '<button id="probabilities" onclick="document.getElementById(\'rates\').hidden=false">'
        "Probabilities</button>" + html.replace('id="rates"', 'id="rates" hidden')
    )
    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    monkeypatch.setenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED", "1")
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


@pytest.mark.parametrize("stale", [False, True])
@pytest.mark.parametrize("grouped", [False, True])
def test_reviewed_meeting_tabs_real_browser(monkeypatch, fixture, stale, grouped):
    from urllib.parse import parse_qs

    from playwright.sync_api import sync_playwright

    from autoaxe_scraper import fedwatch_browser as browser
    from autoaxe_scraper.transport import SourceBlocked

    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium not installed")
    contract, _ = fixture
    targets = ("fixture$meetingA", "fixture$meetingB", "fixture$meetingC")
    contract = replace(
        contract,
        render_mode="dynamic",
        selectors={
            "iframe": "#frame",
            "root": "#rates",
            "meeting_tabs": "a.meeting",
            "meeting_date": "#date",
            "table": "table",
        },
        session_path="/User/QuikStrikeView.aspx",
        meeting_targets=targets,
        current_probability_header="NOW *" if grouped else "Now",
        grouped_current_view=grouped,
    )
    entry = contract.frame_url
    assert entry
    session = entry.replace("QuikStrikeTools.aspx", "QuikStrikeView.aspx")
    session += "&insid=123&qsid=11111111-2222-3333-4444-555555555555"
    dates = [datetime.now(UTC).date() + timedelta(days=10 + i * 42) for i in range(3)]
    links = "".join(
        f"<a class=\"meeting\" href=\"javascript:__doPostBack('{target}','')\">"
        + (f"{day.day} {day.month}{day.year % 100:02}" if grouped else str(day))
        + "</a>"
        for target, day in zip(targets, dates, strict=True)
    )

    def html(index):
        d = dates[index]
        label = f"{d.day} {d.month} {d.year}" if grouped else str(d)
        if grouped:
            header = (
                '<tr><th rowspan="2">TARGET RATE (BPS)</th><th colspan="4">PROBABILITY(%)</th></tr>'
                "<tr><th>NOW&nbsp;*</th><th>1 DAY<br>1 1 2026</th>"
                "<th>1 WEEK<br>1 1 2026</th><th>1 MONTH<br>1 1 2026</th></tr>"
            )
            data = (
                '<tr style="display:none"><td>not visible</td><td>bad</td>'
                "<td></td><td></td><td></td></tr>"
                f"<tr><td>375-400 (Current)</td><td>{93 - index}%</td>"
                "<td>0%</td><td>0%</td><td>0%</td></tr>"
                f"<tr><td>400-425</td><td>{7 + index}%</td><td>0%</td><td>0%</td><td>0%</td></tr>"
                '<tr><td colspan="5">* Data as of 1 1 2026 11:59:51 CT</td></tr>'
            )
        else:
            header = "<tr><th>Target Rate (bps)</th><th>Now</th><th>1 Day</th></tr>"
            data = (
                f"<tr><td>375-400 (Current)</td><td>{93 - index}%</td><td>0%</td></tr>"
                f"<tr><td>400-425</td><td>{7 + index}%</td><td>0%</td></tr>"
            )
        return (
            '<form method="post"><input type="hidden" name="__EVENTTARGET" id="target">'
            '<input type="hidden" name="__EVENTARGUMENT" id="arg" value="">'
            + links
            + "</form><script>function __doPostBack(t,a){"
            'document.getElementById("target").value=t;document.forms[0].submit()}</script>'
            f'<div id="rates"><p id="date">{label}</p><table>' + header + data + "</table></div>"
        )

    calls = []

    class OfflineRoute:
        def __init__(self, route):
            self.route = route
            self.request = route.request

        def fetch(self, **kwargs):
            req = self.request
            if req.method == "POST" and req.url == session:
                target = parse_qs(req.post_data)["__EVENTTARGET"][0]
                calls.append(target)
                body = html(0 if stale else targets.index(target))
            else:
                body = {
                    browser.URL: f'<iframe id="frame" src="{entry}"></iframe>',
                    entry: "<script>setTimeout(()=>location.assign("
                    + json.dumps(session)
                    + "), 100)</script>",
                    session: html(0),
                }.get(req.url)
            response = MagicMock()
            response.status = 200 if body is not None else 404
            response.headers = {}
            response.body.return_value = (body or "").encode()
            return response

        def fulfill(self, *, response):
            self.route.fulfill(
                status=response.status, content_type="text/html", body=response.body()
            )

        def abort(self, reason):
            self.route.abort(reason)

    def configure(context, fence):
        context.route("**/*", lambda route: fence.handle(OfflineRoute(route)))
        context.route_web_socket("**/*", lambda ws: ws.close(code=1008, reason="offline"))

    monkeypatch.setattr(browser, "configure", configure)
    monkeypatch.setattr(browser, "public_addresses", lambda host: ["203.0.113.1"])
    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    monkeypatch.setenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED", "1")
    if stale:
        with pytest.raises(SourceBlocked):
            fedwatch.fetch_fedwatch(contract, permit=MagicMock())
        assert calls == [targets[1]]
    else:
        result = fedwatch.fetch_fedwatch(contract, permit=MagicMock())
        assert result["value"] == "7"
        assert len(result["details"]["meetings"]) == 3
        assert calls == list(targets[1:])
