"""Normal Chromium rendering inspired by cme-fedwatch-tracker's DOM workflow.

Browser-owned redirects, cookies and resources run without application routing.
Production still requires independently restricted egress. Diagnostics contain
counts and public host names, never session URLs or raw errors.
"""

import json
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import (
    ConsoleMessage,
    Frame,
    Page,
    Request,
    Response,
    sync_playwright,
)
from playwright.sync_api import (
    Error as PlaywrightError,
)

from autoaxe_scraper.fedwatch_browser import URL
from autoaxe_scraper.fedwatch_reference import (
    USER_AGENT,
    display_snapshot,
    parse_date,
    parse_meeting,
)
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.reviewed_dom import DOMContract
from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked

TOOLS = "/User/QuikStrikeTools.aspx"
LOGIN = "/Account/Login.aspx"
VIEW = "/User/QuikStrikeView.aspx"
STEP_TIMEOUT_MS = 30_000
IFRAME_RENDER_TIMEOUT_MS = 180_000
MEETING_WAIT_SECONDS = 30
PARENT_TIMEOUT_MS = 60_000
FRAME_POLL_SECONDS = 5
HOST = "cmegroup-tools.quikstrike.net"


def iframe_wait_ms(deadline: float) -> int:
    remaining = int((deadline - time.monotonic()) * 1000)
    if remaining <= 0:
        raise SourceBlocked("FedWatch iframe 180-second render deadline exceeded")
    return max(1, remaining)


def iframe_remaining_ms(deadline: float) -> int:
    return min(STEP_TIMEOUT_MS, iframe_wait_ms(deadline))


def view_url(url: str) -> bool:
    p = urlsplit(url)
    return (p.scheme, p.netloc, p.path) == ("https", HOST, VIEW)


def provider_frame(frame: Frame) -> bool:
    p = urlsplit(frame.url)
    return (p.scheme, p.netloc) == ("https", HOST)


def rendered_widget_frame(frames: list[Frame]) -> Frame | None:
    """Inspect every frame, independently of its hostname, for a rendered widget."""
    for candidate in frames:
        try:
            text = candidate.locator("body").inner_text(timeout=1000)
            if (
                "EASE" in text.upper()
                and len(text) > 500
                and candidate.locator('a[id*="lbMeeting"], a[href*="lbMeeting"], a.meeting').count()
            ):
                return candidate
        except PlaywrightError:
            # Frames can change or detach during ordinary QuikStrike redirects.
            continue
    return None


class BrowserDiagnostics:
    """Non-CDP browser events; no response body reads or lifecycle interception."""

    def __init__(self, parent: str, permit: Callable[[], None]) -> None:
        self.parent = parent
        self.hosts = {urlsplit(parent).hostname, HOST}
        self.permit = permit
        self.error: SourceBlocked | None = None
        self.requests = 0
        self.completed = 0
        self.phase = "parent"
        self.resource_hosts: Counter[str] = Counter()
        self.failures: Counter[str] = Counter()
        self.console: Counter[str] = Counter()
        self.navigation: Counter[str] = Counter()

    def host_label(self, url: str) -> str:
        host = urlsplit(url).hostname
        return "quikstrike" if host == HOST else "parent" if host in self.hosts else "other"

    def category(self, url: str) -> str:
        path = urlsplit(url).path
        return {TOOLS: "tools", LOGIN: "login", VIEW: "view"}.get(path, self.host_label(url))

    def scope(self, url: str) -> bool:
        p = urlsplit(url)
        return (
            p.scheme == "https"
            and p.hostname in self.hosts
            and p.port in (None, 443)
            and not p.username
            and not p.password
        )

    def check(self) -> None:
        if self.error:
            raise self.error

    def request(self, request: Request) -> None:
        self.requests += 1
        host = urlsplit(request.url).hostname or "non-network"
        if len(host) <= 253 and (host in self.resource_hosts or len(self.resource_hosts) < 80):
            self.resource_hosts[host] += 1

    def document_denial(self, response: Response) -> None:
        """Only terminal errors of the actual source documents, never assets.

        The browser renders normally. This is not a resource-status monitor:
        no response statistics, no interception, no redirect-chain enforcement.
        Preserve explicit provider denial and Retry-After for the broker.
        """
        if not response.request.is_navigation_request():
            return
        path = urlsplit(response.url).path
        if response.url != self.parent and not (
            self.scope(response.url)
            and urlsplit(response.url).hostname == HOST
            and path in (TOOLS, LOGIN, VIEW)
        ):
            return
        if response.status >= 400:
            self.error = self.error or ProviderHTTPError(
                response.status, response.headers.get("retry-after")
            )

    def failed(self, request: Request) -> None:
        raw = request.failure or ""
        # Fixed Chromium error labels only; raw messages may contain sensitive data.
        known = (
            "ERR_FAILED",
            "ERR_ABORTED",
            "ERR_TIMED_OUT",
            "ERR_NAME_NOT_RESOLVED",
            "ERR_CONNECTION_RESET",
            "ERR_CONNECTION_REFUSED",
            "ERR_BLOCKED_BY_CLIENT",
            "ERR_CERT_AUTHORITY_INVALID",
            "ERR_SSL_PROTOCOL_ERROR",
        )
        reason = next((x for x in known if x in raw), "other")
        self.failures[f"{self.host_label(request.url)}:{request.resource_type}:{reason}"] += 1

    def navigated(self, frame: Frame) -> None:
        self.navigation[self.category(frame.url)] += 1

    def console_event(self, msg: ConsoleMessage) -> None:
        if msg.type in {"error", "warning"}:
            self.console[msg.type] += 1
            self.classify(msg.text)

    def classify(self, text: str) -> None:
        s = text.lower()
        for category, terms in {
            "csp": ("content security policy", "csp"),
            "cors": ("cors", "cross-origin"),
            "javascript": ("referenceerror", "typeerror", "syntaxerror"),
            "cookie": ("cookie", "samesite"),
            "resource": ("failed to load resource", "net::err"),
        }.items():
            if any(term in s for term in terms):
                self.console[category] += 1

    def report(self, diagnostics: dict[str, str | int], checkpoint: str) -> None:
        diagnostics.update(
            checkpoint=checkpoint,
            flow_phase=self.phase,
            request_count=self.requests,
            completed_meetings=self.completed,
            interception_enabled=0,
        )
        for name in ("resource_hosts", "failures", "console", "navigation"):
            diagnostics[name] = json.dumps(dict(getattr(self, name)), sort_keys=True)


def read_meetings(
    frame: Frame,
    contract: DOMContract,
    monitor: BrowserDiagnostics,
    observed: list[dict[str, Any]],
) -> dict[str, Any]:
    """Discover live meeting links, perform ordinary DOM clicks, preserve all columns."""
    del contract  # v6 uses discovered links rather than hard-coded meeting targets.
    if not provider_frame(frame):
        raise SourceBlocked("FedWatch extracted frame is not from QuikStrike")
    today = datetime.now(UTC).date()
    links = frame.locator('a[id*="lbMeeting"], a[href*="lbMeeting"], a.meeting')
    tabs = [
        (" ".join(link.inner_text(timeout=1000).split()), link.get_attribute("id") or "")
        for link in links.all()
    ]
    if not 1 <= len(tabs) <= 24 or len(set(tabs)) != len(tabs):
        raise SchemaChanged("FedWatch live meeting tabs absent or duplicated")
    dates = [parse_date(label, today=today) for label, _ in tabs]
    if dates != sorted(set(dates)):
        raise SchemaChanged("duplicate or unordered FedWatch meeting dates")

    def load_meeting(
        index: int, *, force_click: bool = False
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        label = tabs[index][0]
        expected = dates[index]
        if not force_click:
            try:
                record, item = parse_meeting(display_snapshot(frame), label, today=today)
                if record["meeting_date"] == expected.isoformat():
                    return record, item
            except SchemaChanged:
                pass

        monitor.check()
        monitor.permit()
        # Preserve the existing indexed DOM click; tab re-discovery is out of scope.
        links.nth(index).evaluate("(element) => element.click()")
        deadline = time.monotonic() + MEETING_WAIT_SECONDS
        while time.monotonic() < deadline:
            monitor.check()
            frame.wait_for_timeout(300)
            state = display_snapshot(frame)
            if frame.locator(".throbber:visible, [class*='loading']:visible").count():
                continue
            try:
                # parse_meeting derives its date exclusively from the displayed
                # page. The desired tab label is metadata, not proof of a reload.
                record, item = parse_meeting(state, label, today=today)
            except SchemaChanged:
                continue
            if record["meeting_date"] == expected.isoformat():
                return record, item
        raise SchemaChanged("FedWatch selected meeting did not update")

    aggregate: dict[str, Any] | None = None
    records: list[dict[str, Any]] = []
    for index, _ in enumerate(tabs):
        monitor.check()
        try:
            record, item = load_meeting(index)
        except SchemaChanged as exc:
            if index == 0 or str(exc) != "FedWatch selected meeting did not update":
                raise
            # One bounded recovery: load the previously completed meeting,
            # then retry this meeting once. Do not append the rollback result.
            monitor.check()
            try:
                load_meeting(index - 1, force_click=True)
            except SchemaChanged as rollback_exc:
                # N-1 is a best-effort reset, not a required new snapshot.
                # Still try N once if N-1 simply failed to update. Structural
                # errors and explicit provider denial must not be retried.
                if str(rollback_exc) != "FedWatch selected meeting did not update":
                    raise
            monitor.check()
            record, item = load_meeting(index, force_click=True)

        if not provider_frame(frame) or record["meeting_date"] != dates[index].isoformat():
            raise SchemaChanged("FedWatch postback did not select the requested meeting")
        if aggregate is None:
            aggregate = item
        else:
            details = aggregate["details"]
            other = item["details"]
            if (details["current_lower_bp"], details["current_upper_bp"]) != (
                other["current_lower_bp"],
                other["current_upper_bp"],
            ):
                raise SchemaChanged("FedWatch current target changed across meetings")
            details["meetings"].extend(other["meetings"])
        records.append(record)
        monitor.completed += 1
        monitor.permit()
    if aggregate is None or len(records) != len(tabs):
        raise SchemaChanged("incomplete FedWatch meeting capture")
    observed.extend(records)
    return aggregate


def fetch_native(
    contract: DOMContract,
    *,
    permit: Callable[[], None],
    diagnostics: dict[str, str | int] | None = None,
    headless: bool = True,
    observed_meetings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """No CDP Guard, no forced redirect sequence, no response interception."""
    parent = contract.parent_url or URL
    if parent != URL:
        raise SourceBlocked("unreviewed FedWatch parent URL")
    monitor = BrowserDiagnostics(parent, permit)
    checkpoint = "chromium_launch"
    with sync_playwright() as pw:
        permit()
        # Reference scraper uses the Playwright default Chromium sandbox setting.
        browser = pw.chromium.launch(headless=headless)
        context = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            user_agent=USER_AGENT,
            accept_downloads=False,
            ignore_https_errors=False,
        )
        try:
            page: Page = context.new_page()
            context.on("request", monitor.request)
            page.on("response", monitor.document_denial)
            context.on("requestfailed", monitor.failed)
            page.on("framenavigated", monitor.navigated)
            page.on("console", monitor.console_event)

            def page_error(error: Any) -> None:
                monitor.console["pageerror"] += 1
                monitor.classify(str(error))

            page.on("pageerror", page_error)
            checkpoint = "parent_navigation"
            page.goto(parent, wait_until="domcontentloaded", timeout=PARENT_TIMEOUT_MS)
            monitor.check()
            if page.url != parent:
                raise SourceBlocked("FedWatch parent navigation failed")
            monitor.phase = "entry"
            checkpoint = "iframe_content"
            deadline = time.monotonic() + IFRAME_RENDER_TIMEOUT_MS / 1000
            frame: Frame | None = None
            # Traverse every frame, as the reference scraper does. Ignore a
            # parent/banner frame containing EASE if it has no meeting links.
            # The selected frame's provider identity is validated when the
            # meeting distribution is extracted, not during frame discovery.
            while frame is None:
                monitor.check()
                page.wait_for_timeout(min(FRAME_POLL_SECONDS * 1000, iframe_wait_ms(deadline)))
                frame = rendered_widget_frame(page.frames)
            if diagnostics is not None:
                diagnostics["probability_table_visible"] = int(
                    "TARGET RATE" in frame.locator("body").inner_text(timeout=1000).upper()
                )
                diagnostics["ease_visible"] = int(
                    "EASE" in frame.locator("body").inner_text(timeout=1000).upper()
                )
            monitor.phase = "ready"
            checkpoint = "meeting_extraction"
            collected: list[dict[str, Any]] = []
            result = read_meetings(frame, contract, monitor, collected)
            monitor.check()
            if page.url != parent:
                raise SourceBlocked("FedWatch parent changed during capture")
            if observed_meetings is not None:
                observed_meetings.extend(collected)
            checkpoint = "complete"
            return result
        except Exception as exc:
            if monitor.error:
                raise monitor.error from exc
            if isinstance(exc, (SourceBlocked, SchemaChanged)):
                raise
            raise SourceBlocked("FedWatch normal browser capture failed") from exc
        finally:
            if diagnostics is not None:
                monitor.report(diagnostics, checkpoint)
            context.close()
            browser.close()
