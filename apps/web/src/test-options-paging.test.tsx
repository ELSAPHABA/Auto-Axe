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
import { afterEach, expect, test, vi } from "vitest";
import { getBinanceOptions } from "./api";
import { BinanceOptionsPanel } from "./reviewed-panels";

const asOf = "2026-12-08T10:00:00Z";
const hash = "a".repeat(64);

const response = (data: unknown, status = 200) =>
  ({ ok: status === 200, status, json: async () => data }) as Response;

function page(offset: number, total = 51, underlying = "BTCUSDT") {
  return {
    snapshot: {
      snapshot_id: "fixture-snapshot",
      server_at: asOf,
      captured_at: asOf,
      available_at: asOf,
      raw_sha256: "b".repeat(64),
      content_hash: hash,
      contract_count: total,
    },
    data: Array.from(
      { length: Math.min(50, Math.max(0, total - offset)) },
      (_, i) => ({
        symbol: "OPTION-" + (offset + i + 1),
        underlying,
        side: "CALL",
        status: "TRADING",
        strike_price: "100",
        quote_asset: "USDT",
        expiry_at: "2026-12-25T08:00:00Z",
        calendar_days_to_expiry: 17,
      }),
    ),
    meta: {
      request_id: "fixture",
      as_of: asOf,
      source_id: "binance_options",
      offset,
      limit: 50,
      total,
    },
  };
}

function setup(handler: (url: URL) => Response | Promise<Response>) {
  const fetcher = vi.fn(async (url: string) => {
    if (url.includes("/auth/session"))
      return response({ meta: { authenticated: true } });
    return handler(new URL(url, "https://fixture.invalid"));
  });
  vi.stubGlobal("fetch", fetcher);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  client.setQueryData(["auth", "session"], true);
  render(
    <QueryClientProvider client={client}>
      <BinanceOptionsPanel />
    </QueryClientProvider>,
  );
  return { client, fetcher };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

test("page movement pins server cutoff and immutable inventory identity; latest resets", async () => {
  const queries: URL[] = [];
  setup((url) => {
    queries.push(url);
    return response(page(Number(url.searchParams.get("offset"))));
  });
  expect(await screen.findByText("OPTION-50")).toBeVisible();
  expect(screen.queryByText("OPTION-51")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "다음 계약 페이지" }));
  expect(await screen.findByText("OPTION-51")).toBeVisible();
  expect(screen.queryByText("OPTION-50")).not.toBeInTheDocument();
  expect(queries.at(-1)?.searchParams.get("as_of")).toBe(asOf);
  expect(queries.at(-1)?.searchParams.get("offset")).toBe("50");
  expect(
    screen.getByRole("button", { name: "다음 계약 페이지" }),
  ).toBeDisabled();
  fireEvent.click(screen.getByRole("button", { name: "이전 계약 페이지" }));
  expect(await screen.findByText("OPTION-1")).toBeVisible();
  expect(queries.at(-1)?.searchParams.get("as_of")).toBe(asOf);
  fireEvent.click(
    screen.getByRole("button", { name: "최신 계약 스냅샷 조회" }),
  );
  await waitFor(() =>
    expect(queries.at(-1)?.searchParams.has("as_of")).toBe(false),
  );
});

test("changed snapshot on a later page fails closed; filter change requests fresh page", async () => {
  const queries: URL[] = [];
  setup((url) => {
    queries.push(url);
    const offset = Number(url.searchParams.get("offset"));
    const data = page(
      offset,
      51,
      url.searchParams.get("underlying") || "BTCUSDT",
    );
    if (offset) data.snapshot.snapshot_id = "changed-snapshot";
    return response(data);
  });
  expect(await screen.findByText("OPTION-1")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "다음 계약 페이지" }));
  expect(
    await screen.findByText("옵션 계약 연결 또는 권한 확인 필요"),
  ).toBeVisible();
  expect(screen.queryByText("OPTION-51")).not.toBeInTheDocument();
  expect(screen.queryByText("OPTION-1")).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole("textbox", { name: "기초자산" }), {
    target: { value: "ethusdt" },
  });
  fireEvent.click(screen.getByRole("button", { name: /^조회$/ }));
  expect(await screen.findByText("OPTION-1")).toBeVisible();
  expect(queries.at(-1)?.searchParams.get("underlying")).toBe("ETHUSDT");
  expect(queries.at(-1)?.searchParams.has("as_of")).toBe(false);
});

test("session loss hides the currently displayed page", async () => {
  const { client } = setup((url) =>
    response(page(Number(url.searchParams.get("offset")))),
  );
  expect(await screen.findByText("OPTION-1")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "다음 계약 페이지" }));
  expect(await screen.findByText("OPTION-51")).toBeVisible();
  act(() => client.setQueryData(["auth", "session"], false));
  expect(
    await screen.findByText("인증된 조회 권한이 필요합니다."),
  ).toBeVisible();
  expect(screen.queryByText("OPTION-51")).not.toBeInTheDocument();
});

test("API rejects malformed pagination and out of scope rows", async () => {
  const fetcher = vi.fn(async () => response(page(0, 51, "ETHUSDT")));
  vi.stubGlobal("fetch", fetcher);
  await expect(getBinanceOptions("BTCUSDT", { offset: 50 })).rejects.toThrow();
  expect(fetcher).not.toHaveBeenCalled();
  await expect(getBinanceOptions("BTCUSDT")).rejects.toThrow(
    "옵션 계약 불일치",
  );
  fetcher.mockResolvedValue(response(page(50)));
  await expect(
    getBinanceOptions("BTCUSDT", {
      offset: 50,
      asOf,
      snapshotId: "fixture-snapshot",
      contentHash: hash,
      total: 51,
    }),
  ).resolves.toMatchObject({ meta: { offset: 50, total: 51 } });
});
