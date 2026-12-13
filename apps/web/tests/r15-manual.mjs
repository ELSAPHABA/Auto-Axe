// Real local HTTPS browser and native SSE, synthetic private manual records.
import console from "node:console";
import process from "node:process";
import { createInterface } from "node:readline";
import { chromium, expect } from "@playwright/test";

const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const { origin, sid, spki } = JSON.parse((await input.next()).value);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("loopback only");
const timeout = 20000;
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.route("**/*", (route) =>
    route
      .request()
      .url()
      .startsWith(origin + "/")
      ? route.continue()
      : route.abort(),
  );
  await ctx.routeWebSocket("**/*", (ws) => ws.close());
  await ctx.addCookies([
    {
      name: "__Host-autoaxe-sid",
      value: sid,
      url: origin,
      secure: true,
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  await cdp.send("Network.enable");
  const events = [];
  cdp.on("Network.eventSourceMessageReceived", (msg) => {
    if (
      ["market.invalidate", "market.refresh", "resync"].includes(msg.eventName)
    )
      events.push({ name: msg.eventName, ...JSON.parse(msg.data) });
  });
  await page.goto(origin + "/");
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  await expect(connected).toBeVisible({ timeout });
  let selected;
  async function panel(id) {
    if (selected === id) return;
    await page.locator('a.nav-link[href="/indicators"]').click();
    await page.getByRole("button", { name: /수동 입력/ }).click();
    const card = page.locator('[data-indicator-id="' + id + '"]');
    // All 14 manual definitions fit the current category page. Wait for the
    // actual query result instead of mistaking loading for another page.
    await expect(card).toBeVisible({ timeout });
    await card.getByRole("link", { name: "전용 패널 조회" }).click();
    await expect(
      page.getByRole("heading", { name: "전용 데이터 조회" }),
    ).toBeVisible({ timeout });
    selected = id;
  }
  const fields = {
    ticker: "종목",
    fiscal_year: "회계연도",
    fiscal_quarter: "회계분기",
    forecast_eps: "예상 EPS",
    forecast_revenue: "예상 매출",
    currency: "통화",
    analyst_count: "애널리스트 수",
    survey_date: "조사일",
    metric: "지표",
    accounting: "회계 기준",
    low: "하한",
    high: "상한",
    unit: "단위",
    published_at: "최초 발표 시각",
    published_date: "발표일",
    review_reason: "검수 필요 사유",
    session_date_et: "ET 세션",
    product: "상품",
    venue: "거래소",
    nominal_expiry_date: "명목 만기일",
    last_trade_date: "최종 거래일",
    last_trade_at: "최종 거래 시각",
    processing_date: "처리일",
    processing_at: "처리 시각",
    settlement_date: "결제일",
    settlement_at: "결제 시각",
    reason: "예외 사유",
    indicator: "지표",
    reference_period: "대상 기간",
    forecast: "예상치",
    survey_at: "조사 시각",
  };
  for await (const line of input) {
    const { stage, rows, invalidations, resync, refresh } = JSON.parse(line);
    for (const [id, version] of invalidations)
      await expect
        .poll(
          () =>
            events.some(
              (e) =>
                e.name === "market.invalidate" &&
                e.aggregate_id === id &&
                e.aggregate_version === version &&
                e.schema_version === 1 &&
                e.mode === "market_read" &&
                e.event_type === "market.observation.recorded",
            ),
          { timeout },
        )
        .toBe(true);
    if (refresh)
      await expect
        .poll(
          () =>
            events.some(
              (e) =>
                e.name === "market.refresh" &&
                e.schema_version === 1 &&
                e.mode === "market_read",
            ),
          { timeout },
        )
        .toBe(true);
    if (resync) {
      await expect
        .poll(
          () => events.some((e) => e.name === "resync" && e.reason === resync),
          { timeout },
        )
        .toBe(true);
      await expect(connected).toBeVisible({ timeout });
    }
    // Verify the panel left open from the previous stage first, without navigation.
    const ordered = [...rows].sort(
      (a, b) => Number(b.id === selected) - Number(a.id === selected),
    );
    for (const row of ordered) {
      await panel(row.id);
      const record = page.locator("[data-manual-record]");
      if (!row.details) {
        await expect(
          page.getByText(
            stage === "REVOKED"
              ? "수동 검수 자료 조회 불가"
              : "검수 완료 자료 없음",
            { exact: true },
          ),
        ).toBeVisible({ timeout });
        await expect(record).toHaveCount(0);
        continue;
      }
      await expect(record).toHaveCount(1, { timeout });
      await expect(record).toHaveAttribute(
        "data-manual-record",
        row.details.record_key,
      );
      await expect(
        record.getByText(`개정 ${row.revision} · 독립 검수 완료`, {
          exact: true,
        }),
      ).toBeVisible({ timeout });
      for (const [key, val] of Object.entries(row.details)) {
        if (!(key in fields)) continue;
        const metric = record
          .locator("dl > div")
          .filter({
            has: page.locator("dt").getByText(fields[key], { exact: true }),
          })
          .locator("dd");
        await expect(metric).toHaveText(val === null ? "미확인" : String(val), {
          timeout,
        });
      }
      if (row.details.families) {
        await expect(record.locator("tbody tr")).toHaveCount(4);
        for (const [family, proof] of Object.entries(row.details.families)) {
          const cells = record
            .getByRole("row")
            .filter({
              has: page.getByRole("cell", { name: family, exact: true }),
            })
            .locator("td");
          await expect(cells).toHaveText([
            family,
            proof.state,
            proof.contract_ref ?? "미확인",
            proof.evidence_ref,
            proof.family_coverage ? "YES" : "NO",
          ]);
          await expect(cells.nth(3).getByRole("link")).toHaveAttribute(
            "href",
            proof.source_url,
          );
        }
      }
      await expect(
        record.getByRole("link", { name: "원문 근거" }),
      ).toBeVisible();
    }
    events.length = 0;
    console.log(stage);
  }
  await ctx.close();
} finally {
  await browser.close();
  await input.return?.();
}
