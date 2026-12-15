/* global fetch */
// Real HTTPS, EventSource and ECharts; all upstream data is synthetic.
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
    if (["market.invalidate", "resync"].includes(msg.eventName))
      events.push({ name: msg.eventName, ...JSON.parse(msg.data) });
  });
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  await page.goto(origin + "/");
  await expect(connected).toBeVisible({ timeout });
  const snapshot = async () =>
    page.evaluate(async () => {
      const response = await fetch("/api/v1/dashboard/authorized/snapshot", {
        cache: "no-store",
      });
      if (!response.ok) throw Error("snapshot failed: " + response.status);
      return response.json();
    });
  const delta = (id, version) =>
    events.some(
      (e) =>
        e.name === "market.invalidate" &&
        e.aggregate_id === id &&
        e.aggregate_version === version &&
        e.schema_version === 1 &&
        e.mode === "market_read" &&
        e.event_type === "market.observation.recorded",
    );
  const card = (id) => page.locator('[data-indicator-id="' + id + '"]');
  async function catalog() {
    await page.getByRole("link", { name: "전체 지표", exact: true }).click();
    await page.getByRole("button", { name: "전체", exact: true }).click();
    const cards = page.locator("[data-indicator-id]");
    await expect(cards.first()).toBeVisible({ timeout });
    const more = page.getByRole("button", { name: "더 보기", exact: true });
    for (let i = 0; i < 10 && (await cards.count()) < 104; i++) {
      await expect(more).toBeVisible({ timeout });
      const before = await cards.count();
      await more.click();
      await expect
        .poll(() => cards.count(), { timeout })
        .toBeGreaterThan(before);
    }
    await expect(cards).toHaveCount(104);
  }
  async function detail(id) {
    await catalog();
    await card(id).getByRole("link", { name: "원본·시계열 상세" }).click();
    await expect(
      page.getByRole("heading", { name: "시계열 차트", exact: true }),
    ).toBeVisible();
  }
  const metric = (key) =>
    page
      .locator("dl > div")
      .filter({ has: page.locator("dt").getByText(key, { exact: true }) })
      .locator("dd");
  const main = page.getByRole("main");
  for await (const line of input) {
    const { stage, rows, invalidations, resync } = JSON.parse(line);
    if (resync) {
      await expect
        .poll(
          () => events.some((e) => e.name === "resync" && e.reason === resync),
          { timeout },
        )
        .toBe(true);
      await expect(connected).toBeVisible({ timeout });
    }
    for (const [id, version] of invalidations)
      await expect
        .poll(() => delta(id, version), { timeout, message: id })
        .toBe(true);
    if (stage === "EMPTY") {
      const body = await snapshot();
      for (const { id } of rows) {
        expect(body.meta.versions[id]).toBe(0);
        expect(body.data.find((p) => p.series_id === id).value).toBeNull();
      }
    } else if (stage === "POPULATED") {
      // Worker commits per symbol: a poll can see bounded deltas or an overflow.
      await expect
        .poll(
          () =>
            events.some(
              (e) => e.name === "resync" && e.reason === "replay_overflow",
            ) || rows.every((r) => delta(r.id, r.version)),
          { timeout },
        )
        .toBe(true);
      await expect(connected).toBeVisible({ timeout });
      const body = await snapshot();
      for (const { id, version } of rows)
        expect(body.meta.versions[id]).toBe(version);
      for (const { id } of rows) {
        await detail(id);
        const first = id.startsWith("NVDA") ? 100 : 50;
        if (id.endsWith("DAILY_OHLCV")) {
          await expect(
            main.getByText("현재 페이지 1 · 표시 200건", { exact: true }),
          ).toBeVisible({ timeout });
          await expect(
            main.getByRole("cell", { name: first + 199 + " USD", exact: true }),
          ).toBeVisible();
          await expect(
            main
              .getByRole("img", { name: "조정 일봉 및 거래량" })
              .locator("svg"),
          ).toBeVisible();
          await expect(metric("SMA_200")).toHaveText(String(first + 99.5));
          await main
            .getByRole("button", { name: "종가선", exact: true })
            .click();
          await expect(
            main.getByRole("button", { name: "종가선", exact: true }),
          ).toHaveAttribute("aria-pressed", "true");
          await main
            .getByText("기술지표 오버레이 (저장된 확정봉 기준)", {
              exact: true,
            })
            .click();
          await main
            .getByRole("button", { name: "SMA_200", exact: true })
            .click();
          await expect(
            main.getByRole("button", { name: "SMA_200", exact: true }),
          ).toHaveAttribute("aria-pressed", "true");
        } else if (id.endsWith("FUNDAMENTALS")) {
          await expect(
            main.getByText("수집 당시 재무 지표 · 과거 발표 시각 미검증"),
          ).toBeVisible({ timeout });
          for (const [key, value] of Object.entries({
            per_ttm: "25",
            per_forward: "20",
            pbr: "5",
            roe_ratio: "0.2",
          })) {
            await expect(metric(key)).toHaveText(
              id.startsWith("NVDA") ? value : "—",
            );
          }
        } else {
          await expect(
            main.getByRole("cell", { name: "123 USD", exact: true }),
          ).toBeVisible({ timeout });
          await expect(
            main.getByRole("cell", { name: "122 USD", exact: true }),
          ).toBeVisible();
          await expect(
            main
              .getByRole("img", {
                name: "승인된 원본 시각을 사용한 관측값 선 그래프",
              })
              .locator("svg"),
          ).toBeVisible();
        }
      }
    } else if (stage === "REVISED") {
      for (const { id } of rows) {
        await detail(id);
        if (id.endsWith("DAILY_OHLCV")) {
          await expect(
            main.getByText("최신 세션 기술지표를 확인할 수 없습니다."),
          ).toBeVisible({ timeout });
          await expect(
            main
              .getByRole("img", { name: "조정 일봉 및 거래량" })
              .locator("svg"),
          ).toBeVisible();
          await expect(
            main.getByRole("cell", { name: "— USD", exact: true }),
          ).toBeVisible();
          await expect(
            main.getByRole("cell", {
              name: (id.startsWith("NVDA") ? "299" : "249") + " USD",
              exact: true,
            }),
          ).toHaveCount(0);
        } else if (id.endsWith("FUNDAMENTALS")) {
          await expect(metric("per_ttm")).toHaveText(
            id.startsWith("NVDA") ? "30" : "—",
            { timeout },
          );
          await expect(metric("roe_ratio")).toHaveText(
            id.startsWith("NVDA") ? "0.25" : "—",
          );
        } else {
          await expect(
            main.getByRole("cell", { name: "— USD", exact: true }),
          ).toBeVisible({ timeout });
          await expect(
            main.getByRole("cell", { name: "123 USD", exact: true }),
          ).toHaveCount(0);
          await expect(
            main.getByRole("cell", { name: "122 USD", exact: true }),
          ).toBeVisible();
        }
      }
    } else if (stage === "PRICE_GRANT_ROTATED" || stage === "REVOKED") {
      for (const { id } of rows) {
        await detail(id);
        await expect(
          main.getByText(
            stage === "REVOKED"
              ? "해당 시계열의 제공 권한 또는 연결을 확인할 수 없습니다."
              : "승인된 관측값이 없습니다.",
            { exact: true },
          ),
        ).toBeVisible({ timeout });
        await expect(main.locator(".official-events-table")).toHaveCount(0);
        await expect(main.locator(".demo-chart")).toHaveCount(0);
      }
      const body = await snapshot();
      for (const { id } of rows) {
        if (stage === "REVOKED") expect(body.meta.versions[id]).toBeUndefined();
        else expect(body.data.find((p) => p.series_id === id).value).toBeNull();
      }
    } else throw Error("unknown stage " + stage);
    events.length = 0;
    console.log(stage);
  }
  await ctx.close();
} finally {
  await browser.close();
  await input.return?.();
}
