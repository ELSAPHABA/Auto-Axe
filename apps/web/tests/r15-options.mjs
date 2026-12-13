// Real HTTPS browser, native SSE; synthetic contract inventory only.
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
    .locator('[data-indicator-id="BINANCE_OPTIONS_EXPIRATION"]')
    .getByRole("link", { name: "전용 패널 조회" });
  await expect(link).toHaveAttribute("href", "/data/binance-options");
  await link.click();
  const panel = page.getByRole("region", {
    name: "Binance 옵션 계약 만기",
    exact: true,
  });
  await expect(panel.getByText(/수집 당시 상태이며 실시간 거래/)).toBeVisible({
    timeout,
  });
  async function verify(data) {
    if (!data.snapshot) {
      await expect(
        panel.getByText("승인된 옵션 계약 스냅샷이 없습니다.", { exact: true }),
      ).toBeVisible({ timeout });
      await expect(panel.locator("table")).toHaveCount(0);
      await expect(
        panel.getByRole("link", { name: "공급원 원본 API" }),
      ).toHaveCount(0);
      return;
    }
    const s = data.snapshot;
    await expect(
      panel.getByText(
        `수집: ${s.captured_at} · 공급원 서버: ${s.server_at} · 전체 ${s.contract_count}개 · 조회 ${data.data.length}/${data.meta.total}개`,
        { exact: true },
      ),
    ).toBeVisible({ timeout });
    await expect(panel.getByText(/조회 가능:/)).toContainText(s.available_at);
    await expect(panel.getByText(/원본 SHA-256:/)).toHaveAttribute(
      "title",
      s.raw_sha256,
    );
    await expect(panel.getByText(/계약 SHA-256:/)).toHaveAttribute(
      "title",
      s.content_hash,
    );
    await expect(
      panel.getByRole("link", { name: "공급원 원본 API" }),
    ).toHaveAttribute("href", "https://eapi.binance.com/eapi/v1/exchangeInfo");
    const contracts = panel.locator("tbody tr");
    await expect(contracts).toHaveCount(data.data.length, { timeout });
    for (const [i, row] of data.data.entries()) {
      await expect(contracts.nth(i).locator("td")).toHaveText([
        row.symbol,
        row.underlying,
        `${row.strike_price} ${row.quote_asset}`,
        row.side,
        row.status,
        row.expiry_at,
        String(row.calendar_days_to_expiry ?? "—"),
      ]);
    }
  }
  for await (const line of input) {
    const { stage, rows, refresh, resync } = JSON.parse(line);
    const [data, btc, eth] = rows;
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
    await verify(data);
    if (btc && eth) {
      const field = panel.getByLabel("기초자산");
      for (const [value, expected] of [
        [" btcusdt ", btc],
        ["ethusdt", eth],
        ["", data],
      ]) {
        await field.fill(value);
        await panel.getByRole("button", { name: "조회", exact: true }).click();
        await verify(expected);
      }
    }
    events.length = 0;
    console.log(stage);
  }
  await ctx.close();
} finally {
  await browser.close();
  await input.return?.();
}
