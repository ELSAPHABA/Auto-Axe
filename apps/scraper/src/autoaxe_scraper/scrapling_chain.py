"""Permission-gated, single-target Scrapling transport progression.

The sequence is Fetcher.get -> AsyncFetcher.get -> StealthyFetcher.fetch.
Only *transport exceptions* advance the sequence. HTTP rejection (including
401/403/418/429), redirects, wrong MIME, oversized bodies and schema errors
are terminal and must never become bot-protection bypass attempts.

This module is only for approved fixed-target HTTP documents. WebSocket,
postback/iframe workflows and undocumented endpoint discovery are excluded.
"""

import asyncio
from collections.abc import Callable
from typing import Any

from curl_cffi.curl import CURL_WRITEFUNC_ERROR
from scrapling.fetchers import AsyncFetcher, Fetcher, StealthyFetcher

from autoaxe_scraper.policy import fixed_target
from autoaxe_scraper.transport import (
    MAX_JSON_BYTES,
    ProviderHTTPError,
    SourceBlocked,
    public_addresses,
)

HEADERS = {
    "Accept": "application/json",
    "Accept-Encoding": "identity",
    "User-Agent": "Auto-Axe/0.1 permission-gated research parser",
}


class _BoundedBody:
    def __init__(self, maximum: int) -> None:
        self.maximum = maximum
        self.buffer = bytearray()
        self.oversized = False

    def consume(self, chunk: bytes) -> int:
        if len(self.buffer) + len(chunk) > self.maximum:
            self.oversized = True
            return CURL_WRITEFUNC_ERROR
        self.buffer.extend(chunk)
        return len(chunk)


def _response_bytes(response: Any, body: bytes, url: str, maximum: int) -> bytes:
    if type(response.status) is not int or not 100 <= response.status <= 599:
        raise SourceBlocked("invalid provider HTTP status")
    if response.status != 200:
        retry = next(
            (value for key, value in response.headers.items() if key.lower() == "retry-after"),
            None,
        )
        raise ProviderHTTPError(response.status, retry)
    if response.url != url or getattr(response, "history", ()):
        raise SourceBlocked("source redirect or target changed")
    media = next(
        (value for key, value in response.headers.items() if key.lower() == "content-type"),
        "",
    )
    if media.split(";", 1)[0].strip().lower() != "application/json":
        raise SourceBlocked("unexpected content type")
    encoding = next(
        (value for key, value in response.headers.items() if key.lower() == "content-encoding"),
        "identity",
    )
    if encoding.lower() != "identity":
        raise SourceBlocked("unsupported content encoding")
    if not body or len(body) > maximum:
        raise SourceBlocked("missing or oversized JSON")
    return body


async def _async_get(url: str, maximum: int) -> bytes:
    bounded = _BoundedBody(maximum)
    # Scrapling 0.4.15 passes through curl_cffi parameters that are not yet
    # included in its typed GetRequestParams.
    request: Any = AsyncFetcher.get
    try:
        response = await request(
            url,
            timeout=8,
            retries=0,
            follow_redirects=False,
            stealthy_headers=False,
            impersonate=None,
            verify=True,
            accept_encoding="identity",
            proxies={"all": ""},
            headers=HEADERS,
            content_callback=bounded.consume,
        )
    except Exception:
        if bounded.oversized:
            raise SourceBlocked("source stream size limit exceeded") from None
        raise
    return _response_bytes(response, bytes(bounded.buffer), url, maximum)


def _sync_get(url: str, maximum: int) -> bytes:
    bounded = _BoundedBody(maximum)
    request: Any = Fetcher.get
    try:
        response = request(
            url,
            timeout=8,
            retries=0,
            follow_redirects=False,
            stealthy_headers=False,
            impersonate=None,
            verify=True,
            accept_encoding="identity",
            proxies={"all": ""},
            headers=HEADERS,
            content_callback=bounded.consume,
        )
    except Exception:
        if bounded.oversized:
            raise SourceBlocked("source stream size limit exceeded") from None
        raise
    return _response_bytes(response, bytes(bounded.buffer), url, maximum)


def _stealth_get(url: str, maximum: int) -> bytes:
    # No CAPTCHA solver, new search referer, proxies, cookies or navigation.
    # The external network must *also* enforce this exact-source egress.
    def setup(page: Any) -> None:
        def guard(route: Any) -> None:
            request = route.request
            if request.url == url and request.method == "GET":
                route.continue_()
            else:
                route.abort("blockedbyclient")

        page.route("**/*", guard)

    response = StealthyFetcher.fetch(
        url,
        headless=True,
        google_search=False,
        solve_cloudflare=False,
        retries=1,
        timeout=8_000,
        wait=0,
        load_dom=False,
        network_idle=False,
        disable_resources=True,
        extra_flags=[
            "--disable-background-networking",
            "--disable-sync",
            "--disable-component-update",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ],
        extra_headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        page_setup=setup,
        additional_args={
            "chromium_sandbox": True,
            "accept_downloads": False,
            "service_workers": "block",
            "ignore_https_errors": False,
        },
    )
    return _response_bytes(response, response.body, url, maximum)


def fetch_cnn_json(
    *,
    permit: Callable[[], None],
    browser_egress_verified: bool = False,
    resolve: Callable[..., Any] | None = None,
) -> bytes:
    """Use each method at most once; fail closed on provider-level responses.

    No automatic browser escalation unless both the source permission gate
    and independent browser/host egress verification have succeeded.
    """
    policy = fixed_target("cnn")
    if policy.source_id != "cnn" or not policy.api_only or policy.mode != "http":
        raise SourceBlocked("unreviewed source policy")
    permit()
    from urllib.parse import urlsplit

    host = urlsplit(policy.url).hostname
    assert host is not None
    # DNS review is defense-in-depth, not a replacement for network egress
    # fencing or curl RESOLVE pinning.
    if resolve is None:
        public_addresses(host)
    else:
        public_addresses(host, resolve=resolve)
    last_error: Exception | None = None
    stages: list[Callable[[], bytes]] = [
        lambda: _sync_get(policy.url, MAX_JSON_BYTES),
        lambda: asyncio.run(_async_get(policy.url, MAX_JSON_BYTES)),
    ]
    if browser_egress_verified:
        stages.append(lambda: _stealth_get(policy.url, MAX_JSON_BYTES))
    for stage in stages:
        permit()
        try:
            document = stage()
        except (ProviderHTTPError, SourceBlocked):
            # HTTP rejection and valid-but-unexpected content are terminal.
            raise
        except Exception as exc:
            # Do not log provider response bodies, URLs, cookies or exceptions.
            last_error = exc
            continue
        permit()
        return document
    raise OSError("Scrapling transport sequence exhausted") from last_error
