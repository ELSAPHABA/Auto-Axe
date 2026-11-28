"""Scrapling normal browser rendering of an explicitly reviewed public iframe.

No stealth, external API discovery, hidden-data extraction or failed HTTP fallback.
An independently restricted host egress network is mandatory.
"""

import os
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import BrowserContext, Error, Locator, Page, Route
from scrapling.fetchers import DynamicSession

from autoaxe_scraper.fedwatch import SOURCE, frame_url, parse_display
from autoaxe_scraper.parsers import SchemaChanged
from autoaxe_scraper.policy import fixed_target
from autoaxe_scraper.reviewed_dom import DOMContract
from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked, public_addresses

URL = fixed_target(SOURCE).url
HOSTS = frozenset({"www.cmegroup.com", "cmegroup-tools.quikstrike.net"})


class Fence:
    def __init__(self, frame: str) -> None:
        self.frame = frame_url(frame)
        self.error: ProviderHTTPError | SourceBlocked | None = None
        self.requests = 0
        self.total = 0

    def handle(self, route: Route) -> None:
        req = route.request
        parts = urlsplit(req.url)
        self.requests += 1
        if self.requests > 160:
            self.error = SourceBlocked("FedWatch browser request limit exceeded")
        if (
            self.error is None
            and parts.scheme == "https"
            and parts.hostname in HOSTS
            and parts.port in (None, 443)
            and not parts.username
            and not parts.password
        ):
            # A provider's own session navigation or postback may be a normal
            # browser action, but it is not yet part of the reviewed transport.
            # Fail the entire capture rather than silently reading stale DOM.
            if req.method != "GET":
                self.error = SourceBlocked("FedWatch browser method requires review")
            elif req.is_navigation_request() and req.url not in (URL, self.frame):
                self.error = SourceBlocked("FedWatch browser navigation requires review")
        if (
            self.error
            or parts.scheme != "https"
            or parts.hostname not in HOSTS
            or parts.port not in (None, 443)
            or parts.username
            or parts.password
            or req.method != "GET"
            or (req.is_navigation_request() and req.url not in (URL, self.frame))
            or req.resource_type in ("image", "media", "font", "websocket")
        ):
            route.abort("blockedbyclient")
            return
        try:
            response = route.fetch(timeout=4000, max_redirects=0, max_retries=0)
            try:
                if response.status in (401, 403, 429) or (
                    req.is_navigation_request() and response.status != 200
                ):
                    self.error = ProviderHTTPError(
                        response.status, response.headers.get("retry-after")
                    )
                    route.abort("blockedbyclient")
                    return
                if 300 <= response.status < 400:
                    route.abort("blockedbyclient")
                    return
                size = response.headers.get("content-length")
                if size is not None and (
                    not size.isascii()
                    or not size.isdecimal()
                    or len(size) > 12
                    or int(size) > 8 * 1024**2
                ):
                    raise SourceBlocked("FedWatch response too large")
                body = response.body()
                self.total += len(body)
                if len(body) > 8 * 1024**2 or self.total > 32 * 1024**2:
                    raise SourceBlocked("FedWatch response budget exceeded")
                route.fulfill(response=response)
            finally:
                response.dispose()
        except (Error, SourceBlocked):
            self.error = SourceBlocked("FedWatch browser request failed")
            route.abort("failed")


def configure(context: BrowserContext, fence: Fence) -> None:
    context.route("**/*", fence.handle)
    context.route_web_socket("**/*", lambda ws: ws.close(code=1008, reason="not required"))


def visible_one(locator: Locator) -> Locator:
    locator.wait_for(state="visible", timeout=4000)
    if locator.count() != 1 or not locator.is_visible():
        raise SchemaChanged("FedWatch visible selector absent or ambiguous")
    return locator


def visible_cells(locator: Locator, limit: int) -> list[str]:
    if not 1 <= locator.count() <= limit:
        raise SchemaChanged("FedWatch rendered cell count invalid")
    return [" ".join(visible_one(cell).inner_text(timeout=1000).split()) for cell in locator.all()]


def read_visible(page: Page, contract: DOMContract) -> dict[str, Any]:
    if page.url != URL or not contract.frame_url:
        raise SchemaChanged("FedWatch page changed")
    selectors = contract.selectors
    node = visible_one(page.locator(selectors["iframe"]))
    if node.get_attribute("src") != contract.frame_url:
        raise SchemaChanged("FedWatch frame source changed")
    element = node.element_handle(timeout=1000)
    frame = element.content_frame() if element else None
    if frame is None or frame.url != contract.frame_url:
        raise SchemaChanged("FedWatch frame navigation changed")
    # Current is the default view in the public user guide. Only interact with
    # the uniquely reviewed visible Probabilities control, never guess a selector.
    if "probabilities_tab" in selectors:
        tab = visible_one(frame.locator(selectors["probabilities_tab"]))
        if " ".join(tab.inner_text(timeout=1000).split()) != "Probabilities":
            raise SchemaChanged("reviewed Probabilities tab changed")
        tab.click(timeout=3000)
    root = visible_one(frame.locator(selectors["root"]))
    title = " ".join(visible_one(root.locator(selectors["title"])).inner_text().split())
    current = " ".join(visible_one(root.locator(selectors["current"])).inner_text().split())
    table = visible_one(root.locator(selectors["table"]))
    rows = table.locator("tr")
    if not 2 <= rows.count() <= 25:
        raise SchemaChanged("FedWatch rendered row count invalid")
    heads = visible_cells(visible_one(rows.nth(0)).locator("th"), 83)
    data = [visible_cells(visible_one(row).locator("td"), 83) for row in rows.all()[1:]]
    if frame.url != contract.frame_url or page.url != URL:
        raise SchemaChanged("FedWatch navigation changed during capture")
    return parse_display(
        title,
        current,
        heads,
        data,
        today=datetime.now(UTC).date(),
        futures_price_header=contract.futures_price_header,
        meeting_date_format=contract.meeting_date_format,
    )


def fetch_rendered(contract: DOMContract, *, permit: Callable[[], None]) -> dict[str, Any]:
    contract.check(SOURCE)
    if os.getenv("AUTOAXE_FEDWATCH_EGRESS_VERIFIED") != "1" or not contract.frame_url:
        raise SourceBlocked("restricted FedWatch egress and reviewed frame required")
    fence = Fence(contract.frame_url)
    permit()
    for host in sorted(HOSTS):
        public_addresses(host)
    permit()
    results: list[dict[str, Any]] = []
    errors: list[Exception] = []
    try:
        with DynamicSession(
            headless=True,
            google_search=False,
            retries=1,
            timeout=8000,
            load_dom=False,
            network_idle=False,
            extra_flags=[
                "--disable-background-networking",
                "--disable-sync",
                "--disable-component-update",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
            additional_args={
                "chromium_sandbox": True,
                "accept_downloads": False,
                "service_workers": "block",
                "ignore_https_errors": False,
                "ignore_default_args": False,
                "user_agent": None,
            },
        ) as session:
            context = session.context
            if context is None:
                raise SourceBlocked("Scrapling context unavailable")
            configure(context, fence)

            def setup(page: Page) -> None:
                try:
                    context.on("page", lambda popup: popup.close())
                    page.on("dialog", lambda dialog: dialog.dismiss())
                    page.on("download", lambda download: download.cancel())
                except Exception as exc:
                    errors.append(exc)
                    fence.error = SourceBlocked("FedWatch browser setup failed")

            def action(page: Page) -> None:
                try:
                    if fence.error:
                        raise fence.error
                    permit()
                    results.append(read_visible(page, contract))
                except Exception as exc:
                    errors.append(exc)

            response = session.fetch(URL, page_setup=setup, page_action=action)
            if fence.error:
                raise fence.error
            if errors or response.status != 200 or response.url != URL or len(results) != 1:
                raise SourceBlocked("FedWatch visible capture failed")
    except (SourceBlocked, ProviderHTTPError):
        raise
    except Exception as exc:
        if fence.error:
            raise fence.error from exc
        raise SourceBlocked("FedWatch browser unavailable") from exc
    permit()
    return results[0]
