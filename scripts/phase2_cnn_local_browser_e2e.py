"""Browser-rendered CNN E2E against the local fixture API and real UI."""

import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".phase0-cache"
HOST = "localhost:" + os.environ.get("AUTOAXE_DEV_WEB_PORT", "18174")
URL = "http://" + HOST


def main() -> None:
    token_file = CACHE / "phase2-cnn-e2e-session.json"
    token = json.loads(token_file.read_text(encoding="utf-8"))["session"]
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            anonymous = browser.new_page()
            anonymous.goto(URL, wait_until="domcontentloaded", timeout=30000)
            assert (
                anonymous.evaluate(
                    "fetch('/api/v1/dashboard/authorized/cnn').then(r=>r.status)"
                )
                == 401
            )
            anonymous.close()

            context = browser.new_context()
            context.add_cookies(
                [
                    {
                        "name": "__Host-autoaxe-sid",
                        "value": token,
                        "url": "https://" + HOST,
                        "httpOnly": True,
                        "secure": True,
                        "sameSite": "Lax",
                    }
                ]
            )
            page = context.new_page()
            page.goto(URL, wait_until="domcontentloaded", timeout=30000)
            panel = page.locator('section[aria-label="CNN 공포·탐욕 분석"]')
            panel.wait_for(state="visible", timeout=20000)
            panel.get_by_text("종합 32", exact=False).wait_for(timeout=20000)
            panel.get_by_text(
                "CNN 자동 수집이 중단된 상태입니다.", exact=False
            ).wait_for(timeout=10000)
            assert "Fear" in panel.inner_text()
            assert panel.get_by_label("지표").locator("option").count() == 8
            assert (
                panel.get_by_role("img", name="종합 공포·탐욕 지수 추이").count() == 1
            )
            panel.get_by_label("지표").select_option("market_volatility_vix")
            panel.locator("p").filter(has_text="CNN VIX 이력 · 지수").first.wait_for(
                timeout=10000
            )
            assert panel.get_by_label("값").locator("option").count() == 2
            panel.get_by_label("값").select_option("score")
            panel.locator("p").filter(has_text="CNN 정규화 점수").first.wait_for(
                timeout=10000
            )
            page_response = page.evaluate("""async () => {
                const r = await fetch('/api/v1/dashboard/authorized/cnn');
                const b = await r.json();
                return {status: r.status, current: b.current?.score,
                    keys: Object.keys(b.graphs ?? {}).length};
            }""")
            assert page_response == {"status": 200, "current": "32", "keys": 17}
            panel.screenshot(path=str(CACHE / "phase2-cnn-local-e2e-ui.png"))
            print(
                json.dumps(
                    {
                        "result": "PASS",
                        "source": "cnn",
                        "ui_score": "32",
                        "graph_keys": 17,
                        "components": 7,
                        "selection": "raw/score",
                        "session_control": "401/200",
                    }
                )
            )
        finally:
            browser.close()
            token_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
