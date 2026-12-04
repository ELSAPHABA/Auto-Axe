"""One-request Scrapling FedWatch entry check with a persistent local budget.

This diagnostic does not submit forms, follow redirects, or download iframe content.
It does not start a collector or modify a market database.
"""

import argparse
import os
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from autoaxe_scraper.policy import FEDWATCH_CN_URL
from scrapling.fetchers import DynamicFetcher, Fetcher

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".phase0-cache"
BUDGET = CACHE / "fedwatch-live.sqlite3"
ENTRY = "https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html"
ENTRIES = {"ko": ENTRY, "cn": FEDWATCH_CN_URL}
LIMIT = 4
WINDOW_SECONDS = 24 * 60 * 60


def reserve() -> int:
    CACHE.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(BUDGET, timeout=10, isolation_level=None) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("CREATE TABLE IF NOT EXISTS starts (at REAL NOT NULL)")
        now = time.time()
        count = conn.execute(
            "SELECT count(*) FROM starts WHERE at > ?", (now - WINDOW_SECONDS,)
        ).fetchone()[0]
        if count >= LIMIT:
            conn.rollback()
            raise RuntimeError("FedWatch daily request budget exhausted")
        conn.execute("INSERT INTO starts(at) VALUES (?)", (now,))
        conn.commit()
        return LIMIT - count - 1


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--portal", choices=("ko", "cn"), default="ko")
    parser.add_argument("--fetcher", choices=("static", "dynamic"), default="static")
    args = parser.parse_args()
    if not args.execute:
        parser.error("Use --execute to consume a rolling-window check")
    if args.portal == "cn" and os.getenv("AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED") != "1":
        parser.error("CME China portal requires an independently verified egress grant")
    entry = ENTRIES[args.portal]
    remaining = reserve()
    success = False
    try:
        if args.fetcher == "dynamic":
            # The entry probe is intentionally NOT an iframe collector. Deny
            # navigations beyond the parent, including QuikStrike sessions.
            # Only same-parent-host scripts may render a public iframe src.
            errors: list[str] = []
            requests = 0

            def setup(page):
                def guard(route):
                    nonlocal requests
                    requests += 1
                    req = route.request
                    parts = urlsplit(req.url)
                    approved = (
                        requests <= 40
                        and req.method == "GET"
                        and parts.scheme == "https"
                        and parts.hostname == urlsplit(entry).hostname
                        and (
                            (req.is_navigation_request() and req.url == entry)
                            or (
                                not req.is_navigation_request()
                                and req.resource_type == "script"
                            )
                        )
                    )
                    if approved:
                        route.continue_()
                    else:
                        route.abort("blockedbyclient")

                try:
                    # A setup failure must leave a default-deny route installed.
                    page.context.route(
                        "**/*", lambda route: route.abort("blockedbyclient")
                    )
                    page.context.route("**/*", guard)
                    page.context.route_web_socket(
                        "**/*", lambda ws: ws.close(code=1008)
                    )
                except Exception:  # noqa: BLE001 - fail closed, avoid browser details
                    errors.append("browser guard setup failed")

            response = DynamicFetcher.fetch(
                entry,
                timeout=20000,
                retries=1,
                headless=True,
                google_search=False,
                load_dom=False,
                network_idle=False,
                disable_resources=True,
                additional_args={
                    "chromium_sandbox": True,
                    "accept_downloads": False,
                    "service_workers": "block",
                    "ignore_https_errors": False,
                },
                page_setup=setup,
            )
            if errors:
                raise RuntimeError("public entry browser guard failed")
        else:
            response = Fetcher.get(
                entry,
                timeout=15,
                retries=0,
                follow_redirects=False,
                headers={"Accept": "text/html", "User-Agent": "Auto-Axe/0.1"},
            )
        status = response.status
        mime = (
            next(
                (v for k, v in response.headers.items() if k.lower() == "content-type"),
                "",
            )
            .split(";", 1)[0]
            .lower()
        )
        body = response.body
        if (
            status != 200
            or response.url != entry
            or mime != "text/html"
            or len(body) > 2 * 1024 * 1024
        ):
            raise RuntimeError("entry response failed status/type/size checks")
        frames = response.css("iframe[src]")
        public = []
        for node in frames:
            src = node.attrib.get("src", "")
            parts = urlsplit(src)
            if (
                parts.scheme == "https"
                and parts.hostname == "cmegroup-tools.quikstrike.net"
                and parts.path == "/User/QuikStrikeTools.aspx"
                and parts.query
                and not parts.fragment
                and not any(
                    k.lower() in {"insid", "qsid"} for k, _ in parse_qsl(parts.query)
                )
            ):
                public.append(src)
        print(f"HTTP {status}; content-type={mime}; bytes={len(body)}")
        print(f"iframe_total={len(frames)}; public_entry_candidates={len(public)}")
        if len(public) == 1:
            # Only the public entry URL; never persist session-specific identifiers.
            (
                CACHE
                / (
                    "fedwatch-cn-public-entry.txt"
                    if args.portal == "cn"
                    else "fedwatch-public-entry.txt"
                )
            ).write_text(public[0], encoding="utf-8")
            print("public_entry_saved_to_ignored_cache=true")
            success = True
    except Exception as exc:  # noqa: BLE001 - redact request or transport details
        print(f"Entry fetch unavailable: {type(exc).__name__}; no retry attempted")
    print(f"local_checks_remaining={remaining}")
    if not success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
