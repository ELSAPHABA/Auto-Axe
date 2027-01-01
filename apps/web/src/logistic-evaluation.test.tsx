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
import LogisticEvaluationPage, {
  logisticEvaluationReportQueryKey,
} from "./logistic-evaluation-page";
import {
  approvedLogisticEvaluationReportSchema,
  approvedLogisticEvaluationReportUrl,
  logisticCountLabels,
  readApprovedLogisticEvaluationReport,
} from "./logistic-evaluation-report";

const sessionUrl = "/api/v1/auth/session";
const tableName = "합성 로지스틱 비교 지표";
const loading = "승인된 합성 로지스틱 평가 보고서를 확인하는 중입니다.";
const login =
  "승인된 사용자로 로그인하면 합성 로지스틱 평가 보고서를 볼 수 있습니다.";
const auth = (authenticated = true) =>
  Response.json({ meta: { authenticated } });
type Exact = [string, string];
type Metric = {
  brier_exact: Exact | null;
  accuracy_exact: Exact | null;
  brier: string | null;
  accuracy: string | null;
  log_loss: string | null;
};
const emptyMetric = (): Metric => ({
  brier_exact: null,
  accuracy_exact: null,
  brier: null,
  accuracy: null,
  log_loss: null,
});
function fixture() {
  // Five issued synthetic Fridays: one dropped, one locally abstained,
  // three paired, of which two scored. Baseline accuracy = half, logistic=1.
  return {
    data: {
      schema: "weekly-logistic-evaluation-report-v1",
      scope: "synthetic-development",
      mode: "RESEARCH_EOD",
      external_order_allowed: false,
      model_version: "weekly-logistic-l2-c1-v1",
      target: "MONDAY_INTRADAY",
      window: {
        fit_at: "2026-03-27T20:00:00Z",
        validation_end: "2026-05-29T20:00:00Z",
      },
      holdout_start: "2026-06-05T20:00:00Z",
      issued_as_of: "2026-05-08T20:00:00.000001Z",
      score_at: "2026-05-11T20:00:00Z",
      n_train: 4,
      up_count: 2,
      fit_reason: null as string | null,
      baseline_reason: null as string | null,
      baseline_probability_exact: ["1", "2"] as Exact | null,
      counts: {
        validation_count: 5,
        not_yet_issued_count: 0,
        feature_dropped_count: 1,
        baseline_abstained_count: 0,
        logistic_abstained_count: 1,
        paired_count: 3,
        unresolved_count: 1,
        scored_count: 2,
      },
      baseline: {
        brier_exact: ["1", "4"],
        accuracy_exact: ["1", "2"],
        brier: "25e-2",
        accuracy: "5e-1",
        log_loss: "6931471805599453094172321214581766e-34",
      } as Metric,
      logistic: {
        brier_exact: ["1", "16"],
        accuracy_exact: ["1", "1"],
        brier: "625e-4",
        accuracy: "1e0",
        log_loss: "2876820724517809274392190059938274e-34",
      } as Metric,
    },
    meta: {
      request_id: "PRIVATE_REQUEST_DO_NOT_RENDER",
      schema_version: 1,
      source: "synthetic_fixture",
      permission: "fixture_only",
      report_kind: "approved_registry",
    },
  };
}
type Fixture = ReturnType<typeof fixture>;
function withNoScores(kind: "empty" | "withheld" | "unresolved") {
  const v = fixture();
  v.data.baseline = emptyMetric();
  v.data.logistic = emptyMetric();
  Object.assign(v.data.counts, {
    validation_count: kind === "empty" ? 0 : 5,
    feature_dropped_count: 0,
    baseline_abstained_count: kind === "withheld" ? 5 : 0,
    logistic_abstained_count: kind === "withheld" ? 5 : 0,
    paired_count: kind === "unresolved" ? 5 : 0,
    unresolved_count: kind === "unresolved" ? 5 : 0,
    scored_count: 0,
  });
  if (kind === "withheld") v.data.fit_reason = "constant_training_feature";
  return v;
}
function minsub(up: boolean) {
  const v = fixture();
  const root = 2n ** 1074n;
  const den = root * root;
  Object.assign(v.data.counts, {
    validation_count: 1,
    feature_dropped_count: 0,
    logistic_abstained_count: 0,
    paired_count: 1,
    unresolved_count: 0,
    scored_count: 1,
  });
  v.data.baseline.accuracy_exact = [up ? "0" : "1", "1"];
  v.data.baseline.accuracy = up ? "0" : "1e0";
  v.data.logistic = {
    brier_exact: [(up ? (root - 1n) ** 2n : 1n).toString(), den.toString()],
    accuracy_exact: [up ? "0" : "1", "1"],
    brier: up ? "1e0" : "2441008624005280586129306571596381e-680",
    accuracy: up ? "0" : "1e0",
    log_loss: up
      ? "7444400719213812623141072984460816e-31"
      : "4940656458412465441765687928682214e-357",
  };
  return v;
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
  if (cached)
    client.setQueryData(logisticEvaluationReportQueryKey, fixture().data);
  render(
    <QueryClientProvider client={client}>
      <LogisticEvaluationPage />
    </QueryClientProvider>,
  );
  return client;
}
function onlyReport(
  report: () => Response | Promise<Response>,
  session: () => Response | Promise<Response> = () => auth(),
) {
  return vi.fn(async (url: RequestInfo | URL) => {
    if (url === sessionUrl) return session();
    if (url === approvedLogisticEvaluationReportUrl) return report();
    throw new Error("unexpected endpoint or fallback");
  });
}
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((r) => {
    resolve = r;
  });
  return { resolve, promise };
}
const reportTable = () => screen.findByRole("table", { name: tableName });
const absent = () => {
  expect(
    screen.queryByRole("table", { name: tableName }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("heading", { name: "승인된 평가 요약" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("heading", { name: "검증 상태와 공통 채점 표본" }),
  ).not.toBeInTheDocument();
};
const model = (table: HTMLElement, label: string) =>
  within(table).getByRole("rowheader", { name: label }).closest("tr")!;

test("only fixed owner-approved GET, exact aggregate metrics, no private metadata or raw predictions", async () => {
  const v = fixture();
  const fetcher = onlyReport(() => Response.json(v));
  mount(fetcher);
  const table = await reportTable();
  expect(
    screen.getByRole("heading", { name: "합성 로지스틱 평가 보고서" }),
  ).toBeVisible();
  expect(screen.getByText(/실제 시장 성과, 미래 예측 능력/)).toBeVisible();
  expect(screen.getByText("월요일 시가 대비 월요일 종가")).toBeVisible();
  expect(screen.getByText("2026-05-08 20:00:00.000001 UTC")).toBeVisible();
  expect(
    screen.getByText(/두 모형에 동일하게 채점된 표본은 2개/),
  ).toBeVisible();
  for (const [key, label] of Object.entries(logisticCountLabels)) {
    const dt = screen.getByText(label, { selector: "dt" });
    expect(dt.nextElementSibling).toHaveTextContent(
      v.data.counts[key as keyof Fixture["data"]["counts"]] + "개",
    );
  }
  const baseline = model(table, "학습 양수 비율 기준 모형");
  const logistic = model(table, "고정 L2 로지스틱 모형");
  for (const [row, m] of [
    [baseline, v.data.baseline],
    [logistic, v.data.logistic],
  ] as const) {
    for (const value of [m.brier!, m.accuracy!, m.log_loss!])
      expect(within(row).getByText(value)).toBeVisible();
    expect(
      within(row).getByText(m.brier_exact!.join("/"), { selector: "code" }),
    ).toBeInTheDocument();
    expect(within(row).getAllByText("정확한 분수")).toHaveLength(2);
  }
  expect(
    screen.queryByText("PRIVATE_REQUEST_DO_NOT_RENDER"),
  ).not.toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledWith(
    approvedLogisticEvaluationReportUrl,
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
    approvedLogisticEvaluationReportUrl,
  ]);
});

test.each(["empty", "withheld", "unresolved"] as const)(
  "unknown %s support stays unavailable rather than score zero",
  async (kind) => {
    const v = withNoScores(kind);
    mount(onlyReport(() => Response.json(v)));
    const table = await reportTable();
    expect(within(table).getAllByText("산출 불가")).toHaveLength(6);
    expect(screen.getByText(/산출 불가는 0점과 다릅니다/)).toBeVisible();
    if (kind === "withheld")
      expect(screen.getByText("학습 입력값에 변동 없음")).toBeVisible();
    expect(within(table).queryByText("0")).not.toBeInTheDocument();
  },
);

test.each([false, true])(
  "native minsub and rounded one preserve exact fraction, compact positive loss and zero accuracy (%s)",
  async (up) => {
    const v = minsub(up);
    mount(onlyReport(() => Response.json(v)));
    const row = model(await reportTable(), "고정 L2 로지스틱 모형");
    const m = v.data.logistic;
    expect(within(row).getByText(m.brier!)).toBeVisible();
    expect(within(row).getByText(m.log_loss!)).toBeVisible();
    expect(
      within(row).getByText(m.brier_exact!.join("/"), { selector: "code" }),
    ).toBeInTheDocument();
    expect(
      within(row).getByText(up ? "0" : "1e0", { selector: "span" }),
    ).toBeVisible();
    expect(within(row).queryByText("Infinity")).not.toBeInTheDocument();
    expect(within(row).queryByText("NaN")).not.toBeInTheDocument();
  },
);

test.each(["MONDAY_GAP", "MONDAY_CLOSE", "MONDAY_INTRADAY"] as const)(
  "target %s is explicit",
  async (target) => {
    const v = fixture();
    v.data.target = target;
    mount(onlyReport(() => Response.json(v)));
    await reportTable();
    const label = {
      MONDAY_GAP: "금요일 종가 대비 월요일 시가",
      MONDAY_CLOSE: "금요일 종가 대비 월요일 종가",
      MONDAY_INTRADAY: "월요일 시가 대비 월요일 종가",
    }[target]!;
    expect(screen.getByText(label)).toBeVisible();
  },
);

test("session unresolved/unauthenticated never requests owner evaluation", async () => {
  const session = deferred<Response>();
  const fetcher = vi.fn((url: RequestInfo | URL) => {
    if (url === sessionUrl) return session.promise;
    throw new Error("unexpected report");
  });
  mount(fetcher);
  expect(await screen.findByText("세션을 확인하는 중입니다.")).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(1);
  await act(async () => session.resolve(auth(false)));
  await screen.findByText(login);
  absent();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

test.each([401, 403, 404, 503, 400, 502])(
  "HTTP %i clears old aggregate, no fallback, explicit recovery",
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
          ? /승인된 사용자만/
          : status === 404
            ? /설정되어 있지 않습니다/
            : /확인할 수 없습니다/,
    );
    expect(
      fetcher.mock.calls.every(
        ([u]) => u === sessionUrl || u === approvedLogisticEvaluationReportUrl,
      ),
    ).toBe(true);
    deny = false;
    fireEvent.click(screen.getByRole("button", { name: "다시 조회" }));
    await reportTable();
  },
);

test("cached previous result remains invisible until current owner request succeeds", async () => {
  const reply = deferred<Response>();
  mount(
    onlyReport(() => reply.promise),
    true,
  );
  await screen.findByText(loading);
  absent();
  await act(async () => reply.resolve(Response.json(fixture())));
  await reportTable();
});

test("manual recheck hides values and rejects malformed 200 with added private data", async () => {
  let first = true;
  const reply = deferred<Response>();
  mount(
    onlyReport(() => {
      if (first) {
        first = false;
        return Response.json(fixture());
      }
      return reply.promise;
    }),
  );
  await reportTable();
  fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
  await screen.findByText(loading);
  absent();
  const corrupt = fixture();
  Object.assign(corrupt.data, { rows: [{ up: true, ref: "PRIVATE_MARKER" }] });
  await act(async () => reply.resolve(Response.json(corrupt)));
  await screen.findByRole("alert");
  absent();
  expect(screen.queryByText("PRIVATE_MARKER")).not.toBeInTheDocument();
});

test("logout aborts old query even if transport ignores signal; relogin only renders current result", async () => {
  const old = deferred<Response>(),
    next = deferred<Response>();
  let firstSignal: AbortSignal | null | undefined;
  let calls = 0;
  const fetcher = vi.fn((url: RequestInfo | URL, options?: RequestInit) => {
    if (url === sessionUrl) return Promise.resolve(auth());
    if (url === approvedLogisticEvaluationReportUrl) {
      calls += 1;
      if (calls === 1) {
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
  absent();
  expect(firstSignal?.aborted).toBe(true);
  await act(async () => {
    c.setQueryData(["auth", "session"], true);
  });
  await screen.findByText(loading);
  absent();
  await act(async () => next.resolve(Response.json(withNoScores("empty"))));
  const table = await reportTable();
  expect(within(table).getAllByText("산출 불가")).toHaveLength(6);
  await act(async () => old.resolve(Response.json(fixture())));
  expect(
    within(screen.getByRole("table", { name: tableName })).getAllByText(
      "산출 불가",
    ),
  ).toHaveLength(6);
});

test("focus rechecks session then owner report; replacement nonowner never sees old values", async () => {
  let replacement = false;
  const session = deferred<Response>(),
    next = deferred<Response>();
  mount(
    onlyReport(
      () => (replacement ? next.promise : Response.json(fixture())),
      () => (replacement ? session.promise : auth()),
    ),
  );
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
  expect(await screen.findByRole("alert")).toHaveTextContent(/승인된 사용자만/);
  absent();
});

test("visible ten-second poll rechecks session and hides report until fresh result", async () => {
  vi.useFakeTimers();
  try {
    focusManager.setFocused(true);
    let cycle = false;
    const session = deferred<Response>(),
      next = deferred<Response>();
    const fetcher = onlyReport(
      () => (cycle ? next.promise : Response.json(fixture())),
      () => (cycle ? session.promise : auth()),
    );
    mount(fetcher);
    for (let i = 0; i < 4; i++)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(25);
      });
    expect(screen.getByRole("table", { name: tableName })).toBeVisible();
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
      next.resolve(Response.json({}, { status: 401 }));
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(screen.getByRole("alert")).toHaveTextContent(/세션 또는 조회 권한/);
    absent();
  } finally {
    vi.useRealTimers();
  }
});

test.each([
  ["scope", (v: Fixture) => Object.assign(v.data, { scope: "live" })],
  ["format", (v: Fixture) => Object.assign(v.data, { schema: "other" })],
  [
    "mode",
    (v: Fixture) => Object.assign(v.data, { mode: "EXECUTION_PRE_CLOSE" }),
  ],
  [
    "order flag",
    (v: Fixture) => Object.assign(v.data, { external_order_allowed: true }),
  ],
  [
    "model",
    (v: Fixture) => Object.assign(v.data, { model_version: "arbitrary" }),
  ],
  ["target", (v: Fixture) => Object.assign(v.data, { target: "OTHER" })],
  ["owner", (v: Fixture) => Object.assign(v.data, { owner_sha256: "private" })],
  ["series", (v: Fixture) => Object.assign(v.data, { series_id: "private" })],
  [
    "issue id",
    (v: Fixture) => Object.assign(v.data, { issue_report_id: "private" }),
  ],
  [
    "report pin",
    (v: Fixture) => Object.assign(v.data, { report_sha256: "private" }),
  ],
  ["per-row forecast", (v: Fixture) => Object.assign(v.data, { rows: [] })],
  [
    "per-row target",
    (v: Fixture) => Object.assign(v.data.logistic, { up: true }),
  ],
  [
    "meta pin",
    (v: Fixture) => Object.assign(v.meta, { approval_sha256: "private" }),
  ],
  ["meta kind", (v: Fixture) => Object.assign(v.meta, { report_kind: "demo" })],
  [
    "meta permission",
    (v: Fixture) => Object.assign(v.meta, { permission: "live" }),
  ],
  ["meta source", (v: Fixture) => Object.assign(v.meta, { source: "actual" })],
  ["meta request", (v: Fixture) => Object.assign(v.meta, { request_id: "" })],
  [
    "meta schema",
    (v: Fixture) => Object.assign(v.meta, { schema_version: true }),
  ],
  ["missing meta", (v: Fixture) => Object.assign(v, { meta: undefined })],
  [
    "native bool count",
    (v: Fixture) => Object.assign(v.data, { n_train: true }),
  ],
  [
    "fractional train count",
    (v: Fixture) => Object.assign(v.data, { n_train: 4.5 }),
  ],
  [
    "fractional scored count",
    (v: Fixture) => Object.assign(v.data.counts, { scored_count: 2.5 }),
  ],
  ["negative train", (v: Fixture) => Object.assign(v.data, { n_train: -1 })],
  ["up > train", (v: Fixture) => Object.assign(v.data, { up_count: 5 })],
  ["bound", (v: Fixture) => Object.assign(v.data, { n_train: 1025 })],
  [
    "joint anchor bound",
    (v: Fixture) => Object.assign(v.data, { n_train: 1020, up_count: 510 }),
  ],
  [
    "future row",
    (v: Fixture) => Object.assign(v.data.counts, { not_yet_issued_count: 1 }),
  ],
  [
    "partition",
    (v: Fixture) => Object.assign(v.data.counts, { validation_count: 4 }),
  ],
  ["paired", (v: Fixture) => Object.assign(v.data.counts, { paired_count: 4 })],
  [
    "unresolved",
    (v: Fixture) => Object.assign(v.data.counts, { unresolved_count: 2 }),
  ],
  [
    "withheld baseline on fitted",
    (v: Fixture) =>
      Object.assign(v.data.counts, { baseline_abstained_count: 1 }),
  ],
  [
    "withheld fit with scored rows",
    (v: Fixture) =>
      Object.assign(v.data, { fit_reason: "constant_training_feature" }),
  ],
  [
    "wrong reason",
    (v: Fixture) =>
      Object.assign(v.data, { baseline_reason: "single_training_class" }),
  ],
  [
    "wrong prevalence",
    (v: Fixture) =>
      Object.assign(v.data, { baseline_probability_exact: ["1", "3"] }),
  ],
  [
    "prevalence endpoint",
    (v: Fixture) =>
      Object.assign(v.data, { baseline_probability_exact: ["0", "1"] }),
  ],
  [
    "nonreduced",
    (v: Fixture) =>
      Object.assign(v.data, { baseline_probability_exact: ["2", "4"] }),
  ],
  [
    "fraction zero denominator",
    (v: Fixture) =>
      Object.assign(v.data, { baseline_probability_exact: ["1", "0"] }),
  ],
  [
    "fraction malformed digits",
    (v: Fixture) =>
      Object.assign(v.data, { baseline_probability_exact: ["x", "2"] }),
  ],
  [
    "fraction newline",
    (v: Fixture) =>
      Object.assign(v.data, { baseline_probability_exact: ["1\n", "2"] }),
  ],
  [
    "fraction length",
    (v: Fixture) =>
      Object.assign(v.data, {
        baseline_probability_exact: ["1", "2".repeat(701)],
      }),
  ],
  [
    "fraction leading zero",
    (v: Fixture) =>
      Object.assign(v.data.logistic, { brier_exact: ["01", "16"] }),
  ],
  [
    "fraction non-string",
    (v: Fixture) => Object.assign(v.data.logistic, { brier_exact: [1, "16"] }),
  ],
  [
    "fraction shape",
    (v: Fixture) =>
      Object.assign(v.data.logistic, { brier_exact: ["1", "16", "1"] }),
  ],
  [
    "fraction numerator range",
    (v: Fixture) =>
      Object.assign(v.data.logistic, { brier_exact: ["17", "16"] }),
  ],
  [
    "exact brier zero",
    (v: Fixture) => Object.assign(v.data.logistic, { brier_exact: ["0", "1"] }),
  ],
  [
    "exact brier one",
    (v: Fixture) => Object.assign(v.data.logistic, { brier_exact: ["1", "1"] }),
  ],
  [
    "accuracy wrong grid",
    (v: Fixture) =>
      Object.assign(v.data.logistic, { accuracy_exact: ["1", "3"] }),
  ],
  [
    "accuracy malformed",
    (v: Fixture) =>
      Object.assign(v.data.logistic, { accuracy_exact: ["1", "x"] }),
  ],
  [
    "accuracy zero denominator",
    (v: Fixture) =>
      Object.assign(v.data.logistic, { accuracy_exact: ["1", "0"] }),
  ],
  [
    "partial missing score",
    (v: Fixture) => Object.assign(v.data.logistic, { log_loss: null }),
  ],
  [
    "no paired metrics",
    (v: Fixture) => Object.assign(v.data, { logistic: emptyMetric() }),
  ],
  [
    "brier display zero",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "0" }),
  ],
  [
    "brier display >1",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "11e-1" }),
  ],
  [
    "accuracy display >1",
    (v: Fixture) => Object.assign(v.data.logistic, { accuracy: "2e0" }),
  ],
  [
    "logloss zero",
    (v: Fixture) => Object.assign(v.data.logistic, { log_loss: "0" }),
  ],
  [
    "negative logloss",
    (v: Fixture) => Object.assign(v.data.logistic, { log_loss: "-1e-5" }),
  ],
  [
    "invalid coefficient",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "0625e-4" }),
  ],
  [
    "untrimmed coefficient",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "6250e-5" }),
  ],
  [
    "oversize coefficient",
    (v: Fixture) =>
      Object.assign(v.data.logistic, { brier: "1".repeat(35) + "e-36" }),
  ],
  [
    "plain decimal",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "0.0625" }),
  ],
  [
    "native number",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: 0.0625 }),
  ],
  [
    "exp plus sign",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "1e+0" }),
  ],
  [
    "exp negative zero",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "1e-0" }),
  ],
  [
    "exp leading zero",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "625e-04" }),
  ],
  [
    "exp over bound",
    (v: Fixture) => Object.assign(v.data.logistic, { log_loss: "1e-1001" }),
  ],
  [
    "decimal newline",
    (v: Fixture) => Object.assign(v.data.logistic, { brier: "625e-4\r\n" }),
  ],
  [
    "noncanonical UTC",
    (v: Fixture) =>
      Object.assign(v.data, { score_at: "2026-05-11T20:00:00+00:00" }),
  ],
  [
    "UTC zero fraction",
    (v: Fixture) =>
      Object.assign(v.data, { score_at: "2026-05-11T20:00:00.000000Z" }),
  ],
  [
    "UTC fractional width",
    (v: Fixture) =>
      Object.assign(v.data, { score_at: "2026-05-11T20:00:00.1Z" }),
  ],
  [
    "zero year",
    (v: Fixture) =>
      Object.assign(v.data.window, { fit_at: "0000-03-27T20:00:00Z" }),
  ],
  [
    "invalid civil date",
    (v: Fixture) =>
      Object.assign(v.data.window, { fit_at: "2026-02-30T20:00:00Z" }),
  ],
  [
    "equal fit issue",
    (v: Fixture) =>
      Object.assign(v.data, { issued_as_of: v.data.window.fit_at }),
  ],
  [
    "score microsecond before issue",
    (v: Fixture) => Object.assign(v.data, { score_at: "2026-05-08T20:00:00Z" }),
  ],
  [
    "score equal holdout",
    (v: Fixture) => Object.assign(v.data, { score_at: v.data.holdout_start }),
  ],
  [
    "window reversed",
    (v: Fixture) =>
      Object.assign(v.data.window, { validation_end: v.data.window.fit_at }),
  ],
] as const)(
  "invalid %s never leaves safe parser or fetch as report",
  async (_label, mutate) => {
    const v = fixture();
    mutate(v);
    expect(approvedLogisticEvaluationReportSchema.safeParse(v).success).toBe(
      false,
    );
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json(v)),
    );
    await expect(
      readApprovedLogisticEvaluationReport(new AbortController().signal),
    ).rejects.toThrow("Synthetic logistic evaluation report unavailable");
  },
);

test("all metrics must be null without scored support; withheld status counts partition exactly", () => {
  const valid = withNoScores("withheld");
  expect(approvedLogisticEvaluationReportSchema.safeParse(valid).success).toBe(
    true,
  );
  for (const mutate of [
    (v: Fixture) => Object.assign(v.data.logistic, { accuracy: "0" }),
    (v: Fixture) =>
      Object.assign(v.data.counts, { baseline_abstained_count: 4 }),
    (v: Fixture) =>
      Object.assign(v.data.counts, {
        feature_dropped_count: 1,
        logistic_abstained_count: 4,
      }),
    (v: Fixture) => Object.assign(v.data, { baseline_probability_exact: null }),
  ]) {
    const v = withNoScores("withheld");
    mutate(v);
    expect(approvedLogisticEvaluationReportSchema.safeParse(v).success).toBe(
      false,
    );
  }
});

test("native no-train, one-train and nonempty single class distinguish endpoint withholding", () => {
  for (const [n, up, baseline, fit] of [
    [0, 0, "no_training_rows", "insufficient_training_rows"],
    [1, 0, "single_training_class", "insufficient_training_rows"],
    [1, 1, "single_training_class", "insufficient_training_rows"],
    [4, 0, "single_training_class", "single_training_class"],
    [4, 4, "single_training_class", "single_training_class"],
  ] as const) {
    const v = withNoScores("withheld");
    Object.assign(v.data, {
      n_train: n,
      up_count: up,
      baseline_reason: baseline,
      fit_reason: fit,
      baseline_probability_exact: null,
    });
    expect(approvedLogisticEvaluationReportSchema.safeParse(v).success).toBe(
      true,
    );
    Object.assign(v.data, { fit_reason: null });
    expect(approvedLogisticEvaluationReportSchema.safeParse(v).success).toBe(
      false,
    );
  }
});

test("canonical UTC exact mixed widths chronological comparisons and civil bounds", () => {
  const v = fixture();
  // Equality issuance/score is allowed; one microsecond before is not.
  Object.assign(v.data, {
    issued_as_of: "2026-05-08T20:00:00Z",
    score_at: "2026-05-08T20:00:00.000001Z",
  });
  expect(approvedLogisticEvaluationReportSchema.safeParse(v).success).toBe(
    true,
  );
  Object.assign(v.data, { score_at: "2026-05-08T20:00:00Z" });
  expect(approvedLogisticEvaluationReportSchema.safeParse(v).success).toBe(
    true,
  );
  Object.assign(v.data.window, {
    fit_at: "0001-01-01T00:00:00Z",
    validation_end: "9999-01-01T00:00:00Z",
  });
  Object.assign(v.data, { holdout_start: "9999-12-31T23:59:59.999999Z" });
  expect(approvedLogisticEvaluationReportSchema.safeParse(v).success).toBe(
    true,
  );
});

test("valid canonical Brier display may round to one; exact ratio remains interior", () => {
  // Display no additional arithmetic authority; exact source digest already
  // checked by S95 before API projection. Both representable extremes retained.
  for (const up of [false, true])
    expect(
      approvedLogisticEvaluationReportSchema.safeParse(minsub(up)).success,
    ).toBe(true);
});
