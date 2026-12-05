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
from unittest.mock import MagicMock
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from playwright.sync_api import BrowserType, sync_playwright

from autoaxe_scraper import fedwatch
from autoaxe_scraper import fedwatch_browser as browser
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.reviewed_dom import DOMContract
from autoaxe_scraper.transport import SourceBlocked

pytest.importorskip("websockets", exc_type=ImportError)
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


@pytest.mark.parametrize(
    "bad",
    [
        LOGIN.replace("ReturnUrl=", "Other="),
        LOGIN + "&ReturnUrl=duplicate",
        LOGIN.replace("fixture%3D1", "fixture%3D2"),
        LOGIN.replace("cmegroup-tools.quikstrike.net", "example.test"),
        LOGIN.replace("%2FUser", "%2F%2Fevil.test%2FUser"),
    ],
)
def test_login_destination_rejects_changed_scope(bad):
    assert native.login_matches(TOOLS, LOGIN)
    assert not native.login_matches(TOOLS, bad)


def test_session_query_comparison():
    assert native.same_url(VIEW, POST_VIEW)
    assert not native.same_url(VIEW, POST_VIEW + "&fixture=1")
    assert not native.same_url(VIEW, POST_VIEW.replace("insid=123", "insid=124"))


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
        raw = json.dumps(data).encode()
        path.write_bytes(raw)
        monkeypatch.setenv("AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256", hashlib.sha256(raw).hexdigest())
        loaded = load_contract(c.source_id)
        assert loaded.native_redirect_flow == (version == 6)


def test_reviewed_cme_china_parent_needs_separate_egress(monkeypatch, tmp_path):
    """Reference repo's official CN portal is opt-in, not a 403 fallback."""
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

    fence = native.NativeFence(reviewed, permit)
    assert (
        fence.request(
            {
                "request": {"url": FEDWATCH_CN_URL, "method": "GET"},
                "resourceType": "Document",
                "frameId": "parent-fixture",
            }
        )
        == "parent"
    )
    assert fence.parent_id == "parent-fixture"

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


def test_v6_native_safe_diagnostic_checkpoint(monkeypatch, tmp_path):
    """Local-only progress reports a phase/count, never a generated session URL."""
    diagnostics = {}
    exercise_v6_fixture(monkeypatch, tmp_path, "ok", diagnostics=diagnostics)
    assert diagnostics["checkpoint"] == "complete"
    assert diagnostics["flow_phase"] == "ready"
    assert diagnostics["request_count"] >= 10
    assert diagnostics["completed_meetings"] == 7
    assert diagnostics["ease_visible"] == 1
    assert diagnostics["probability_table_visible"] == 1
    assert not any("https" in str(value) for value in diagnostics.values())


def test_native_render_budget_and_provider_resource_policy():
    assert native.STEP_TIMEOUT_MS == 30_000
    assert native.IFRAME_RENDER_TIMEOUT_MS == 180_000
    assert native.MAX_BROWSER_REQUESTS == 500
    deadline = time.monotonic() + 180
    assert 0 < native.iframe_remaining_ms(deadline) <= 30_000
    assert 170_000 < native.iframe_wait_ms(deadline) <= 180_000
    with pytest.raises(SourceBlocked, match="180-second"):
        native.iframe_remaining_ms(time.monotonic() - 1)

    fence = native.NativeFence(contract(), MagicMock())
    fence.parent_id = "parent"
    fence.entry_id = "iframe"
    document = "https://cmegroup-tools.quikstrike.net/User/render.js"
    xhr = "https://cmegroup-tools.quikstrike.net/optional"
    for url, kind in ((document, "Script"), (xhr, "XHR")):
        assert (
            fence.request(
                {
                    "request": {"url": url, "method": "GET"},
                    "resourceType": kind,
                    "frameId": "iframe",
                }
            )
            == "resource"
        )
    assert fence.response("resource", xhr, 404, []) is False
    assert (
        fence.request(
            {
                "request": {"url": "https://example.test/escape", "method": "GET"},
                "resourceType": "XHR",
                "frameId": "iframe",
            }
        )
        is None
    )
    assert (
        fence.request(
            {
                "request": {"url": xhr, "method": "POST", "postData": "{}"},
                "resourceType": "Fetch",
                "frameId": "iframe",
            }
        )
        is None
    )


def test_native_optional_resource_transport_failure_is_nonfatal(monkeypatch):
    fence = native.NativeFence(contract(), MagicMock())
    guard = native.CDPGuard("ws://127.0.0.1:1", "unused", fence)
    emitted = []
    monkeypatch.setattr(guard, "command", lambda *args, **kwargs: emitted.append(args))
    key = ("session", "request")
    fence.pending[key] = ("resource", "https://cmegroup-tools.quikstrike.net/optional")
    guard.paused(
        key[0],
        {
            "requestId": key[1],
            "request": {"url": fence.pending[key][1], "method": "GET"},
            "resourceType": "Fetch",
            "responseErrorReason": "Failed",
        },
    )
    assert fence.error is None and key not in fence.pending
    assert fence.optional_resource_failures == 1
    assert emitted[0][0] == "Fetch.failRequest"


def exercise_v6_fixture(
    monkeypatch,
    tmp_path,
    mode,
    *,
    capture=None,
    permission_version=1,
    parent_url=None,
    diagnostics=None,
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
    c = replace(contract(), permission_version=permission_version, parent_url=parent_url)
    reviewed_parent = parent_url or browser.URL
    dates = [datetime.now(UTC).date() + timedelta(days=10 + i * 42) for i in range(len(TARGETS))]
    links = "".join(
        f"""<a class="meeting" href="javascript:__doPostBack('{target}','')">"""
        f"{d.day} {d.month}{d.year % 100:02}</a>"
        for target, d in zip(TARGETS, dates, strict=True)
    )

    def html(index):
        d = dates[index]
        return (
            f'<form method="post" action="{escape(POST_VIEW)}">'
            '<input type="hidden" name="__EVENTTARGET" id="target">'
            '<input type="hidden" name="__EVENTARGUMENT" value="">' + links + "</form>"
            '<script src="https://example.test/unreviewed.js"></script>'
            '<script>fetch("/unreviewed-api").catch(()=>{})</script>'
            '<script src="/fixture.js"></script>'
            f'<div id="rates"><p>EASE</p><p id="date">{d.day} {d.month} {d.year}</p><table>'
            '<tr><th rowspan="2">TARGET RATE (BPS)</th><th colspan="4">PROBABILITY(%)</th></tr>'
            "<tr><th>NOW *</th><th>1 DAY<br>1 1 2026</th><th>1 WEEK<br>1 1 2026</th>"
            "<th>1 MONTH<br>1 1 2026</th></tr>"
            f"<tr><td>375-400 (Current)</td><td>{93 - index}%</td>"
            "<td>0%</td><td>0%</td><td>0%</td></tr>"
            f"<tr><td>400-425</td><td>{7 + index}%</td><td>0%</td><td>0%</td><td>0%</td></tr>"
            '<tr><td colspan="5">* Data as of 1 1 2026 11:59:51 CT</td></tr></table></div>'
        )

    calls = []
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
                    self.send(200, "<script>location.assign(" + json.dumps(VIEW) + ")</script>")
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
            if url != POST_VIEW or len(selected) != 1 or selected[0] not in TARGETS[1:]:
                self.send(400)
            else:
                post_targets.append(selected[0])
                self.send(200, html(0 if mode == "stale" else TARGETS.index(selected[0])))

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
    original = BrowserType.launch_persistent_context

    def launch(self, *args, **kwargs):
        port = server.server_port
        kwargs["args"] += [
            f"--host-resolver-rules=MAP www.cmegroup.com 127.0.0.1:{port},"
            f"MAP www.cmegroup.cn 127.0.0.1:{port},"
            f"MAP cmegroup-tools.quikstrike.net 127.0.0.1:{port},"
            f"MAP example.test 127.0.0.1:{port},MAP * ~NOTFOUND",
            "--no-proxy-server",
            "--ignore-certificate-errors-spki-list=" + pin,
        ]
        return original(self, *args, **kwargs)

    monkeypatch.setattr(BrowserType, "launch_persistent_context", launch)
    observed = []
    original_pause = native.CDPGuard.paused

    def record(self, sid, event):
        observed.append(
            (
                sid,
                event["request"]["method"],
                event["request"]["url"],
                event.get("responseStatusCode"),
            )
        )
        return original_pause(self, sid, event)

    monkeypatch.setattr(native.CDPGuard, "paused", record)
    monkeypatch.setattr(browser, "public_addresses", lambda host: ["203.0.113.1"])
    monkeypatch.setenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED", "1")
    if parent_url is not None:
        monkeypatch.setenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED", "1")
    try:
        if mode == "ok":
            if capture is None:
                result = (
                    native.fetch_native(c, permit=MagicMock(), diagnostics=diagnostics)
                    if diagnostics is not None
                    else fedwatch.fetch_fedwatch(c, permit=MagicMock())
                )
                assert result["value"] == "7"
                assert len(result["details"]["meetings"]) == len(TARGETS)
            else:
                assert capture(c) == "quarantined"
            assert post_targets == list(TARGETS[1:])
            assert ("GET", "https://cmegroup-tools.quikstrike.net/fixture.js") in calls
            assert ("POST", POST_VIEW) in calls
            parent = next(
                sid
                for sid, method, url, code in observed
                if method == "GET" and url == reviewed_parent and code == 200
            )
            child = next(
                sid
                for sid, method, url, code in observed
                if method == "POST" and url == POST_VIEW and code == 200
            )
            assert child != parent
            assert (
                child,
                "GET",
                "https://cmegroup-tools.quikstrike.net/fixture.js",
                200,
            ) in observed
        elif capture is not None:
            assert mode == "rate_limit"
            assert capture(c) == "failed"
            assert ("GET", ENTRY) in calls
            assert ("GET", TOOLS) not in calls
            assert not post_targets
        else:
            with pytest.raises(SourceBlocked) as failure:
                fedwatch.fetch_fedwatch(c, permit=MagicMock())
            if mode == "unexpected_login":
                assert "redirect chain changed" in str(failure.value)
            elif mode == "foreign_redirect":
                assert "redirect outside reviewed chain" in str(failure.value)
            elif mode == "wrong_postback":
                assert "postback target changed" in str(failure.value)
                assert not any(method == "POST" for method, _ in calls)
            elif mode == "rate_limit":
                assert getattr(failure.value, "status", None) == 429
                assert getattr(failure.value, "retry_header", None) == "1800"
            else:
                assert ("POST", POST_VIEW) in calls, str(failure.value)
        assert ("GET", "https://example.test/escape") not in calls
        assert ("GET", "https://example.test/unreviewed.js") not in calls
        # A browser-originated same-provider GET is now allowed to complete
        # (its fixture 404 remains non-fatal); no external origin is allowed.
        if mode in ("ok", "stale", "wrong_postback"):
            assert ("GET", "https://cmegroup-tools.quikstrike.net/unreviewed-api") in calls
        if mode == "unexpected_login":
            assert ("GET", LOGIN) in calls
            assert ("GET", VIEW) not in calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)
