import "@testing-library/jest-dom/vitest";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { getApprovedMarketSeries, getPagedMarketSeries } from "./api";
import { MarketDetailPage } from "./dashboard";

vi.mock("./approved-chart", () => ({
  ApprovedChart: () => <div>차트 fixture</div>,
}));

const asOf = "2026-12-08T10:00:00Z";
const nextAsOf = "2026-12-09T10:00:00Z";
const point = (value: string) => ({
  event_key: value,
  revision: 1,
  value,
  quality: "valid",
  source_event_at: asOf,
  received_at: asOf,
  available_at: asOf,
});
const page = (
  data: ReturnType<typeof point>[],
  overrides: Record<string, unknown> = {},
) => ({
  data,
  meta: {
    series_id: "VIX",
    source_id: "yfinance",
    unit: "index",
    currency: null,
    as_of: asOf,
    permission: "approved_personal_education",
    request_id: "test",
    next_cursor: null,
    snapshot_version: "9",
    range_start: null,
    range_end: null,
    quality_filter: null,
    time_basis: "source_event_at",
    scanned_count: data.length,
    ...overrides,
  },
});
const response = (data: unknown, status = 200) =>
  ({ ok: status === 200, status, json: async () => data }) as Response;
const isHistory = (url: string) => url.includes("/authorized/market/VIX");
function setup(
  handler: (url: URL, options?: RequestInit) => Response | Promise<Response>,
) {
  const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
    if (isHistory(url))
      return handler(new URL(url, "https://fixture.invalid"), options);
    if (url.includes("/auth/session"))
      return response({ meta: { authenticated: true } });
    return response({ data: [], meta: { next_cursor: null } });
  });
  vi.stubGlobal("fetch", fetcher);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  client.setQueryData(["auth", "session"], true);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/market/VIX"]}>
        <Routes>
          <Route path="/market/:instrumentId" element={<MarketDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { client, fetcher };
}
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("paged API keeps legacy URL and sends opaque cursor, range, quality and abort signal", async () => {
  const fetcher = vi.fn(async () =>
    response(
      page([], {
        quality_filter: "valid",
        range_start: "2026-11-08T10:00:00Z",
        range_end: asOf,
      }),
    ),
  );
  vi.stubGlobal("fetch", fetcher);
  await getApprovedMarketSeries("VIX", 1);
  expect(fetcher).toHaveBeenLastCalledWith(
    "/api/v1/dashboard/authorized/market/VIX?limit=1",
    { credentials: "same-origin", cache: "no-store" },
  );
  const signal = new AbortController().signal;
  await getPagedMarketSeries("VIX", {
    rangeDays: 30,
    quality: "valid",
    cursor: "opaque+/=",
    signal,
  });
  expect(fetcher).toHaveBeenLastCalledWith(
    "/api/v1/dashboard/authorized/market/VIX?limit=200&paged=true&range_days=30&quality=valid&cursor=opaque%2B%2F%3D",
    { credentials: "same-origin", cache: "no-store", signal },
  );
  await expect(getPagedMarketSeries("VIX", { rangeDays: 0 })).rejects.toThrow(
    "잘못된 조회 기간",
  );
});

test.each([
  ["null snapshot", { snapshot_version: null }],
  ["leading zero snapshot", { snapshot_version: "09" }],
  ["negative snapshot", { snapshot_version: "-1" }],
  ["noncanonical snapshot", { snapshot_version: "9\n" }],
  ["null count", { scanned_count: null }],
  ["negative count", { scanned_count: -1 }],
  ["fractional count", { scanned_count: 1.5 }],
  ["overbound count", { scanned_count: 1001 }],
  ["too few scanned", { scanned_count: 0 }],
  ["oversize cursor", { next_cursor: "x".repeat(2049) }],
  ["repeated cursor", { next_cursor: "older" }],
  ["unexpected range", { range_start: asOf, range_end: asOf }],
])("paged API rejects %s", async (_label, overrides) => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(page([point("111")], overrides))),
  );
  await expect(
    getPagedMarketSeries("VIX", { cursor: "older" }),
  ).rejects.toThrow("시계열 페이지 계약 불일치");
});

test("paged API validates server range, filtered quality and unique event keys", async () => {
  const cutoff = "2026-12-08T10:00:00.123456Z";
  const meta = {
    as_of: cutoff,
    range_start: "2026-11-08T10:00:00.123456Z",
    range_end: cutoff,
    quality_filter: "valid",
    snapshot_version: "0",
    scanned_count: 1000,
  };
  let body = page([point("111")], meta);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => response(body)),
  );
  const request = () =>
    getPagedMarketSeries("VIX", { rangeDays: 30, quality: "valid" });
  await expect(request()).resolves.toMatchObject({ meta });
  for (const overrides of [
    { range_start: null },
    { range_end: null },
    { range_end: asOf },
    { range_start: "2026-11-08T10:00:00.126456Z" },
  ]) {
    body = page([point("111")], { ...meta, ...overrides });
    await expect(request()).rejects.toThrow("시계열 페이지 계약 불일치");
  }
  body = page([{ ...point("111"), quality: "stale" }], meta);
  await expect(request()).rejects.toThrow("시계열 페이지 계약 불일치");
  body = page([point("111"), { ...point("111"), revision: 2 }], meta);
  await expect(request()).rejects.toThrow("시계열 페이지 계약 불일치");
});

test("empty page can continue, filtered pages keep server cutoff, reset returns latest", async () => {
  const { fetcher } = setup((url) => {
    const quality = url.searchParams.get("quality");
    const range = url.searchParams.get("range_days");
    const cursor = url.searchParams.get("cursor");
    const filters = {
      quality_filter: quality,
      range_start: range ? "2026-11-08T10:00:00Z" : null,
      range_end: range ? asOf : null,
    };
    if (!quality) return response(page([point("111")], filters));
    if (cursor === "older") return response(page([point("222")], filters));
    return response(
      page([], { ...filters, next_cursor: "older", scanned_count: 200 }),
    );
  });
  expect(await screen.findByText("111 index")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "30일" }));
  await waitFor(() =>
    expect(
      fetcher.mock.calls.some(
        ([url]) => isHistory(url) && url.includes("range_days=30"),
      ),
    ).toBe(true),
  );
  fireEvent.change(screen.getByLabelText("저장 이력 품질"), {
    target: { value: "valid" },
  });
  expect(await screen.findByText("현재 페이지 1 · 표시 0건")).toBeVisible();
  expect(screen.queryByText("111 index")).not.toBeInTheDocument();
  expect(
    screen.getByText(
      "이 페이지에는 조건에 맞는 관측값이 없습니다. 이전 이력을 계속 조회할 수 있습니다.",
    ),
  ).toBeVisible();
  const next = screen.getByRole("button", { name: "이전 이력 더 보기" });
  expect(next).toBeEnabled();
  fireEvent.click(next);
  expect(await screen.findByText("현재 페이지 2 · 표시 1건")).toBeVisible();
  expect(screen.getByText("222 index")).toBeVisible();
  expect(screen.queryByText("차트 fixture")).not.toBeInTheDocument();
  expect(next).toBeDisabled();
  expect(
    fetcher.mock.calls.some(
      ([url]) =>
        isHistory(url) &&
        url.includes("range_days=30&quality=valid&cursor=older"),
    ),
  ).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "처음/최신으로" }));
  expect(await screen.findByText("현재 페이지 1 · 표시 0건")).toBeVisible();
  expect(screen.queryByText("222 index")).not.toBeInTheDocument();
});

test("mismatched cursor response and denied refresh hide history; refresh starts a new chain", async () => {
  let denied = false;
  let refreshed = false;
  setup((url) => {
    if (denied) return response({}, 403);
    if (url.searchParams.has("cursor"))
      return response(
        page([point("999")], { as_of: nextAsOf, snapshot_version: "10" }),
      );
    return response(
      page([point(refreshed ? "333" : "111")], {
        as_of: refreshed ? nextAsOf : asOf,
        next_cursor: "older",
      }),
    );
  });
  expect(await screen.findByText("111 index")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "이전 이력 더 보기" }));
  const error = "해당 시계열의 제공 권한 또는 연결을 확인할 수 없습니다.";
  expect(await screen.findByText(error)).toBeVisible();
  expect(screen.queryByText("999 index")).not.toBeInTheDocument();
  expect(screen.queryByText("111 index")).not.toBeInTheDocument();
  refreshed = true;
  fireEvent.click(screen.getByRole("button", { name: "저장 이력 새로고침" }));
  expect(await screen.findByText("333 index")).toBeVisible();
  expect(screen.getByText("현재 페이지 1 · 표시 1건")).toBeVisible();
  denied = true;
  fireEvent.click(screen.getByRole("button", { name: "저장 이력 새로고침" }));
  expect(await screen.findByText(error)).toBeVisible();
  expect(screen.queryByText("333 index")).not.toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});

test("session revocation hides mounted rows and drops delayed next-page response", async () => {
  let release: (value: Response) => void = () => {};
  const delayed = new Promise<Response>((resolve) => {
    release = resolve;
  });
  let started = false;
  let signal: AbortSignal | null | undefined;
  const { client } = setup((url, options) => {
    if (url.searchParams.has("cursor")) {
      started = true;
      signal = options?.signal;
      return delayed;
    }
    return response(page([point("111")], { next_cursor: "older" }));
  });
  expect(await screen.findByText("111 index")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "이전 이력 더 보기" }));
  await waitFor(() => expect(started).toBe(true));
  act(() => {
    client.setQueryData(["auth", "session"], false);
  });
  expect(
    await screen.findByText(
      "시세 내역은 인증 및 해당 계정의 열람 권한이 확인된 경우에만 조회합니다.",
    ),
  ).toBeVisible();
  expect(signal?.aborted).toBe(true);
  await act(async () => {
    release(response(page([point("999")])));
    await delayed;
  });
  expect(screen.queryByText("999 index")).not.toBeInTheDocument();
  expect(screen.queryByText("111 index")).not.toBeInTheDocument();
  act(() => {
    client.setQueryData(["auth", "session"], true);
  });
  expect(await screen.findByText("111 index")).toBeVisible();
  expect(screen.getByText("현재 페이지 1 · 표시 1건")).toBeVisible();
});
