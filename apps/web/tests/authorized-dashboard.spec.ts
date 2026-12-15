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
      expect(url.searchParams.get("paged")).toBe("true");
      const rangeDays = url.searchParams.get("range_days");
      const quality = url.searchParams.get("quality");
      const rows = [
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
      ];
      const data = (rangeDays === "30" ? rows.slice(0, 2) : rows).filter(
        (row) => !quality || row.quality === quality,
      );
      return route.fulfill({
        json: {
          meta: {
            series_id: series,
            source_id: "yfinance",
            unit: "USD",
            as_of: now,
            permission: "approved_personal_education",
            request_id: "offline-browser",
            next_cursor: null,
            snapshot_version: "3",
            range_start: rangeDays === "30" ? "2026-11-08T10:00:00Z" : null,
            range_end: rangeDays ? now : null,
            quality_filter: quality,
            time_basis: "session_date",
            scanned_count: data.length,
          },
          data,
        },
      });
    }
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/market/" + series);
  await expect(page.getByText("현재 페이지 1 · 표시 3건")).toBeVisible();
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
  await expect(page.getByText("현재 페이지 1 · 표시 2건")).toBeVisible();
  await expect(page.getByText("103 USD", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "조회 전체" }).click();
  await expect(page.getByText("현재 페이지 1 · 표시 3건")).toBeVisible();
  await page.getByLabel("저장 이력 품질").selectOption("valid");
  await expect(page.getByText("현재 페이지 1 · 표시 0건")).toBeVisible();
  await expect(chart).toHaveCount(0);
  await page.getByLabel("저장 이력 품질").selectOption("all");
  await expect(page.getByText("현재 페이지 1 · 표시 3건")).toBeVisible();
  // A layout container may resize independently of the browser viewport.
  const svgFits = () =>
    chart.evaluate((host) => {
      const svg = host.querySelector("svg");
      return (
        !!svg &&
        Math.abs(svg.getBoundingClientRect().width - host.clientWidth) <= 1
      );
    });
  await chart.evaluate((host) => {
    host.style.width = "180px";
  });
  await expect
    .poll(
      async () =>
        (await chart.evaluate((host) => host.clientWidth)) === 180 &&
        (await svgFits()),
    )
    .toBe(true);
  await chart.evaluate((host) => {
    host.style.width = "100%";
  });
  await expect.poll(svgFits).toBe(true);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(chart.locator("svg")).toBeVisible();
  await expect.poll(svgFits).toBe(true);
  await expect
    .poll(() =>
      page.evaluate(
        () =>
          document.documentElement.scrollWidth <=
          document.documentElement.clientWidth,
      ),
    )
    .toBe(true);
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

test("terminal market SSE authority loss hides mounted history before session recheck", async ({
  page,
}) => {
  // Chromium renders the real application; only the transport and API are
  // deterministic fixtures here. PostgreSQL/HTTP SSE has its own integration test.
  await page.addInitScript(() => {
    const NativeEventSource = window.EventSource;
    class ControlledStream extends EventTarget {
      private timer: number;
      private revoke = () =>
        this.dispatchEvent(
          new MessageEvent("resync", {
            data: JSON.stringify({ reason: "authority_unavailable" }),
          }),
        );
      constructor() {
        super();
        window.addEventListener("fixture-authority-revoke", this.revoke);
        this.timer = window.setTimeout(
          () =>
            this.dispatchEvent(
              new MessageEvent("ready", {
                data: JSON.stringify({
                  schema_version: 1,
                  mode: "market_read",
                }),
              }),
            ),
          0,
        );
      }
      close() {
        window.clearTimeout(this.timer);
        window.removeEventListener("fixture-authority-revoke", this.revoke);
      }
    }
    window.EventSource = function (
      url: string | URL,
      options?: EventSourceInit,
    ) {
      if (String(url).includes("/dashboard/authorized/stream"))
        return new ControlledStream();
      return new NativeEventSource(url, options);
    } as unknown as typeof EventSource;
  });
  let revoked = false;
  let release: () => void = () => {};
  const delayed = new Promise<void>((resolve) => {
    release = resolve;
  });
  const series = "VIX";
  const now = "2026-12-08T10:00:00Z";
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/auth/session")) {
      if (revoked) await delayed;
      return route.fulfill({ json: { meta: { authenticated: !revoked } } });
    }
    if (path.endsWith("/authorized/snapshot"))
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
    if (path.endsWith("/dashboard/indicators"))
      return route.fulfill({
        json: { data: [], meta: { next_cursor: null, version: 0 } },
      });
    if (path.endsWith("/authorized/market/" + series))
      return route.fulfill({
        json: {
          data: [
            {
              event_key: "synthetic-private",
              revision: 1,
              value: "987.65",
              quality: "valid",
              source_event_at: now,
              received_at: now,
              available_at: now,
            },
          ],
          meta: {
            series_id: series,
            source_id: "yfinance",
            unit: "index",
            as_of: now,
            permission: "approved_personal_education",
            request_id: "offline-browser",
            next_cursor: null,
            snapshot_version: "1",
            range_start: null,
            range_end: null,
            quality_filter: null,
            time_basis: "source_event_at",
            scanned_count: 1,
          },
        },
      });
    return route.fulfill({ status: 404, json: {} });
  });
  try {
    await page.goto("/market/" + series);
    await expect(page.getByText("MARKET / CONNECTED")).toBeVisible();
    await expect(page.getByText("987.65 index", { exact: true })).toBeVisible();
    revoked = true;
    await page.evaluate(() =>
      window.dispatchEvent(new Event("fixture-authority-revoke")),
    );
    await expect(page.getByText("987.65 index", { exact: true })).toHaveCount(
      0,
    );
    await expect(page.getByText("MARKET / CONNECTED")).toHaveCount(0);
    await expect(
      page.getByText(
        "시세 내역은 인증 및 해당 계정의 열람 권한이 확인된 경우에만 조회합니다.",
      ),
    ).toBeVisible();
  } finally {
    release();
  }
});
