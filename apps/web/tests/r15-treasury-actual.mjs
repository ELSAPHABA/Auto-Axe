// Actual official XML -> disposable DB -> local HTTPS, UI and native SSE.
/* global fetch */
import console from "node:console";
import process from "node:process";
import { createInterface } from "node:readline";
import { chromium, expect } from "@playwright/test";

const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const { origin, sid, spki } = JSON.parse((await input.next()).value);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("loopback only");
const timeout = 20000;
const base = "/api/v1/dashboard/authorized/";
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  const context = await browser.newContext({ serviceWorkers: "block" });
  await context.route("**/*", (route) =>
    route
      .request()
      .url()
      .startsWith(origin + "/")
      ? route.continue()
      : route.abort(),
  );
  await context.routeWebSocket("**/*", (ws) => ws.close());
  await context.addCookies([
    {
      name: "__Host-autoaxe-sid",
      value: sid,
      url: origin,
      secure: true,
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  const events = [];
  cdp.on("Network.eventSourceMessageReceived", (message) => {
    if (message.eventName === "resync") events.push(JSON.parse(message.data));
  });
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  const card = (id) => page.locator('[data-indicator-id="' + id + '"]');
  const get = (path) =>
    page.evaluate(async (p) => {
      const r = await fetch(p, { cache: "no-store" });
      return { status: r.status, body: await r.json() };
    }, path);
  await page.goto(origin + "/");
  await expect(connected).toBeVisible({ timeout });
  for await (const line of input) {
    const { stage, rows, resync } = JSON.parse(line);
    if (stage === "ACTUAL_VISIBLE") {
      const twoYear = rows.find((row) => row.id === "UST_2Y_TREASURY");
      const selected = card("UST_2Y_TOSS");
      await expect(selected.locator(".indicator-value")).toHaveText(
        twoYear.value + "percent",
        { timeout },
      );
      await expect(selected).toContainText(
        "미 재무부 공식 일별값 · 장중 실시간 아님",
      );
      for (const row of rows) {
        await page
          .getByRole("link", { name: "전체 지표", exact: true })
          .click();
        await page.getByRole("searchbox", { name: "지표 검색" }).fill(row.id);
        await card(row.id)
          .getByRole("link", { name: "원본·시계열 상세" })
          .click({ timeout });
        await expect(page).toHaveURL(origin + "/market/" + row.id);
        await expect(connected).toBeVisible({ timeout });
        await expect(card(row.id).locator(".indicator-value")).toHaveText(
          row.value + "percent",
          { timeout },
        );
        await expect(card(row.id).locator(".data-status")).toHaveText(
          "저장 관측 · unknown",
          { timeout },
        );
        const table = page.locator(".official-events-table");
        await expect(table.locator("tbody tr")).toHaveCount(row.count, {
          timeout,
        });
        await expect(
          table.locator("tbody tr").first().locator("td").first(),
        ).toHaveText("원본 시각 미확인");
        const response = await get(base + "market/" + row.id + "?paged=true");
        expect(response.status).toBe(200);
        expect(response.body.data).toHaveLength(row.count);
        expect(response.body.data[0].value).toBe(row.value);
        expect(
          response.body.data.every((p) => p.source_event_at === null),
        ).toBe(true);
      }
    } else if (stage === "SOURCE_REVOKED") {
      await expect
        .poll(() => events.some((event) => event.reason === resync), {
          timeout,
        })
        .toBe(true);
      await expect(connected).toBeVisible({ timeout });
      for (const row of rows) {
        expect(
          (await get(base + "market/" + row.id + "?paged=true")).status,
        ).toBe(403);
      }
      await expect(page.locator(".official-events-table")).toHaveCount(0, {
        timeout,
      });
      await page.goto(origin + "/");
      await expect(card("UST_2Y_TOSS").locator(".indicator-value")).toHaveText(
        "—데이터 없음",
        { timeout },
      );
    } else if (stage === "SESSION_REVOKED") {
      await expect(connected).toHaveCount(0, { timeout });
      expect((await get(base + "snapshot")).status).toBe(401);
    } else {
      throw Error("unexpected stage");
    }
    events.length = 0;
    console.log(stage);
  }
  await context.close();
} finally {
  await browser.close();
  await input.return?.();
}
