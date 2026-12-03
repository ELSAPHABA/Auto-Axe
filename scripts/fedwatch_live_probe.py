"""One-request FedWatch entry-page check with a persistent local daily budget.

This diagnostic does not submit forms, follow redirects, or download iframe content.
It does not start a collector or modify a market database.
"""

import argparse
import sqlite3
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".phase0-cache"
BUDGET = CACHE / "fedwatch-live.sqlite3"
ENTRY = "https://www.cmegroup.com/ko/markets/interest-rates/cme-fedwatch-tool.html"
LIMIT = 4
WINDOW_SECONDS = 24 * 60 * 60


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Frames(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "iframe":
            self.urls.extend(v for k, v in attrs if k == "src" and v)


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
    opener = build_opener(NoRedirect())
    request = Request(
        ENTRY, headers={"Accept": "text/html", "User-Agent": "Auto-Axe/0.1"}
    )
    success = False
    try:
        with opener.open(request, timeout=15) as response:
            status = response.status
            mime = response.headers.get_content_type()
            body = response.read(2 * 1024 * 1024 + 1)
        if status != 200 or mime != "text/html" or len(body) > 2 * 1024 * 1024:
            raise RuntimeError("entry response failed status/type/size checks")
        frames = Frames()
        frames.feed(body.decode("utf-8", errors="replace"))
        public = []
        for src in frames.urls:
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
        print(f"iframe_total={len(frames.urls)}; public_entry_candidates={len(public)}")
        if len(public) == 1:
            # Only the public entry URL; never persist session-specific identifiers.
            (CACHE / "fedwatch-public-entry.txt").write_text(
                public[0], encoding="utf-8"
            )
            print("public_entry_saved_to_ignored_cache=true")
            success = True
    except HTTPError as exc:
        print(f"HTTP {exc.code}; no redirect or retry attempted")
    except (URLError, TimeoutError, OSError) as exc:
        print(f"Entry fetch unavailable: {type(exc).__name__}; no retry attempted")
    print(f"local_checks_remaining={remaining}")
    if not success:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
