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

function setup(authorized: boolean, asOf = "2026-11-28T00:00:00Z") {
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
          meta: { as_of: asOf },
          data: [
            {
              received_at: "2026-11-28T00:00:00Z",
              fedwatch: {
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
  fireEvent.change(screen.getByLabelText("FOMC 회의"), {
    target: { value: "2027-01-27" },
  });
  expect(
    screen.getByText("인하 45% · 동결 45% · 인상 10%"),
  ).toBeInTheDocument();
});

test("FedWatch does not request data without a session", async () => {
  const fetcher = setup(false);
  expect(
    await screen.findByText(/승인된 수집 데이터 없음/),
  ).toBeInTheDocument();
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
