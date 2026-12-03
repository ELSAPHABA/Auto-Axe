"""One-request Scrapling FedWatch entry check with a persistent local budget.

This diagnostic does not submit forms, follow redirects, or download iframe content.
It does not start a collector or modify a market database.
"""

import argparse
import sqlite3
import time
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from scrapling.fetchers import Fetcher

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".phase0-cache"
BUDGET = CACHE / "fedwatch-live.sqlite3"
ENTRY = "https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html"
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
    args = parser.parse_args()
    if not args.execute:
        parser.error("Use --execute to consume a rolling-window check")
    remaining = reserve()
    success = False
    try:
        response = Fetcher.get(
            ENTRY,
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
            or response.url != ENTRY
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
            (CACHE / "fedwatch-public-entry.txt").write_text(
                public[0], encoding="utf-8"
            )
            print("public_entry_saved_to_ignored_cache=true")
            success = True
    except Exception as exc:  # noqa: BLE001 - redact request or transport details
        print(f"Entry fetch unavailable: {type(exc).__name__}; no retry attempted")
    print(f"local_checks_remaining={remaining}")
    if not success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
