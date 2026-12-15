import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  render,
  screen,
  fireEvent,
  within,
} from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { useUi } from "./store";

// JSDOM tests the chart fallbacks, not chart bundle loading time. Load the
// actual lazy modules once before timing individual dashboard interactions.
await Promise.all([import("./cnn-panel"), import("./fixture-chart")]);

let queryClient: QueryClient | undefined;

const fake = [
  {
    indicator_id: "PENTAGON_PIZZA_PIZZINT",
    label: "DOUGHCON",
    category: "sentiment",
    source_id: "pizzint",
    unit: "level",
    cadence: "5m",
    source_note: "참고용",
    value: null,
    quality: "permission_required",
    source_event_at: null,
    observed_at: null,
    available_at: null,
    permission: "unverified",
  },
  {
    indicator_id: "FIXTURE_PRICE",
    label: "합성 가격",
    category: "market",
    source_id: "fixture",
    unit: "USD",
    cadence: "trade",
    source_note: "검증용",
    value: "123.45",
    quality: "synthetic_fixture",
    source_event_at: null,
    observed_at: null,
    available_at: null,
    permission: "fixture_only",
  },
  {
    indicator_id: "BITCOIN_BINANCE_SPOT",
    label: "BTCUSDT",
    category: "market",
    source_id: "binance_spot",
    unit: "USDT/BTC",
    cadence: "trade",
    source_note: "권한 필요",
    value: null,
    quality: "permission_required",
    source_event_at: null,
    observed_at: null,
    available_at: null,
    permission: "unverified",
  },
  {
    indicator_id: "BINANCE_GLOBAL_ACCOUNTS_BTCUSDT",
    label: "롱숏 전체 계정",
    category: "market",
    source_id: "binance_futures",
    unit: "ratio",
    cadence: "5m",
    source_note: "5분",
    value: null,
    quality: "permission_required",
    source_event_at: null,
    observed_at: null,
    available_at: null,
    permission: "unverified",
  },
];

function setup(
  failure = false,
  authorized = false,
  seibroTrading?: boolean,
  oilHistory: boolean | "legacy" = false,
  mexc = false,
  qqq = false,
  paginated = false,
  initialPath = "/",
) {
  const oilSeries =
    oilHistory === "legacy"
      ? "WTI_YAHOO_FUTURES_WS"
      : "WTI_YAHOO_FUTURES_HISTORY";
  const qqqRows = qqq
    ? [
        {
          ...fake[2],
          indicator_id: "NASDAQ100_BINANCE_QQQ_PERP_USDT",
          label: "Binance QQQ ETF 연동 영구선물 (REST)",
          source_id: "binance_futures",
          unit: "USDT/QQQ",
          cadence: "5m",
        },
      ]
    : [];
  const mexcRows = mexc
    ? [
        {
          ...fake[2],
          indicator_id: "NASDAQ100_MEXC_PERP_USDT",
          label: "MEXC Nasdaq 연동 영구선물 (REST)",
          source_id: "mexc",
          unit: "USDT/contract",
          cadence: "5m",
        },
        {
          ...fake[2],
          indicator_id: "NASDAQ100_MEXC_PERP_USDT_WS",
          label: "MEXC Nasdaq 연동 영구선물 (Protobuf)",
          source_id: "mexc",
          unit: "USDT/contract",
          cadence: "ticker",
        },
      ]
    : [];
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) =>
      failure
        ? Promise.reject(new Error("network down"))
        : Promise.resolve({
            ok: true,
            json: async () =>
              String(url).includes("dashboard/authorized/snapshot")
                ? {
                    data: [
                      {
                        series_id: "BITCOIN_BINANCE_SPOT",
                        source_id: "binance_spot",
                        unit: "USDT/BTC",
                        value: "98765",
                        quality: "valid",
                        version: 1,
                        source_event_at: "2026-11-27T02:00:00Z",
                        received_at: "2026-11-27T02:00:00Z",
                        collector_status: "healthy",
                        collector_checked_at: null,
                      },
                      {
                        series_id: "BINANCE_GLOBAL_ACCOUNTS_BTCUSDT",
                        source_id: "binance_futures",
                        unit: "ratio",
                        value: "1.5",
                        quality: "valid",
                        version: 2,
                        source_event_at: "2026-11-27T02:00:00Z",
                        received_at: "2026-11-27T02:00:00Z",
                        collector_status: "healthy",
                        collector_checked_at: null,
                      },
                      ...(oilHistory
                        ? [
                            {
                              series_id: oilSeries,
                              source_id: "yfinance",
                              unit: "USD/bbl",
                              value: "83.15",
                              quality: "stale",
                              version: 1,
                              source_event_at: "2026-12-04T21:59:58Z",
                              received_at: "2026-12-05T12:00:00Z",
                              collector_status: "session_closed",
                              collector_checked_at: "2026-12-05T12:00:00Z",
                            },
                          ]
                        : []),
                      ...mexcRows.map((row, index) => ({
                        series_id: row.indicator_id,
                        source_id: row.source_id,
                        unit: row.unit,
                        value: index === 0 ? "26859" : "26862",
                        quality: "unknown",
                        version: 1,
                        source_event_at: "2026-12-05T18:52:49Z",
                        received_at: "2026-12-05T18:52:50Z",
                        collector_status: "unknown",
                        collector_checked_at: "2026-12-05T18:52:50Z",
                      })),
                      ...qqqRows.map((row) => ({
                        series_id: row.indicator_id,
                        source_id: row.source_id,
                        unit: row.unit,
                        value: "651.97",
                        quality: "unknown",
                        version: 1,
                        source_event_at: "2026-12-06T05:12:32.795Z",
                        received_at: "2026-12-06T05:12:40.356Z",
                        collector_status: "unknown",
                        collector_checked_at: "2026-12-06T05:12:40.356Z",
                      })),
                    ],
                    meta: {
                      mode: "market_read",
                      versions: {
                        BITCOIN_BINANCE_SPOT: 1,
                        BINANCE_GLOBAL_ACCOUNTS_BTCUSDT: 2,
                      },
                      as_of: "2026-11-27T02:00:00Z",
                      request_id: "test",
                      schema_version: 1,
                      ...(oilHistory
                        ? {
                            oil_selected: {
                              WTI_BINANCE_PERP: oilSeries,
                            },
                          }
                        : {}),
                    },
                  }
                : String(url).includes("dashboard/authorized/seibro")
                  ? {
                      data:
                        seibroTrading === undefined
                          ? null
                          : {
                              snapshot_id: "fixture",
                              country_code: "US",
                              period_code: "1",
                              rank_basis: "4",
                              period_start: "2026-11-20",
                              period_end: "2026-11-27",
                              as_of_date_kst: "2026-11-27",
                              revision: 1,
                              row_count: 1,
                              currency: "USD",
                              quality: "adapter_validated",
                              automated_trading_allowed: seibroTrading,
                              capture_mode: "browser_capture",
                              amount_coverage: "complete",
                              rows: [
                                {
                                  rank: 1,
                                  isin: "US0000000001",
                                  security_name: "합성 SEIBro 종목",
                                  buy_settlement_usd: "100",
                                  sell_settlement_usd: "40",
                                  net_buy_settlement_usd: "60",
                                  gross_settlement_usd: "140",
                                },
                              ],
                            },
                      meta: { source_id: "seibro" },
                    }
                  : String(url).includes("dashboard/corporate-guidance")
                    ? {
                        data: [
                          {
                            cik: "0001045810",
                            accession: "0001045810-24-000113",
                            source_id: "sec_edgar",
                            fiscal_period: "FY2027Q2",
                            metric: "gross_margin",
                            basis: "ADJUSTED",
                            low: "72",
                            high: "73",
                            unit: "percent",
                            issued_at: null,
                            sec_accepted_at: "2024-05-22T20:00:00Z",
                            capture_id: "fixture-capture",
                            document_sha256: "a".repeat(64),
                            first_seen_at: "2026-11-27T02:00:00Z",
                            available_at: "2026-11-27T02:00:00Z",
                            source_url:
                              "https://www.sec.gov/Archives/edgar/data/1045810/000104581024000113/exhibit.htm",
                          },
                          {
                            cik: "0001045810",
                            accession: null,
                            source_id: "nvda_ir",
                            document_ref: "b".repeat(64),
                            fiscal_period: "FY2027Q2",
                            metric: "revenue",
                            basis: "GAAP",
                            low: "10",
                            high: "20",
                            unit: "USD",
                            issued_at: "2026-11-26T20:00:00Z",
                            sec_accepted_at: null,
                            capture_id: "fixture-ir-capture",
                            document_sha256: "c".repeat(64),
                            first_seen_at: "2026-11-27T02:00:00Z",
                            available_at: "2026-11-27T02:00:00Z",
                            source_url:
                              "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-third-quarter-fiscal-2026",
                          },
                        ],
                      }
                    : String(url).includes(
                          "dashboard/binance-options-expirations",
                        )
                      ? {
                          snapshot: {
                            snapshot_id: "fixture-options",
                            server_at: "2026-11-27T02:00:00Z",
                            captured_at: "2026-11-27T02:00:01Z",
                            available_at: "2026-11-27T02:00:02Z",
                            raw_sha256: "d".repeat(64),
                            content_hash: "e".repeat(64),
                            contract_count: 1,
                          },
                          data: [
                            {
                              symbol: "BTC-FIXTURE-C",
                              underlying: "BTCUSDT",
                              strike_price: "100",
                              quote_asset: "USDT",
                              side: "CALL",
                              status: "TRADING",
                              expiry_at: "2026-12-25T08:00:00Z",
                              calendar_days_to_expiry: 28,
                            },
                          ],
                          meta: {
                            source_id: "binance_options",
                            total: 1,
                            offset: 0,
                            limit: 50,
                            as_of: "2026-11-27T02:00:03Z",
                            request_id: "fixture",
                          },
                        }
                      : String(url).includes("dashboard/expiry-calendar")
                        ? {
                            projection: {
                              nominal_date: "2027-06-18",
                              estimated_date: "2027-06-17",
                              calendar_days: 1,
                              equity_session_days: 1,
                              calendar_version: "fixture",
                              rule_version:
                                "us_equity_quarterly_previous_session_v1",
                            },
                            evidence: [],
                            sessions: [
                              {
                                session_date: null,
                                event_type: "PENDING_VERIFICATION",
                                family_status: {
                                  EQUITY_OPTION: "UNKNOWN",
                                  INDEX_OPTION: "UNKNOWN",
                                  INDEX_FUTURE: "UNKNOWN",
                                  SINGLE_STOCK_FUTURE: "UNKNOWN",
                                },
                                conflicted: false,
                                calendar_days_to_session: null,
                                trading_days_to_session: null,
                              },
                            ],
                          }
                        : String(url).includes("dashboard/official-events")
                          ? {
                              data: [
                                {
                                  event_key: "US_CPI:2026-10",
                                  source_id: "bls",
                                  revision: 2,
                                  actual: "321.75",
                                  forecast: null,
                                  previous: null,
                                  unit: "index",
                                  scheduled_at: null,
                                  released_at: null,
                                  first_seen_at: "2026-11-27T02:00:00Z",
                                  available_at: "2026-11-27T02:00:00Z",
                                  source_url: "https://www.bls.gov/developers/",
                                },
                                {
                                  event_key: "FED_TARGET_LOWER:2026-11-26",
                                  source_id: "fred",
                                  revision: 1,
                                  actual: "3.5",
                                  forecast: null,
                                  previous: null,
                                  unit: "percent",
                                  scheduled_at: null,
                                  released_at: null,
                                  first_seen_at: "2026-11-27T02:00:00Z",
                                  available_at: "2026-11-27T02:00:00Z",
                                  source_url:
                                    "https://fred.stlouisfed.org/series/DFEDTARL",
                                  fred_realtime_start: "2026-11-27",
                                  fred_realtime_end: "2026-11-27",
                                  rate_kind: "target_lower",
                                  rate_date_role: "observation_date",
                                  rate_reference_date: "2026-11-26",
                                  rate_effective_date: null,
                                },
                                {
                                  event_key:
                                    "FED_DECISION_TARGET_LOWER:2026-11-26",
                                  source_id: "fed",
                                  revision: 1,
                                  actual: "3.25",
                                  forecast: null,
                                  previous: null,
                                  unit: "percent",
                                  scheduled_at: null,
                                  released_at: null,
                                  first_seen_at: "2026-11-27T02:00:00Z",
                                  available_at: "2026-11-27T02:01:00Z",
                                  source_url:
                                    "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261126a.htm",
                                  rate_kind: "target_lower",
                                  rate_date_role: "decision_date",
                                  rate_reference_date: "2026-11-26",
                                  rate_effective_date: null,
                                  policy_review_id: "fixture-reviewed-decision",
                                  policy_document_sha256: "a".repeat(64),
                                },
                              ],
                              meta: {
                                request_id: "test",
                                as_of: "2026-11-27T02:01:00Z",
                                source_scope: null,
                                available_count: 3,
                              },
                            }
                          : String(url).includes(
                                "/dashboard/authorized/market/PENTAGON_PIZZA_PIZZINT",
                              )
                            ? {
                                data: [
                                  {
                                    value: "5",
                                    source_event_at: "2026-11-27T04:00:00Z",
                                  },
                                ],
                                meta: {
                                  unit: "level",
                                  collector_status: "healthy",
                                  collector_checked_at: "2026-11-27T04:01:00Z",
                                  as_of: "2026-11-27T04:01:10Z",
                                },
                              }
                            : String(url).includes("/auth/session")
                              ? { meta: { authenticated: authorized } }
                              : String(url).includes("dashboard/indicators")
                                ? {
                                    data: paginated
                                      ? String(url).includes(
                                          "category=sentiment",
                                        )
                                        ? [fake[0]]
                                        : String(url).includes("cursor=")
                                          ? [fake[0]]
                                          : fake.slice(1)
                                      : oilHistory
                                        ? [
                                            ...fake,
                                            ...mexcRows,
                                            ...qqqRows,
                                            {
                                              ...fake[2],
                                              indicator_id: "WTI_BINANCE_PERP",
                                              label: "WTI Binance",
                                              source_id: "binance_futures",
                                              unit: "USDT/bbl",
                                            },
                                          ]
                                        : [...fake, ...mexcRows, ...qqqRows],
                                    meta: {
                                      next_cursor:
                                        paginated &&
                                        !String(url).includes("category=") &&
                                        !String(url).includes("cursor=")
                                          ? fake[3]!.indicator_id
                                          : null,
                                      environment: "fixture",
                                      schema_version: 1,
                                      as_of: "2026-11-27T00:00:00Z",
                                      version: 0,
                                      request_id: "test",
                                      live_enabled: false,
                                      external_mcp_enabled: false,
                                    },
                                  }
                                : {
                                    data: {
                                      status: "ok",
                                      environment: "fixture",
                                      live_enabled: false,
                                      external_mcp_enabled: false,
                                    },
                                    meta: { request_id: "test" },
                                  },
          }),
    ),
  );
  queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialPath]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  queryClient?.clear();
  queryClient = undefined;
  vi.unstubAllGlobals();
  useUi.setState({
    favoriteIndicatorIds: [],
    showRatios: false,
    ratioKind: "global_accounts",
  });
});

test("Phase 2 home marks synthetic and missing sources accurately", async () => {
  setup();
  expect(screen.getByText("영리적 목적의 사용을 금지합니다")).toBeVisible();
  expect(
    screen.queryByText(/개인.교육용 모드|연구\/개발 환경 · 데이터 이용 권한/),
  ).not.toBeInTheDocument();
  expect(
    await screen.findByRole("heading", { name: "시장 대시보드" }),
  ).toBeVisible();
  expect(await screen.findByText("123.45")).toBeVisible();
  const pizza = screen.getByRole("article", { name: "DOUGHCON" });
  expect(within(pizza).queryByText("5")).not.toBeInTheDocument();
  expect(screen.getAllByText("수집 권한 미확인").length).toBeGreaterThan(0);
  expect(screen.getByText("자동 거래")).toBeVisible();
  expect(
    within(
      screen.getByRole("region", { name: "기업 실적 가이던스" }),
    ).queryByText("ADJUSTED"),
  ).not.toBeInTheDocument();
  const box = screen.getByRole("region", { name: "롱숏 비율" });
  fireEvent.click(within(box).getByRole("switch", { name: "글로벌 비율" }));
  expect(within(box).getByText("확인된 비율 없음")).toBeVisible();
  fireEvent.change(
    within(box).getByRole("combobox", { name: "롱숏 집계 기준" }),
    { target: { value: "taker_volume" } },
  );
  expect(within(box).getByText(/보유 포지션 비율이 아닙니다/)).toBeVisible();
});

test("fixture dashboard backend failure never displays a live price", async () => {
  setup(true);
  expect(await screen.findByText(/지표를 불러오지 못했습니다/)).toBeVisible();
  expect(screen.queryByText("123.45")).not.toBeInTheDocument();
});

test("oil History fallback is visibly separate from the Binance perpetual", async () => {
  setup(false, true, undefined, true);
  const card = await screen.findByRole("article", {
    name: "WTI (Yahoo 선물 History fallback)",
  });
  expect(within(card).getByText("83.15")).toBeVisible();
  expect(within(card).getByText("USD/bbl")).toBeVisible();
  expect(within(card).getByText("저장 관측 · stale")).toBeVisible();
  expect(
    within(card).getByText(/시장 휴장.*정산가\/계약월 미검증/),
  ).toBeVisible();
  expect(within(card).getByText(/2026-12-04T21:59:58Z/)).toBeVisible();
});

test("retired Yahoo oil WS selection never displays an active quote", async () => {
  setup(false, true, undefined, "legacy");
  const card = await screen.findByRole("article", { name: "WTI Binance" });
  expect(await within(card).findByText("unavailable")).toBeVisible();
  expect(within(card).queryByText("83.15")).not.toBeInTheDocument();
  expect(within(card).getByText("활성 원유 공급원 없음")).toBeVisible();
});

test("MEXC REST and Protobuf are separate authorized watchlist quotes", async () => {
  setup(false, true, undefined, false, true);
  const watchlist = within(screen.getByRole("region", { name: "롱숏 비율" }));
  for (const [label, price, id] of [
    ["REST", "26859", "NASDAQ100_MEXC_PERP_USDT"],
    ["Protobuf", "26862", "NASDAQ100_MEXC_PERP_USDT_WS"],
  ] as const) {
    const card = await watchlist.findByRole("article", {
      name: `MEXC Nasdaq 연동 영구선물 (${label})`,
    });
    expect(await within(card).findByText(price)).toBeVisible();
    expect(within(card).getByText("USDT/contract")).toBeVisible();
    expect(within(card).getByText("저장 관측 · unknown")).toBeVisible();
    expect(within(card).getByText(/2026-12-05T18:52:49Z/)).toBeVisible();
    expect(
      within(card).getByRole("link", { name: "원본·시계열 상세" }),
    ).toHaveAttribute("href", `/market/${id}`);
  }
});

test("Binance QQQ REST remains distinct from MEXC Nasdaq contracts", async () => {
  setup(false, true, undefined, false, true, true);
  const card = await screen.findByRole("article", {
    name: "Binance QQQ ETF 연동 영구선물 (REST)",
  });
  expect(await within(card).findByText("651.97")).toBeVisible();
  expect(within(card).getByText("USDT/QQQ")).toBeVisible();
  expect(within(card).getByText("저장 관측 · unknown")).toBeVisible();
  expect(within(card).getByText(/2026-12-06T05:12:32.795Z/)).toBeVisible();
  expect(
    within(card).getByRole("link", { name: "원본·시계열 상세" }),
  ).toHaveAttribute("href", "/market/NASDAQ100_BINANCE_QQQ_PERP_USDT");
  const mexc = await screen.findByRole("article", {
    name: "MEXC Nasdaq 연동 영구선물 (REST)",
  });
  expect(await within(mexc).findByText("26859")).toBeVisible();
  expect(within(mexc).getByText("USDT/contract")).toBeVisible();
});

test("only authorized, permission-gated official events appear separately", async () => {
  setup(false, true);
  expect(
    await screen.findByText("US_CPI:2026-10", {}, { timeout: 5000 }),
  ).toBeVisible();
  expect(screen.getByText("321.75 index")).toBeVisible();
  expect(screen.getByText(/FRED 조회 범위:.*발표 시각 아님/)).toBeVisible();
  expect(
    screen.getByText(/정책 목표 하단.*관측일:.*발효일:.*미확인/),
  ).toBeVisible();
  expect(
    screen.getByRole("columnheader", { name: "개정별 최초 관측 (UTC)" }),
  ).toBeVisible();
  const policyRow = screen.getByRole("row", {
    name: /FED_DECISION_TARGET_LOWER:2026-11-26/,
  });
  expect(within(policyRow).getByText(/결정일:.*발효일:.*미확인/)).toBeVisible();
  expect(within(policyRow).getByText("독립 정책 검수 기록")).toBeVisible();
  expect(
    within(policyRow).getByText("문서 SHA-256: aaaaaaaaaaaa…"),
  ).toBeVisible();
  expect(within(policyRow).getByText("2026-11-27T02:01:00Z")).toBeVisible();
  expect(
    screen.getByRole("columnheader", { name: "조회 가능 (UTC)" }),
  ).toBeVisible();
  expect(screen.getByText("합성 검증 값")).toBeVisible();
  expect(await screen.findByText("98765", {}, { timeout: 5000 })).toBeVisible();
  const ratios = screen.getByRole("region", { name: "롱숏 비율" });
  const toggle = within(ratios).getByRole("switch", { name: "글로벌 비율" });
  if (toggle.getAttribute("aria-checked") !== "true") fireEvent.click(toggle);
  fireEvent.change(
    within(ratios).getByRole("combobox", { name: "롱숏 집계 기준" }),
    { target: { value: "global_accounts" } },
  );
  const btc = within(ratios).getByRole("article", { name: "BTCUSDT" });
  expect(await within(btc).findByText("LONG 60.0%")).toBeVisible();
  expect(within(btc).getByText("SHORT 40.0%")).toBeVisible();
});

test("reviewed guidance, expiry uncertainty and SEIBro empty state stay separate", async () => {
  setup(false, true);
  await screen.findByRole("region", { name: "기업 실적 가이던스" });
  const guidance = screen.getByRole("region", { name: "기업 실적 가이던스" });
  expect(await within(guidance).findByText("ADJUSTED")).toBeVisible();
  expect(within(guidance).getByText("72 ~ 73 percent")).toBeVisible();
  expect(within(guidance).getByText("0001045810-24-000113")).toBeVisible();
  expect(within(guidance).getByText("기업 IR 발표 시각 아님")).toBeVisible();
  expect(within(guidance).getAllByText("수집 기록 연결")).toHaveLength(2);
  expect(within(guidance).getByText("IR bbbbbbbbbbbb")).toBeVisible();
  expect(
    within(guidance).getByRole("link", { name: "기업 IR 원문" }),
  ).toBeVisible();
  expect(within(guidance).getByText("2026-11-26T20:00:00Z")).toBeVisible();
  expect(
    within(guidance).getByRole("columnheader", { name: "검수 공개 (UTC)" }),
  ).toBeVisible();
  const expiry = screen.getByRole("region", { name: "파생상품 만기 일정" });
  expect(await within(expiry).findByText("PENDING_VERIFICATION")).toBeVisible();
  expect(
    within(expiry).getByText(/규칙 기반 예상 만기:.*2027-06-17/),
  ).toBeVisible();
  expect(within(expiry).getByText(/휴장일 보정/)).toBeVisible();
  expect(within(expiry).getByText("미확정")).toBeVisible();
  const options = screen.getByRole("region", {
    name: "Binance 옵션 계약 만기",
  });
  expect(await within(options).findByText("BTC-FIXTURE-C")).toBeVisible();
  expect(within(options).getByText("2026-12-25T08:00:00Z")).toBeVisible();
  expect(within(options).getByText(/미국 위칭 근거가 아님/)).toBeVisible();
  const seibro = screen.getByRole("region", { name: "해외주식 결제 TOP50" });
  expect(
    await within(seibro).findByText("검수된 결제 자료가 없습니다."),
  ).toBeVisible();
}, 10000);

test("DOUGHCON only shows an authenticated stored level and API timestamp", async () => {
  setup(false, true);
  const card = await screen.findByRole("article", { name: "DOUGHCON" });
  expect(await within(card).findByText("5")).toBeVisible();
  expect(within(card).getByText("최근 저장값 · 참고용")).toBeVisible();
  expect(within(card).getByText(/API 시각.*2026-11-27/)).toBeVisible();
});

test("home DOUGHCON is independent of the general catalog cursor", async () => {
  setup(false, true, undefined, false, false, false, true);
  const card = await screen.findByRole("article", { name: "DOUGHCON" });
  expect(await within(card).findByText("5")).toBeVisible();
  expect(
    screen.getByRole("button", { name: "지표 더 가져오기" }),
  ).toBeVisible();
  expect(screen.getAllByRole("article", { name: "DOUGHCON" })).toHaveLength(1);
});

test("catalog search includes the second page and keeps missing values unverified", async () => {
  // Route transitions are covered by the sorting/favorites test below.
  setup(false, false, undefined, false, false, false, true, "/indicators");
  const catalog = within(screen.getByRole("main"));
  expect(
    await catalog.findByRole("article", { name: "BTCUSDT" }),
  ).toBeVisible();
  expect(catalog.getByRole("button", { name: "더 보기" })).toBeVisible();
  const search = catalog.getByRole("searchbox", { name: "지표 검색" });
  fireEvent.change(search, { target: { value: "ｐｉｚｚｉｎｔ" } });
  const card = await catalog.findByRole("article", { name: "DOUGHCON" });
  expect(card).toBeVisible();
  expect(within(card).queryByText("5")).not.toBeInTheDocument();
  expect(
    catalog.queryByRole("article", { name: "BTCUSDT" }),
  ).not.toBeInTheDocument();
  expect(catalog.getByText("검색 결과 1개")).toBeVisible();
  expect(
    catalog.queryByRole("button", { name: "더 보기" }),
  ).not.toBeInTheDocument();
  fireEvent.change(search, { target: { value: "no-such-indicator" } });
  expect(catalog.getByText(/조건에 맞는 지표가 없습니다/)).toBeVisible();
});

test("catalog sorting and favorites work across pages and route changes", async () => {
  setup(false, false, undefined, false, false, false, true);
  fireEvent.click(screen.getByRole("link", { name: "전체 지표" }));
  const favorite = await screen.findByRole("button", {
    name: "BTCUSDT 즐겨찾기",
  });
  expect(favorite).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(favorite);
  expect(favorite).toHaveAttribute("aria-pressed", "true");
  fireEvent.change(screen.getByRole("combobox", { name: "정렬" }), {
    target: { value: "name-desc" },
  });
  const cards = await screen.findAllByRole("article");
  // Wait for all pages rather than the previous partial catalog.
  expect(await screen.findByText("검색 결과 4개")).toBeVisible();
  const names = screen
    .getAllByRole("article")
    .map((card) => card.getAttribute("aria-label")!);
  expect(names).toEqual(
    [...names].sort((a, b) =>
      new Intl.Collator("ko", {
        sensitivity: "base",
        numeric: true,
      }).compare(b, a),
    ),
  );
  expect(cards.length).toBeGreaterThan(0);
  fireEvent.click(screen.getByRole("button", { name: "즐겨찾기만" }));
  expect(screen.getByText("검색 결과 1개")).toBeVisible();
  expect(screen.getByRole("article", { name: "BTCUSDT" })).toBeVisible();
  expect(
    screen.queryByRole("article", { name: "DOUGHCON" }),
  ).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "시장 대시보드" }));
  fireEvent.click(screen.getByRole("link", { name: "전체 지표" }));
  const retained = await screen.findByRole("button", {
    name: "BTCUSDT 즐겨찾기",
  });
  expect(retained).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(retained);
  expect(retained).toHaveAttribute("aria-pressed", "false");
});

test.each([true, false])(
  "SEIBro shows actual trading eligibility (%s)",
  async (eligible) => {
    setup(false, true, eligible);
    const seibro = await screen.findByRole("region", {
      name: "해외주식 결제 TOP50",
    });
    expect(await within(seibro).findByText("합성 SEIBro 종목")).toBeVisible();
    expect(within(seibro).getByText(/Scrapling 자동 검증/)).toBeVisible();
    expect(
      within(seibro).getByText(
        eligible ? /자동매매 판단 활용 가능/ : /자동매매 판단 권한 미확인/,
      ),
    ).toBeVisible();
  },
);
