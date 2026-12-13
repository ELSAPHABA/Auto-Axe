// Real HTTPS/Chromium and native SSE; upstream documents are synthetic.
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
    .locator('[data-indicator-id="US_CORPORATE_GUIDANCE"]')
    .getByRole("link", { name: "전용 패널 조회" });
  await expect(link).toHaveAttribute("href", "/data/guidance");
  await link.click();
  const panel = page.getByRole("region", {
    name: "기업 실적 가이던스",
    exact: true,
  });
  await expect(
    panel.getByText("기업 자체 전망 · GAAP / 조정 지표", { exact: false }),
  ).toBeVisible({ timeout });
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
    if (!rows.length) {
      await expect(
        panel.getByText("검수된 기업 전망이 없습니다.", { exact: true }),
      ).toBeVisible({ timeout });
      await expect(panel.locator("table")).toHaveCount(0);
    } else {
      await expect(panel.locator("tbody tr")).toHaveCount(rows.length, {
        timeout,
      });
      for (const [index, row] of rows.entries()) {
        const cells = panel.locator("tbody tr").nth(index).locator("td");
        await expect(cells.nth(0)).toHaveText(row.cik);
        await expect(cells.nth(1)).toHaveText(
          row.accession ?? `IR ${row.document_ref?.slice(0, 12) ?? "미확인"}`,
        );
        await expect(cells.nth(2)).toHaveText(row.fiscal_period);
        await expect(cells.nth(3)).toHaveText(row.metric);
        await expect(cells.nth(4)).toHaveText(row.basis);
        await expect(cells.nth(5)).toHaveText(
          `${row.low} ~ ${row.high} ${row.unit}`,
        );
        if (row.source_id === "nvda_ir") {
          await expect(cells.nth(6)).toHaveText(row.issued_at ?? "미확인");
        } else {
          await expect(cells.nth(6)).toContainText(
            row.sec_accepted_at ?? "미확인",
          );
          if (row.sec_accepted_at)
            await expect(cells.nth(6)).toContainText("기업 IR 발표 시각 아님");
        }
        await expect(cells.nth(7)).toHaveText(row.first_seen_at);
        await expect(cells.nth(8)).toHaveText(row.available_at);
        await expect(
          cells
            .nth(9)
            .getByRole("link", {
              name: row.source_id === "nvda_ir" ? "기업 IR 원문" : "SEC 원문",
              exact: true,
            }),
        ).toHaveAttribute("href", row.source_url);
        await expect(cells.nth(9)).toContainText(
          row.capture_id ? "수집 기록 연결" : "수집 기록 미연결",
        );
        await expect(cells.nth(9).locator("[title]")).toHaveAttribute(
          "title",
          row.document_sha256,
        );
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
