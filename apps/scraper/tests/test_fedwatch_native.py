"""Real Chromium against an isolated HTTPS fixture and strict v6 policy tests."""

import base64
import hashlib
import json
import shutil
import ssl
import subprocess
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from playwright.sync_api import BrowserType, sync_playwright

from autoaxe_scraper import fedwatch
from autoaxe_scraper import fedwatch_browser as browser
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.reviewed_dom import DOMContract
from autoaxe_scraper.transport import SourceBlocked

native = import_module("autoaxe_scraper.fedwatch_native")

ENTRY = "https://cmegroup-tools.quikstrike.net" + native.TOOLS + "?fixture=1"
TOOLS = ENTRY + "&insid=123&qsid=11111111-2222-3333-4444-555555555555"
VIEW = TOOLS.replace(native.TOOLS, native.VIEW)
POST_VIEW = VIEW.split("?")[0] + "?" + "&".join(reversed(urlsplit(VIEW).query.split("&")))
LOGIN = (
    TOOLS.replace(native.TOOLS, native.LOGIN)
    + "&ReturnUrl="
    + quote(native.TOOLS + "?" + urlsplit(TOOLS).query, safe="")
)
TARGETS = tuple(f"fixture$meeting{i}" for i in range(8))


def contract():
    return DOMContract(
        "cme_fedwatch",
        1,
        datetime.now(UTC) + timedelta(days=1),
        {
            "iframe": "#frame",
            "root": "#rates",
            "table": "table",
            "meeting_tabs": "a.meeting",
            "meeting_date": "#date",
        },
        ENTRY,
        "dynamic",
        meeting_date_format="numeric_dmy",
        session_path=native.VIEW,
        meeting_targets=TARGETS,
        current_probability_header="NOW *",
        grouped_current_view=True,
        native_redirect_flow=True,
    )


def test_rendered_view_identity_and_scope():
    monitor = native.BrowserDiagnostics(browser.URL, MagicMock())
    assert native.view_url(VIEW)
    assert native.view_url(POST_VIEW)
    assert not native.view_url(TOOLS)
    assert not native.view_url(VIEW.replace("quikstrike.net", "example.test"))
    assert monitor.scope(ENTRY)
    assert not monitor.scope("https://example.test/escape")
    assert not monitor.scope("http://cmegroup-tools.quikstrike.net/")
    assert not monitor.scope("https://cmegroup-tools.quikstrike.net:444/")


def test_direct_native_capture_rejects_non_china_parent_before_browser():
    permit = MagicMock()
    korean = replace(
        contract(),
        parent_url="https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html",
    )
    with pytest.raises(SourceBlocked, match="unreviewed FedWatch parent URL"):
        native.fetch_native(korean, permit=permit)
    permit.assert_not_called()


def test_frame_discovery_traverses_all_origins_and_ignores_non_widgets():
    seen: list[str] = []

    def frame(url: str, *, has_meetings: bool, body: str):
        fake = SimpleNamespace(url=url)

        def locator(selector):
            if selector == "body":

                def inner_text(*, timeout):
                    assert timeout == 1000
                    seen.append(url)
                    return body

                return SimpleNamespace(inner_text=inner_text)
            assert "lbMeeting" in selector
            return SimpleNamespace(count=lambda: int(has_meetings))

        fake.locator = locator
        return fake

    parent = frame(browser.URL, has_meetings=False, body="EASE " * 150)
    foreign = frame("https://example.test/advertisement", has_meetings=False, body="EASE " * 150)
    widget = frame(VIEW, has_meetings=True, body="EASE " * 150)
    assert native.rendered_widget_frame([parent, foreign, widget]) is widget
    assert seen == [browser.URL, "https://example.test/advertisement", VIEW]


def test_manifest_v6_requires_explicit_version(monkeypatch, tmp_path):
    from autoaxe_scraper.reviewed_dom import load_contract

    c = contract()
    data = dict(
        version=6,
        source_id=c.source_id,
        source_url=browser.URL,
        permission_version=c.permission_version,
        expires_at=c.expires_at.isoformat(),
        evidence_ref="synthetic fixture only",
        selectors=c.selectors,
        frame_url=c.frame_url,
        render_mode=c.render_mode,
        futures_price_header=None,
        meeting_date_format=c.meeting_date_format,
        session_path=c.session_path,
        meeting_targets=list(c.meeting_targets),
        current_probability_header="NOW *",
    )
    path = tmp_path / "manifest.json"
    monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT", str(path))
    for version in (5, 6):
        data["version"] = version
        data["meeting_date_format"] = "auto" if version == 6 else "numeric_dmy"
        data["meeting_targets"] = [] if version == 6 else list(c.meeting_targets)
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256", hashlib.sha256(raw).hexdigest())
        loaded = load_contract(c.source_id)
        assert loaded.native_redirect_flow == (version == 6)
        assert len(loaded.meeting_targets) == (0 if version == 6 else len(TARGETS))


def test_reviewed_cme_china_is_only_parent_and_requires_egress(monkeypatch, tmp_path):
    """The only permitted parent is CN; a different locale fails closed."""
    from autoaxe_scraper.policy import FEDWATCH_CN_URL
    from autoaxe_scraper.reviewed_dom import load_contract
    from autoaxe_scraper.transport import SourceBlocked

    c = contract()
    data = dict(
        version=6,
        source_id=c.source_id,
        source_url=FEDWATCH_CN_URL,
        permission_version=c.permission_version,
        expires_at=c.expires_at.isoformat(),
        evidence_ref="synthetic CN parent fixture; not a live permission grant",
        selectors=c.selectors,
        frame_url=c.frame_url,
        render_mode="dynamic",
        futures_price_header=None,
        meeting_date_format="numeric_dmy",
        session_path=native.VIEW,
        meeting_targets=list(c.meeting_targets),
        current_probability_header="NOW *",
    )
    path = tmp_path / "cn-contract.json"
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT", str(path))
    monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256", hashlib.sha256(raw).hexdigest())
    reviewed = load_contract("cme_fedwatch")
    assert reviewed.parent_url == FEDWATCH_CN_URL
    assert reviewed.native_redirect_flow is True

    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    monkeypatch.delenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED", raising=False)
    permit = MagicMock()
    with pytest.raises(SourceBlocked, match="China egress"):
        browser.fetch_rendered(reviewed, permit=permit)
    permit.assert_not_called()

    monitor = native.BrowserDiagnostics(FEDWATCH_CN_URL, permit)
    assert monitor.scope(FEDWATCH_CN_URL)
    assert browser.URL == FEDWATCH_CN_URL
    assert not monitor.scope(
        "https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html"
    )

    data["source_url"] = "https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html"
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256", hashlib.sha256(raw).hexdigest())
    with pytest.raises(SchemaChanged):
        load_contract("cme_fedwatch")

    data["source_url"] = "https://example.org/fed-watch/"
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256", hashlib.sha256(raw).hexdigest())
    with pytest.raises(SchemaChanged):
        load_contract("cme_fedwatch")


@pytest.mark.parametrize(
    "mode",
    [
        "ok",
        "optional_denied",
        "foreign_redirect",
        "unexpected_login",
        "stale",
        "wrong_postback",
        "rate_limit",
    ],
)
def test_v6_real_browser_tls_redirects(monkeypatch, tmp_path, mode):
    exercise_v6_fixture(monkeypatch, tmp_path, mode)


def test_v6_cme_china_real_browser_tls_fixture(monkeypatch, tmp_path):
    """The explicitly selected CN parent uses the same reviewed iframe fence."""
    from autoaxe_scraper.policy import FEDWATCH_CN_URL

    exercise_v6_fixture(monkeypatch, tmp_path, "ok", parent_url=FEDWATCH_CN_URL)


def test_v6_dynamic_meeting_count_not_fixed_to_eight(monkeypatch, tmp_path):
    """Reference scraper enumerates tabs from the DOM, not its manifest."""
    exercise_v6_fixture(monkeypatch, tmp_path, "ok", meeting_count=3)


def test_v6_retry_failed_meeting_via_preceding_meeting(monkeypatch, tmp_path):
    """An unsuccessful third meeting loads the second then retries the third once."""

    def capture(c):
        meetings = []
        result = native.fetch_native(c, permit=MagicMock(), observed_meetings=meetings)
        assert result["value"] == "7"
        assert len(result["details"]["meetings"]) == len(meetings) == 3
        dates = [meeting["meeting_date"] for meeting in meetings]
        assert len(set(dates)) == 3
        assert dates == sorted(dates)
        return "quarantined"

    exercise_v6_fixture(monkeypatch, tmp_path, "retry_once", capture=capture, meeting_count=3)


def test_v6_retry_exhaustion_is_bounded(monkeypatch, tmp_path):
    """A second failed attempt does not loop forever or emit partial results."""
    exercise_v6_fixture(monkeypatch, tmp_path, "retry_exhausted", meeting_count=3)


def test_v6_retry_target_even_if_previous_meeting_stays_stale(monkeypatch, tmp_path):
    """Best-effort N-1 reset must still be followed by the single N retry."""

    def capture(c):
        meetings = []
        result = native.fetch_native(c, permit=MagicMock(), observed_meetings=meetings)
        assert result["value"] == "7"
        assert len(meetings) == 3
        return "quarantined"

    exercise_v6_fixture(
        monkeypatch, tmp_path, "retry_prev_timeout", capture=capture, meeting_count=3
    )


def test_v6_missing_displayed_date_is_not_filled_from_tab(monkeypatch, tmp_path):
    """The tab title cannot turn an undated probability table into a success."""
    exercise_v6_fixture(monkeypatch, tmp_path, "missing_date", meeting_count=3)


def test_v6_browser_to_reference_json_csv_export(monkeypatch, tmp_path):
    """Actual Chromium DOM -> validated candidate -> reference-shaped files."""
    from autoaxe_scraper import fedwatch_archive as archive
    from autoaxe_scraper.fedwatch_reference import write_snapshots

    def capture(c):
        meetings = []
        parsed = native.fetch_native(c, permit=MagicMock(), observed_meetings=meetings)
        assert parsed["value"] == "7"
        assert len(meetings) == 8
        assert meetings[0]["rate_probabilities"][0]["now"] == "93"
        assert meetings[0]["rate_probabilities"][0]["day1"] == "0"
        daily, csv_path, count = write_snapshots(
            meetings, tmp_path / "exports", source_url=archive.ORIGIN
        )
        assert count == 16
        today = datetime.now(UTC).date()
        assert archive.parse_daily(daily.read_bytes(), snapshot=today, today=today)["value"] == "7"
        assert archive.parse_history(csv_path.read_bytes(), today=today)["value"] == "7"
        return "quarantined"

    exercise_v6_fixture(monkeypatch, tmp_path, "ok", capture=capture)


def test_v6_native_safe_diagnostic_checkpoint(monkeypatch, tmp_path):
    """Local-only progress reports a phase/count, never a generated session URL."""
    diagnostics = {}
    exercise_v6_fixture(monkeypatch, tmp_path, "ok", diagnostics=diagnostics)
    assert diagnostics["checkpoint"] == "complete"
    assert diagnostics["flow_phase"] == "ready"
    assert diagnostics["request_count"] >= 10
    assert diagnostics["completed_meetings"] == 8
    assert diagnostics["ease_visible"] == 1
    assert diagnostics["probability_table_visible"] == 1
    assert not any("https" in str(value) for value in diagnostics.values())
    assert "navigation" in diagnostics and "console" in diagnostics
    assert diagnostics["interception_enabled"] == 0
    assert "example.test" in diagnostics["resource_hosts"]
    assert "status" not in diagnostics


def test_native_render_budget_and_provider_resource_policy():
    assert native.STEP_TIMEOUT_MS == 30_000
    assert native.IFRAME_RENDER_TIMEOUT_MS == 180_000
    assert native.MEETING_WAIT_SECONDS == 30
    assert native.FRAME_POLL_SECONDS == 5
    assert not hasattr(native, "MAX_BROWSER_REQUESTS")
    deadline = time.monotonic() + 180
    assert 0 < native.iframe_remaining_ms(deadline) <= 30_000
    assert 170_000 < native.iframe_wait_ms(deadline) <= 180_000
    with pytest.raises(SourceBlocked, match="180-second"):
        native.iframe_remaining_ms(time.monotonic() - 1)

    monitor = native.BrowserDiagnostics(browser.URL, MagicMock())
    monitor.classify("Refused to load script because of Content Security Policy")
    monitor.classify("TypeError: sample diagnostic")
    assert monitor.console["csp"] == 1
    assert monitor.console["javascript"] == 1
    # Resource count is observational, not an upper bound on Chromium requests.
    for _ in range(600):
        monitor.request(SimpleNamespace(url="https://example.test/script.js"))
    assert monitor.requests == 600 and monitor.error is None


def exercise_v6_fixture(
    monkeypatch,
    tmp_path,
    mode,
    *,
    capture=None,
    permission_version=1,
    parent_url=None,
    diagnostics=None,
    meeting_count=None,
):
    """Shared offline upstream for parser tests and the actual worker smoke."""
    with sync_playwright() as pw:
        if not Path(pw.chromium.executable_path).is_file():
            pytest.skip("pinned Chromium not installed")
    # OpenSSL generates an ephemeral certificate; no provider requests, no
    # persistent key or trust-store modification. Map both names to loopback.
    openssl = shutil.which("openssl")
    if openssl is None:
        candidate = Path(r"C:\Program Files\Git\usr\bin\openssl.exe")
        if candidate.is_file():
            openssl = str(candidate)
        else:
            pytest.fail("OpenSSL required for local TLS fixture")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            openssl,
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=offline-fixture",
            "-days",
            "1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
    )
    pub = subprocess.check_output([openssl, "pkey", "-in", str(key), "-pubout", "-outform", "DER"])
    pin = base64.b64encode(hashlib.sha256(pub).digest()).decode()
    c = replace(
        contract(),
        permission_version=permission_version,
        parent_url=parent_url,
        meeting_targets=(),
    )
    reviewed_parent = parent_url or browser.URL
    targets = TARGETS[:meeting_count] if meeting_count is not None else TARGETS
    dates = [datetime.now(UTC).date() + timedelta(days=10 + i * 42) for i in range(len(targets))]
    links = "".join(
        f'<a class="meeting" id="{target}_lbMeeting" '
        f"href=\"javascript:__doPostBack('{target}','')\">"
        f"{d.day} {d.month}{d.year % 100:02}</a>"
        for target, d in zip(targets, dates, strict=True)
    )

    def html(index):
        d = dates[index]
        displayed_date = (
            "" if mode == "missing_date" else f'<p id="date">{d.day} {d.month} {d.year}</p>'
        )
        return (
            f'<form method="post" action="{escape(POST_VIEW)}">'
            '<input type="hidden" name="__EVENTTARGET" id="target">'
            '<input type="hidden" name="__EVENTARGUMENT" value="">' + links + "</form>"
            '<script src="https://example.test/unreviewed.js"></script>'
            '<script>fetch("/unreviewed-api").catch(()=>{})</script>'
            + (
                '<img src="/optional-denied.png">'
                '<script>fetch("/optional-auth").catch(()=>{})</script>'
                if mode == "optional_denied"
                else ""
            )
            + '<script src="/fixture.js"></script>'
            f'<div id="rates"><p>EASE</p>{displayed_date}'
            "<p>" + ("Visible official-format fixture description. " * 17) + "</p>"
            "<table>"
            '<tr><th rowspan="2">TARGET RATE (BPS)</th><th colspan="4">PROBABILITY(%)</th></tr>'
            "<tr><th>NOW *</th><th>1 DAY<br>1 1 2026</th><th>1 WEEK<br>1 1 2026</th>"
            "<th>1 MONTH<br>1 1 2026</th></tr>"
            f"<tr><td>375-400 (Current)</td><td>{93 - index}%</td>"
            "<td>0%</td><td>0%</td><td>0%</td></tr>"
            f"<tr><td>400-425</td><td>{7 + index}%</td><td>0%</td><td>0%</td><td>0%</td></tr>"
            '<tr><td colspan="5">* Data as of 1 1 2026 11:59:51 CT</td></tr></table></div>'
        )

    calls = []
    agents = []
    post_targets = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def send(self, status, body="", location=None, media="text/html"):
            raw = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(raw)))
            if location:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            url = "https://" + self.headers["Host"] + self.path
            calls.append(("GET", url))
            if url == reviewed_parent:
                agents.append(self.headers.get("User-Agent", ""))
                self.send(200, f'<iframe id="frame" src="{ENTRY}"></iframe>')
            elif url == ENTRY:
                if mode == "rate_limit":
                    self.send_response(429)
                    self.send_header("Retry-After", "1800")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send(
                    302,
                    location="https://example.test/escape" if mode == "foreign_redirect" else TOOLS,
                )
            elif url == TOOLS:
                # Cookies are set and returned by the ordinary browser, not by the adapter.
                if "fixture_session=1" in self.headers.get("Cookie", ""):
                    self.send(
                        200,
                        '<script src="https://example.test/unreviewed.js"></script>'
                        "<script>if (window.fixtureExternalLoaded) location.assign("
                        + json.dumps(VIEW)
                        + ")</script>",
                    )
                else:
                    self.send(302, location=LOGIN)
            elif url == LOGIN:
                if mode == "unexpected_login":
                    self.send(200, "<form>Login required</form>")
                else:
                    self.send_response(302)
                    self.send_header(
                        "Set-Cookie", "fixture_session=1; Path=/; Secure; SameSite=None"
                    )
                    self.send_header("Location", TOOLS)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
            elif url == VIEW:
                self.send(200, html(0))
            elif url == "https://example.test/unreviewed.js":
                self.send(
                    200, "window.fixtureExternalLoaded = true;", media="application/javascript"
                )
            elif self.path == "/optional-denied.png":
                self.send(403)
            elif self.path == "/optional-auth":
                self.send(401)
            elif self.path == "/fixture.js":
                target = "'fixture$other'" if mode == "wrong_postback" else "t"
                self.send(
                    200,
                    "function __doPostBack(t,a){"
                    f"document.getElementById('target').value={target};"
                    "document.forms[0].submit()}",
                    media="application/javascript",
                )
            else:
                self.send(404)

        def do_POST(self):
            url = "https://" + self.headers["Host"] + self.path
            raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
            calls.append(("POST", url))
            selected = parse_qs(raw).get("__EVENTTARGET", [])
            if (
                url != POST_VIEW
                or len(selected) != 1
                or selected[0]
                not in (targets if mode in {"stale", "missing_date"} else targets[1:])
            ):
                self.send(400)
            else:
                post_targets.append(selected[0])
                index = targets.index(selected[0])
                if mode == "stale":
                    index = 0
                elif mode in {"retry_once", "retry_exhausted", "retry_prev_timeout"} and index == 2:
                    # The first attempt at meeting 3 remains on meeting 2.
                    # A rollback to meeting 2 must be followed by one retry.
                    if mode == "retry_exhausted" or post_targets.count(targets[2]) == 1:
                        index = 1
                elif (
                    mode == "retry_prev_timeout"
                    and index == 1
                    and post_targets.count(targets[1]) == 2
                ):
                    index = 0
                self.send(200, html(index))

    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)

    class TLSServer(ThreadingHTTPServer):
        def process_request_thread(self, request, address):
            # Chrome can speculatively open several connections. Do the
            # handshake in its own thread rather than block the accept loop.
            try:
                request.settimeout(10)
                wrapped = tls.wrap_socket(request, server_side=True)
            except OSError:
                request.close()
                return
            super().process_request_thread(wrapped, address)

    server = TLSServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    original = BrowserType.launch

    def launch(self, *args, **kwargs):
        port = server.server_port
        assert not kwargs.get("args"), "Production browser must not filter resources"
        assert "chromium_sandbox" not in kwargs, "Reference uses browser sandbox default"
        kwargs["args"] = []
        kwargs["args"] += [
            f"--host-resolver-rules=MAP www.cmegroup.cn 127.0.0.1:{port},"
            f"MAP cmegroup-tools.quikstrike.net 127.0.0.1:{port},"
            f"MAP example.test 127.0.0.1:{port},MAP * ~NOTFOUND",
            "--no-proxy-server",
            "--ignore-certificate-errors-spki-list=" + pin,
        ]
        return original(self, *args, **kwargs)

    monkeypatch.setattr(BrowserType, "launch", launch)
    monkeypatch.setattr(browser, "public_addresses", lambda host: ["203.0.113.1"])
    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    monkeypatch.setenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED", "1")
    if mode in ("unexpected_login", "foreign_redirect"):
        monkeypatch.setattr(native, "IFRAME_RENDER_TIMEOUT_MS", 3000)
    if mode in {"stale", "missing_date"}:
        monkeypatch.setattr(native, "MEETING_WAIT_SECONDS", 1)
    elif mode in {"retry_once", "retry_exhausted", "retry_prev_timeout"}:
        # Browser form POST and DOM reload use a genuine local TLS server.
        # One second is vulnerable to scheduling jitter under full-suite load.
        monkeypatch.setattr(native, "MEETING_WAIT_SECONDS", 3)
    monkeypatch.setattr(native, "FRAME_POLL_SECONDS", 0.05)
    monkeypatch.setattr(native, "IFRAME_RENDER_TIMEOUT_MS", 3500)
    try:
        if mode in ("ok", "optional_denied", "retry_once", "retry_prev_timeout"):
            if capture is None:
                result = (
                    native.fetch_native(c, permit=MagicMock(), diagnostics=diagnostics)
                    if diagnostics is not None
                    else fedwatch.fetch_fedwatch(c, permit=MagicMock())
                )
                assert result["value"] == "7"
                assert len(result["details"]["meetings"]) == len(targets)
            else:
                assert capture(c) == "quarantined"
            expected_posts = (
                [targets[1], targets[2], targets[1], targets[2]]
                if mode in {"retry_once", "retry_prev_timeout"}
                else list(targets[1:])
            )
            assert post_targets == expected_posts
            assert ("GET", "https://cmegroup-tools.quikstrike.net/fixture.js") in calls
            assert ("POST", POST_VIEW) in calls
            from autoaxe_scraper.fedwatch_reference import USER_AGENT

            assert agents == [USER_AGENT]
        elif capture is not None:
            assert mode == "rate_limit"
            assert capture(c) == "failed"
            assert ("GET", ENTRY) in calls
            assert ("GET", TOOLS) not in calls
            assert not post_targets
        else:
            with pytest.raises((SourceBlocked, SchemaChanged)) as failure:
                fedwatch.fetch_fedwatch(c, permit=MagicMock())
            if mode == "unexpected_login":
                assert "render deadline" in str(failure.value)
            elif mode == "foreign_redirect":
                assert "render deadline" in str(failure.value)
            elif mode == "wrong_postback":
                assert getattr(failure.value, "status", None) == 400
                assert ("POST", POST_VIEW) in calls
            elif mode == "rate_limit":
                assert getattr(failure.value, "status", None) == 429
                assert getattr(failure.value, "retry_header", None) == "1800"
            else:
                assert isinstance(failure.value, SchemaChanged)
                assert "selected meeting did not update" in str(failure.value)
                assert ("POST", POST_VIEW) in calls
            if mode == "retry_exhausted":
                assert post_targets == [targets[1], targets[2], targets[1], targets[2]]
            if mode == "stale":
                assert post_targets == [targets[1], targets[0], targets[1]]
            if mode == "missing_date":
                assert post_targets == [targets[0]]
        if mode in ("ok", "optional_denied"):
            assert ("GET", "https://example.test/unreviewed.js") in calls
        if mode == "optional_denied":
            assert ("GET", "https://cmegroup-tools.quikstrike.net/optional-denied.png") in calls
            assert ("GET", "https://cmegroup-tools.quikstrike.net/optional-auth") in calls
        # Ordinary resources may load, including the separately mapped fixture CDN.
        if mode in ("ok", "stale", "wrong_postback"):
            assert ("GET", "https://cmegroup-tools.quikstrike.net/unreviewed-api") in calls
        if mode == "unexpected_login":
            assert ("GET", LOGIN) in calls
            assert ("GET", VIEW) not in calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)
