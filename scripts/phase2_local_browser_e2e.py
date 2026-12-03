"""Verify live local Web/API integration using a disposable fixture session.

No external provider requests or production user credentials are involved.
"""

import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".phase0-cache"
HOST = "localhost:" + os.environ.get("AUTOAXE_DEV_WEB_PORT", "18174")
URL = "http://" + HOST


def main() -> None:
    session_path = CACHE / "phase2-local-e2e-session.json"
    session = json.loads(session_path.read_text())
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context()
            context.add_cookies(
                [
                    {
                        "name": "__Host-autoaxe-sid",
                        "value": session["session"],
                        "url": "https://" + HOST,
                        "httpOnly": True,
                        "secure": True,
                        "sameSite": "Lax",
                    }
                ]
            )
            page = context.new_page()
            page.goto(URL, wait_until="domcontentloaded", timeout=30000)
            session_status = page.evaluate(
                "fetch('/api/v1/auth/session').then(r=>r.status)"
            )
            if session_status != 200:
                raise RuntimeError(
                    f"browser session unavailable: HTTP {session_status}"
                )
            card = page.locator(
                'article.indicator-card:has(a[href*="cmegroup.com/ko/markets/interest-rates"])'
            )
            card.wait_for(state="visible", timeout=20000)
            statuses = page.evaluate("""async () => {
              const base = '/api/v1/dashboard/authorized/market/';
              const result = {};
              for (const [key, name] of [['direct','US_FED_RATE_PROBABILITY'],['archive','US_FED_RATE_PROBABILITY_ARCHIVE']]) {
                const r = await fetch(base + name + '?limit=1');
                const b = await r.json();
                result[key] = {status: r.status, count: b.data?.length ?? null,
                  collection: b.meta?.collector_status ?? null,
                  snapshot: b.data?.[0]?.fedwatch?.snapshot_date ?? null};
              }
              return result;
            }""")
            assert statuses["direct"]["status"] == 200
            assert statuses["archive"]["status"] == 200
            assert statuses["direct"]["collection"] == "unknown"
            assert statuses["archive"]["snapshot"] is not None
            card.get_by_text("FedWatch Tracker · GitHub fallback").wait_for(
                timeout=15000
            )
            assert "인상 12%" in card.inner_text(timeout=3000)
            assert "실시간 CME 데이터 아님" in card.inner_text(timeout=3000)
            assert card.locator("select option").count() == 8
            assert (
                card.locator(".indicator-value").inner_text().strip().startswith("12")
            )
            screenshot = CACHE / "phase2-local-e2e-ui.png"
            card.screenshot(path=str(screenshot))
            print(
                json.dumps(
                    {
                        "result": "PASS",
                        "ui": "real-browser+api+fallback",
                        "visible_hike": "12",
                        "meeting_options": 8,
                        "image_in_ignored_cache": True,
                    }
                )
            )
        finally:
            browser.close()
    session_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
