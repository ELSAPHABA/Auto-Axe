import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import type { AuthorizedSnapshot, IndicatorView, SnapshotPoint } from "./api";
import {
  IndicatorCard,
  ProductRatioPanel,
  RatioBar,
  RatioPanel,
} from "./dashboard";
import { useUi, type RatioKind } from "./store";

const STAMP = "2026-01-01T00:00:00Z";
const SNAPSHOT_KEY = ["authorized", "snapshot", "market_read"];
const SESSION_KEY = ["auth", "session"];

function point(
  symbol: string,
  kind: RatioKind,
  value: string | null,
  quality = "valid",
): SnapshotPoint {
  return {
    series_id: `BINANCE_${kind.toUpperCase()}_${symbol}`,
    source_id: "binance_futures",
    unit: "ratio",
    value,
    quality,
    version: 1,
    source_event_at: STAMP,
    received_at: STAMP,
    collector_status: "healthy",
    collector_checked_at: STAMP,
  };
}

function snapshot(
  data: SnapshotPoint[],
  oil_selected?: Record<string, string | null>,
): AuthorizedSnapshot {
  return {
    data,
    meta: {
      request_id: "test",
      schema_version: 1,
      mode: "market_read",
      as_of: STAMP,
      versions: Object.fromEntries(
        data.map((row) => [row.series_id, row.version]),
      ),
      oil_selected,
    },
  };
}

function card(
  id: string,
  label: string,
  source_id = "binance_futures",
): IndicatorView {
  return {
    indicator_id: id,
    label,
    category: "market",
    source_id,
    unit: "USD",
    cadence: "trade",
    source_note: "",
    value: null,
    quality: "permission_required",
    permission: "unverified",
    source_event_at: null,
    observed_at: null,
    available_at: null,
  };
}

function setup(ui: React.ReactNode, data: AuthorizedSnapshot) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  const fetch = vi.fn().mockRejectedValue(new Error("unexpected network"));
  vi.stubGlobal("fetch", fetch);
  client.setQueryData(SESSION_KEY, true);
  client.setQueryData(SNAPSHOT_KEY, data);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
  return { client, fetch };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  useUi.setState({ showRatios: false, ratioKind: "global_accounts" });
});

test.each([
  ["0", "0.0", "100.0"],
  ["1", "50.0", "50.0"],
  ["3.1322314", "75.8", "24.2"],
])(
  "verified ratio %s preserves rounded complementary percentages",
  (value, left, right) => {
    const { container } = render(
      <RatioBar
        symbol="BTCUSDT"
        kind="global_accounts"
        snapshot={snapshot([point("BTCUSDT", "global_accounts", value!)])}
      />,
    );
    expect(screen.getByText(`LONG ${left}%`)).toBeVisible();
    expect(screen.getByText(`SHORT ${right}%`)).toBeVisible();
    expect(container.querySelector(".ratio-fill")).toBeInTheDocument();
    expect(screen.getByText(/KST/)).toHaveAttribute("title", STAMP);
  },
);

test.each(["stale", "unknown", "no_data"])(
  "%s remains neutral, never 50/50",
  (quality) => {
    const { container } = render(
      <RatioBar
        symbol="BTCUSDT"
        kind="global_accounts"
        snapshot={snapshot([point("BTCUSDT", "global_accounts", "1", quality)])}
      />,
    );
    expect(
      screen.getByText(`확인된 비율 없음 · ${quality}`, { exact: false }),
    ).toBeVisible();
    expect(screen.getByText("LONG —")).toBeVisible();
    expect(container.querySelector(".ratio-fill")).not.toBeInTheDocument();
  },
);

test("global card expansion selects only matching product and kind, no fallback blending", async () => {
  const btc = card("BITCOIN_BINANCE_SPOT", "BTC", "binance_spot");
  const gold = card("GOLD_BINANCE_PERP", "Gold");
  const oil = card("WTI_BINANCE_PERP", "Oil");
  const unsupported = card("VIX", "VIX", "yfinance");
  const { client, fetch } = setup(
    <>
      <RatioPanel />
      {[btc, gold, oil, unsupported].map((row) => (
        <IndicatorCard key={row.indicator_id} row={row} expandRatio />
      ))}
    </>,
    snapshot(
      [
        point("BTCUSDT", "global_accounts", "1"),
        point("BTCUSDT", "taker_volume", "0"),
        point("XAUUSDT", "global_accounts", "3.1322314"),
        point("CLUSDT", "global_accounts", "1"),
      ],
      { WTI_BINANCE_PERP: "WTI_YAHOO_FUTURES_HISTORY" },
    ),
  );
  const toggle = screen.getByRole("switch", { name: "글로벌 비율" });
  expect(toggle).toHaveAttribute("aria-checked", "false");
  expect(screen.queryByText("LONG 50.0%")).not.toBeInTheDocument();
  fireEvent.click(toggle);
  const btcCard = screen.getByRole("article", { name: "BTC" });
  expect(within(btcCard).getByText("LONG 50.0%")).toBeVisible();
  expect(within(btcCard).getByText(/BTCUSDT Futures/)).toBeVisible();
  expect(
    within(screen.getByRole("article", { name: "Gold" })).getByText(
      "LONG 75.8%",
    ),
  ).toBeVisible();
  const oilCard = screen.getByRole("article", { name: /WTI.*Yahoo/ });
  expect(within(oilCard).getByText(/다른 공급원 비율 미연결/)).toBeVisible();
  expect(within(oilCard).queryByText(/CLUSDT Futures/)).not.toBeInTheDocument();
  expect(
    within(screen.getByRole("article", { name: "VIX" })).getByText(
      "미지원 종목",
    ),
  ).toBeVisible();
  fireEvent.change(screen.getByRole("combobox", { name: "롱숏 집계 기준" }), {
    target: { value: "taker_volume" },
  });
  expect(within(btcCard).getByText("BUY 0.0%")).toBeVisible();
  expect(within(btcCard).getByText("SELL 100.0%")).toBeVisible();
  expect(within(btcCard).queryByText("LONG 50.0%")).not.toBeInTheDocument();
  await act(async () => {
    client.setQueryData(SESSION_KEY, false);
  });
  await waitFor(() => expect(within(btcCard).getByText("BUY —")).toBeVisible());
  expect(within(btcCard).queryByText("BUY 0.0%")).not.toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
  fireEvent.click(toggle);
  expect(within(btcCard).queryByText("BUY —")).not.toBeInTheDocument();
});

test("detail defaults OFF independently and shows three denominators plus separate taker for one symbol", async () => {
  useUi.setState({ showRatios: true, ratioKind: "taker_volume" });
  const { client } = setup(
    <ProductRatioPanel instrumentId="GOLD_BINANCE_PERP" />,
    snapshot([
      point("XAUUSDT", "global_accounts", "1"),
      point("XAUUSDT", "top_accounts", "0"),
      point("XAUUSDT", "top_positions", "3.1322314"),
      point("XAUUSDT", "taker_volume", "1"),
      point("BTCUSDT", "global_accounts", "1"),
    ]),
  );
  const toggle = screen.getByRole("switch", { name: "상세 비율" });
  expect(toggle).toHaveAttribute("aria-checked", "false");
  fireEvent.click(toggle);
  expect(screen.getByText("LONG 50.0%")).toBeVisible();
  expect(screen.getByText("LONG 0.0%")).toBeVisible();
  expect(screen.getByText("LONG 75.8%")).toBeVisible();
  expect(screen.getByText("BUY 50.0%")).toBeVisible();
  expect(screen.queryByText(/BTCUSDT/)).not.toBeInTheDocument();
  expect(useUi.getState().showRatios).toBe(true);
  act(() => useUi.setState({ showRatios: false }));
  expect(screen.getByText("BUY 50.0%")).toBeVisible();
  // A failed authorized snapshot must hide even previously cached ratios.
  await act(async () => {
    await client
      .fetchQuery({
        queryKey: SNAPSHOT_KEY,
        staleTime: 0,
        queryFn: async () => {
          throw new Error("403");
        },
      })
      .catch(() => undefined);
  });
  await waitFor(() => expect(screen.getByText("BUY —")).toBeVisible());
  expect(screen.queryByText("LONG 75.8%")).not.toBeInTheDocument();
});
