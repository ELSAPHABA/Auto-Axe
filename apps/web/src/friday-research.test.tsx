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
import {
  approvedFridayReportUrl,
  fridayReportUrl,
  readApprovedFridayReport,
  readFridayReport,
} from "./friday-research";
import {
  approvedReportFixture,
  reportFixture,
} from "../tests/friday-research-fixture";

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

function selectSource(kind: "approved" | "demo") {
  fireEvent.click(
    screen.getByRole("button", {
      name: kind === "approved" ? "승인된 합성 보고서" : "고정 합성 예시",
    }),
  );
}
function sourceFetcher(
  approved: () => Promise<Response> | Response,
  demo: () => Promise<Response> | Response = () =>
    Response.json(reportFixture()),
) {
  return vi.fn(async (url: RequestInfo | URL) => {
    if (url === "/api/v1/auth/session") return current();
    if (url === fridayReportUrl) return demo();
    if (url === approvedFridayReportUrl) return approved();
    throw new Error("unexpected URL");
  });
}
test("explicit approved selection only fetches one fixed GET and shows the registered, not example, population", async () => {
  const f = sourceFetcher(() => Response.json(approvedReportFixture()));
  mount(f);
  await screen.findByText("DEMO");
  expect(
    screen.getByRole("button", { name: "고정 합성 예시" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(f.mock.calls.map(([url]) => url)).not.toContain(
    approvedFridayReportUrl,
  );
  selectSource("approved");
  await screen.findByText("weekly_2026-01");
  expect(
    screen.getByRole("button", { name: "승인된 합성 보고서" }),
  ).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByText("DEMO")).not.toBeInTheDocument();
  expect(screen.getByText("2024-07-26 19:59:59.999999 UTC")).toBeVisible();
  const table = screen.getByRole("table", { name: "전체 모델 점수" });
  expect(within(table).getByText("정확한 값: 11/48")).toBeVisible();
  expect(within(table).getByText("정확한 값: 5/18")).toBeVisible();
  expect(
    screen.getByRole("heading", { name: "검증 구간별 결과 (2개)" }),
  ).toBeVisible();
  expect(
    screen.queryByText("private-approved-request"),
  ).not.toBeInTheDocument();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(f).toHaveBeenCalledWith(
    approvedFridayReportUrl,
    expect.objectContaining({
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      signal: expect.any(AbortSignal),
    }),
  );
});
test.each([
  [404, "서버에 승인된 합성 보고서가 설정되어 있지 않습니다."],
  [503, "승인된 합성 보고서를 확인할 수 없습니다."],
  [403, "소유자 계정으로만 볼 수 있습니다."],
  [401, "다시 로그인해 주세요."],
])(
  "HTTP %i for the approved source is not the demo or zero support",
  async (status, msg) => {
    const f = sourceFetcher(() =>
      Response.json({ private: "DO_NOT_PAINT_APPROVAL_LOCATION" }, { status }),
    );
    mount(f);
    await screen.findByText("DEMO");
    selectSource("approved");
    expect(await screen.findByRole("alert")).toHaveTextContent(msg);
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByText("DEMO")).not.toBeInTheDocument();
    expect(screen.queryByText("산출 불가")).not.toBeInTheDocument();
    expect(
      screen.queryByText(/DO_NOT_PAINT_APPROVAL_LOCATION/),
    ).not.toBeInTheDocument();
    expect(
      f.mock.calls.filter(([url]) => url === fridayReportUrl),
    ).toHaveLength(1);
    expect(
      screen.getByRole("button", { name: "승인된 합성 보고서" }),
    ).toHaveAttribute("aria-pressed", "true");
  },
);
test("late former source result cannot restore its rows after switching; every revisit rechecks the current source", async () => {
  const pending: ((v: Response) => void)[] = [];
  const f = sourceFetcher(
    () => new Promise<Response>((resolve) => pending.push(resolve)),
  );
  mount(f);
  await screen.findByText("DEMO");
  selectSource("approved");
  await waitFor(() => expect(pending).toHaveLength(1));
  expect(screen.queryByText("DEMO")).not.toBeInTheDocument();
  selectSource("demo");
  await screen.findByText("DEMO");
  await act(async () => {
    pending[0]!(Response.json(approvedReportFixture()));
  });
  expect(screen.queryByText("weekly_2026-01")).not.toBeInTheDocument();
  selectSource("approved");
  await waitFor(() => expect(pending).toHaveLength(2));
  expect(screen.queryByText("weekly_2026-01")).not.toBeInTheDocument();
  await act(async () => {
    pending[1]!(Response.json({}, { status: 404 }));
  });
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "설정되어 있지 않습니다",
  );
});
test("expired session removes previously successful approved data, pending replacement cannot repopulate it", async () => {
  let reply!: (r: Response) => void;
  let n = 0;
  const c = mount(
    sourceFetcher(() =>
      n++ === 0
        ? Response.json(approvedReportFixture())
        : new Promise<Response>((resolve) => {
            reply = resolve;
          }),
    ),
  );
  await screen.findByText("DEMO");
  selectSource("approved");
  await screen.findByText("weekly_2026-01");
  fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
  await screen.findByText("보고서를 불러오는 중입니다.");
  expect(screen.queryByText("fixture-series")).not.toBeInTheDocument();
  await act(async () => {
    c.setQueryData(["auth", "session"], false);
  });
  await screen.findByText(/소유자 계정으로 로그인하면/);
  await act(async () => {
    reply(Response.json(approvedReportFixture()));
  });
  expect(screen.queryByRole("table")).not.toBeInTheDocument();
  expect(screen.queryByText("weekly_2026-01")).not.toBeInTheDocument();
});
test("unscored registered report keeps its registered identity with null scores, no demo fallthrough", async () => {
  const v = approvedReportFixture();
  const empty = reportFixture(false).data;
  v.data = { ...empty, series_id: "별도 등록 테스트", target: "MONDAY_CLOSE" };
  const f = sourceFetcher(() => Response.json(v));
  mount(f);
  await screen.findByText("DEMO");
  selectSource("approved");
  await screen.findByText("별도 등록 테스트");
  expect(screen.getByText("금요일 종가 대비 월요일 종가")).toBeVisible();
  const table = screen.getByRole("table", { name: "전체 모델 점수" });
  expect(within(table).getAllByText("산출 불가")).toHaveLength(4);
  expect(within(table).queryByText("정확한 값: 1/9")).not.toBeInTheDocument();
});
test.each(["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"] as const)(
  "registered %s permits exactly 256 printable Unicode codepoints including internal ASCII space",
  async (target) => {
    const v = approvedReportFixture();
    v.data.series_id = "🟠".repeat(250) + " 한글abc";
    v.data.target = target;
    expect([...v.data.series_id]).toHaveLength(256);
    vi.stubGlobal("fetch", fetchGood(v));
    const r = await readApprovedFridayReport(new AbortController().signal);
    expect([r.reportId, r.data.series_id, r.data.target]).toEqual([
      "weekly_2026-01",
      v.data.series_id,
      target,
    ]);
  },
);
test.each([
  [
    "wrong kind",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.meta, { report_kind: "demo" }),
  ],
  [
    "missing kind",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Reflect.deleteProperty(v.meta, "report_kind"),
  ],
  [
    "reserved ID",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.meta, { report_id: "friday-demo-v1" }),
  ],
  [
    "path ID",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.meta, { report_id: "../file" }),
  ],
  [
    "long ID",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.meta, { report_id: "a".repeat(65) }),
  ],
  [
    "raw pin",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.meta, { approval_sha256: "0".repeat(64) }),
  ],
  [
    "raw rows",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data.folds[0]!, { rows: ["fixture-private"] }),
  ],
  [
    "order authorization",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { external_order_allowed: true }),
  ],
  [
    "nonresearch mode",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { mode: "EXECUTION_PRE_CLOSE" }),
  ],
  [
    "target",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { target: "OTHER" }),
  ],
  [
    "blank",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { series_id: " " }),
  ],
  [
    "leading space",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { series_id: " X" }),
  ],
  [
    "trailing space",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { series_id: "X " }),
  ],
  [
    "control",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { series_id: "X\nY" }),
  ],
  [
    "bidi",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { series_id: "X\u202eY" }),
  ],
  [
    "unpaired surrogate",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { series_id: "X\ud83dY" }),
  ],
  [
    "non-ASCII separator",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { series_id: "X\u00a0Y" }),
  ],
  [
    "long series",
    (v: ReturnType<typeof approvedReportFixture>) =>
      Object.assign(v.data, { series_id: "🟠".repeat(257) }),
  ],
] as const)("registered envelope rejects %s", async (_why, modify) => {
  const v = approvedReportFixture();
  modify(v);
  vi.stubGlobal("fetch", fetchGood(v));
  await expect(
    readApprovedFridayReport(new AbortController().signal),
  ).rejects.toThrow("Friday report unavailable");
});
test("the two response envelopes cannot be interchanged even if the displayed series and target match", async () => {
  const d = reportFixture(),
    a = approvedReportFixture();
  a.data = { ...d.data };
  vi.stubGlobal("fetch", fetchGood(d));
  await expect(
    readApprovedFridayReport(new AbortController().signal),
  ).rejects.toThrow();
  vi.stubGlobal("fetch", fetchGood(a));
  await expect(
    readFridayReport(new AbortController().signal),
  ).rejects.toThrow();
});
