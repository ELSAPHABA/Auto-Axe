"""Offline browser boundary and verified control-ID fixtures (no SEIBro I/O)."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from scrapling.fetchers import DynamicFetcher, StealthyFetcher

browser = pytest.importorskip("autoaxe_scraper.seibro_browser", exc_type=ImportError)
sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright


def _single_ticket() -> dict:
    return {
        "country": "US",
        "period": "1",
        "basis": "4",
        "permission_version": 1,
        "deadline": (datetime.now(UTC) + timedelta(seconds=120)).isoformat(),
    }


def test_seibro_fetcher_preflight_then_dynamic_one_page(monkeypatch):
    events = []
    page = MagicMock()
    page.url = browser.SOURCE_URL

    def probe():
        events.append("fetcher")

    def dynamic(url, **kwargs):
        events.append("dynamic")
        assert url == browser.SOURCE_URL
        assert kwargs["google_search"] is False
        assert kwargs["additional_args"]["chromium_sandbox"] is True
        kwargs["page_setup"](page)
        kwargs["page_action"](page)
        return SimpleNamespace(
            status=200, url=url, history=False, headers={"content-type": "text/html"}
        )

    monkeypatch.setattr(browser, "_preflight", probe)
    monkeypatch.setattr(DynamicFetcher, "fetch", dynamic)
    monkeypatch.setattr(StealthyFetcher, "fetch", lambda *_a, **_k: pytest.fail("stealth"))
    monkeypatch.setattr(
        browser, "capture_page", lambda *_a, **_k: events.append("capture") or {"ok": True}
    )
    assert browser.capture(_single_ticket()) == {"ok": True}
    assert events == ["fetcher", "dynamic", "capture"]
    assert page.context.route.call_count >= 2
    page.context.route_web_socket.assert_called_once()


def test_seibro_all_scopes_one_dynamic_page(monkeypatch):
    events = []
    page = MagicMock()
    page.url = browser.SOURCE_URL
    monkeypatch.setattr(browser, "_preflight", lambda: events.append("fetcher"))

    def dynamic(url, **kwargs):
        events.append("dynamic")
        kwargs["page_setup"](page)
        kwargs["page_action"](page)
        return SimpleNamespace(
            status=200, url=url, history=False, headers={"content-type": "text/html"}
        )

    monkeypatch.setattr(DynamicFetcher, "fetch", dynamic)
    monkeypatch.setattr(
        browser,
        "capture_page",
        lambda page, country, period, basis, **kwargs: (
            events.append((period, basis, id(page))) or {"period_code": period, "rank_basis": basis}
        ),
    )
    ticket = daily_ticket()
    result = browser.capture(ticket)
    assert len(result["captures"]) == 15
    assert events[:2] == ["fetcher", "dynamic"]
    assert [(item[0], item[1]) for item in events[2:]] == [
        (v["period"], v["basis"]) for v in ticket["scopes"]
    ]
    assert len({item[2] for item in events[2:]}) == 1


@pytest.mark.parametrize("status", [401, 403, 418, 429, 500])
def test_seibro_preflight_http_rejection_never_launches_browser(monkeypatch, status):
    from autoaxe_scraper.transport import ProviderHTTPError

    monkeypatch.setattr(
        browser, "_preflight", lambda: (_ for _ in ()).throw(ProviderHTTPError(status, None))
    )
    monkeypatch.setattr(DynamicFetcher, "fetch", lambda *_a, **_k: pytest.fail("dynamic"))
    monkeypatch.setattr(StealthyFetcher, "fetch", lambda *_a, **_k: pytest.fail("stealth"))
    with pytest.raises(ProviderHTTPError) as caught:
        browser.capture(_single_ticket())
    assert caught.value.status == status


def test_seibro_transport_failure_stealth_only_when_egress_verified(monkeypatch):
    events = []
    monkeypatch.setattr(browser, "_preflight", lambda: events.append("fetcher"))
    monkeypatch.setattr(
        browser,
        "_capture_browser",
        lambda country, scopes, deadline, *, stealth: (
            events.append("stealth" if stealth else "dynamic")
            or ({"ok": True} if stealth else (_ for _ in ()).throw(OSError("transport")))
        ),
    )
    monkeypatch.delenv("AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED", raising=False)
    with pytest.raises(OSError):
        browser.capture(_single_ticket())
    assert events == ["fetcher", "dynamic"]
    events.clear()
    monkeypatch.setenv("AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED", "1")
    assert browser.capture(_single_ticket()) == {"ok": True}
    assert events == ["fetcher", "dynamic", "stealth"]


def test_seibro_failed_capture_or_schema_is_terminal(monkeypatch):
    stages = []
    monkeypatch.setenv("AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED", "1")
    monkeypatch.setattr(browser, "_preflight", lambda: None)
    monkeypatch.setattr(
        browser,
        "_capture_browser",
        lambda country, scopes, deadline, *, stealth: (
            stages.append(stealth) or (_ for _ in ()).throw(ValueError("incomplete result"))
        ),
    )
    with pytest.raises(ValueError, match="incomplete result"):
        browser.capture(_single_ticket())
    assert stages == [False]


def test_seibro_dynamic_http_418_is_terminal(monkeypatch):
    from autoaxe_scraper.transport import ProviderHTTPError

    monkeypatch.setattr(browser, "_preflight", lambda: None)
    monkeypatch.setenv("AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED", "1")
    monkeypatch.setattr(
        DynamicFetcher,
        "fetch",
        lambda url, **kwargs: SimpleNamespace(status=418, url=url, history=False, headers={}),
    )
    monkeypatch.setattr(StealthyFetcher, "fetch", lambda *_a, **_k: pytest.fail("stealth"))
    with pytest.raises(ProviderHTTPError) as caught:
        browser.capture(_single_ticket())
    assert caught.value.status == 418


def test_seibro_fallback_never_enabled_after_fence_failure(monkeypatch):

    monkeypatch.setenv("AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED", "1")
    monkeypatch.setattr(browser, "_preflight", lambda: None)

    def broken(url, **kwargs):
        page = MagicMock()
        page.url = browser.SOURCE_URL
        kwargs["page_setup"](page)
        raise TimeoutError("route failed")

    monkeypatch.setattr(DynamicFetcher, "fetch", broken)
    monkeypatch.setattr(StealthyFetcher, "fetch", lambda *_a, **_k: pytest.fail("stealth"))
    monkeypatch.setattr(
        browser, "configure_context", lambda ctx, deadline: SimpleNamespace(failed=True)
    )
    with pytest.raises(ValueError, match="fence"):
        browser.capture(_single_ticket())


@pytest.mark.parametrize("when", ["before", "after", "transport_error"])
def test_websocket_attempt_discards_capture_and_never_falls_back(monkeypatch, when):
    page, ws = MagicMock(), MagicMock()
    page.url = browser.SOURCE_URL
    candidate = MagicMock(return_value={"ok": True})
    monkeypatch.setattr(browser, "capture_page", candidate)
    monkeypatch.setattr(browser, "_preflight", lambda: None)
    monkeypatch.setenv("AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED", "1")

    def dynamic(url, **kwargs):
        kwargs["page_setup"](page)
        _, deny = page.context.route_web_socket.call_args.args
        if when == "before":
            deny(ws)
        kwargs["page_action"](page)
        if when != "before":
            deny(ws)
        if when == "transport_error":
            raise OSError("synthetic transport fault")
        return SimpleNamespace(status=200, url=url, history=False, headers={})

    monkeypatch.setattr(DynamicFetcher, "fetch", dynamic)
    monkeypatch.setattr(StealthyFetcher, "fetch", lambda *_a, **_k: pytest.fail("stealth"))
    with pytest.raises(ValueError, match="fence|capture|blocked"):
        browser.capture(_single_ticket())
    assert candidate.call_count == (0 if when == "before" else 1)
    assert ws.mock_calls == []


def test_seibro_stealth_fetcher_uses_same_fenced_visible_page(monkeypatch):
    page = MagicMock()
    page.url = browser.SOURCE_URL
    recorded = []

    def fake_stealth(url, **kwargs):
        recorded.append("stealth")
        assert url == browser.SOURCE_URL
        assert kwargs["solve_cloudflare"] is False
        assert kwargs["hide_canvas"] is False
        assert kwargs["additional_args"]["chromium_sandbox"] is True
        kwargs["page_setup"](page)
        kwargs["page_action"](page)
        return SimpleNamespace(
            status=200, url=url, history=False, headers={"content-type": "text/html"}
        )

    monkeypatch.setattr(StealthyFetcher, "fetch", fake_stealth)
    monkeypatch.setattr(
        browser, "capture_page", lambda *_a, **_k: recorded.append("visible UI") or {"ok": True}
    )
    result = browser._capture_browser(
        "US",
        [("1", "4")],
        datetime.now(UTC) + timedelta(seconds=110),
        stealth=True,
    )
    assert result == {"ok": True}
    assert recorded == ["stealth", "visible UI"]
    assert page.context.route.call_count >= 2
    page.context.route_web_socket.assert_called_once()


def test_seibro_preflight_is_exact_html_get(monkeypatch):
    calls = []

    def fetch(url, maximum, media):
        calls.append((url, maximum, media))
        return b"<html>WebSquare shell</html>"

    monkeypatch.setattr(browser, "_sync_get", fetch)
    browser._preflight()
    assert calls == [(browser.SOURCE_URL, 65_536, "html")]


def test_seibro_cli_requires_independent_egress_review(monkeypatch):
    import sys

    monkeypatch.setattr(sys, "argv", ["seibro_browser", "--reserved-capture"])
    monkeypatch.delenv("AUTOAXE_SEIBRO_BROWSER_EGRESS_VERIFIED", raising=False)
    monkeypatch.setattr(browser, "capture", lambda ticket: pytest.fail("unverified launch"))
    with pytest.raises(SystemExit, match="blocked or invalid"):
        browser.main()


@pytest.mark.parametrize(
    "url",
    [
        "http://seibro.or.kr/",
        "https://seibro.or.kr.example.com/",
        "https://seibro.or.kr@127.0.0.1/",
        "https://seibro.or.kr:8443/",
        "https://user@seibro.or.kr/",
        "wss://seibro.or.kr/",
        "https://127.0.0.1/",
        "https://localhost/",
        "file:///etc/passwd",
    ],
)
def test_disallowed_scheme_host_port(url):
    route = MagicMock()
    route.request.url = url
    route.request.method = "GET"
    route.request.is_navigation_request.return_value = False
    browser.RequestFence().handle(route)
    route.abort.assert_called_once()
    route.fetch.assert_not_called()


def test_ui_request_forwarding_and_redirect_denial():
    route = MagicMock()
    route.request.url = browser.SOURCE_URL
    route.request.method = "GET"
    route.request.is_navigation_request.return_value = True
    response = route.fetch.return_value
    response.url = browser.SOURCE_URL
    response.status = 200
    response.body.return_value = b"fixture"
    fence = browser.RequestFence()
    fence.handle(route)
    route.fetch.assert_called_once_with(timeout=10_000, max_redirects=0, max_retries=0)
    route.fulfill.assert_called_once_with(response=response)
    response.dispose.assert_called_once()
    assert fence.bytes == 7 and not fence.failed
    response.status = 302
    fence.handle(route)
    assert fence.failed
    route.abort.assert_called_once()
    assert route.fulfill.call_count == 1


def test_long_settlement_query_timeout_is_bounded_by_reservation():
    route = MagicMock()
    route.request.url = browser.SOURCE_URL
    route.request.method = "POST"
    route.request.resource_type = "xhr"
    route.request.is_navigation_request.return_value = False
    response = route.fetch.return_value
    response.url = browser.SOURCE_URL
    response.status = 200
    response.body.return_value = b"fixture"
    browser.RequestFence().handle(route)
    route.fetch.assert_called_once_with(
        timeout=browser.QUERY_REQUEST_TIMEOUT_MS, max_redirects=0, max_retries=0
    )
    route.fetch.reset_mock()
    fence = browser.RequestFence(datetime.now(UTC) + timedelta(seconds=5))
    fence.handle(route)
    assert 0 < route.fetch.call_args.kwargs["timeout"] <= 5000
    assert route.fetch.call_args.kwargs["max_retries"] == 0
    assert route.fetch.call_args.kwargs["max_redirects"] == 0


def test_one_year_live_budget_remains_bounded_without_retries():
    # A real one-year UI POST hit the previous 90s ceiling on 2026-12-04.
    assert browser.QUERY_REQUEST_TIMEOUT_MS == 180_000
    assert browser.QUERY_TIMEOUT_SECONDS == 195
    assert browser.MAX_SINGLE_SECONDS == 260
    assert browser.MAX_BATCH_SECONDS == 930
    assert browser.QUERY_REQUEST_TIMEOUT_MS < browser.MAX_SINGLE_SECONDS * 1000
    assert browser.MAX_REQUESTS == 400
    assert browser.MAX_TOTAL == 48 * 1024 * 1024


def test_websocket_denies_capture_without_connect_or_close_and_no_cross_navigation():
    context = MagicMock()
    fence = browser.configure_context(context)
    pattern, handler = context.route_web_socket.call_args.args
    assert pattern == "**/*"
    socket = MagicMock()
    handler(socket)
    assert fence.failed
    assert socket.mock_calls == []
    valid = MagicMock()
    valid.request.url = browser.SOURCE_URL
    valid.request.method = "GET"
    fence.handle(valid)
    valid.fetch.assert_not_called()
    valid.abort.assert_called_once()
    route = MagicMock()
    route.request.url = "https://seibro.or.kr/other"
    route.request.method = "GET"
    route.request.is_navigation_request.return_value = True
    browser.RequestFence().handle(route)
    route.fetch.assert_not_called()


def test_missing_or_expired_ticket_never_launches(monkeypatch):
    launch = MagicMock()
    monkeypatch.setattr(DynamicFetcher, "fetch", launch)
    with pytest.raises(ValueError):
        browser.capture({})
    with pytest.raises(ValueError):
        browser.capture(
            {
                "country": "US",
                "period": "1",
                "basis": "4",
                "permission_version": 1,
                "deadline": (datetime.now(UTC) - timedelta(seconds=1)).isoformat(),
            }
        )
    launch.assert_not_called()


def html_fixture(basis):
    # Synthetic amounts/ISINs. Exact known DOM IDs and visible header labels.
    headers = list(browser.HEADER)
    hidden = {
        "1": {"매도결제", "매수+매도결제", "순매수결제"},
        "2": {"매수결제", "매수+매도결제", "순매수결제"},
        "3": {"순매수결제"},
        "4": {"매수+매도결제"},
    }[basis]
    header_html = "".join(
        f'<th style="display:none">{label}</th>' if label in hidden else f"<th>{label}</th>"
        for label in headers
    )
    rows = []
    for rank in range(1, 51):
        buy = 1000 - rank
        cells = [
            str(rank),
            "미국",
            f"US{rank:09d}0",
            "Fixture",
            str(buy),
            "100",
            str(buy + 100),
            str(buy - 100),
        ]
        rows.append(
            "<tr>"
            + "".join(
                '<td style="display:none">DO NOT READ</td>'
                if label in hidden
                else f"<td>{value}</td>"
                for label, value in zip(headers, cells, strict=True)
            )
            + "</tr>"
        )
    html = (
        '<input type="radio" id="a1_radio1_input_0" name="settlement" value="2">'
        '<input type="radio" id="area_radio_input_1" name="country" value="US">'
        f'<input type="radio" id="area_radio_2_input_{int(basis) - 1}" '
        f'name="basis" value="{basis}">'
        '<select id="sd1_selectbox1_input_0"><option>1개월</option><option>1주</option></select>'
        '<input id="sd1_inputCalendar1_input" value="2026/11/10">'
        '<input id="sd1_inputCalendar2_input" value="2026/11/17">'
        '<div id="DDD1">단위 : USD</div>'
        f'<table id="grid2_head_table"><tr>{header_html}</tr></table>'
        '<table id="grid2_body_table" style="width:500px;height:10px">'
        '<tbody id="grid2_body_tbody"></tbody></table>'
        '<button id="image2">조회</button>'
        '<script>window.clicks=0;document.querySelector("#image2").onclick=()=>{'
        'window.clicks++;document.querySelector("#grid2_body_tbody").innerHTML='
        f"`{''.join(rows)}`;"
        "};</script>"
    )
    return html


@pytest.mark.parametrize("delta,accepted", [(-1, True), (0, True), (1, True), (2, False)])
def test_visible_net_whole_dollar_rounding(delta, accepted):
    labels = list(browser.HEADER)[:4] + ["매수결제", "매도결제", "순매수결제"]
    header = "".join(f"<th>{label}</th>" for label in labels)
    rows = []
    for rank in range(1, 51):
        cells = [
            str(rank),
            "미국",
            f"US{rank:09d}0",
            "Fixture",
            str(1000 - rank),
            "100",
            str(900 - rank + delta),
        ]
        rows.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    html = f"<table><thead><tr>{header}</tr></thead><tbody>{''.join(rows)}</tbody></table>"
    if accepted:
        parsed = browser._grid(html, "4")
        assert parsed[0]["SUM_FRSEC_NET_BUY_AMT"] == str(899 + delta)
        assert parsed[0]["SUM_FRSEC_TOT_AMT"] == "1099"
    else:
        with pytest.raises(ValueError, match="net mismatch"):
            browser._grid(html, "4")
    if delta == 1:
        with pytest.raises(ValueError, match="net mismatch"):
            browser._grid(html.replace("<td>999</td>", "<td>998.5</td>", 1), "4")


@pytest.mark.parametrize(
    "basis,derived",
    [
        ("1", None),
        ("2", None),
        ("3", "net_buy_settlement_usd"),
        ("4", "gross_settlement_usd"),
    ],
)
def test_local_chromium_fixture_visible_ui_only(basis, derived):
    # No navigation or external resources. Fail if any request is attempted.
    with sync_playwright() as pw:
        if not __import__("pathlib").Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium binary is not installed")
        instance = pw.chromium.launch(headless=True, chromium_sandbox=True)
        try:
            context = instance.new_context(accept_downloads=False, service_workers="block")
            requests = []

            def deny(route):
                requests.append(route.request.url)
                route.abort()

            context.route("**/*", deny)
            page = context.new_page()
            page.set_content(html_fixture(basis))
            candidate = browser.capture_page(page, "US", "1", basis)
            assert page.evaluate("window.clicks") == 1
            assert requests == []
            assert candidate["capture_mode"] == "browser_capture"
            assert candidate["derived_amount"] == derived
            assert candidate["period_start"] == "2026-11-10"
            assert candidate["as_of_date_kst"] == "2026-11-17"
            assert len(candidate["rows"]) == 50
            row = candidate["rows"][0]
            if basis in ("1", "2"):
                assert candidate["amount_coverage"] == ("buy_only" if basis == "1" else "sell_only")
                assert row["buy_settlement_usd"] == ("999" if basis == "1" else None)
                assert row["sell_settlement_usd"] == ("100" if basis == "2" else None)
                assert row["gross_settlement_usd"] is row["net_buy_settlement_usd"] is None
            else:
                assert row["gross_settlement_usd"] == "1099"
                assert row["net_buy_settlement_usd"] == "899"
        finally:
            instance.close()


def daily_ticket():
    return {
        "country": "US",
        "scopes": [
            {"period": str(period), "basis": basis}
            for basis in ("1", "2", "4")
            for period in range(1, 6)
        ],
        "permission_version": 1,
        "deadline": (datetime.now(UTC) + timedelta(seconds=500)).isoformat(),
    }


def test_batch_reservation_requires_complete_unique_us_scopes(monkeypatch):
    launch = MagicMock()
    monkeypatch.setattr(DynamicFetcher, "fetch", launch)
    ticket = daily_ticket()
    assert set(browser._reservation(ticket)[1]) == set(browser.DAILY_SCOPES)
    for invalid in (
        ticket | {"country": "ALL"},
        ticket | {"scopes": ticket["scopes"][:-1]},
        ticket | {"scopes": ticket["scopes"][:-1] + ticket["scopes"][:1]},
        ticket
        | {
            "deadline": (
                datetime.now(UTC) + timedelta(seconds=browser.MAX_BATCH_SECONDS + 1)
            ).isoformat()
        },
        ticket | {"deadline": datetime.now().isoformat()},
    ):
        with pytest.raises(ValueError):
            browser.capture(invalid)
    launch.assert_not_called()


def batch_html_fixture():
    # All rows are intentionally identical for a given basis across periods.
    # A query-specific busy lifecycle and complete row replacement supplies
    # the evidence for accepting those identical results.
    return """
    <input type="radio" id="a1_radio1_input_0" name="settlement" value="2">
    <input type="radio" id="area_radio_input_1" name="country" value="US">
    <input type="radio" id="area_radio_2_input_0" name="basis" value="1">
    <input type="radio" id="area_radio_2_input_1" name="basis" value="2">
    <input type="radio" id="area_radio_2_input_3" name="basis" value="4">
    <select id="sd1_selectbox1_input_0">
        <option>1주</option><option>1개월</option><option>3개월</option>
        <option>6개월</option><option>1년</option>
    </select>
    <input id="sd1_inputCalendar1_input" value="2026/11/10">
    <input id="sd1_inputCalendar2_input" value="2026/11/17">
    <div id="DDD1">단위 : USD</div>
    <table id="grid2_head_table"><tr></tr></table>
    <table id="grid2_body_table" style="width:500px;height:10px" aria-busy="false">
        <tbody id="grid2_body_tbody"></tbody>
    </table>
    <button id="image2">조회</button>
    <script>
    const grid = document.querySelector('#grid2_body_table');
    const select = document.querySelector('#sd1_selectbox1_input_0');
    select.onchange = () => {
        document.querySelector('#sd1_inputCalendar1_input').value =
            ['2026/11/10','2026/10/17','2026/08/17','2026/05/17','2025/11/17']
            [select.selectedIndex];
    };
    const headings = ['순위','국가','종목코드','종목명','매수결제','매도결제',
        '매수+매도결제','순매수결제'];
    window.clicks = 0;
    document.querySelector('#image2').onclick = () => {
        window.clicks++;
        const basis = document.querySelector('input[name=basis]:checked').value;
        const visible = {1:[0,1,2,3,4],2:[0,1,2,3,5],4:[0,1,2,3,4,5,7]}[basis];
        grid.setAttribute('aria-busy','true');
        document.querySelector('#grid2_head_table tr').innerHTML =
            headings.map((value,index) => visible.includes(index) ?
                '<th>'+value+'</th>' : '<th style="display:none">HIDDEN</th>').join('');
        document.querySelector('#grid2_body_tbody').innerHTML =
            Array.from({length:50},(_,index) => {
                const rank = index+1;
                const buy = 1000-rank*2, sell = 100-rank;
                const values = [rank,'미국','US'+String(rank).padStart(9,'0')+'0',
                    'A &amp; B &lt;Fixture&gt;',buy,sell,buy+sell,buy-sell];
                return '<tr>'+values.map((value,i) => visible.includes(i) ?
                    '<td>'+value+'</td>' : '<td style="display:none">DO NOT READ</td>')
                    .join('')+'</tr>';
            }).join('');
        grid.setAttribute('aria-busy','false');
    };
    </script>
    """


def test_daily_batch_chromium_all_15_scopes(monkeypatch):
    requests = []
    contexts = []
    monkeypatch.setattr(browser, "_preflight", lambda: None)

    def local_only(context, deadline=None):
        contexts.append(context)

        def serve(route):
            requests.append(route.request.url)
            if route.request.url == browser.SOURCE_URL:
                route.fulfill(
                    status=200, content_type="text/html; charset=utf-8", body=batch_html_fixture()
                )
            else:
                route.abort()

        context.route("**/*", serve)
        context.route_web_socket("**/*", lambda ws: ws.close())
        return browser.RequestFence(deadline)

    monkeypatch.setattr(browser, "configure_context", local_only)
    ticket = daily_ticket()
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium binary is not installed")
    result = browser.capture(ticket)
    assert set(result) == {"captures"}
    captures = result["captures"]
    assert len(contexts) == 1 and requests == [browser.SOURCE_URL]
    assert len(captures) == 15
    assert [(item["period_code"], item["rank_basis"]) for item in captures] == [
        (scope["period"], scope["basis"]) for scope in ticket["scopes"]
    ]
    assert len({item["period_start"] for item in captures}) == 5
    for item in captures:
        assert item["country_code"] == "US" and len(item["rows"]) == 50
        row = item["rows"][0]
        assert row["security_name"] == "A & B <Fixture>"
        if item["rank_basis"] == "1":
            assert row["buy_settlement_usd"] == "998"
            assert row["sell_settlement_usd"] is None
        elif item["rank_basis"] == "2":
            assert row["sell_settlement_usd"] == "99"
            assert row["buy_settlement_usd"] is None
        else:
            assert row["net_buy_settlement_usd"] == "899"
            assert row["gross_settlement_usd"] == "1097"


@pytest.mark.parametrize("repaint", [False, True])
def test_identical_without_completion_is_rejected(monkeypatch, repaint):
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium binary is not installed")
        instance = pw.chromium.launch(headless=True, chromium_sandbox=True)
        try:
            context = instance.new_context(accept_downloads=False, service_workers="block")
            context.route("**/*", lambda route: route.abort())
            page = context.new_page()
            page.set_content(batch_html_fixture())
            browser.capture_page(page, "US", "1", "1")
            # Even replacing all old nodes with identical text cannot establish
            # completion without the explicit post-click busy lifecycle.
            if repaint:
                page.evaluate("""() => {
                    document.querySelector('#image2').onclick = () => {
                        const body = document.querySelector('#grid2_body_tbody');
                        body.innerHTML = body.innerHTML;
                    };
                }""")
            else:
                page.evaluate("document.querySelector('#image2').onclick = () => {}")
            monkeypatch.setattr(browser, "QUERY_TIMEOUT_SECONDS", 1.5)
            with pytest.raises(ValueError, match="fresh complete result"):
                browser.capture_page(page, "US", "2", "1")
        finally:
            instance.close()


def test_visibility_toggle_without_query_data_change_is_rejected(monkeypatch):
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium binary is not installed")
        instance = pw.chromium.launch(headless=True, chromium_sandbox=True)
        try:
            context = instance.new_context(accept_downloads=False, service_workers="block")
            context.route("**/*", lambda route: route.abort())
            page = context.new_page()
            page.set_content(batch_html_fixture())
            browser.capture_page(page, "US", "1", "1")
            # Pretend the old grid holds a hidden stale sell column. Merely
            # showing it after the click is not evidence of a new ranking.
            page.evaluate("""() => {
                const head = document.querySelector('#grid2_head_table tr').children;
                head[5].textContent = '매도결제';
                const rows = document.querySelector('#grid2_body_tbody').children;
                for (let i = 0; i < rows.length; i++) rows[i].children[5].textContent = 100-i;
                document.querySelector('#image2').onclick = () => {
                    head[4].style.display = 'none';
                    head[5].style.display = '';
                    for (const row of rows) {
                        row.children[4].style.display = 'none';
                        row.children[5].style.display = '';
                    }
                };
            }""")
            monkeypatch.setattr(browser, "QUERY_TIMEOUT_SECONDS", 1.5)
            with pytest.raises(ValueError, match="fresh complete result"):
                browser.capture_page(page, "US", "1", "2")
        finally:
            instance.close()
