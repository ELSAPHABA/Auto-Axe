import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ApprovedChart } from "./approved-chart";
import type { ApprovedMarketPage } from "./api";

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
      xAxis: expect.objectContaining({ data: [a, b, c, d] }),
      series: [
        expect.objectContaining({
          data: [123, 123, null, null],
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
      xAxis: expect.objectContaining({ data: [stamp, later] }),
      series: [
        expect.objectContaining({ data: [123, null], connectNulls: false }),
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
  expect(screen.getByText("SMA_5")).toBeVisible();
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
  expect(screen.queryByText("SMA_5")).not.toBeInTheDocument();
  expect(
    screen.getByText("최신 세션 기술지표를 확인할 수 없습니다."),
  ).toBeVisible();
  rerender(<ApprovedChart page={page("NVDA_DAILY_OHLCV", [rejected])} />);
  expect(screen.getByText("확정된 조정 일봉이 없습니다.")).toBeVisible();
});
