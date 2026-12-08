import { expect, test } from "@playwright/test";

test("authorized fixture daily chart, period controls and denied refresh", async ({
  page,
}) => {
  const series = "NVDA_DAILY_OHLCV";
  const now = "2026-12-08T10:00:00Z";
  let denied = false;
  let requests = 0;
  const makeBar = (day: string, value: string) => ({
    event_key: day,
    revision: 1,
    value,
    quality: "unknown",
    source_event_at: null,
    received_at: now,
    available_at: now,
    bar: {
      session_date: day,
      open: "100",
      high: "110",
      low: "90",
      close: value,
      volume: "1000",
      features: { SMA_5: "101", EMA_12: null },
    },
  });
  await page.route("**/api/v1/**", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.endsWith("/auth/session"))
      return route.fulfill({ json: { meta: { authenticated: true } } });
    if (url.pathname.endsWith("/authorized/stream"))
      return route.fulfill({
        contentType: "text/event-stream",
        body: 'event: ready\ndata: {"schema_version":1,"mode":"market_read"}\n\n',
      });
    if (url.pathname.endsWith("/authorized/snapshot"))
      return route.fulfill({
        json: {
          data: [],
          meta: {
            mode: "market_read",
            schema_version: 1,
            versions: {},
            as_of: now,
          },
        },
      });
    if (url.pathname.endsWith("/dashboard/indicators"))
      return route.fulfill({
        json: { data: [], meta: { next_cursor: null, version: 0 } },
      });
    if (url.pathname.endsWith("/authorized/market/" + series)) {
      requests++;
      if (denied) return route.fulfill({ status: 403, json: {} });
      return route.fulfill({
        json: {
          meta: {
            series_id: series,
            source_id: "yfinance",
            unit: "USD",
            as_of: now,
            permission: "approved_personal_education",
            request_id: "offline-browser",
          },
          data: [
            makeBar("2026-12-07", "106"),
            {
              event_key: "2026-12-04",
              revision: 2,
              value: null,
              quality: "unknown",
              bar: null,
              source_event_at: null,
              received_at: now,
              available_at: now,
            },
            makeBar("2026-10-01", "103"),
          ],
        },
      });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/market/" + series);
  await expect(page.getByText("표시 3 / 조회 3건")).toBeVisible();
  const chart = page.getByRole("img", { name: "조정 일봉 및 거래량" });
  await expect(chart.locator("svg")).toBeVisible();
  await page.getByText("기술지표 오버레이 (저장된 확정봉 기준)").click();
  await expect(page.getByRole("button", { name: "EMA_12" })).toBeDisabled();
  await page.getByRole("button", { name: "SMA_5", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "SMA_5", exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await page.getByRole("button", { name: "종가선" }).click();
  await expect(chart.locator("svg")).toBeVisible();
  await page.getByRole("button", { name: "30일", exact: true }).click();
  await expect(page.getByText("표시 2 / 조회 3건")).toBeVisible();
  await page.getByRole("button", { name: "조회 전체" }).click();
  await expect(page.getByText("표시 3 / 조회 3건")).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(chart.locator("svg")).toBeVisible();
  const extent = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    screen: document.documentElement.clientWidth,
  }));
  expect(extent.scroll).toBeLessThanOrEqual(extent.screen);
  denied = true;
  const before = requests;
  await page.getByRole("button", { name: "저장 이력 새로고침" }).click();
  await expect(
    page.getByText("해당 시계열의 제공 권한 또는 연결을 확인할 수 없습니다."),
  ).toBeVisible();
  await expect(chart).toHaveCount(0);
  await expect(page.getByText("106 USD")).toHaveCount(0);
  expect(requests).toBeGreaterThan(before);
});
