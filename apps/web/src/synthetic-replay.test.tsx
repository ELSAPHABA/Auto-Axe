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
import SyntheticReplayPage, {
  replayReportQueryKey,
} from "./synthetic-replay-page";
import {
  approvedReplayReportSchema,
  approvedReplayReportUrl,
  readApprovedReplayReport,
} from "./synthetic-replay-report";

const sessionUrl = "/api/v1/auth/session";
const tableName = "최종 조건 상태별 개수";
const loading = "승인된 합성 리플레이 보고서를 확인하는 중입니다.";
const login =
  "소유자 계정으로 로그인하면 승인된 합성 리플레이 보고서를 볼 수 있습니다.";
const auth = (authenticated = true) =>
  Response.json({ meta: { authenticated } });

function fixture() {
  return {
    data: {
      format_version: "synthetic-replay-report-v1",
      scope: "SYNTHETIC_CONDITION_REPLAY",
      external_order_allowed: false,
      cut_count: 6,
      condition_result_count: 2,
      offered_cut_count: 5,
      missing_offer_cut_count: 1,
      source_quality_ok_cut_count: 3,
      source_quality_not_ok_cut_count: 3,
      effective_truth_counts: {
        TRUE: 4,
        FALSE: 2,
        UNKNOWN: 1,
        SKIPPED: 3,
        UNEVALUATED: 2,
      },
      definite_support_count: 6,
    },
    meta: {
      request_id: "private-request-test-marker",
      schema_version: 1,
      source: "synthetic_fixture",
      permission: "fixture_only",
      report_kind: "approved_registry",
    },
  };
}
let client: QueryClient | undefined;
afterEach(() => {
  cleanup();
  client?.clear();
  focusManager.setFocused(undefined);
  vi.unstubAllGlobals();
});
function mount(fetcher: typeof fetch, cached = false) {
  vi.stubGlobal("fetch", fetcher);
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  if (cached) client.setQueryData(replayReportQueryKey, fixture().data);
  render(
    <QueryClientProvider client={client}>
      <SyntheticReplayPage />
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
    if (u === approvedReplayReportUrl) return report();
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
const reportTable = () => screen.findByRole("table", { name: tableName });
const absent = () =>
  expect(
    screen.queryByRole("table", { name: tableName }),
  ).not.toBeInTheDocument();

test("fixed authorized GET, exact denominator and all five descriptive truth categories", async () => {
  const f = onlyReport(() => Response.json(fixture()));
  mount(f);
  const table = await reportTable();
  expect(
    screen.getByRole("heading", { name: "합성 리플레이 보고서" }),
  ).toBeVisible();
  expect(
    screen.getByText("6개 평가 시점 × 2개 최종 조건 노드 = 12개 조건 결과"),
  ).toBeVisible();
  expect(screen.getByText(/참·거짓으로 판정된 결과: 6 \/ 12개/)).toBeVisible();
  const cells = [
    ["참 (TRUE)", "4"],
    ["거짓 (FALSE)", "2"],
    ["알 수 없음 (UNKNOWN)", "1"],
    ["건너뜀 (SKIPPED)", "3"],
    ["평가하지 않음 (UNEVALUATED)", "2"],
  ] as const;
  for (const [label, value] of cells) {
    const rowHeader = within(table).getByRole("rowheader", { name: label });
    expect(
      within(rowHeader.closest("tr")!).getByRole("cell"),
    ).toHaveTextContent(value);
  }
  const coverage = screen
    .getByRole("heading", { name: "관측 및 입력 품질" })
    .closest("section")!;
  expect(within(coverage).getByText("5 / 6개")).toBeVisible();
  expect(within(coverage).getByText("1 / 6개")).toBeVisible();
  expect(within(coverage).getAllByText("3 / 6개")).toHaveLength(2);
  expect(screen.getByText(/실제 시장 데이터, 수익률, 모델 성능/)).toBeVisible();
  expect(
    screen.queryByText("private-request-test-marker"),
  ).not.toBeInTheDocument();
  expect(f).toHaveBeenCalledWith(
    approvedReplayReportUrl,
    expect.objectContaining({
      method: "GET",
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
      signal: expect.any(AbortSignal),
    }),
  );
  expect(f.mock.calls.map(([url]) => url)).toEqual([
    sessionUrl,
    approvedReplayReportUrl,
  ]);
});

test("zero counts are shown as zero, not false or omitted", async () => {
  const v = fixture();
  v.data.effective_truth_counts = {
    TRUE: 0,
    FALSE: 0,
    UNKNOWN: 0,
    SKIPPED: 0,
    UNEVALUATED: 12,
  };
  v.data.definite_support_count = 0;
  v.data.offered_cut_count = v.data.source_quality_ok_cut_count = 0;
  v.data.missing_offer_cut_count = v.data.source_quality_not_ok_cut_count = 6;
  mount(onlyReport(() => Response.json(v)));
  const table = await reportTable();
  expect(
    within(table)
      .getAllByRole("cell")
      .map((x) => x.textContent),
  ).toEqual(["0", "0", "0", "0", "12"]);
  expect(screen.getByText(/참·거짓으로 판정된 결과: 0 \/ 12개/)).toBeVisible();
});

test("does not request a report while session unresolved or unauthenticated", async () => {
  const s = deferred<Response>();
  const f = vi.fn((u: RequestInfo | URL) => {
    if (u === sessionUrl) return s.promise;
    throw new Error("unexpected report");
  });
  mount(f);
  expect(await screen.findByText("세션을 확인하는 중입니다.")).toBeVisible();
  expect(f).toHaveBeenCalledTimes(1);
  await act(async () => s.resolve(auth(false)));
  await screen.findByText(login);
  absent();
  expect(f).toHaveBeenCalledTimes(1);
});

test.each([401, 403, 404, 503, 400, 502])(
  "HTTP %i clears private results and never falls back",
  async (status) => {
    let deny = false;
    const f = onlyReport(() =>
      deny
        ? Response.json({ message: "PRIVATE_ERROR_DO_NOT_RENDER" }, { status })
        : Response.json(fixture()),
    );
    mount(f);
    await reportTable();
    deny = true;
    fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
    const error = await screen.findByRole("alert");
    absent();
    expect(error).not.toHaveTextContent("PRIVATE_ERROR_DO_NOT_RENDER");
    const expected =
      status === 401
        ? /세션 또는 조회 권한/
        : status === 403
          ? /소유자 계정으로만/
          : status === 404
            ? /지정되어 있지 않습니다/
            : /확인할 수 없습니다/;
    expect(error).toHaveTextContent(expected);
    expect(
      f.mock.calls.every(
        ([u]) => u === sessionUrl || u === approvedReplayReportUrl,
      ),
    ).toBe(true);
    deny = false;
    fireEvent.click(screen.getByRole("button", { name: "다시 조회" }));
    await reportTable();
  },
);

test("cached report never shows before current mounted request succeeds", async () => {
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

test("manual revalidation hides previously rendered data until latest response", async () => {
  let first = true;
  const response = deferred<Response>();
  mount(
    onlyReport(() => {
      if (first) {
        first = false;
        return Response.json(fixture());
      }
      return response.promise;
    }),
  );
  await reportTable();
  fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
  await screen.findByText(loading);
  absent();
  await act(async () =>
    response.resolve(
      Response.json({ reason: "PRIVATE_ERROR" }, { status: 503 }),
    ),
  );
  await screen.findByRole("alert");
  absent();
});

test("session loss aborts pending report; late old owner response cannot become visible", async () => {
  const r = deferred<Response>();
  let requestSignal: AbortSignal | null | undefined;
  const f = vi.fn((u: RequestInfo | URL, options?: RequestInit) => {
    if (u === sessionUrl) return Promise.resolve(auth());
    if (u === approvedReplayReportUrl) {
      requestSignal = options?.signal;
      return r.promise;
    }
    throw new Error("unexpected endpoint");
  });
  const c = mount(f);
  await waitFor(() => expect(requestSignal).toBeDefined());
  await act(async () => {
    c.setQueryData(["auth", "session"], false);
  });
  await screen.findByText(login);
  expect(requestSignal?.aborted).toBe(true);
  await act(async () => r.resolve(Response.json(fixture())));
  absent();
});

test("focus revalidation with replacement valid-session nonowner hides previous table while pending", async () => {
  let replacement = false;
  const session = deferred<Response>();
  const next = deferred<Response>();
  const f = onlyReport(
    () => (replacement ? next.promise : Response.json(fixture())),
    () => (replacement ? session.promise : auth()),
  );
  mount(f);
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
  await screen.findByRole("alert");
  absent();
});

test("prior successful report disappears on malformed later success payload", async () => {
  let corrupt = false;
  mount(
    onlyReport(() =>
      Response.json(
        corrupt ? { ...fixture(), owner: "PRIVATE_LEAK" } : fixture(),
      ),
    ),
  );
  await reportTable();
  corrupt = true;
  fireEvent.click(screen.getByRole("button", { name: "보고서 다시 조회" }));
  await screen.findByRole("alert");
  absent();
  expect(screen.queryByText(/PRIVATE_LEAK/)).not.toBeInTheDocument();
});

test.each([
  [
    "count bool",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { cut_count: true }),
  ],
  [
    "scope",
    (v: ReturnType<typeof fixture>) => Object.assign(v.data, { scope: "LIVE" }),
  ],
  [
    "order allowed",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { external_order_allowed: true }),
  ],
  [
    "format",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { format_version: "other" }),
  ],
  [
    "cuts zero",
    (v: ReturnType<typeof fixture>) => Object.assign(v.data, { cut_count: 0 }),
  ],
  [
    "cuts above max",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { cut_count: 257 }),
  ],
  [
    "terminals above max",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { condition_result_count: 100 }),
  ],
  [
    "offered partition",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { offered_cut_count: 4 }),
  ],
  [
    "quality partition",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { source_quality_not_ok_cut_count: 2 }),
  ],
  [
    "quality exceeds offered",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, {
        source_quality_ok_cut_count: 6,
        source_quality_not_ok_cut_count: 0,
      }),
  ],
  [
    "truth partition",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data.effective_truth_counts, { TRUE: 5 }),
  ],
  [
    "negative truth",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data.effective_truth_counts, { UNKNOWN: -1 }),
  ],
  [
    "float truth",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data.effective_truth_counts, { TRUE: 4.5 }),
  ],
  [
    "missing truth",
    (v: ReturnType<typeof fixture>) => {
      const t: Partial<typeof v.data.effective_truth_counts> =
        v.data.effective_truth_counts;
      delete t.SKIPPED;
    },
  ],
  [
    "private truth extra",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data.effective_truth_counts, { PRIVATE_NODE: 0 }),
  ],
  [
    "support mismatch",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { definite_support_count: 5 }),
  ],
  [
    "raw pin",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { checkpoint_sha256: "PRIVATE_PIN" }),
  ],
  [
    "raw row",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.data, { tape: ["PRIVATE_TAPE"] }),
  ],
  [
    "report selector",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.meta, { report_id: "PRIVATE_ID" }),
  ],
  [
    "path",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.meta, { path: "PRIVATE_PATH" }),
  ],
  [
    "permission",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.meta, { permission: "public" }),
  ],
  [
    "source",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.meta, { source: "live" }),
  ],
  [
    "kind",
    (v: ReturnType<typeof fixture>) =>
      Object.assign(v.meta, { report_kind: "demo" }),
  ],
] as const)(
  "invalid %s payload is rejected as a whole",
  async (_label, mutate) => {
    const bad = fixture();
    mutate(bad);
    expect(approvedReplayReportSchema.safeParse(bad).success).toBe(false);
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json(bad)),
    );
    await expect(
      readApprovedReplayReport(new AbortController().signal),
    ).rejects.toThrow("Synthetic replay report unavailable");
  },
);

test.each([
  [1, 1],
  [256, 99],
] as const)(
  "accepts exact admitted bounds %i cuts and %i terminals",
  (n, terminals) => {
    const payload = fixture();
    Object.assign(payload.data, {
      cut_count: n,
      condition_result_count: terminals,
      offered_cut_count: n,
      missing_offer_cut_count: 0,
      source_quality_ok_cut_count: 0,
      source_quality_not_ok_cut_count: n,
      effective_truth_counts: {
        TRUE: 0,
        FALSE: 0,
        UNKNOWN: 0,
        SKIPPED: 0,
        UNEVALUATED: n * terminals,
      },
      definite_support_count: 0,
    });
    expect(approvedReplayReportSchema.safeParse(payload).success).toBe(true);
  },
);

test("ten-second visible polling rechecks auth and report even without user interaction", async () => {
  vi.useFakeTimers();
  try {
    focusManager.setFocused(true);
    let nextCycle = false;
    const session = deferred<Response>();
    const nextReport = deferred<Response>();
    const f = onlyReport(
      () => (nextCycle ? nextReport.promise : Response.json(fixture())),
      () => (nextCycle ? session.promise : auth()),
    );
    mount(f);
    // Query observers and React renders can schedule more than one tick.
    for (let i = 0; i < 4; i++) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(25);
      });
    }
    expect(screen.getByRole("table", { name: tableName })).toBeVisible();
    nextCycle = true;
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_100);
    });
    expect(
      f.mock.calls.filter(([u]) => u === sessionUrl).length,
    ).toBeGreaterThanOrEqual(2);
    absent();
    await act(async () => {
      session.resolve(auth());
      await vi.advanceTimersByTimeAsync(100);
    });
    absent();
    await act(async () => {
      nextReport.resolve(Response.json({}, { status: 401 }));
      await vi.advanceTimersByTimeAsync(100);
    });
    expect(screen.getByRole("alert")).toHaveTextContent(/세션 또는 조회 권한/);
    expect(
      f.mock.calls.filter(([u]) => u === approvedReplayReportUrl).length,
    ).toBeGreaterThanOrEqual(2);
    absent();
  } finally {
    vi.useRealTimers();
  }
});
