import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, expect, test, vi } from "vitest";
import { FedWatchCard } from "./dashboard";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const meeting = (meeting_date: string, hike: string) => ({
  meeting_date,
  hike,
  cut: "45",
  hold: String(55 - Number(hike)),
  probabilities: [
    { lower_bp: 350, upper_bp: 375, probability: "45" },
    { lower_bp: 375, upper_bp: 400, probability: String(55 - Number(hike)) },
    { lower_bp: 400, upper_bp: 425, probability: hike },
  ],
});

function setup(
  authorized: boolean,
  asOf = "2026-11-28T00:00:00Z",
  primaryFailed = false,
  archiveDay?: string,
  capturedAt?: string,
) {
  const fetcher = vi.fn(async (url: string) => {
    if (url.includes("/auth/session"))
      return {
        ok: authorized,
        status: authorized ? 200 : 401,
        json: async () => ({ meta: { authenticated: authorized } }),
      };
    if (url.includes("/market/US_FED_RATE_PROBABILITY?limit=1"))
      return {
        ok: true,
        json: async () => ({
          meta: {
            as_of: asOf,
            collector_status: primaryFailed ? "unknown" : "healthy",
          },
          data: [
            {
              received_at: "2026-11-28T00:00:00Z",
              fedwatch: {
                captured_at: capturedAt,
                current_lower_bp: 375,
                current_upper_bp: 400,
                meetings: [
                  meeting("2026-12-09", "7"),
                  meeting("2027-01-27", "10"),
                ],
              },
            },
          ],
        }),
      };
    if (url.includes("/market/US_FED_RATE_PROBABILITY_ARCHIVE?limit=1"))
      return {
        ok: true,
        json: async () => ({
          meta: { as_of: asOf },
          data: archiveDay
            ? [
                {
                  received_at: asOf,
                  fedwatch: {
                    current_lower_bp: 375,
                    current_upper_bp: 400,
                    snapshot_date: archiveDay,
                    archive_format: "csv",
                    meetings: [meeting("2026-12-09", "12")],
                  },
                },
              ]
            : [],
        }),
      };
    throw new Error("unexpected request");
  });
  vi.stubGlobal("fetch", fetcher);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <FedWatchCard />
    </QueryClientProvider>,
  );
  return fetcher;
}

test("FedWatch displays reviewed meeting probabilities and supports meeting selection", async () => {
  setup(true);
  expect(
    await screen.findByText("인하 45% · 동결 48% · 인상 7%"),
  ).toBeInTheDocument();
  expect(screen.getByText(/브로커 수신 시각/)).toBeInTheDocument();
  expect(screen.getByText(/직접 수집 최소 6시간 간격/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("FOMC 회의"), {
    target: { value: "2027-01-27" },
  });
  expect(
    screen.getByText("인하 45% · 동결 45% · 인상 10%"),
  ).toBeInTheDocument();
});

test("FedWatch does not request data without a session", async () => {
  const fetcher = setup(false);
  expect(await screen.findByText(/수집 데이터가 없습니다/)).toBeInTheDocument();
  expect(
    fetcher.mock.calls.every(([url]) => url.includes("/auth/session")),
  ).toBe(true);
});

test("FedWatch past meeting is labeled historical", async () => {
  setup(true, "2026-12-10T00:00:00Z");
  expect(
    await screen.findByText("지난 회의의 과거 검수 데이터입니다."),
  ).toBeInTheDocument();
});

test("FedWatch switches to a labeled archive after primary failure", async () => {
  setup(true, "2026-11-28T00:00:00Z", true, "2026-11-28");
  expect(await screen.findByText(/GitHub fallback/)).toBeInTheDocument();
  expect(screen.getByText(/기준일 2026-11-28/)).toBeInTheDocument();
  expect(screen.queryByText(/실시간 CME 데이터 아님/)).not.toBeInTheDocument();
  expect(
    screen.getByText("인하 45% · 동결 43% · 인상 12%"),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("link", { name: "GitHub 아카이브 출처" }),
  ).toHaveAttribute(
    "href",
    "https://github.com/zuowood1234/cme-fedwatch-tracker/blob/main/data/fedwatch_history.csv",
  );
});

test("FedWatch never replaces a newer direct capture with an older archive", async () => {
  setup(true, "2026-11-28T00:00:00Z", true, "2026-11-27");
  expect(await screen.findByText(/직접 수집 실패/)).toBeInTheDocument();
  expect(screen.getByText("인하 45% · 동결 48% · 인상 7%")).toBeInTheDocument();
  expect(screen.queryByText(/GitHub fallback/)).not.toBeInTheDocument();
});

test("FedWatch compares actual capture day, not delayed broker receipt day", async () => {
  setup(
    true,
    "2026-11-28T00:00:00Z",
    false,
    "2026-11-28",
    "2026-11-27T23:50:00Z",
  );
  expect(await screen.findByText(/GitHub fallback/)).toBeInTheDocument();
  expect(screen.getByText(/기준일 2026-11-28/)).toBeInTheDocument();
});
