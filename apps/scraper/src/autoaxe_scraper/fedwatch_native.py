"""Opt-in v6 browser transport for the reviewed public initial redirect chain.

The browser follows server-issued redirects itself. Nothing reconstructs a
session, submits credentials, or retries a denied request. A separate local
CDP connection intercepts both the top target and newly attached OOPIFs
before scripts run. External network isolation remains mandatory.
"""

import base64
import json
import re
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from urllib.parse import parse_qsl, urljoin, urlsplit

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright
from websockets.sync.client import connect

from autoaxe_scraper.fedwatch import session_url_matches
from autoaxe_scraper.fedwatch_browser import URL, Fence, read_visible, visible_one
from autoaxe_scraper.reviewed_dom import DOMContract
from autoaxe_scraper.transport import ProviderHTTPError, SourceBlocked

TOOLS = "/User/QuikStrikeTools.aspx"
LOGIN = "/Account/Login.aspx"
VIEW = "/User/QuikStrikeView.aspx"
MAX_RESPONSE = 8 * 1024**2
# The reviewed page can take substantially longer to establish its first
# QuikStrike session than a simple static page.  The 180 s limit is shared by
# iframe session navigation, rendered UI and EASE/probability inspection.
STEP_TIMEOUT_MS = 30_000
IFRAME_RENDER_TIMEOUT_MS = 180_000
MAX_BROWSER_REQUESTS = 500


def iframe_remaining_ms(deadline: float) -> int:
    """Bound every iframe wait by one shared wall-clock deadline."""
    remaining = int((deadline - time.monotonic()) * 1000)
    if remaining <= 0:
        raise SourceBlocked("FedWatch iframe 180-second render deadline exceeded")
    return max(1, min(STEP_TIMEOUT_MS, remaining))


def iframe_wait_ms(deadline: float) -> int:
    """Permit the initial iframe navigation to use the whole 180-second budget."""
    remaining = int((deadline - time.monotonic()) * 1000)
    if remaining <= 0:
        raise SourceBlocked("FedWatch iframe 180-second render deadline exceeded")
    return max(1, remaining)


def same_url(a: str, b: str) -> bool:
    """Permit query reordering only; preserve duplicate parameters and values."""
    try:
        if any(len(u) > 8192 or not u.isascii() for u in (a, b)):
            return False
        x, y = urlsplit(a), urlsplit(b)
        return (x.scheme, x.netloc, x.path, x.fragment) == (
            y.scheme,
            y.netloc,
            y.path,
            y.fragment,
        ) and sorted(
            parse_qsl(
                x.query,
                keep_blank_values=True,
                strict_parsing=True,
                max_num_fields=128,
                errors="strict",
            )
        ) == sorted(
            parse_qsl(
                y.query,
                keep_blank_values=True,
                strict_parsing=True,
                max_num_fields=128,
                errors="strict",
            )
        )
    except ValueError:
        return False


def login_matches(session: str, candidate: str) -> bool:
    """Only a server-issued login redirect back to this exact public session."""
    try:
        a, b = urlsplit(session), urlsplit(candidate)
        fields = parse_qsl(
            b.query,
            keep_blank_values=True,
            strict_parsing=True,
            max_num_fields=128,
            errors="strict",
        )
        returns = [v for k, v in fields if k == "ReturnUrl"]
        stable = [(k, v) for k, v in fields if k != "ReturnUrl"]
        return (
            len(candidate) <= 8192
            and candidate.isascii()
            and (a.scheme, a.netloc, LOGIN, "") == (b.scheme, b.netloc, b.path, b.fragment)
            and len(returns) == 1
            and returns[0].startswith(TOOLS + "?")
            and same_url(session, a.scheme + "://" + a.netloc + returns[0])
            and sorted(stable)
            == sorted(parse_qsl(a.query, keep_blank_values=True, strict_parsing=True))
        )
    except ValueError:
        return False


class NativeFence(Fence):
    def __init__(self, contract: DOMContract, permit: Callable[[], None]) -> None:
        assert contract.frame_url is not None
        super().__init__(
            contract.frame_url,
            None,
            permit,
            contract.session_path,
            contract.meeting_targets,
            contract.parent_url or URL,
        )
        self.phase = "parent"
        self.parent_id: str | None = None
        self.entry_id: str | None = None
        self.tools_url: str | None = None
        self.expected: str | None = None
        self.pending: dict[tuple[str, str], tuple[str, str]] = {}
        self.optional_resource_failures = 0

    def request(self, event: dict[str, Any]) -> str | None:
        req = event["request"]
        url, method = req["url"], req["method"]
        kind, frame = event["resourceType"], event.get("frameId")
        parts = urlsplit(url)
        self.requests += 1
        if self.requests > MAX_BROWSER_REQUESTS or self.error:
            raise SourceBlocked("FedWatch browser request budget or previous failure")
        allowed = (
            parts.scheme == "https"
            and parts.hostname in self.hosts
            and parts.port in (None, 443)
            and not parts.username
            and not parts.password
            and not parts.fragment
        )
        if kind != "Document":
            if (
                allowed
                and frame in {self.parent_id, self.entry_id}
                and frame is not None
                and (
                    (
                        method == "GET"
                        and kind
                        in {
                            "Script",
                            "Stylesheet",
                            "Image",
                            "Font",
                            "XHR",
                            "Fetch",
                            "Other",
                            "Media",
                        }
                    )
                    or (
                        method == "POST"
                        and kind in {"XHR", "Fetch"}
                        and parts.hostname == "cmegroup-tools.quikstrike.net"
                        and parts.path.startswith("/User/")
                        and isinstance(req.get("postData"), str)
                        and len(req["postData"]) <= 512 * 1024
                    )
                )
            ):
                return "resource"
            return None
        if not allowed or not frame:
            raise SourceBlocked("FedWatch document outside reviewed scope")
        if any(step != "resource" for step, _ in self.pending.values()):
            raise SourceBlocked("FedWatch concurrent document navigation")
        if self.phase == "parent" and method == "GET" and url == self.parent_url:
            self.parent_id = frame
            return "parent"
        if self.phase == "entry" and method == "GET" and url == self.frame:
            if frame == self.parent_id:
                raise SourceBlocked("FedWatch entry is not an iframe")
            self.entry_id = frame
            return "entry"
        if frame != self.entry_id:
            raise SourceBlocked("FedWatch iframe identity changed")
        if method == "GET" and self.expected is not None and url == self.expected:
            if self.phase in {"tools_redirect", "login_redirect", "tools_final"}:
                return self.phase
        if (
            self.phase == "view"
            and method == "GET"
            and self.tools_url
            and session_url_matches(self.frame, url, VIEW)
            and same_url(self.tools_url.replace(TOOLS, VIEW, 1), url)
        ):
            return "view"
        if (
            self.phase == "ready"
            and method == "POST"
            and self.session_url
            and same_url(self.session_url, url)
            and self.postback_armed
            and not event.get("redirectedRequestId")
        ):
            headers = {k.lower(): v for k, v in req["headers"].items()}
            body = req.get("postData", "")
            if (
                headers.get("content-type", "").split(";", 1)[0].strip().lower()
                != "application/x-www-form-urlencoded"
                or not isinstance(body, str)
                or not body.isascii()
                or not 1 <= len(body) <= 512 * 1024
            ):
                raise SourceBlocked("FedWatch postback body changed")
            fields = parse_qsl(
                body, keep_blank_values=True, strict_parsing=True, max_num_fields=256
            )
            if [v for k, v in fields if k == "__EVENTTARGET"] != [self.active_target] or [
                v for k, v in fields if k == "__EVENTARGUMENT"
            ] != [""]:
                raise SourceBlocked("FedWatch postback target changed")
            self.postback_armed = False
            return "postback"
        raise SourceBlocked("FedWatch unexpected document transition")

    def response(self, step: str, url: str, status: int, headers: list[dict[str, str]]) -> bool:
        """Return whether to read the response body before releasing it."""

        def values(name: str) -> list[str]:
            return [h["value"] for h in headers if h["name"].lower() == name]

        if status in {401, 403, 429}:
            retry = values("retry-after")
            raise ProviderHTTPError(status, retry[0] if len(retry) == 1 else None)
        if step == "resource":
            # Ordinary browser resources may redirect, be absent or fail
            # independently; the reviewed DOM and every meeting still have
            # to validate. Provider 401/403/429 remains terminal above.
            if not 200 <= status < 300:
                return False
            lengths = values("content-length")
            if lengths and (
                len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,12}", lengths[0])
                or int(lengths[0]) > MAX_RESPONSE
            ):
                raise SourceBlocked("FedWatch resource response length outside budget")
            return status == 200
        if step in {"entry", "tools_redirect", "login_redirect"}:
            locations = values("location")
            if status >= 400:
                raise ProviderHTTPError(status, None)
            if status != 302 or len(locations) != 1:
                raise SourceBlocked("FedWatch redirect chain changed")
            raw = locations[0]
            if not raw.isascii() or len(raw) > 8192 or any(c in raw for c in "\r\n\\"):
                raise SourceBlocked("FedWatch invalid redirect location")
            target = urljoin(url, raw)
            if step == "entry" and session_url_matches(self.frame, target):
                self.tools_url = target
                self.phase = "tools_redirect"
            elif (
                step == "tools_redirect"
                and self.tools_url
                and login_matches(self.tools_url, target)
            ):
                self.phase = "login_redirect"
            elif step == "login_redirect" and self.tools_url and same_url(self.tools_url, target):
                self.phase = "tools_final"
            else:
                raise SourceBlocked("FedWatch redirect outside reviewed chain")
            self.expected = target
            return False
        if status != 200:
            raise ProviderHTTPError(status, None)
        lengths = values("content-length")
        if lengths and (
            len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,12}", lengths[0])
            or int(lengths[0]) > MAX_RESPONSE
        ):
            raise SourceBlocked("FedWatch response length outside budget")
        return True

    def accepted(self, step: str, url: str) -> None:
        if step == "parent":
            self.phase = "entry"
        elif step == "tools_final":
            self.phase = "view"
            self.entry_loaded = True
        elif step == "view":
            self.phase = "ready"
            self.session_url = url
        elif step == "postback":
            assert self.active_target is not None
            self.session_url = url
            self.completed_targets.add(self.active_target)
            self.postback_complete = True


class CDPGuard:
    """One local CDP channel; route all target events on a single thread."""

    def __init__(self, endpoint: str, target: str, fence: NativeFence) -> None:
        self.endpoint, self.target, self.fence = endpoint, target, fence
        self.ready = threading.Event()
        self.closing = threading.Event()
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.seq = 0
        self.replies: dict[int, dict[str, Any]] = {}
        self.sessions: set[str] = set()
        self.socket: Any = None

    def command(
        self, method: str, params: dict[str, Any] | None = None, session: str | None = None
    ) -> Any:
        self.seq += 1
        key = self.seq
        message: dict[str, Any] = {"id": key, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        self.socket.send(json.dumps(message))
        while key not in self.replies:
            self.receive(STEP_TIMEOUT_MS / 1000)
        reply = self.replies.pop(key)
        if "error" in reply:
            raise SourceBlocked("FedWatch CDP command failed")
        return reply.get("result", {})

    def receive(self, timeout: float) -> None:
        msg = json.loads(self.socket.recv(timeout=timeout))
        if "id" in msg:
            self.replies[msg["id"]] = msg
            return
        event, p = msg.get("method"), msg.get("params", {})
        sid = msg.get("sessionId")
        if event == "Target.attachedToTarget":
            child, info = p["sessionId"], p["targetInfo"]
            if self.closing.is_set():
                return
            root = info["targetId"] == self.target and info["type"] == "page"
            if not root and (info["type"] != "iframe" or sid not in self.sessions):
                if p.get("waitingForDebugger"):
                    raise SourceBlocked("FedWatch unexpected new browser target")
                return
            self.sessions.add(child)
            self.command(
                "Fetch.enable",
                {
                    "patterns": [
                        {"urlPattern": "*", "requestStage": "Request"},
                        {"urlPattern": "*", "requestStage": "Response"},
                    ]
                },
                child,
            )
            self.command("Network.setCacheDisabled", {"cacheDisabled": True}, child)
            self.command("Network.setBypassServiceWorker", {"bypass": True}, child)
            self.command(
                "Target.setAutoAttach",
                {
                    "autoAttach": True,
                    "waitForDebuggerOnStart": True,
                    "flatten": True,
                },
                child,
            )
            self.command("Runtime.runIfWaitingForDebugger", {}, child)
            if root:
                self.ready.set()
        elif event == "Target.detachedFromTarget":
            child = p["sessionId"]
            if not self.closing.is_set() and any(key[0] == child for key in self.fence.pending):
                raise SourceBlocked("FedWatch target detached during request")
            self.sessions.discard(child)
        elif event == "Fetch.requestPaused":
            if sid not in self.sessions:
                raise SourceBlocked("FedWatch unreviewed CDP target")
            self.paused(sid, p)

    def paused(self, sid: str, p: dict[str, Any]) -> None:
        rid = p["requestId"]
        args = {"requestId": rid}
        key = (sid, rid)
        try:
            if self.closing.is_set():
                self.command("Fetch.failRequest", {**args, "errorReason": "BlockedByClient"}, sid)
                return
            if "responseErrorReason" in p:
                reason = p["responseErrorReason"]
                # A failed optional image, font, stylesheet, script or XHR
                # must not veto an otherwise fully validated probability
                # table. A failed navigation still fails the entire capture.
                if self.fence.pending.get(key, ("", ""))[0] == "resource" or (
                    p.get("resourceType") != "Document" and key not in self.fence.pending
                ):
                    self.fence.pending.pop(key, None)
                    self.fence.optional_resource_failures += 1
                    with suppress(Exception):
                        self.command(
                            "Fetch.failRequest",
                            {**args, "errorReason": "BlockedByClient"},
                            sid,
                        )
                    return
                if reason not in {
                    "Failed",
                    "Aborted",
                    "TimedOut",
                    "ConnectionClosed",
                    "ConnectionReset",
                    "ConnectionRefused",
                    "InternetDisconnected",
                    "NameNotResolved",
                    "BlockedByClient",
                    "BlockedByResponse",
                    "SslProtocolError",
                }:
                    reason = "Other"
                raise SourceBlocked(f"FedWatch browser transport failed ({reason})")
            if "responseStatusCode" not in p:
                step = self.fence.request(p)
                if step is None:
                    self.command(
                        "Fetch.failRequest", {**args, "errorReason": "BlockedByClient"}, sid
                    )
                    return
                if key in self.fence.pending:
                    raise SourceBlocked("FedWatch duplicate paused request")
                if self.fence.permit:
                    self.fence.permit()
                self.fence.pending[key] = (step, p["request"]["url"])
                self.command("Fetch.continueRequest", args, sid)
                return
            step, url = self.fence.pending[key]
            if url != p["request"]["url"]:
                raise SourceBlocked("FedWatch response request identity changed")
            body = self.fence.response(
                step, url, p["responseStatusCode"], p.get("responseHeaders", [])
            )
            if body:
                content = self.command("Fetch.getResponseBody", args, sid)
                raw = content["body"]
                size = (
                    len(base64.b64decode(raw, validate=True))
                    if content["base64Encoded"]
                    else len(raw.encode())
                )
                self.fence.total += size
                if size > MAX_RESPONSE or self.fence.total > 32 * 1024**2:
                    raise SourceBlocked("FedWatch response budget exceeded")
                self.fence.accepted(step, url)
            self.fence.pending.pop(key)
            self.command("Fetch.continueResponse", args, sid)
        except Exception as exc:
            self.fence.error = self.fence.error or (
                exc
                if isinstance(exc, SourceBlocked)
                else SourceBlocked("FedWatch CDP request validation failed")
            )
            with suppress(Exception):
                self.command("Fetch.failRequest", {**args, "errorReason": "BlockedByClient"}, sid)
            raise self.fence.error from exc

    def run(self) -> None:
        try:
            with connect(
                self.endpoint,
                proxy=None,
                compression=None,
                open_timeout=30,
                close_timeout=1,
                max_size=16 * 1024**2,
            ) as socket:
                self.socket = socket
                try:
                    self.command(
                        "Target.setAutoAttach",
                        {
                            "autoAttach": True,
                            "waitForDebuggerOnStart": True,
                            "flatten": True,
                        },
                    )
                    while not self.stopped.is_set():
                        try:
                            self.receive(0.2)
                        except TimeoutError:
                            continue
                except Exception as exc:
                    if not self.closing.is_set():
                        self.fence.error = self.fence.error or (
                            exc
                            if isinstance(exc, SourceBlocked)
                            else SourceBlocked("FedWatch CDP guard unavailable")
                        )
                        # This browser belongs only to this job. Close it before
                        # dropping interception on policy failure.
                        with suppress(Exception):
                            self.command("Browser.close")
                    raise
        except Exception as exc:
            if not self.closing.is_set():
                self.fence.error = self.fence.error or (
                    exc
                    if isinstance(exc, SourceBlocked)
                    else SourceBlocked("FedWatch CDP guard unavailable")
                )
        finally:
            self.ready.set()

    def check(self) -> None:
        if self.fence.error:
            raise self.fence.error
        if not self.thread.is_alive():
            raise SourceBlocked("FedWatch CDP guard stopped")


def endpoint(profile: Path) -> str:
    lines = (profile / "DevToolsActivePort").read_text(encoding="ascii").splitlines()
    if (
        len(lines) != 2
        or not re.fullmatch(r"[0-9]{1,5}", lines[0])
        or not 1 <= int(lines[0]) <= 65535
        or not re.fullmatch(r"/devtools/browser/[0-9a-f-]{36}", lines[1])
    ):
        raise SourceBlocked("FedWatch local browser endpoint invalid")
    return "ws://127.0.0.1:" + lines[0] + lines[1]


def fetch_native(
    contract: DOMContract,
    *,
    permit: Callable[[], None],
    diagnostics: dict[str, str | int] | None = None,
) -> dict[str, Any]:
    """Capture reviewed DOM, optionally recording only fixed, non-secret progress labels.

    The diagnostics do not contain visited session URLs, response bodies, or cookies.
    The optional observer never changes the request fence or retry behavior.
    """
    fence = NativeFence(contract, permit)
    checkpoint = "chromium_launch"
    if diagnostics is not None:
        diagnostics["checkpoint"] = checkpoint
    with TemporaryDirectory(prefix="autoaxe-fedwatch-") as tmp, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            tmp,
            channel="chromium",
            headless=True,
            chromium_sandbox=True,
            accept_downloads=False,
            service_workers="block",
            ignore_https_errors=False,
            args=[
                "--remote-debugging-port=0",
                "--remote-debugging-address=127.0.0.1",
                "--site-per-process",
                "--disable-background-networking",
                "--disable-sync",
                "--disable-component-update",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
            ],
        )
        guard: CDPGuard | None = None
        try:
            checkpoint = "cdp_guard_attach"
            if len(context.pages) != 1:
                raise SourceBlocked("FedWatch browser initial page count changed")
            page = context.pages[0]
            context.on("page", lambda popup: popup.close())
            page.on("dialog", lambda dialog: dialog.dismiss())
            page.on("download", lambda download: download.cancel())
            context.route_web_socket("**/*", lambda ws: ws.close(code=1008, reason="not required"))
            cdp = context.new_cdp_session(page)
            target = cdp.send("Target.getTargetInfo")["targetInfo"]["targetId"]
            cdp.detach()
            guard = CDPGuard(endpoint(Path(tmp)), target, fence)
            guard.thread.start()
            if not guard.ready.wait(STEP_TIMEOUT_MS / 1000):
                raise SourceBlocked("FedWatch CDP setup timeout")
            guard.check()
            checkpoint = "parent_navigation"
            response = page.goto(
                fence.parent_url, wait_until="domcontentloaded", timeout=STEP_TIMEOUT_MS
            )
            if response is None or response.status != 200 or page.url != fence.parent_url:
                raise SourceBlocked("FedWatch parent navigation failed")
            checkpoint = "iframe_presence"
            page.locator(contract.selectors["iframe"]).wait_for(
                state="visible", timeout=STEP_TIMEOUT_MS
            )
            node = visible_one(page.locator(contract.selectors["iframe"]))
            element = node.element_handle(timeout=STEP_TIMEOUT_MS)
            frame = element.content_frame() if element else None
            if frame is None or node.get_attribute("src") != contract.frame_url:
                raise SourceBlocked("FedWatch reviewed iframe absent")
            iframe_deadline = time.monotonic() + IFRAME_RENDER_TIMEOUT_MS / 1000
            checkpoint = "iframe_session"
            while True:
                try:
                    frame.wait_for_url(
                        lambda url: url == fence.session_url,
                        timeout=iframe_remaining_ms(iframe_deadline),
                        wait_until="domcontentloaded",
                    )
                    break
                except PlaywrightTimeoutError:
                    guard.check()
                    iframe_wait_ms(iframe_deadline)
            checkpoint = "frame_root"
            while True:
                try:
                    frame.locator(contract.selectors["root"]).wait_for(
                        state="visible", timeout=iframe_remaining_ms(iframe_deadline)
                    )
                    break
                except PlaywrightTimeoutError:
                    guard.check()
                    iframe_wait_ms(iframe_deadline)
            checkpoint = "iframe_content"
            root = visible_one(frame.locator(contract.selectors["root"]))
            table = root.locator(contract.selectors["table"])
            while True:
                try:
                    table.wait_for(state="visible", timeout=iframe_remaining_ms(iframe_deadline))
                    probability_table_visible = (
                        "PROBABILITY"
                        in table.inner_text(timeout=iframe_remaining_ms(iframe_deadline)).upper()
                    )
                    if probability_table_visible:
                        break
                except PlaywrightTimeoutError:
                    guard.check()
                guard.check()
                iframe_wait_ms(iframe_deadline)
                frame.wait_for_timeout(min(250, iframe_remaining_ms(iframe_deadline)))
            # An "EASE" marker is a useful diagnostic of the public embedded
            # tool, not a substitute for validating real meeting probability
            # tables. Some approved layouts may omit the branding text.
            ease_visible = (
                "EASE"
                in frame.locator("body")
                .inner_text(timeout=iframe_remaining_ms(iframe_deadline))
                .upper()
            )
            if diagnostics is not None:
                diagnostics["ease_visible"] = int(ease_visible)
                diagnostics["probability_table_visible"] = int(probability_table_visible)
            guard.check()
            if fence.phase != "ready" or not fence.entry_id or not fence.session_url:
                raise SourceBlocked("FedWatch initial chain incomplete")
            # Confirm that the reviewed DOM selector owns the exact frame ID
            # whose native document requests passed the request filter.
            checkpoint = "frame_owner"
            cdp = context.new_cdp_session(page)
            try:
                root = cdp.send("DOM.getDocument")["root"]["nodeId"]
                node_id = cdp.send(
                    "DOM.querySelector",
                    {
                        "nodeId": root,
                        "selector": contract.selectors["iframe"],
                    },
                )["nodeId"]
                selected = cdp.send("DOM.describeNode", {"nodeId": node_id})["node"]
                owner = cdp.send("DOM.getFrameOwner", {"frameId": fence.entry_id})
                if selected["backendNodeId"] != owner["backendNodeId"]:
                    raise SourceBlocked("FedWatch reviewed iframe owner changed")
                if cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"] != fence.parent_id:
                    raise SourceBlocked("FedWatch reviewed parent frame changed")
            finally:
                cdp.detach()
            fence.entry_frame = frame
            checkpoint = "meeting_extraction"
            result = read_visible(page, contract, fence)
            checkpoint = "request_drain"
            until = time.monotonic() + 2
            while fence.pending and time.monotonic() < until:
                guard.check()
                time.sleep(0.05)
            if fence.pending:
                raise SourceBlocked("FedWatch requests still pending after capture")
            guard.check()
            permit()
            guard.check()
            checkpoint = "complete"
            return result
        except Exception as exc:
            if fence.error:
                raise fence.error from exc
            if isinstance(exc, SourceBlocked):
                raise
            raise SourceBlocked("FedWatch native browser capture failed") from exc
        finally:
            if diagnostics is not None:
                diagnostics.update(
                    checkpoint=checkpoint,
                    flow_phase=fence.phase,
                    request_count=fence.requests,
                    completed_meetings=len(fence.completed_targets),
                    optional_resource_failures=fence.optional_resource_failures,
                )
            if guard:
                guard.closing.set()
            with suppress(Exception):
                context.close()
            if guard:
                guard.stopped.set()
                guard.thread.join(3)
