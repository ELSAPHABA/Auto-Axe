import "@testing-library/jest-dom/vitest";
import {
  focusManager,
  QueryClient,
  QueryClientProvider,
} from "@tanstack/react-query";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import FridayResearchPage from "./friday-research-page";
import { fridayReportUrl, readFridayReport } from "./friday-research";
import { reportFixture } from "../tests/friday-research-fixture";

let client: QueryClient | undefined;
afterEach(() => {
  cleanup();
  client?.clear();
  focusManager.setFocused(undefined);
  vi.unstubAllGlobals();
});
function mount(fetcher: typeof fetch) {
  vi.stubGlobal("fetch", fetcher);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <FridayResearchPage />
    </QueryClientProvider>,
  );
  return client;
}
const current = () => Response.json({ meta: { authenticated: true } });
const fetchGood = (v: unknown) =>
  vi.fn(async (url: RequestInfo | URL) =>
    url === "/api/v1/auth/session" ? current() : Response.json(v),
  );
test("fixed same-origin read; exact scores refer to common scored weeks, not all planned weeks", async () => {
  const f = fetchGood(reportFixture());
  mount(f);
  expect(
    await screen.findByRole("heading", { name: "전체 검증 결과" }),
  ).toBeVisible();
  expect(f).toHaveBeenCalledWith(
    fridayReportUrl,
    expect.objectContaining({
      method: "GET",
      cache: "no-store",
      credentials: "same-origin",
      redirect: "error",
      signal: expect.any(AbortSignal),
    }),
  );
  expect(
    screen.getByRole("heading", { name: "금요일 종가 연구 보고서" }),
  ).toBeVisible();
  expect(screen.getByText("2025-05-05 13:30:00 UTC")).toHaveAttribute(
    "datetime",
    "2025-05-05T13:30:00Z",
  );
  const table = screen.getByRole("table", { name: "전체 모델 점수" });
  expect(within(table).getAllByText("정확한 값: 1/9")).toHaveLength(2);
  expect(within(table).getAllByText("정확한 값: 1/1")).toHaveLength(2);
  expect(screen.queryByText("private-request-fixture")).not.toBeInTheDocument();
});
test("zero score is not an unscored sample; explicates unresolved denominators and reasons", async () => {
  const v = reportFixture(false);
  mount(fetchGood(v));
  const table = await screen.findByRole("table", { name: "전체 모델 점수" });
  expect(within(table).getAllByText("산출 불가")).toHaveLength(4);
  fireEvent.click(screen.getByText("전체 표본 상태와 보류 사유"));
  expect(
    await screen.findByRole("list", { name: "전체 평가 시각까지 확인된 사유" }),
  ).toHaveTextContent("평가 시각까지 결과 미확정: 1주");
  const zero = reportFixture();
  zero.data.pooled.baseline = {
    brier: "0",
    brier_exact: "0/1",
    accuracy: "1",
    accuracy_exact: "1/1",
  };
  zero.data.folds[0]!.baseline = { ...zero.data.pooled.baseline };
  vi.stubGlobal("fetch", fetchGood(zero));
  fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
  expect(
    within(
      await screen.findByRole("table", { name: "전체 모델 점수" }),
    ).getByText("정확한 값: 0/1"),
  ).toBeVisible();
});
test("unauthenticated sessions cannot request the report", async () => {
  const f = vi.fn(async () => Response.json({}, { status: 401 }));
  mount(f);
  expect(await screen.findByText(/소유자 계정으로 로그인하면/)).toBeVisible();
  expect(f).toHaveBeenCalledTimes(1);
  expect(f).toHaveBeenCalledWith("/api/v1/auth/session", expect.anything());
});
test.each([401, 403, 503])(
  "after a successful read, HTTP %i hides the old report and never displays the error body",
  async (status) => {
    let denied = false;
    const f = vi.fn(async (url: RequestInfo | URL) =>
      url === "/api/v1/auth/session"
        ? current()
        : denied
          ? Response.json({ message: "DO_NOT_RENDER_PRIVATE_REF" }, { status })
          : Response.json(reportFixture()),
    );
    mount(f);
    await screen.findByRole("table", { name: "전체 모델 점수" });
    denied = true;
    fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
    await screen.findByRole("alert");
    expect(screen.queryByText("DEMO")).not.toBeInTheDocument();
    expect(
      screen.queryByText(/DO_NOT_RENDER_PRIVATE_REF/),
    ).not.toBeInTheDocument();
  },
);
test("session loss unmounts report while pending; late former response cannot reveal private details", async () => {
  let release!: (r: Response) => void;
  const f = vi.fn((u: RequestInfo | URL) =>
    u === "/api/v1/auth/session"
      ? Promise.resolve(current())
      : new Promise<Response>((resolve) => {
          release = resolve;
        }),
  );
  const c = mount(f);
  await waitFor(() =>
    expect(f).toHaveBeenCalledWith(fridayReportUrl, expect.anything()),
  );
  await act(async () => {
    c.setQueryData(["auth", "session"], false);
  });
  await screen.findByText(/소유자 계정으로 로그인하면/);
  await act(async () => {
    release(Response.json(reportFixture()));
  });
  expect(screen.queryByText("DEMO")).not.toBeInTheDocument();
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
});
test("focus rechecks the BFF even if a replacement user still has a valid session", async () => {
  let owner = true;
  const f = vi.fn(async (url: RequestInfo | URL) =>
    url === "/api/v1/auth/session"
      ? current()
      : owner
        ? Response.json(reportFixture())
        : Response.json({}, { status: 403 }),
  );
  mount(f);
  await screen.findByRole("table", { name: "전체 모델 점수" });
  owner = false;
  await act(async () => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  await screen.findByRole("alert");
  expect(screen.queryByText("DEMO")).not.toBeInTheDocument();
});
test("delayed manual refetch hides the current report before the next reply arrives", async () => {
  let first = true;
  let reply!: (r: Response) => void;
  const f = vi.fn((u: RequestInfo | URL) => {
    if (u === "/api/v1/auth/session") return Promise.resolve(current());
    if (first) {
      first = false;
      return Promise.resolve(Response.json(reportFixture()));
    }
    return new Promise<Response>((r) => {
      reply = r;
    });
  });
  mount(f);
  await screen.findByRole("table", { name: "전체 모델 점수" });
  fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
  await screen.findByText("보고서를 불러오는 중입니다.");
  expect(screen.queryByText("DEMO")).not.toBeInTheDocument();
  await act(async () => {
    reply(Response.json({}, { status: 401 }));
  });
  await screen.findByRole("alert");
});
test("client cache alone never renders a report from an earlier page mount", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn((u: RequestInfo | URL) =>
      u === "/api/v1/auth/session"
        ? Promise.resolve(current())
        : new Promise<Response>(() => {}),
    ),
  );
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  client.setQueryData(
    ["authorized", "friday-research-report", "friday-demo-v1"],
    reportFixture().data,
  );
  render(
    <QueryClientProvider client={client}>
      <FridayResearchPage />
    </QueryClientProvider>,
  );
  await screen.findByText("보고서를 불러오는 중입니다.");
  expect(screen.queryByText("DEMO")).not.toBeInTheDocument();
});
test.each([
  [
    "order permission",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data, { external_order_allowed: true }),
  ],
  [
    "execution mode",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data, { mode: "EXECUTION_PRE_CLOSE" }),
  ],
  [
    "report scope",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data, { scope: "actual" }),
  ],
  [
    "owner envelope",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.meta, { permission: "public", file: "secret" }),
  ],
  [
    "extra raw outcome",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data.folds[0]!, { outcome: "DO_NOT_RENDER" }),
  ],
  [
    "unknown reason",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data.pooled.reason_counts, { private_future_ref: 1 }),
  ],
  [
    "extra output path",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data.pooled.baseline, { path: "private/path" }),
  ],
  [
    "missing exact rate",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data.pooled.knn, { accuracy_exact: null }),
  ],
  [
    "nonzero unsupported score",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data.pooled.counts, {
        scored_count: 0,
        unresolved_count: 1,
      }),
  ],
  [
    "out-of-range fraction",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data.pooled.baseline, { brier_exact: "2/1" }),
  ],
  [
    "noncanonical zero fraction",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data.pooled.knn, { brier_exact: "0/2" }),
  ],
  [
    "wrong fixed series",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data, { series_id: "PRIVATE_OTHER_SERIES" }),
  ],
  [
    "wrong fixed target",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data, { target: "MONDAY_CLOSE" }),
  ],
  [
    "noncanonical decimal",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data.pooled.knn, { brier: "0.0" }),
  ],
  [
    "invalid time",
    (v: ReturnType<typeof reportFixture>) =>
      Object.assign(v.data, { score_at: "future-ref" }),
  ],
] as const)("invalid %s is rejected as a whole", async (_why, modify) => {
  const v = reportFixture();
  modify(v);
  vi.stubGlobal("fetch", fetchGood(v));
  await expect(readFridayReport(new AbortController().signal)).rejects.toThrow(
    "Friday report unavailable",
  );
});
