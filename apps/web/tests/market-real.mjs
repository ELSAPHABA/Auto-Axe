/* global fetch, URLSearchParams */ // These are evaluated inside the Chromium page.
// Opt-in local acceptance: real HTTPS, native EventSource, no response mocks.
import console from "node:console";
import process from "node:process";
import { createInterface } from "node:readline";
import { chromium, expect } from "@playwright/test";

const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const { origin, sid, other, spki } = JSON.parse((await input.next()).value);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("disposable loopback origin required");
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
const base = "/api/v1/dashboard/authorized/";
const cnnId = "CNN_FEAR_GREED_CNN";
const pizzaId = "PENTAGON_PIZZA_PIZZINT";
const archiveId = "US_FED_RATE_PROBABILITY_ARCHIVE";
const dramId = "DRAM_DDR5_UDIMM_AUTO";
const rdimmId = "DRAM_DDR5_RDIMM_AUTO";
const tossId = "UST_2Y_TOSS";
const timeout = 12000;

async function stage(name) {
  console.log(name);
  const next = await input.next();
  if (next.done || next.value !== "continue") throw Error("fixture stopped");
}

try {
  async function contextFor(token) {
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
    if (token)
      await ctx.addCookies([
        {
          name: "__Host-autoaxe-sid",
          value: token,
          url: origin,
          secure: true,
          httpOnly: true,
          sameSite: "Lax",
        },
      ]);
    return ctx;
  }
  for (const token of [undefined, other]) {
    const ctx = await contextFor(token);
    const page = await ctx.newPage();
    await page.goto(origin + "/");
    const status = await page.evaluate(
      (path) => fetch(path).then((r) => r.status),
      base + "cnn",
    );
    expect(status).toBe(token ? 403 : 401);
    if (!token) {
      // Compare every card with the actual paginated backend catalog. This is
      // display/routing coverage, not evidence of an active data provider.
      const expected = await page.evaluate(async () => {
        const ids = [];
        let cursor = null;
        do {
          const params = new URLSearchParams({ limit: "17" });
          if (cursor) params.set("cursor", cursor);
          const response = await fetch(
            "/api/v1/dashboard/indicators?" + params,
          );
          if (!response.ok) throw Error("catalog page unavailable");
          const body = await response.json();
          ids.push(...body.data.map((r) => r.indicator_id));
          cursor = body.meta.next_cursor;
        } while (cursor);
        return ids.sort();
      });
      await page.getByRole("link", { name: "전체 지표", exact: true }).click();
      const cards = page.locator("[data-indicator-id]");
      await expect(cards.first()).toBeVisible({ timeout });
      const more = page.getByRole("button", { name: "더 보기", exact: true });
      for (let i = 0; i < 10 && (await cards.count()) < expected.length; i++) {
        await expect(more).toBeVisible({ timeout });
        const before = await cards.count();
        await more.click();
        await expect
          .poll(() => cards.count(), { timeout })
          .toBeGreaterThan(before);
      }
      expect(
        (
          await cards.evaluateAll((items) =>
            items.map((item) => item.dataset.indicatorId),
          )
        ).sort(),
      ).toEqual(expected);
      await expect(
        page.locator('[data-indicator-id="NASDAQ100_CME_NQ_YAHOO_DELAYED"]'),
      ).toContainText("월물·롤 미검증");
      for (const [id, region] of [
        ["US_CPI", "경제지표 발표·수정 이력"],
        ["US_CORPORATE_GUIDANCE", "기업 실적 가이던스"],
        ["US_WITCHING", "파생상품 만기 일정"],
        ["BINANCE_OPTIONS_EXPIRATION", "Binance 옵션 계약 만기"],
        ["SEIBRO_TOP50_USD", "해외주식 결제 TOP50"],
      ]) {
        const category =
          id === "US_CPI"
            ? "경제 지표"
            : id === "SEIBRO_TOP50_USD"
              ? "산업"
              : "일정 / 공시";
        await page.getByRole("button", { name: category, exact: true }).click();
        await page
          .locator('[data-indicator-id="' + id + '"]')
          .getByRole("link", { name: "전용 패널 조회" })
          .click();
        await expect(page.getByRole("region", { name: region })).toBeVisible();
        await page
          .getByRole("main")
          .getByRole("link", { name: "전체 지표", exact: true })
          .click();
      }
    }
    await ctx.close();
  }
  const context = await contextFor(sid);
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  const events = [];
  cdp.on("Network.eventSourceMessageReceived", (message) => {
    try {
      events.push({ name: message.eventName, ...JSON.parse(message.data) });
    } catch {
      // The public fixture SSE is unrelated to the market protocol.
    }
  });
  async function snapshot() {
    const result = await page.evaluate(async (path) => {
      const r = await fetch(path, { cache: "no-store" });
      return { status: r.status, body: await r.json() };
    }, base + "snapshot");
    expect(result.status).toBe(200);
    return result.body;
  }
  async function delta(id, version) {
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
        { timeout, message: `missing delta ${id} v${version}` },
      )
      .toBe(true);
  }
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  const cnn = page.getByRole("region", { name: "CNN 공포·탐욕 분석" });
  const pizza = page.locator("article.indicator-card").filter({
    has: page.getByRole("heading", { name: "DOUGHCON", exact: true }),
  });
  const fed = page.getByRole("article", { name: "미국 금리 인상 확률" });
  await page.goto(origin + "/");
  await expect(connected).toBeVisible({ timeout });
  await expect(cnn.getByText("검수된 CNN 관측값 없음")).toBeVisible({
    timeout,
  });
  const initial = await snapshot();
  expect(initial.meta.versions[cnnId]).toBe(0);
  expect(initial.data.find((p) => p.series_id === cnnId).value).toBeNull();
  expect(initial.meta.versions[pizzaId]).toBe(0);
  expect(initial.meta.versions[archiveId]).toBe(0);
  for (const id of [dramId, rdimmId, tossId]) {
    expect(initial.meta.versions[id]).toBe(0);
    expect(initial.data.find((p) => p.series_id === id).value).toBeNull();
  }
  await stage("QUARANTINE_HIDDEN");

  try {
    await delta(cnnId, 1);
  } catch (error) {
    console.error("Observed market events:", JSON.stringify(events.slice(-30)));
    throw error;
  }
  await delta(pizzaId, 1);
  await delta(archiveId, 1);
  for (const id of [dramId, rdimmId, tossId]) await delta(id, 1);
  await expect(cnn.getByText(/종합 32 · Fear/)).toBeVisible({ timeout });
  await expect(
    cnn.getByRole("img", { name: "종합 공포·탐욕 지수 추이" }),
  ).toBeVisible();
  await expect(pizza.locator(".indicator-value")).toHaveText("3", { timeout });
  await expect(fed.getByText("FedWatch Tracker · GitHub fallback")).toBeVisible(
    {
      timeout,
    },
  );
  await expect(fed.getByText(/인상 7%/)).toBeVisible();
  await expect(fed.getByText(/제3자 일별 아카이브 · 기준일/)).toBeVisible();
  await expect(fed.getByText(/실시간 CME 데이터 아님/)).toHaveCount(0);
  const promoted = await snapshot();
  for (const [id, value] of [
    [cnnId, "32"],
    [pizzaId, "3"],
    [archiveId, "7"],
    [dramId, "12.5"],
    [rdimmId, "22.5"],
    [tossId, "4.2"],
  ]) {
    expect(promoted.meta.versions[id]).toBe(1);
    expect(promoted.data.find((p) => p.series_id === id).value).toBe(value);
  }
  const toss = page.getByRole("article", { name: "미국 국채 2년 (토스증권)" });
  await expect(toss.locator(".indicator-value")).toContainText("4.2", {
    timeout,
  });
  await expect(toss.getByText(/수집 시각 \(UTC\):/)).toBeVisible();
  await expect(toss.getByText(/원본 갱신 시각 미확인/)).toHaveCount(0);
  const tossHistory = await page.evaluate(
    async (path) => {
      const r = await fetch(path);
      return { status: r.status, body: await r.json() };
    },
    base + "market/" + tossId,
  );
  expect(tossHistory.status).toBe(200);
  expect(tossHistory.body.data[0].source_event_at).toBeNull();
  await toss.getByRole("link", { name: "원본·시계열 상세" }).click();
  await expect(
    page.getByRole("cell", { name: "4.2 percent", exact: true }),
  ).toBeVisible();
  await expect(page.getByText(/원본 (갱신 )?시각 미확인/)).toHaveCount(0);
  await page.getByRole("link", { name: "시장 대시보드", exact: true }).click();
  await page.getByRole("link", { name: "전체 지표", exact: true }).click();
  await page.getByRole("button", { name: /산업/ }).click();
  for (const [id, value] of [
    [dramId, "12.5"],
    [rdimmId, "22.5"],
  ]) {
    const card = page.locator("article.indicator-card").filter({
      has: page.locator('a[href="/market/' + id + '"]'),
    });
    await expect(card.locator(".indicator-value")).toContainText(value, {
      timeout,
    });
    await expect(card.locator(".indicator-value")).toContainText("USD/module");
    await expect(card.getByText(/사용자 지정|공급자 단위 미확인/)).toHaveCount(
      0,
    );
    const history = await page.evaluate(
      async (path) => {
        const r = await fetch(path);
        return { status: r.status, body: await r.json() };
      },
      base + "market/" + id,
    );
    expect(history.status).toBe(200);
    expect(history.body.data[0].unit_basis).toBe("user_configured");
    expect(history.body.data[0].source_unit_verified).toBe(false);
    await card.getByRole("link", { name: "원본·시계열 상세" }).click();
    await expect(
      page.getByRole("cell", { name: value + " USD/module", exact: true }),
    ).toBeVisible();
    await expect(
      page.getByText(/사용자 지정 단위|원본 단위 미검증|공급자 단위 미확인/),
    ).toHaveCount(0);
    await page.getByRole("link", { name: "전체 지표", exact: true }).click();
    await page.getByRole("button", { name: /산업/ }).click();
  }
  await page.getByRole("link", { name: "시장 대시보드", exact: true }).click();
  await stage("PROMOTED_VISIBLE");

  await delta(cnnId, 2);
  await delta(pizzaId, 2);
  await expect(cnn.getByText(/종합 65 · Greed/)).toBeVisible({ timeout });
  await expect(pizza.locator(".indicator-value")).toHaveText("4", { timeout });
  await expect(cnn.getByText(/종합 32 · Fear/)).toHaveCount(0);
  const revised = await snapshot();
  expect(revised.meta.versions[cnnId]).toBe(2);
  expect(revised.meta.versions[pizzaId]).toBe(2);
  expect(revised.meta.versions[archiveId]).toBe(1);
  await stage("REVISED_VISIBLE");

  const twoYear = page.locator('[data-indicator-id="UST_2Y_TOSS"]');
  await delta("UST_2Y_TREASURY", 1);
  await expect(twoYear.locator("h3")).toHaveText(
    "미국 국채 2년 (미 재무부 일별 fallback)",
    { timeout },
  );
  await expect(twoYear.locator(".indicator-value")).toHaveText("4.1percent", {
    timeout,
  });
  await expect(
    twoYear.getByRole("link", { name: "원본·시계열 상세" }),
  ).toHaveAttribute("href", "/market/UST_2Y_TREASURY");
  await expect(
    twoYear.getByText("미 재무부 공식 일별값 · 장중 실시간 아님"),
  ).toBeVisible();
  expect((await snapshot()).meta.two_year_selected).toBe("UST_2Y_TREASURY");
  await stage("TOSS_FALLBACK");
  await expect(twoYear.locator("h3")).toHaveText("미국 국채 2년 (토스증권)", {
    timeout,
  });
  await expect(twoYear.locator(".indicator-value")).toHaveText("4.2percent", {
    timeout,
  });
  await expect(
    twoYear.getByRole("link", { name: "원본·시계열 상세" }),
  ).toHaveAttribute("href", "/market/" + tossId);
  expect((await snapshot()).meta.two_year_selected).toBe(tossId);
  await stage("TOSS_RECOVERED");

  await expect
    .poll(
      () =>
        events.some(
          (e) => e.name === "resync" && e.reason === "authorization_changed",
        ),
      { timeout },
    )
    .toBe(true);
  await expect(cnn.getByText(/종합 65 · Greed/)).toHaveCount(0, { timeout });
  await expect(cnn.getByText("수집·열람 권한 또는 연결 미확인")).toBeVisible();
  await expect(connected).toBeVisible({ timeout });
  const revoked = await snapshot();
  expect(revoked.meta.versions[cnnId]).toBeUndefined();
  expect(revoked.meta.versions[pizzaId]).toBe(2);
  expect(revoked.meta.versions[archiveId]).toBe(1);
  expect(
    await page.evaluate(
      (path) => fetch(path).then((r) => r.status),
      base + "cnn",
    ),
  ).toBe(403);
  await expect(pizza.locator(".indicator-value")).toHaveText("4", { timeout });
  await stage("SOURCE_REVOKED");

  await expect(pizza.locator(".indicator-value")).toHaveText("—", { timeout });
  await expect(twoYear.locator(".indicator-value")).toHaveText("—데이터 없음", {
    timeout,
  });
  await expect(connected).toBeVisible({ timeout });
  await expect
    .poll(
      async () => {
        const data = await snapshot();
        return (
          [pizzaId, dramId, rdimmId, tossId, "UST_2Y_TREASURY"].every(
            (id) => data.meta.versions[id] === undefined,
          ) && data.meta.two_year_selected === null
        );
      },
      { timeout },
    )
    .toBe(true);
  await page.getByRole("link", { name: "전체 지표", exact: true }).click();
  await page.getByRole("button", { name: /산업/ }).click();
  for (const id of [dramId, rdimmId]) {
    const card = page.locator('[data-indicator-id="' + id + '"]');
    await expect(card.locator(".indicator-value")).toHaveText("—데이터 없음", {
      timeout,
    });
  }
  await page.getByRole("link", { name: "시장 대시보드", exact: true }).click();
  await stage("SPECIAL_REVOKED");

  await expect
    .poll(
      () =>
        events.some(
          (e) => e.name === "resync" && e.reason === "authority_unavailable",
        ),
      { timeout },
    )
    .toBe(true);
  await expect(connected).toHaveCount(0, { timeout });
  await expect(pizza.locator(".indicator-value")).toHaveText("—");
  await expect(fed.getByText(/인상 7%/)).toHaveCount(0);
  expect(
    await page.evaluate(
      (path) => fetch(path).then((r) => r.status),
      base + "snapshot",
    ),
  ).toBe(401);
  console.log("SESSION_REVOKED");
} finally {
  await browser.close();
  await input.return?.();
}
