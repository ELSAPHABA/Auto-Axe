// Real local HTTPS browser and native EventSource; synthetic settlement data.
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
    if (["market.refresh", "resync"].includes(msg.eventName))
      events.push({ name: msg.eventName, ...JSON.parse(msg.data) });
  });
  await page.goto(origin + "/");
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  await expect(connected).toBeVisible({ timeout });
  await page.locator('a.nav-link[href="/indicators"]').click();
  await page.getByRole("button", { name: "전체", exact: true }).click();
  const cards = page.locator("[data-indicator-id]");
  await expect(cards.first()).toBeVisible({ timeout });
  for (let i = 0; i < 10 && (await cards.count()) < 104; i++) {
    const more = page.getByRole("button", { name: "더 보기", exact: true });
    await expect(more).toBeVisible({ timeout });
    const before = await cards.count();
    await more.click();
    await expect.poll(() => cards.count(), { timeout }).toBeGreaterThan(before);
  }
  await expect(cards).toHaveCount(104);
  const link = page
    .locator('[data-indicator-id="SEIBRO_TOP50_USD"]')
    .getByRole("link", { name: "전용 패널 조회" });
  await expect(link).toHaveAttribute("href", "/data/seibro");
  await link.click();
  const panel = page.getByRole("region", {
    name: "해외주식 결제 TOP50",
    exact: true,
  });
  await expect(panel.getByText(/자동 수집 범위: 미국/)).toBeVisible({
    timeout,
  });
  const show = (value) => String(value ?? "—");
  async function verify({ country, period, basis, data, denied }) {
    for (const [label, value] of [
      ["국가", country],
      ["기간", period],
      ["순위 기준", basis],
    ]) {
      const control = panel.getByLabel(label, { exact: true });
      if ((await control.inputValue()) !== value)
        await control.selectOption(value);
    }
    if (!data) {
      await expect(
        panel.getByText(
          denied
            ? "SEIBro 조회 권한 또는 연결 확인 필요"
            : "검수된 결제 자료가 없습니다.",
          { exact: true },
        ),
      ).toBeVisible({ timeout });
      await expect(panel.locator("table")).toHaveCount(0);
      return;
    }
    await expect(
      panel.getByText(
        `기준일 ${data.as_of_date_kst} · 기간 ${data.period_start ?? "미확인"} ~ ${data.period_end ?? "미확인"} · ${data.row_count}개 · 수정 ${data.revision} · ${data.automated_trading_allowed ? "자동매매 판단 활용 가능" : "자동매매 판단 권한 미확인"}`,
        { exact: true },
      ),
    ).toBeVisible({ timeout });
    const quality = panel.getByText(/—는 관측되지 않은 금액/);
    await expect(quality).toContainText(
      data.quality === "adapter_validated"
        ? "Scrapling 자동 검증"
        : data.capture_mode === "browser_capture"
          ? "브라우저 수집 · 독립 검수"
          : "수동 등록 · 독립 검수",
    );
    if (data.last_validated_at)
      await expect(quality).toContainText(
        `최근 자동 검증: ${data.last_validated_at}`,
      );
    if (data.amount_coverage === "buy_only")
      await expect(quality).toContainText("매수 금액만 관측");
    if (data.amount_coverage === "sell_only")
      await expect(quality).toContainText("매도 금액만 관측");
    if (data.derived_amount)
      await expect(quality).toContainText(`산술 계산: ${data.derived_amount}`);
    await expect(
      panel.getByText(
        `수집: ${data.retrieved_at} · 조회 가능: ${data.available_at}`,
        { exact: true },
      ),
    ).toBeVisible({ timeout });
    const cells = data.rows.map((row) =>
      [
        row.rank,
        row.security_name,
        row.isin,
        row.buy_settlement_usd,
        row.sell_settlement_usd,
        row.net_buy_settlement_usd,
        row.gross_settlement_usd,
      ].map(show),
    );
    await expect
      .poll(
        () =>
          panel
            .locator("tbody tr")
            .evaluateAll((rows) =>
              rows.map((row) =>
                Array.from(row.cells, (cell) => cell.textContent.trim()),
              ),
            ),
        { timeout },
      )
      .toEqual(cells);
  }
  for await (const line of input) {
    const { stage, rows, refresh, resync } = JSON.parse(line);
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
    for (const row of rows) await verify(row);
    // Return to the default scope; subsequent changes are tested while mounted.
    const primary = rows.find(
      (row) => row.country === "US" && row.period === "1" && row.basis === "4",
    );
    if (primary) await verify(primary);
    events.length = 0;
    console.log(stage);
  }
  await ctx.close();
} finally {
  await browser.close();
  await input.return?.();
}
