"""Permission-gated HTTP transport with source-specific Scrapling progression.

For ordinary fixed GET documents: Fetcher.get -> DynamicFetcher.fetch ->
StealthyFetcher.fetch. CNN skips Fetcher and starts with DynamicFetcher.
Only *transport exceptions* advance the sequence. Provider HTTP rejection,
redirects, invalid MIME/encoding, oversized payloads and schema failures
are terminal and never trigger a bot-protection bypass.

Browser sessions for reviewed interactive protocols and WebSocket feeds
must keep their own source-specific, isolated collectors.
"""

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from curl_cffi.curl import CURL_WRITEFUNC_ERROR
from scrapling.fetchers import DynamicFetcher, Fetcher, StealthyFetcher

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


def _accept(media: str) -> str:
    if media == "json":
        return "application/json"
    if media == "html":
        return "text/html"
    if media == "archive":
        return "text/plain, text/csv, application/json"
    raise SourceBlocked("unsupported document media")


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


def _response_bytes(
    response: Any, body: bytes, url: str, maximum: int, media: str = "json"
) -> bytes:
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
    content_type = next(
        (value for key, value in response.headers.items() if key.lower() == "content-type"),
        "",
    )
    expected = set(_accept(media).split(", "))
    if content_type.split(";", 1)[0].strip().lower() not in expected:
        raise SourceBlocked("unexpected content type")
    encoding = next(
        (value for key, value in response.headers.items() if key.lower() == "content-encoding"),
        "identity",
    )
    if encoding.lower() != "identity":
        raise SourceBlocked("unsupported content encoding")
    if not body or len(body) > maximum:
        raise SourceBlocked("missing or oversized source response")
    return body


def _sync_get(url: str, maximum: int, media: str = "json", *, proxy: str | None = None) -> bytes:
    bounded = _BoundedBody(maximum)
    # curl_cffi's streaming callback is forwarded in Scrapling 0.4.15.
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
            proxies={"all": proxy or ""},
            discard_cookies=True,
            headers={**HEADERS, "Accept": _accept(media)},
            content_callback=bounded.consume,
        )
    except Exception:
        if bounded.oversized:
            raise SourceBlocked("source stream size limit exceeded") from None
        raise
    return _response_bytes(response, bytes(bounded.buffer), url, maximum, media)


def _browser_get(url: str, maximum: int, media: str, *, stealth: bool) -> bytes:
    # No CAPTCHA solver, new search referer, proxies, cookies or navigation.
    # The external network must *also* enforce this exact-source egress.
    ready = False
    attempted = False
    delivered = False
    upstream_body: bytes | None = None
    inert_body = b"fixed document received"
    failure: SourceBlocked | None = None
    transport_failure: Exception | None = None

    def deny_websocket(_route: Any) -> None:
        nonlocal failure
        # A routed socket does not connect unless explicitly forwarded. Never
        # synchronously close it: that can stall the browser callback/teardown.
        if failure is None:
            failure = SourceBlocked("fixed-document WebSocket outside reviewed scope")

    def setup(page: Any) -> None:
        nonlocal ready, failure

        def guard(route: Any) -> None:
            nonlocal attempted, delivered, upstream_body, failure, transport_failure
            request = route.request
            if (
                not ready
                or failure is not None
                or attempted
                or request.url != url
                or request.method != "GET"
                or not request.is_navigation_request()
                or request.frame != page.main_frame
            ):
                route.abort("blockedbyclient")
                return
            attempted = True
            response = None
            try:
                response = route.fetch(timeout=8_000, max_redirects=0, max_retries=0)
                # Check status before body; no provider rejection or redirect
                # can be turned into a browser-level transport retry.
                if response.status != 200:
                    _response_bytes(response, b"", url, maximum, media)
                upstream_body = _response_bytes(response, response.body(), url, maximum, media)
                if stealth:
                    # Fixed-document transport only. The Patchright WS route
                    # callback did not invalidate a synthetic active HTML page.
                    # Do not execute any upstream content in this engine. The
                    # parser receives the original validated bytes, not the
                    # inert renderer acknowledgement or a transformed DOM.
                    route.fulfill(status=200, content_type="text/plain", body=inert_body)
                else:
                    route.fulfill(response=response)
                delivered = True
            except SourceBlocked as exc:
                failure = exc
                route.abort("blockedbyclient")
            except Exception as exc:
                transport_failure = exc
                route.abort("failed")
            finally:
                if response is not None:
                    try:
                        response.dispose()
                    except Exception:
                        if failure is None:
                            failure = SourceBlocked("fixed-document response cleanup failed")

        try:
            context = page.context
            # Scrapling catches page_setup exceptions and still calls goto.
            # Install a default-deny context route before any allow handler.
            context.route("**/*", lambda route: route.abort("blockedbyclient"))
            context.route_web_socket("**/*", deny_websocket)
            context.route("**/*", guard)
            ready = True
        except Exception as exc:
            failure = SourceBlocked("fixed-document browser fence setup failed")
            # Even if default-deny registration failed, do not navigate an
            # unfenced page. The independent network fence remains mandatory.
            try:
                page.close()
            except Exception:
                pass
            raise failure from exc

    options: dict[str, Any] = {
        "headless": True,
        "google_search": False,
        "retries": 1,
        "timeout": 8_000,
        "wait": 0,
        "load_dom": False,
        "network_idle": False,
        # Scrapling's page-level resource route would take precedence over
        # our context-wide fence. The latter already denies other resources.
        "disable_resources": False,
        "extra_flags": [
            "--disable-background-networking",
            "--disable-sync",
            "--disable-component-update",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ],
        "extra_headers": {
            "Accept": _accept(media),
            "Accept-Encoding": "identity",
        },
        "page_setup": setup,
        "additional_args": {
            "chromium_sandbox": True,
            "accept_downloads": False,
            "service_workers": "block",
            "ignore_https_errors": False,
        },
    }
    if stealth:
        options["solve_cloudflare"] = False
        options["additional_args"]["java_script_enabled"] = False
    fetch: Any = StealthyFetcher.fetch if stealth else DynamicFetcher.fetch
    try:
        response = fetch(url, **options)
    except Exception as exc:
        if failure is not None:
            raise failure from exc
        raise
    if failure is not None:
        raise failure
    if transport_failure is not None:
        raise OSError("fixed-document browser transport unavailable") from transport_failure
    if not ready or not delivered or upstream_body is None:
        raise SourceBlocked("fixed-document browser fence incomplete")
    if stealth:
        if _response_bytes(response, response.body, url, len(inert_body), "archive") != inert_body:
            raise SourceBlocked("fixed-document inert browser acknowledgement changed")
        return upstream_body
    return _response_bytes(response, response.body, url, maximum, media)


def _dynamic_get(url: str, maximum: int, media: str = "json") -> bytes:
    return _browser_get(url, maximum, media, stealth=False)


def _stealth_get(url: str, maximum: int, media: str = "json") -> bytes:
    return _browser_get(url, maximum, media, stealth=True)


def _execute(
    *,
    permit: Callable[[], None],
    stages: list[Callable[[], bytes]],
) -> bytes:
    last_error: Exception | None = None
    for stage in stages:
        permit()
        try:
            document = stage()
        except (ProviderHTTPError, SourceBlocked):
            # Provider-level responses / invalid material are terminal.
            raise
        except Exception as exc:
            last_error = exc
            continue
        permit()
        return document
    raise OSError("Scrapling transport sequence exhausted") from last_error


def _check_source(source_id: str, permit: Callable[[], None], resolve: Any) -> Any:
    policy = fixed_target(source_id)
    if policy.mode != "http":
        raise SourceBlocked("only reviewed fixed HTTP sources supported")
    parsed = urlsplit(policy.url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise SourceBlocked("fixed HTTPS target required")
    permit()
    if resolve is None:
        public_addresses(parsed.hostname)
    else:
        public_addresses(parsed.hostname, resolve=resolve)
    return policy


def fetch_http_document(
    source_id: str,
    *,
    permit: Callable[[], None],
    browser_egress_verified: bool = False,
    resolve: Callable[..., Any] | None = None,
) -> bytes:
    """Ordinary fixed HTML/JSON: Fetcher -> Dynamic -> optional Stealthy.

    Browser stages only run in an independently egress-fenced network. This
    reader does not handle interactive frames, forms or streaming protocols.
    """
    if source_id == "cnn":
        return fetch_cnn_json(
            permit=permit, browser_egress_verified=browser_egress_verified, resolve=resolve
        )
    if source_id not in ("dramexchange", "pizzint"):
        raise SourceBlocked("no reviewed fixed-document adapter")
    policy = _check_source(source_id, permit, resolve)
    media = "json" if policy.api_only else "html"
    maximum = MAX_JSON_BYTES if policy.api_only else 1_000_000
    stages: list[Callable[[], bytes]] = [
        lambda: _sync_get(policy.url, maximum, media),
    ]
    if browser_egress_verified:
        stages.extend(
            [
                lambda: _dynamic_get(policy.url, maximum, media),
                lambda: _stealth_get(policy.url, maximum, media),
            ]
        )
    return _execute(permit=permit, stages=stages)


def fetch_reviewed_archive(
    url: str,
    *,
    permit: Callable[[], None],
    browser_egress_verified: bool = False,
) -> bytes:
    """Only the explicitly named FedWatch archive history/daily file set."""
    parsed = urlsplit(url)
    allowed_root = "/zuowood1234/cme-fedwatch-tracker/main/data/"
    if (
        parsed.scheme != "https"
        or parsed.hostname != "raw.githubusercontent.com"
        or parsed.port is not None
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
        or not parsed.path.startswith(allowed_root)
        or not (
            parsed.path == allowed_root + "fedwatch_history.csv"
            or re.fullmatch(allowed_root + r"daily/\d{4}-\d{2}-\d{2}\.json", parsed.path)
        )
    ):
        raise SourceBlocked("unreviewed archive URL")
    permit()
    public_addresses(parsed.hostname)
    maximum = 2_000_000
    stages: list[Callable[[], bytes]] = [lambda: _sync_get(url, maximum, "archive")]
    if browser_egress_verified:
        stages.extend(
            [
                lambda: _dynamic_get(url, maximum, "archive"),
                lambda: _stealth_get(url, maximum, "archive"),
            ]
        )
    return _execute(permit=permit, stages=stages)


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
    _check_source("cnn", permit, resolve)
    stages: list[Callable[[], bytes]] = [
        lambda: _dynamic_get(policy.url, MAX_JSON_BYTES),
    ]
    if browser_egress_verified:
        stages.append(lambda: _stealth_get(policy.url, MAX_JSON_BYTES))
    return _execute(permit=permit, stages=stages)
