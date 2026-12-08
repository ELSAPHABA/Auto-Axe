import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ApprovedChart, OfficialHistory } from "./approved-chart";
import type { ApprovedMarketPage, OfficialEventsPage } from "./api";
import { withinHistoryRange } from "./dashboard";

const { setOption } = vi.hoisted(() => ({ setOption: vi.fn() }));
vi.mock("echarts/core", () => ({
  use: vi.fn(),
  init: () => ({ setOption, resize: vi.fn(), dispose: vi.fn() }),
}));

type Point = ApprovedMarketPage["data"][number];
const stamp = "2026-12-07T15:30:00Z";
function point(
  event_key: string,
  received_at: string,
  overrides: Partial<Point> = {},
): Point {
  return {
    event_key,
    revision: 1,
    value: "123",
    quality: "valid",
    source_event_at: stamp,
    received_at,
    available_at: received_at,
    ...overrides,
  };
}
function page(series_id: string, data: Point[]): ApprovedMarketPage {
  return {
    data,
    meta: {
      series_id,
      source_id: "yfinance",
      unit: "USD",
      currency: "USD",
      permission: "approved_personal_education",
      request_id: "fixture",
      as_of: "2026-12-08T00:00:00Z",
    },
  };
}
beforeEach(() => {
  setOption.mockClear();
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(400);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

test("official history never combines source, unit or policy rate role", () => {
  type Event = OfficialEventsPage["data"][number];
  const base: Event = {
    event_key: "US_CPI:2026-10",
    source_id: "bls",
    revision: 1,
    actual: "100",
    forecast: null,
    previous: null,
    unit: "index",
    scheduled_at: null,
    released_at: null,
    first_seen_at: stamp,
    available_at: stamp,
    source_url: "https://www.bls.gov/",
    metric_id: "US_CPI",
    reference_period: "2026-10",
    link_status: "unmatched",
  };
  render(
    <OfficialHistory
      page={{
        meta: { request_id: "fixture", as_of: stamp, available_count: 6 },
        data: [
          base,
          { ...base, revision: 2, actual: "101" },
          {
            ...base,
            event_key: "US_CPI:2026-11",
            reference_period: "2026-11",
            actual: "102",
          },
          { ...base, source_id: "other", actual: "999" },
          { ...base, unit: "percent", actual: "3" },
          {
            ...base,
            event_key: "schedule",
            actual: null,
            calendar: {
              title: "Schedule",
              date_only: "2026-12-07",
              status: "confirmed",
            },
          },
        ],
      }}
    />,
  );
  expect(setOption).toHaveBeenLastCalledWith(
    expect.objectContaining({
      xAxis: expect.objectContaining({ data: ["2026-10", "2026-11"] }),
      series: [expect.objectContaining({ data: [101, 102] })],
    }),
  );
  fireEvent.change(screen.getByLabelText("경제·정책 지표 그래프"), {
    target: { value: "other · US_CPI · index · " },
  });
  expect(setOption).toHaveBeenLastCalledWith(
    expect.objectContaining({
      series: [expect.objectContaining({ data: [999] })],
    }),
  );
});

test("history period uses source time or local sampling time without inventing timestamps", () => {
  const rows = [
    point("recent", stamp),
    point("unknown", stamp, { source_event_at: null }),
    point("old", stamp, { source_event_at: "2026-10-01T00:00:00Z" }),
  ];
  const history = page("VIX_YAHOO_WS", rows);
  expect(
    withinHistoryRange(history, "30").data.map((r) => r.event_key),
  ).toEqual(["recent"]);
  expect(withinHistoryRange(history, "all")).toBe(history);
  expect(
    withinHistoryRange(page("US_STOCK_DAILY_CUM_VOLUME_1S_NVDA", rows), "30")
      .data,
  ).toEqual(rows);
});

test("local cumulative volume uses distinct sample times; reset and stale are gaps", () => {
  const a = "2026-12-07T15:30:01Z";
  const b = "2026-12-07T15:30:02Z";
  const c = "2026-12-07T15:30:03Z";
  const d = "2026-12-07T15:30:04Z";
  render(
    <ApprovedChart
      page={page("US_STOCK_DAILY_CUM_VOLUME_1S_NVDA", [
        point("d", d, { quality: "stale" }),
        point("c", c, { quality: "unknown", source_event_at: null }),
        point("b", b, { quality: "no_update" }),
        point("a", a),
      ])}
    />,
  );
  expect(
    screen.getByRole("img", { name: "로컬 샘플 시각 기준 누적 거래량" }),
  ).toBeVisible();
  expect(setOption).toHaveBeenCalledWith(
    expect.objectContaining({
      xAxis: expect.objectContaining({ type: "time" }),
      series: [
        expect.objectContaining({
          data: [
            [Date.parse(a), 123],
            [Date.parse(b), 123],
            [Date.parse(c), null],
            [Date.parse(d), null],
          ],
          connectNulls: false,
        }),
      ],
    }),
  );
});

test("regular-session quote chart preserves an invalidation as a gap", () => {
  const later = "2026-12-07T15:30:01Z";
  render(
    <ApprovedChart
      page={page("NVDA_REGULAR_PRICE", [
        point(later, later, {
          source_event_at: later,
          value: null,
          quality: "unknown",
        }),
        point(stamp, stamp),
      ])}
    />,
  );
  expect(setOption).toHaveBeenCalledWith(
    expect.objectContaining({
      xAxis: expect.objectContaining({ type: "time" }),
      series: [
        expect.objectContaining({
          data: [
            [Date.parse(stamp), 123],
            [Date.parse(later), null],
          ],
          connectNulls: false,
        }),
      ],
    }),
  );
});

test("an invalidated latest daily row cannot revive an older technical snapshot", () => {
  const bar = {
    session_date: "2026-12-04",
    open: "100",
    high: "105",
    low: "99",
    close: "104",
    volume: "1234",
    features: { SMA_5: "102" },
  };
  const prior = point("2026-12-04", stamp, {
    bar,
    source_event_at: null,
    quality: "unknown",
  });
  const rejected = point("2026-12-07", stamp, {
    bar: null,
    value: null,
    source_event_at: null,
    quality: "unknown",
    revision: 2,
  });
  const { rerender } = render(
    <ApprovedChart page={page("NVDA_DAILY_OHLCV", [prior])} />,
  );
  expect(screen.getByText("SMA_5", { selector: "dt" })).toBeVisible();
  expect(setOption).toHaveBeenCalledWith(
    expect.objectContaining({
      series: [
        expect.objectContaining({ data: [[100, 104, 99, 105]] }),
        expect.objectContaining({ data: [1234] }),
      ],
    }),
  );
  rerender(
    <ApprovedChart page={page("NVDA_DAILY_OHLCV", [rejected, prior])} />,
  );
  expect(
    screen.queryByText("SMA_5", { selector: "dt" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText("최신 세션 기술지표를 확인할 수 없습니다."),
  ).toBeVisible();
  rerender(<ApprovedChart page={page("NVDA_DAILY_OHLCV", [rejected])} />);
  expect(screen.getByText("확정된 조정 일봉이 없습니다.")).toBeVisible();
});

test("stored overlays and close line retain invalidated daily session as a gap", () => {
  const rows = [
    point("2026-12-07", stamp, {
      bar: {
        session_date: "2026-12-07",
        open: "105",
        high: "110",
        low: "104",
        close: "108",
        volume: "1200",
        features: { SMA_5: "104", EMA_12: null },
      },
    }),
    point("2026-12-04", stamp, { bar: null, value: null, quality: "unknown" }),
    point("2026-12-03", stamp, {
      bar: {
        session_date: "2026-12-03",
        open: "100",
        high: "103",
        low: "99",
        close: "102",
        volume: "1000",
        features: { SMA_5: "101" },
      },
    }),
  ];
  render(<ApprovedChart page={page("NVDA_DAILY_OHLCV", rows)} />);
  fireEvent.click(screen.getByText("기술지표 오버레이 (저장된 확정봉 기준)"));
  expect(screen.getByRole("button", { name: "EMA_12" })).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: /^SMA_5$/ }));
  fireEvent.click(screen.getByRole("button", { name: "종가선" }));
  expect(setOption).toHaveBeenLastCalledWith(
    expect.objectContaining({
      series: [
        expect.objectContaining({
          data: [102, null, 108],
          connectNulls: false,
        }),
        expect.objectContaining({ data: [1000, null, 1200] }),
        expect.objectContaining({
          name: "SMA_5",
          data: [101, null, 104],
          connectNulls: false,
        }),
      ],
    }),
  );
});

test("generic historical observations separate delayed data from confirmed line", () => {
  const a = "2026-12-07T15:30:00Z";
  const b = "2026-12-07T15:31:00Z";
  const c = "2026-12-07T15:45:00Z";
  render(
    <ApprovedChart
      page={page("VIX_YAHOO_WS", [
        point("a", a, { source_event_at: a }),
        point("b", b, { source_event_at: b, value: null, quality: "no_data" }),
        point("c", c, { source_event_at: c, value: "22", quality: "stale" }),
      ])}
    />,
  );
  expect(screen.getByText(/지연·미확인 참고값/)).toBeVisible();
  expect(setOption).toHaveBeenLastCalledWith(
    expect.objectContaining({
      series: [
        expect.objectContaining({
          data: [
            [Date.parse(a), 123],
            [Date.parse(b), null],
            [Date.parse(c), null],
          ],
          connectNulls: false,
        }),
        expect.objectContaining({
          type: "scatter",
          data: [[Date.parse(c), 22]],
        }),
      ],
    }),
  );
});
