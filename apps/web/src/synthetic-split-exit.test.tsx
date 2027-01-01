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
import SyntheticSplitExitPage, {
  splitExitReportQueryKey,
} from "./synthetic-split-exit-page";
import {
  approvedSplitExitReportSchema,
  approvedSplitExitReportUrl,
  readApprovedSplitExitReport,
} from "./synthetic-split-exit-report";

const sessionUrl = "/api/v1/auth/session";
const weeksTable = "주차별 합성 손익 및 자료 완전성";
const jobsTable = "합성 작업 상태별 개수";
const closesTable = "공개된 가상 순손익";
const loading = "승인된 합성 분할청산 보고서를 확인하는 중입니다.";
const login =
  "소유자 계정으로 로그인하면 승인된 합성 분할청산 보고서를 볼 수 있습니다.";
const auth = (authenticated = true) =>
  Response.json({ meta: { authenticated } });
const stamps = [
  "2026-11-06T15:00:00.000000Z",
  "2026-11-13T15:00:00.000000Z",
  "2026-11-20T15:00:00.000000Z",
  "2026-11-27T15:00:00.000000Z",
  "2026-12-04T15:00:00.000000Z",
  "2026-12-11T15:00:00.000000Z",
] as const;
function week(
  i: number,
  fields: {
    effective: boolean;
    count: number | null;
    net: string | null;
    opening: string | null;
    ending: string | null;
    ratio: string | null;
    activity: string;
    supplied?: boolean;
  },
) {
  return {
    start_at: stamps[i]!,
    end_at: stamps[i + 1]!,
    supplied_complete: fields.supplied ?? true,
    effective_complete: fields.effective,
    activity_status: fields.activity,
    trade_count: fields.count,
    net: fields.net,
    opening_balance: fields.opening,
    ending_balance: fields.ending,
    return_fraction: fields.ratio,
  };
}
function gap(i: number) {
  return week(i, {
    effective: false,
    count: null,
    net: null,
    opening: null,
    ending: null,
    ratio: null,
    activity: "UNKNOWN",
  });
}
function fixture() {
  // Same S90 fixture semantics: six completed jobs, three CLOSED, but one
  // closed result belongs to a masked week and is absent from the disclosed log.
  return {
    data: {
      format_version: "synthetic-split-exit-job-report-v1",
      scope: "HYPOTHETICAL_SYNTHETIC_REPLAY",
      external_order_allowed: false,
      currency: "USD",
      coverage_status: "INCOMPLETE_COVERAGE",
      start_at: stamps[0],
      end_at: stamps[5],
      opening_balance: "1000",
      job_count: 6,
      job_status_counts: {
        CLOSED: 3,
        NO_SIGNAL: 1,
        INDETERMINATE: 0,
        ENTRY_UNFILLED: 1,
        OPEN_UNVALUED: 0,
        PARTIALLY_CLOSED: 1,
      },
      weeks: [
        week(0, {
          effective: true,
          count: 1,
          net: "4.85",
          opening: "1000",
          ending: "1004.85",
          ratio: "0.00485",
          activity: "ACTIVE",
        }),
        gap(1),
        week(2, {
          effective: true,
          count: 0,
          net: "0",
          opening: null,
          ending: null,
          ratio: null,
          activity: "CONFIRMED_IDLE",
        }),
        gap(3),
        week(4, {
          effective: true,
          count: 1,
          net: "1.85",
          opening: null,
          ending: null,
          ratio: null,
          activity: "ACTIVE",
        }),
      ],
      trade_log: [
        { closed_at: "2026-11-09T15:00:30.000000Z", net: "4.85" },
        { closed_at: "2026-12-07T15:00:30.000000Z", net: "1.85" },
      ],
      equity: null,
      payoff: null,
      sharpe: {
        status: "INCOMPLETE_COVERAGE",
        weekly_risk_free: "0.001",
        periods_per_year: 52,
        weekly_sharpe: null,
        annualized_sharpe: null,
      },
    },
    meta: {
      request_id: "PRIVATE_REQUEST_MARKER",
      schema_version: 1,
      source: "synthetic_fixture",
      permission: "fixture_only",
      report_kind: "approved_registry",
    },
  };
}
function complete() {
  const original = fixture();
  return {
    ...original,
    data: {
      ...original.data,
      coverage_status: "COMPLETE",
      end_at: stamps[2],
      job_count: 2,
      job_status_counts: {
        CLOSED: 2,
        NO_SIGNAL: 0,
        INDETERMINATE: 0,
        ENTRY_UNFILLED: 0,
        OPEN_UNVALUED: 0,
        PARTIALLY_CLOSED: 0,
      },
      weeks: [
        week(0, {
          effective: true,
          count: 1,
          net: "4.85",
          opening: "1000",
          ending: "1004.85",
          ratio: "0.00485",
          activity: "ACTIVE",
        }),
        week(1, {
          effective: true,
          count: 1,
          net: "0",
          opening: "1004.85",
          ending: "1004.85",
          ratio: "0",
          activity: "ACTIVE",
        }),
      ],
      trade_log: [
        original.data.trade_log[0]!,
        { closed_at: "2026-11-16T15:00:30.000000Z", net: "0" },
      ],
      equity: {
        ending_balance: "1004.85",
        max_absolute_drawdown_amount: "0",
        max_relative_drawdown_fraction: "0",
      },
      payoff: {
        win_count: 1,
        loss_count: 0,
        zero_count: 1,
        net: "4.85",
        payoff_ratio: null,
      },
      sharpe: {
        status: "OK",
        weekly_risk_free: "0.001",
        periods_per_year: 52,
        weekly_sharpe: "0.415516355748642151294807375",
        annualized_sharpe: "2.9964382",
      },
    },
  };
}

let client: QueryClient | undefined;
afterEach(() => {
  cleanup();
  client?.clear();
  focusManager.setFocused(undefined);
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
function mount(fetcher: typeof fetch, cached = false) {
  vi.stubGlobal("fetch", fetcher);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (cached) client.setQueryData(splitExitReportQueryKey, fixture().data);
  render(
    <QueryClientProvider client={client}>
      <SyntheticSplitExitPage />
    </QueryClientProvider>,
  );
  return client;
}
function onlyReport(
  report: () => Response | Promise<Response>,
  session: () => Response | Promise<Response> = () => auth(),
) {
  return vi.fn(async (u: RequestInfo | URL) => {
    if (u === sessionUrl) return session();
    if (u === approvedSplitExitReportUrl) return report();
    throw new Error("unexpected endpoint / fallback");
  });
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { resolve, promise };
}
const reportTable = () => screen.findByRole("table", { name: weeksTable });
const absent = () => {
  for (const name of [weeksTable, jobsTable, closesTable])
    expect(screen.queryByRole("table", { name })).not.toBeInTheDocument();
};
const cells = (table: HTMLElement, index: number) =>
  within(within(table).getAllByRole("row")[index]!)
    .getAllByRole("cell")
    .map((cell) => cell.textContent);

test("read-only fixed authorized GET and masked weeks distinguish idle zero and unknown", async () => {
  const fetcher = onlyReport(() => Response.json(fixture()));
  mount(fetcher);
  const table = await reportTable();
  expect(
    screen.getByRole("heading", { name: "합성 분할청산 보고서" }),
  ).toBeVisible();
  expect(screen.getByText(/실제 시장 데이터, 투자 성과/)).toBeVisible();
  expect(
    screen.getByText(
      /작업 완료는 가상 포지션이 모두 청산되었다는 뜻이 아닙니다/,
    ),
  ).toBeVisible();
  const status = screen.getByRole("table", { name: jobsTable });
  const expected = [
    ["가상 청산 완료 (CLOSED)", "3"],
    ["진입 조건 불충족 (NO_SIGNAL)", "1"],
    ["조건 판정 불가 (INDETERMINATE)", "0"],
    ["가상 진입 미체결 (ENTRY_UNFILLED)", "1"],
    ["미청산·평가 불가 (OPEN_UNVALUED)", "0"],
    ["가상 분할 부분청산 (PARTIALLY_CLOSED)", "1"],
  ];
  for (const [label, amount] of expected) {
    const row = within(status)
      .getByRole("rowheader", { name: label })
      .closest("tr")!;
    expect(within(row).getByRole("cell")).toHaveTextContent(amount!);
  }
  expect(cells(table, 1).slice(1)).toEqual([
    "완전",
    "완전",
    "확인된 청산 있음",
    "1",
    "4.85",
    "1000",
    "1004.85",
    "0.00485",
  ]);
  expect(cells(table, 2).slice(1)).toEqual([
    "완전",
    "미확정",
    "알 수 없음",
    "산출 불가",
    "산출 불가",
    "산출 불가",
    "산출 불가",
    "산출 불가",
  ]);
  expect(cells(table, 3).slice(1)).toEqual([
    "완전",
    "완전",
    "확인된 청산 없음",
    "0",
    "0",
    "산출 불가",
    "산출 불가",
    "산출 불가",
  ]);
  expect(cells(table, 5).slice(1)).toEqual([
    "완전",
    "완전",
    "확인된 청산 있음",
    "1",
    "1.85",
    "산출 불가",
    "산출 불가",
    "산출 불가",
  ]);
  const trades = screen.getByRole("table", { name: closesTable });
  expect(
    within(trades)
      .getAllByRole("cell")
      .map((x) => x.textContent),
  ).toEqual(["4.85", "1.85"]);
  expect(
    screen.getByText(/전체 잔액·낙폭·손익비는 산출할 수 없습니다/),
  ).toBeVisible();
  expect(screen.getByText("미확정 주차로 산출 불가")).toBeVisible();
  expect(screen.queryByText("PRIVATE_REQUEST_MARKER")).not.toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledWith(
    approvedSplitExitReportUrl,
    expect.objectContaining({
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      signal: expect.any(AbortSignal),
    }),
  );
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    sessionUrl,
    approvedSplitExitReportUrl,
  ]);
});

test("complete coverage exposes disclosed metrics and known zero CLOSED remains active", async () => {
  const value = complete();
  mount(onlyReport(() => Response.json(value)));
  const table = await reportTable();
  expect(cells(table, 2).slice(3)).toEqual([
    "확인된 청산 있음",
    "1",
    "0",
    "1004.85",
    "1004.85",
    "0",
  ]);
  expect(screen.getByText("1 / 0 / 1개")).toBeVisible();
  const metric = screen
    .getByRole("heading", { name: "합성 청산 지표" })
    .closest("section")!;
  expect(within(metric).getByText("1004.85")).toBeVisible();
  expect(within(metric).getByText("4.85")).toBeVisible();
  expect(
    within(metric).getByText(value.data.sharpe.weekly_sharpe),
  ).toBeVisible();
  expect(
    within(metric).getByText(value.data.sharpe.annualized_sharpe),
  ).toBeVisible();
  expect(within(metric).getByText("산출 불가")).toBeVisible(); // no losing close -> payoff undefined.
});

test("extreme decimal display remains exact text; no coercion to Infinity, rounded or exponent-expanded", async () => {
  const v = complete();
  const precise = "1." + "1234567890".repeat(18) + "e120";
  v.data.opening_balance = precise;
  v.data.job_count = 1;
  v.data.job_status_counts = {
    CLOSED: 0,
    NO_SIGNAL: 1,
    INDETERMINATE: 0,
    ENTRY_UNFILLED: 0,
    OPEN_UNVALUED: 0,
    PARTIALLY_CLOSED: 0,
  };
  v.data.trade_log = [];
  v.data.weeks = [0, 1].map((i) =>
    week(i, {
      effective: true,
      count: 0,
      net: "0",
      opening: precise,
      ending: precise,
      ratio: "0",
      activity: "CONFIRMED_IDLE",
    }),
  );
  v.data.equity.ending_balance = precise;
  Object.assign(v.data.payoff, {
    win_count: 0,
    loss_count: 0,
    zero_count: 0,
    net: "0",
  });
  Object.assign(v.data.sharpe, {
    status: "ZERO_VARIANCE",
    weekly_sharpe: null,
    annualized_sharpe: null,
  });
  mount(onlyReport(() => Response.json(v)));
  await reportTable();
  expect(screen.getAllByText(precise).length).toBeGreaterThanOrEqual(6);
  expect(screen.getByText("공개된 가상 청산 결과가 없습니다.")).toBeVisible();
  expect(screen.queryByText("Infinity")).not.toBeInTheDocument();
});

test("no report while session unresolved or unauthenticated", async () => {
  const s = deferred<Response>();
  const fetcher = vi.fn((u: RequestInfo | URL) => {
    if (u === sessionUrl) return s.promise;
    throw new Error("unexpected report");
  });
  mount(fetcher);
  expect(await screen.findByText("세션을 확인하는 중입니다.")).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(1);
  await act(async () => s.resolve(auth(false)));
  await screen.findByText(login);
  absent();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

test.each([401, 403, 404, 503, 400, 502])(
  "HTTP %i clears private values, no fallback, explicit recovery",
  async (status) => {
    let deny = false;
    const fetcher = onlyReport(() =>
      deny
        ? Response.json({ message: "PRIVATE_ERROR_DO_NOT_RENDER" }, { status })
        : Response.json(fixture()),
    );
    mount(fetcher);
    await reportTable();
    deny = true;
    fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
    const error = await screen.findByRole("alert");
    absent();
    expect(error).not.toHaveTextContent("PRIVATE_ERROR_DO_NOT_RENDER");
    expect(error).toHaveTextContent(
      status === 401
        ? /세션 또는 조회 권한/
        : status === 403
          ? /소유자 계정으로만/
          : status === 404
            ? /지정되어 있지 않습니다/
            : /확인할 수 없습니다/,
    );
    expect(
      fetcher.mock.calls.every(
        ([u]) => u === sessionUrl || u === approvedSplitExitReportUrl,
      ),
    ).toBe(true);
    deny = false;
    fireEvent.click(screen.getByRole("button", { name: "다시 조회" }));
    await reportTable();
  },
);

test("previous cache remains invisible until current mounted authorized request succeeds", async () => {
  const r = deferred<Response>();
  mount(
    onlyReport(() => r.promise),
    true,
  );
  await screen.findByText(loading);
  absent();
  await act(async () => r.resolve(Response.json(fixture())));
  await reportTable();
});

test("manual recheck hides previously shown data and fails closed on a malformed new success", async () => {
  let first = true;
  const r = deferred<Response>();
  mount(
    onlyReport(() => {
      if (first) {
        first = false;
        return Response.json(fixture());
      }
      return r.promise;
    }),
  );
  await reportTable();
  fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
  await screen.findByText(loading);
  absent();
  const corrupt = fixture();
  Object.assign(corrupt.data, { report_id: "PRIVATE_MARKER" });
  await act(async () => r.resolve(Response.json(corrupt)));
  await screen.findByRole("alert");
  absent();
  expect(screen.queryByText("PRIVATE_MARKER")).not.toBeInTheDocument();
});

test("logout aborts old query even if old transport ignores AbortSignal, relogin only renders new session result", async () => {
  const old = deferred<Response>(),
    next = deferred<Response>();
  let firstSignal: AbortSignal | null | undefined;
  let count = 0;
  const fetcher = vi.fn((u: RequestInfo | URL, options?: RequestInit) => {
    if (u === sessionUrl) return Promise.resolve(auth());
    if (u === approvedSplitExitReportUrl) {
      count += 1;
      if (count === 1) {
        firstSignal = options?.signal;
        return old.promise;
      }
      return next.promise;
    }
    throw new Error("unexpected endpoint");
  });
  const c = mount(fetcher);
  await waitFor(() => expect(firstSignal).toBeDefined());
  await act(async () => {
    c.setQueryData(["auth", "session"], false);
  });
  await screen.findByText(login);
  expect(firstSignal?.aborted).toBe(true);
  absent();
  await act(async () => {
    c.setQueryData(["auth", "session"], true);
  });
  await screen.findByText(loading);
  absent();
  await act(async () => next.resolve(Response.json(complete())));
  const table = await reportTable();
  expect(within(table).getAllByRole("row")).toHaveLength(3);
  await act(async () => old.resolve(Response.json(fixture())));
  expect(
    within(screen.getByRole("table", { name: weeksTable })).getAllByRole("row"),
  ).toHaveLength(3);
});

test("focus revalidates session then owner report; replacement nonowner never sees old table", async () => {
  let replacement = false;
  const session = deferred<Response>(),
    next = deferred<Response>();
  const fetcher = onlyReport(
    () => (replacement ? next.promise : Response.json(fixture())),
    () => (replacement ? session.promise : auth()),
  );
  mount(fetcher);
  await reportTable();
  replacement = true;
  await act(async () => {
    focusManager.setFocused(false);
    focusManager.setFocused(true);
  });
  await screen.findByText(/확인하는 중입니다/);
  absent();
  await act(async () => session.resolve(auth()));
  await screen.findByText(loading);
  absent();
  await act(async () => next.resolve(Response.json({}, { status: 403 })));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    /소유자 계정으로만/,
  );
  absent();
});

test("ten-second visible poll rechecks session and report with old report hidden until latest authorization", async () => {
  vi.useFakeTimers();
  try {
    focusManager.setFocused(true);
    let cycle = false;
    const session = deferred<Response>(),
      newReport = deferred<Response>();
    const fetcher = onlyReport(
      () => (cycle ? newReport.promise : Response.json(fixture())),
      () => (cycle ? session.promise : auth()),
    );
    mount(fetcher);
    for (let i = 0; i < 4; i++)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(25);
      });
    expect(screen.getByRole("table", { name: weeksTable })).toBeVisible();
    cycle = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_100);
    });
    expect(
      fetcher.mock.calls.filter(([u]) => u === sessionUrl).length,
    ).toBeGreaterThanOrEqual(2);
    absent();
    await act(async () => {
      session.resolve(auth());
      await vi.advanceTimersByTimeAsync(100);
    });
    absent();
    await act(async () => {
      newReport.resolve(Response.json({}, { status: 401 }));
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(screen.getByRole("alert")).toHaveTextContent(/세션 또는 조회 권한/);
    absent();
  } finally {
    vi.useRealTimers();
  }
});

type Fixture = ReturnType<typeof fixture>;
test.each([
  ["scope", (v: Fixture) => Object.assign(v.data, { scope: "LIVE" })],
  [
    "format",
    (v: Fixture) => Object.assign(v.data, { format_version: "other" }),
  ],
  [
    "order allowed",
    (v: Fixture) => Object.assign(v.data, { external_order_allowed: true }),
  ],
  ["raw owner", (v: Fixture) => Object.assign(v.data, { owner: "private" })],
  [
    "raw job id",
    (v: Fixture) =>
      Object.assign(v.data.job_status_counts, { job_id: "private" }),
  ],
  [
    "raw pin",
    (v: Fixture) =>
      Object.assign(v.data.weeks[0]!, { ledger_sha256: "private" }),
  ],
  [
    "raw fill",
    (v: Fixture) => Object.assign(v.data.trade_log[0]!, { fill: "private" }),
  ],
  [
    "meta pin",
    (v: Fixture) => Object.assign(v.meta, { report_sha256: "private" }),
  ],
  [
    "non-fixture meta",
    (v: Fixture) => Object.assign(v.meta, { source: "live" }),
  ],
  [
    "fallback meta",
    (v: Fixture) => Object.assign(v.meta, { report_kind: "demo" }),
  ],
  [
    "negative count",
    (v: Fixture) =>
      Object.assign(v.data.job_status_counts, { ENTRY_UNFILLED: -1 }),
  ],
  ["bool count", (v: Fixture) => Object.assign(v.data, { job_count: true })],
  ["count bound", (v: Fixture) => Object.assign(v.data, { job_count: 33 })],
  [
    "count sum",
    (v: Fixture) => Object.assign(v.data.job_status_counts, { CLOSED: 4 }),
  ],
  [
    "negative numeric money",
    (v: Fixture) => Object.assign(v.data, { opening_balance: 1000 }),
  ],
  [
    "decimal NaN",
    (v: Fixture) => Object.assign(v.data.weeks[0]!, { net: "NaN" }),
  ],
  [
    "decimal empty",
    (v: Fixture) => Object.assign(v.data.weeks[0]!, { net: "" }),
  ],
  [
    "decimal bound",
    (v: Fixture) => Object.assign(v.data.weeks[0]!, { net: "1".repeat(1025) }),
  ],
  [
    "decimal prefix",
    (v: Fixture) => Object.assign(v.data.weeks[0]!, { net: "00.1" }),
  ],
  [
    "wrong UTC",
    (v: Fixture) => Object.assign(v.data, { start_at: "2026-11-06T15:00:00Z" }),
  ],
  [
    "invalid civil date",
    (v: Fixture) =>
      Object.assign(v.data.weeks[0]!, {
        start_at: "2026-02-30T15:00:00.000000Z",
      }),
  ],
  [
    "microsecond week gap",
    (v: Fixture) =>
      Object.assign(v.data.weeks[0]!, {
        end_at: "2026-11-13T15:00:00.000001Z",
      }),
  ],
  ["non-contiguous weeks", (v: Fixture) => v.data.weeks.reverse()],
  ["empty weeks", (v: Fixture) => Object.assign(v.data, { weeks: [] })],
  [
    "week bound",
    (v: Fixture) =>
      Object.assign(v.data, { weeks: Array(257).fill(v.data.weeks[0]) }),
  ],
  [
    "incomplete but supposedly valid",
    (v: Fixture) =>
      Object.assign(v.data.weeks[0]!, { supplied_complete: false }),
  ],
  [
    "coverage complete conflict",
    (v: Fixture) => Object.assign(v.data, { coverage_status: "COMPLETE" }),
  ],
  [
    "hidden missing week net",
    (v: Fixture) => Object.assign(v.data.weeks[1]!, { net: "1234" }),
  ],
  [
    "hidden count",
    (v: Fixture) => Object.assign(v.data.weeks[1]!, { trade_count: 0 }),
  ],
  [
    "gap idle",
    (v: Fixture) =>
      Object.assign(v.data.weeks[1]!, { activity_status: "CONFIRMED_IDLE" }),
  ],
  [
    "complete null net",
    (v: Fixture) => Object.assign(v.data.weeks[0]!, { net: null }),
  ],
  [
    "idle positive net",
    (v: Fixture) => Object.assign(v.data.weeks[2]!, { net: "1" }),
  ],
  [
    "complete claimed missing activity",
    (v: Fixture) =>
      Object.assign(v.data.weeks[0]!, { activity_status: "UNKNOWN" }),
  ],
  [
    "restored opening",
    (v: Fixture) =>
      Object.assign(v.data.weeks[4]!, {
        opening_balance: "1000",
        ending_balance: "1001.85",
        return_fraction: "0.00185",
      }),
  ],
  [
    "hidden close in gap",
    (v: Fixture) =>
      Object.assign(v.data.trade_log[1]!, {
        closed_at: "2026-11-16T15:00:30.000000Z",
      }),
  ],
  [
    "trade count mismatch",
    (v: Fixture) => Object.assign(v.data.weeks[4]!, { trade_count: 2 }),
  ],
  ["trade order", (v: Fixture) => v.data.trade_log.reverse()],
  [
    "duplicate trade",
    (v: Fixture) => v.data.trade_log.push(v.data.trade_log[0]!),
  ],
  [
    "foreign report data",
    (v: Fixture) =>
      Object.assign(v.data, {
        equity: {
          ending_balance: "1",
          max_absolute_drawdown_amount: "0",
          max_relative_drawdown_fraction: "0",
        },
      }),
  ],
  [
    "Sharpe withheld but value",
    (v: Fixture) => Object.assign(v.data.sharpe, { weekly_sharpe: "0" }),
  ],
  [
    "Sharpe incomplete wrong reason",
    (v: Fixture) => Object.assign(v.data.sharpe, { status: "ZERO_VARIANCE" }),
  ],
  [
    "annual periods out of bounds",
    (v: Fixture) => Object.assign(v.data.sharpe, { periods_per_year: 367 }),
  ],
] as const)("invalid %s payload cannot render", async (_label, mutate) => {
  const v = fixture();
  mutate(v);
  expect(approvedSplitExitReportSchema.safeParse(v).success).toBe(false);
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => Response.json(v)),
  );
  await expect(
    readApprovedSplitExitReport(new AbortController().signal),
  ).rejects.toThrow("Synthetic split-exit report unavailable");
});

test("complete result also refuses contradictory payoff, equity and Sharpe shape", () => {
  const valid = complete();
  expect(approvedSplitExitReportSchema.safeParse(valid).success).toBe(true);
  for (const mutate of [
    (v: ReturnType<typeof complete>) => Object.assign(v.data, { equity: null }),
    (v: ReturnType<typeof complete>) => Object.assign(v.data, { payoff: null }),
    (v: ReturnType<typeof complete>) =>
      Object.assign(v.data.equity, { ending_balance: "999" }),
    (v: ReturnType<typeof complete>) =>
      Object.assign(v.data.payoff, { win_count: 0 }),
    (v: ReturnType<typeof complete>) =>
      Object.assign(v.data.payoff, { payoff_ratio: "1" }),
    (v: ReturnType<typeof complete>) =>
      Object.assign(v.data.sharpe, { weekly_sharpe: null }),
    (v: ReturnType<typeof complete>) =>
      Object.assign(v.data.weeks[1]!, { return_fraction: null }),
  ]) {
    const v = complete();
    mutate(v);
    expect(approvedSplitExitReportSchema.safeParse(v).success).toBe(false);
  }
});

test("strict scalar edge refuses zero civil year and trailing newline in decimal text", () => {
  const year = fixture();
  Object.assign(year.data, { start_at: "0000-11-06T15:00:00.000000Z" });
  expect(approvedSplitExitReportSchema.safeParse(year).success).toBe(false);
  for (const newline of ["1\n", "1\r\n"]) {
    const v = fixture();
    Object.assign(v.data.weeks[0]!, { net: newline });
    expect(approvedSplitExitReportSchema.safeParse(v).success).toBe(false);
  }
});

test("complete week after negative realized balance stays known but return fraction is unavailable", () => {
  const v = complete();
  v.data.opening_balance = "100";
  v.data.job_status_counts = {
    CLOSED: 1,
    NO_SIGNAL: 1,
    INDETERMINATE: 0,
    ENTRY_UNFILLED: 0,
    OPEN_UNVALUED: 0,
    PARTIALLY_CLOSED: 0,
  };
  v.data.weeks = [
    week(0, {
      effective: true,
      count: 1,
      net: "-101",
      opening: "100",
      ending: "-1",
      ratio: "-1.01",
      activity: "ACTIVE",
    }),
    week(1, {
      effective: true,
      count: 0,
      net: "0",
      opening: "-1",
      ending: "-1",
      ratio: null,
      activity: "CONFIRMED_IDLE",
    }),
  ];
  v.data.trade_log = [
    { closed_at: "2026-11-09T15:00:30.000000Z", net: "-101" },
  ];
  v.data.equity = {
    ending_balance: "-1",
    max_absolute_drawdown_amount: "101",
    max_relative_drawdown_fraction: "1.01",
  };
  Object.assign(v.data.payoff, {
    win_count: 0,
    loss_count: 1,
    zero_count: 0,
    net: "-101",
  });
  Object.assign(v.data.sharpe, {
    status: "NONPOSITIVE_OPENING",
    weekly_sharpe: null,
    annualized_sharpe: null,
  });
  expect(approvedSplitExitReportSchema.safeParse(v).success).toBe(true);
});

test("complete coverage cannot coexist with any unresolved terminal ledger count", () => {
  for (const status of [
    "INDETERMINATE",
    "ENTRY_UNFILLED",
    "OPEN_UNVALUED",
    "PARTIALLY_CLOSED",
  ] as const) {
    const v = complete();
    v.data.job_count += 1;
    v.data.job_status_counts[status] += 1;
    expect(approvedSplitExitReportSchema.safeParse(v).success).toBe(false);
  }
});
