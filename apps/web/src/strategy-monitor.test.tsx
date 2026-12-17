import "@testing-library/jest-dom/vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import type { GraphRecord, RunLiveView } from "./strategy-api";
import {
  CommittedMonitor,
  ConditionOverview,
  GroupMonitor,
  RunLiveMonitor,
  RunMonitor,
} from "./strategy-monitor";

afterEach(cleanup);
afterEach(() => vi.unstubAllGlobals());

type NodeView = RunLiveView["nodes"][number];
type NodeResult = NonNullable<NodeView["result"]>;

function node(
  id: string,
  effective: NodeResult["effective"] | null,
  raw = effective,
  operator: NodeView["operator"] = null,
): NodeView {
  return {
    node_id: id,
    kind: operator ? "logic" : "indicator",
    operator,
    required_hits: null,
    expires_at: null,
    result:
      effective && raw
        ? { effective, raw, reason: "fixture", hits: 0, input_refs: [] }
        : null,
  };
}

test("uses server root truth, not the sum of input truth; expands deduplicated inputs", () => {
  const view = {
    stopped: false,
    nodes: [
      node("a", "TRUE", "FALSE"),
      node("b", "UNKNOWN"),
      node("outer", "TRUE", "TRUE", "OR"),
      node("independent", "FALSE"),
      node("skipped", "SKIPPED"),
      node("pending", null),
    ],
    condition_summary: [
      { node_id: "outer", inputs: ["a", "b"], edges: [] },
      { node_id: "independent", inputs: [], edges: [] },
      { node_id: "skipped", inputs: [], edges: [] },
      { node_id: "pending", inputs: [], edges: [] },
    ],
  };
  const { rerender } = render(<ConditionOverview view={view} />);
  const summary = screen.getByRole("region", { name: "연결 조건식 요약" });
  expect(within(summary).getByText(/충족 1\/4 · 미충족 1/)).toHaveTextContent(
    "UNKNOWN 0 · 미평가 1 · 미선택 1 · 중단 0",
  );
  expect(within(summary).getByText("outer OR · TRUE")).toBeInTheDocument();
  expect(within(summary).getByText(/FALSE \/ TRUE/)).toBeInTheDocument();
  expect(summary.querySelectorAll("summary")).toHaveLength(4);
  rerender(<ConditionOverview view={{ ...view, stopped: true }} />);
  expect(within(summary).getByText(/충족 0\/4/)).toHaveTextContent("중단 4");
  expect(within(summary).queryByText(/FALSE \/ TRUE/)).not.toBeInTheDocument();
});

test("shows historical clock records separately from recent poll evidence", () => {
  render(
    <CommittedMonitor
      view={{
        status: "active",
        reason: null,
        ordinal: 2,
        frame_kind: "clock",
        evaluated_at: "2026-11-27T15:00:00Z",
        execution_allowed: false,
        poll_recent_seconds: 120,
        historical: {
          execution_allowed: false,
          reset_epoch: 0,
          source_quality_ok: false,
          nodes: {
            c: {
              raw: "UNKNOWN",
              effective: "UNKNOWN",
              reason: "clock_input_invalidated",
              hits: 0,
              input_refs: [],
            },
          },
        },
        polls: [
          { kind: "clock", checked_at: null, result: null, recent: false },
        ],
        series: [
          {
            series_id: "UST_10Y",
            baseline_version: 1,
            received_version: 3,
            evaluated_version: 2,
            source_head_at_poll: 4,
            pending_evaluation: 1,
            pending_ingress_at_poll: 1,
            last_frame_reason: "await_new_event",
          },
        ],
      }}
    />,
  );
  expect(screen.getByText(/별도 평가 #2 · Clock 전이/)).toBeInTheDocument();
  expect(
    screen.getByText(/clock Worker · 최근 poll 미확인/),
  ).toBeInTheDocument();
  expect(screen.getByText(/평가 대기 1/)).toBeInTheDocument();
  expect(screen.getByText("마지막 확정 평가 기록 (과거)")).toBeInTheDocument();
  expect(screen.getByText("UNKNOWN / UNKNOWN")).toBeInTheDocument();
});

test("ingress audit requires explicit fetch, binds the frame and clears stale detail", async () => {
  const hash = "a".repeat(64);
  const approval = "b".repeat(64);
  const nodes = {
    left: {
      raw: "TRUE",
      effective: "TRUE",
      reason: "child:result",
      hits: 0,
      input_refs: [],
      value: null,
    },
  } as const;
  const view: NonNullable<RunLiveView["committed"]> = {
    status: "active",
    reason: null,
    ordinal: 4,
    frame_kind: "market",
    evaluated_at: "2026-11-25T16:00:00Z",
    frame_hash: hash,
    approval_hash: approval,
    execution_allowed: false,
    poll_recent_seconds: 120,
    polls: [],
    series: [],
    historical: {
      execution_allowed: false,
      reset_epoch: 0,
      source_quality_ok: true,
      nodes: { left: { ...nodes.left, input_refs: [] } },
    },
  };
  const root = {
    path: [],
    workflow_id: "parent",
    workflow_version: 1,
    approval_hash: approval,
    reset_epoch: 0,
    nodes,
    edges: [],
  };
  const audit = {
    run_id: "run",
    ordinal: 4,
    frame_hash: hash,
    approval_hash: approval,
    as_of: view.evaluated_at,
    frame_kind: "market",
    reset_epoch: 0,
    source_quality_ok: true,
    execution_allowed: false,
    nodes,
    paths: [root, { ...root, path: ["left"], workflow_id: "child" }],
  };
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce({ ok: true, json: async () => audit })
    .mockResolvedValueOnce({ ok: true, json: async () => audit });
  vi.stubGlobal("fetch", fetcher);
  const { rerender } = render(<CommittedMonitor runId="run" view={view} />);
  expect(screen.queryByText("시장 평가 목록 조회")).not.toBeInTheDocument();
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByRole("button", { name: "원본 검증 및 상세 조건 조회" }),
  );
  expect(await screen.findByText(/left · child v1/)).toBeInTheDocument();
  expect(fetcher.mock.calls[0]?.[0]).toBe(
    "/api/v1/strategy/dry-runs/run/ingress-history/4",
  );
  rerender(<CommittedMonitor runId="run" view={{ ...view, ordinal: 5 }} />);
  expect(screen.queryByText(/left · child v1/)).not.toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "원본 검증 및 상세 조건 조회" }),
  );
  expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
  rerender(
    <CommittedMonitor
      runId="run"
      view={{
        ...view,
        status: "authority_changed",
        historical: null,
        frame_hash: null,
        approval_hash: null,
      }}
    />,
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

function ingressHistory() {
  const { pinned } = mixedFixture();
  const run = "ingress";
  const approval = pinned.approval_hash;
  const ref = (ordinal: number) => ({
    ordinal,
    frame_hash: ordinal.toString(16).repeat(64),
    as_of: new Date(Date.UTC(2026, 10, 25, 16, 0, ordinal)).toISOString(),
    frame_kind: (ordinal === 2 ? "clock" : "market") as "clock" | "market",
  });
  const audit = (ordinal: number) => {
    const truth = ordinal === 2 ? ("UNKNOWN" as const) : ("TRUE" as const);
    const nodes = {
      invoke: {
        raw: truth,
        effective: truth,
        reason: "fixture-result-" + ordinal,
        hits: 0,
        input_refs: [],
        value: null,
      },
    };
    const withChild = ordinal === 1;
    const root = {
      path: [],
      workflow_id: pinned.data.workflow_id,
      workflow_version: 1,
      approval_hash: approval,
      reset_epoch: 0,
      nodes,
      edges: [],
    };
    return {
      ...ref(ordinal),
      run_id: run,
      approval_hash: approval,
      execution_allowed: false as const,
      reset_epoch: root.reset_epoch,
      source_quality_ok: ordinal !== 2,
      nodes,
      paths: withChild
        ? [
            root,
            {
              ...root,
              path: ["invoke"],
              workflow_id: "child",
              approval_hash: "d".repeat(64),
            },
          ]
        : [root],
    };
  };
  const head = audit(12);
  const page = {
    run_id: run,
    workflow_id: pinned.data.workflow_id,
    workflow_version: 1,
    approval_hash: approval,
    data: Array.from({ length: 10 }, (_, i) => ref(12 - i)),
    next_cursor: 3,
  };
  const view: NonNullable<RunLiveView["committed"]> = {
    ...head,
    status: "stopped",
    reason: "operator",
    evaluated_at: head.as_of,
    historical: head,
    polls: [],
    series: [],
    poll_recent_seconds: 120,
  };
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  const respond = (data: unknown) =>
    fetcher.mockResolvedValueOnce({ ok: true, json: async () => data });
  const monitor = (next: typeof view) => (
    <CommittedMonitor runId={run} pinned={pinned} view={next} />
  );
  const { rerender } = render(monitor(view));
  const list = () => fireEvent.click(screen.getByText("시장 평가 목록 조회"));
  const select = async (ordinal: number) => {
    const picker = await screen.findByLabelText("과거 시장 평가");
    fireEvent.change(picker, { target: { value: String(ordinal) } });
  };
  return {
    page,
    ref,
    audit,
    head,
    fetcher,
    respond,
    list,
    select,
    read: () => screen.getByText("원본 검증 및 상세 조건 조회"),
    advance: () =>
      rerender(monitor({ ...view, ...ref(13), evaluated_at: ref(13).as_of })),
    revoke: () =>
      rerender(
        monitor({ ...view, status: "authority_changed", historical: null }),
      ),
  };
}

test("ingress page uses ordinals only and reads earlier projections on exact choice", async () => {
  const { page, ref, audit, fetcher, respond, list, select, read } =
    ingressHistory();
  respond(page);
  respond({ ...page, data: [ref(2), ref(1)], next_cursor: null });
  respond(audit(2));
  respond(audit(1));
  expect(fetcher).not.toHaveBeenCalled();
  list();
  await select(3);
  fireEvent.click(screen.getByText("더 이전 평가"));
  expect(await screen.findByLabelText("과거 시장 평가")).toHaveValue("");
  expect(read()).toBeDisabled();
  await select(2);
  expect(fetcher).toHaveBeenCalledTimes(2);
  fireEvent.click(read());
  expect(await screen.findByText(/선택한 평가 #2 · clock/)).toBeInTheDocument();
  expect(screen.getByText(/fixture-result-2/)).toBeInTheDocument();
  expect(screen.queryByText(/invoke · child/)).not.toBeInTheDocument();
  await select(1);
  expect(screen.queryByText(/fixture-result-2/)).not.toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledTimes(3);
  fireEvent.click(read());
  expect(await screen.findByText(/invoke · child v1/)).toBeInTheDocument();
  expect(screen.getAllByText(/fixture-result-1 · hit/)[0]).toBeVisible();
  expect(screen.getByText(/fixture-result-12/)).toBeInTheDocument();
  fireEvent.click(screen.getByText("최신 평가로 돌아가기"));
  expect(screen.queryByText(/invoke · child/)).not.toBeInTheDocument();
  expect(read()).toBeEnabled();
  const base = "/api/v1/strategy/dry-runs/ingress/ingress-history";
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    base + "?limit=10",
    base + "?limit=10&before=3",
    base + "/2",
    base + "/1",
  ]);
  for (const [, options] of fetcher.mock.calls)
    expect(options).toMatchObject({
      method: "GET",
      cache: "no-store",
      credentials: "same-origin",
    });
});

test("ingress rejects unbound or malformed cursor pages without falling back to latest", async () => {
  const { page, ref, respond, list, read } = ingressHistory();
  for (const mismatch of [
    { run_id: "other" },
    { workflow_id: "other" },
    { workflow_version: 2 },
    { approval_hash: "9".repeat(64) },
    { next_cursor: 4 },
    { data: [ref(13), ...page.data.slice(1)] },
    { data: [{ ...ref(12), frame_kind: "clock" }, ...page.data.slice(1)] },
    {
      data: [
        ref(12),
        { ...ref(11), frame_kind: "ready" },
        ...page.data.slice(2),
      ],
    },
    {
      data: [
        ...page.data.slice(0, 9),
        { ...ref(3), frame_hash: ref(4).frame_hash },
      ],
    },
  ]) {
    respond({ ...page, ...mismatch });
    list();
    expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
    expect(read()).toBeDisabled();
    expect(screen.queryByLabelText("과거 시장 평가")).not.toBeInTheDocument();
  }
});

test("ingress selection rejects wrong pins, frame/epoch or Clock invocation and keeps the latest projection contract", async () => {
  const { page, ref, audit, head, respond, list, select, read } =
    ingressHistory();
  const clock = audit(2);
  const root = clock.paths[0]!;
  for (const mismatch of [
    { run_id: "other" },
    { ordinal: 3 },
    { frame_hash: "9".repeat(64) },
    { as_of: "2026-11-25T16:00:00Z" },
    { frame_kind: "market" },
    { reset_epoch: 1 },
    { approval_hash: "9".repeat(64) },
    { paths: [{ ...root, workflow_version: 2 }] },
    {
      paths: [
        root,
        {
          ...root,
          path: ["invoke"],
          workflow_id: "child",
          approval_hash: "d".repeat(64),
        },
      ],
    },
    {
      paths: [
        {
          ...root,
          edges: [
            {
              edge_id: "forged",
              source_node_id: "invoke",
              target_node_id: "invoke",
              status: "evaluated",
            },
          ],
        },
      ],
    },
    { execution_allowed: true },
    { nodes: { invoke: { ...clock.nodes.invoke, value: "12.3" } } },
  ]) {
    respond(page);
    respond({ ...page, data: [ref(2), ref(1)], next_cursor: null });
    respond({ ...clock, ...mismatch });
    list();
    await screen.findByLabelText("과거 시장 평가");
    fireEvent.click(screen.getByText("더 이전 평가"));
    await select(2);
    fireEvent.click(read());
    expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
    expect(screen.queryByLabelText("과거 시장 평가")).not.toBeInTheDocument();
    expect(screen.queryByText(/과거 Ingress 평가 #2/)).not.toBeInTheDocument();
    expect(read()).toBeDisabled();
  }

  const first = audit(1);
  respond(page);
  respond({ ...page, data: [ref(2), ref(1)], next_cursor: null });
  respond({
    ...first,
    paths: [
      first.paths[0],
      { ...first.paths[1], approval_hash: "9".repeat(64) },
    ],
  });
  list();
  await screen.findByLabelText("과거 시장 평가");
  fireEvent.click(screen.getByText("더 이전 평가"));
  await select(1);
  fireEvent.click(read());
  expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
  expect(screen.queryByText(/invoke · child/)).not.toBeInTheDocument();

  respond(page);
  respond({ ...head, source_quality_ok: false });
  list();
  await select(12);
  fireEvent.click(read());
  expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
  expect(screen.queryByText(/과거 Ingress 평가 #12/)).not.toBeInTheDocument();
});

test.each(["new head", "authority loss"])(
  "delayed ingress replay remains discarded after %s",
  async (change) => {
    const {
      page,
      audit,
      fetcher,
      respond,
      list,
      select,
      read,
      advance,
      revoke,
    } = ingressHistory();
    respond(page);
    list();
    await select(3);
    let finish!: (data: unknown) => void;
    const late = new Promise((resolve) => {
      finish = resolve;
    });
    fetcher.mockResolvedValueOnce({ ok: true, json: () => late });
    fireEvent.click(read());
    expect(read()).toBeDisabled();
    if (change === "new head") advance();
    else revoke();
    await act(async () => {
      finish(audit(3));
      await late;
    });
    expect(screen.queryByLabelText("과거 시장 평가")).not.toBeInTheDocument();
    expect(screen.queryByText(/과거 Ingress 평가 #3/)).not.toBeInTheDocument();
    if (change === "authority loss")
      expect(screen.queryByRole("button")).not.toBeInTheDocument();
  },
);

test("group metadata is separate from permission-checked historical replay", async () => {
  const view: NonNullable<RunLiveView["committed_group"]> = {
    status: "managed",
    ordinal: 34,
    request_id: "r34",
    frame_hash: "a".repeat(64),
    evaluated_at: "2026-11-25T16:00:00Z",
    frame_kind: "ready",
    checkpoint_ordinal: 32,
    execution_allowed: false,
    poll_recent_seconds: 120,
    polls: [
      { kind: "clock", checked_at: null, result: "idle", recent: true },
      {
        kind: "event",
        checked_at: null,
        result: "waiting_clock_poll",
        recent: false,
      },
    ],
  };
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        run_id: "run",
        request_id: "r34",
        ordinal: 34,
        frame_hash: view.frame_hash,
        execution_allowed: false,
        source_quality_ok: true,
        nodes: {
          cross: {
            raw: "TRUE",
            effective: "TRUE",
            value: null,
            reason: "cross",
            hits: 1,
          },
        },
      }),
    })
    .mockResolvedValueOnce({ ok: false, status: 403 });
  vi.stubGlobal("fetch", fetcher);
  const { rerender } = render(<GroupMonitor runId="run" view={view} />);
  expect(screen.queryByText("그룹 평가 목록 조회")).not.toBeInTheDocument();
  expect(screen.getByText(/그룹 평가 #34/)).toHaveTextContent("Checkpoint #32");
  expect(
    screen.getByText(/event Worker · 최근 정상 poll 미확인/),
  ).toBeInTheDocument();
  expect(fetcher).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByRole("button", { name: "원본 검증 및 상세 조건 조회" }),
  );
  expect(await screen.findByText("TRUE / TRUE")).toBeInTheDocument();
  expect(fetcher.mock.calls[0]?.[0]).toBe(
    "/api/v1/strategy/dry-runs/run/group-sequence/r34",
  );
  rerender(
    <GroupMonitor
      runId="run"
      view={{
        ...view,
        ordinal: 35,
        request_id: "r35",
        frame_hash: "b".repeat(64),
      }}
    />,
  );
  expect(screen.queryByText("TRUE / TRUE")).not.toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "원본 검증 및 상세 조건 조회" }),
  );
  expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
  rerender(
    <GroupMonitor
      runId="run"
      view={{
        ...view,
        status: "authority_changed",
        ordinal: 0,
        request_id: null,
        frame_hash: null,
        polls: [],
      }}
    />,
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

function mixedFixture() {
  const approval = "c".repeat(64);
  const childApproval = "d".repeat(64);
  const pinned: GraphRecord = {
    approval_hash: approval,
    data: {
      schema_version: 2,
      workflow_id: "parent",
      workflow_version: 1,
      name: "parent",
      mode: "DRY_RUN",
      fixture_only: true,
      priority: 50,
      reset_policy: {
        business_days: 1,
        calendar_id: "XNYS",
        calendar_version: "fixture-1",
        timezone: "America/New_York",
      },
      edges: [],
      nodes: [
        {
          node_id: "invoke",
          node_type: "workflow_condition",
          node_schema_version: 1,
          config: {
            workflow_id: "child",
            workflow_version: 1,
            approval_hash: childApproval,
          },
        },
      ],
    },
  };
  const view: NonNullable<RunLiveView["committed_mixed"]> = {
    status: "managed",
    ordinal: 42,
    request_id: "mixed-r42",
    frame_hash: "a".repeat(64),
    frame_kind: "clock",
    checkpoint_ordinal: 32,
    execution_allowed: false,
    poll_recent_seconds: 120,
    polls: [],
  };
  const outcome = {
    raw: "UNKNOWN",
    effective: "UNKNOWN",
    reason: "clock_reset",
    hits: 0,
    value: null,
  };
  const nodes = { invoke: outcome };
  const root = {
    path: [],
    workflow_id: "parent",
    workflow_version: 1,
    approval_hash: approval,
    reset_epoch: 1,
    nodes,
    edges: [],
  };
  const child = {
    ...root,
    path: ["invoke"],
    workflow_id: "child",
    approval_hash: childApproval,
    nodes: { result: outcome },
  };
  const response = {
    run_id: "mixed-run",
    request_id: "mixed-r42",
    ordinal: 42,
    frame_hash: view.frame_hash,
    execution_allowed: false,
    source_quality_ok: false,
    nodes,
    paths: [root],
  };
  const readyView: typeof view = {
    ...view,
    frame_kind: "ready",
    ordinal: 43,
    request_id: "mixed-r43",
    frame_hash: "f".repeat(64),
  };
  const ready = {
    ...response,
    ordinal: readyView.ordinal,
    request_id: readyView.request_id,
    frame_hash: readyView.frame_hash,
    source_quality_ok: true,
    paths: [root, child],
  };
  return { pinned, view, response, readyView, ready, root, child };
}

test("mixed monitor binds the frame, parent and recorded child to the imported definition", async () => {
  const { pinned, view, response, readyView, ready, root, child } =
    mixedFixture();
  const fetcher = vi.fn();
  for (const answer of [
    response, // A Clock record legitimately has only its root.
    ready,
    { ...ready, paths: [{ ...root, workflow_version: 2 }, child] },
    { ...ready, paths: [root, { ...child, workflow_version: 2 }] },
    { ...ready, paths: [root, { ...child, approval_hash: "e".repeat(64) }] },
    { ...ready, frame_hash: "b".repeat(64) },
  ]) {
    fetcher.mockResolvedValueOnce({ ok: true, json: async () => answer });
  }
  vi.stubGlobal("fetch", fetcher);
  const mixedMonitor = (next: typeof view) => (
    <GroupMonitor runId="mixed-run" view={next} lane="mixed" pinned={pinned} />
  );
  const { rerender } = render(mixedMonitor(view));
  expect(
    screen.getByRole("region", { name: "확정 혼합 조건 모니터링" }),
  ).toBeInTheDocument();
  expect(screen.getByText(/혼합 평가 #42/)).toHaveTextContent("Checkpoint #32");
  expect(fetcher).not.toHaveBeenCalled();
  const button = () =>
    screen.getByRole("button", {
      name: "원본 검증 및 상세 조건 조회",
    });
  fireEvent.click(button());
  expect(
    await screen.findByText(/최상위 Workflow · parent v1/),
  ).toBeInTheDocument();
  expect(screen.queryByText(/invoke · child/)).not.toBeInTheDocument();
  expect(fetcher.mock.calls[0]?.[0]).toBe(
    "/api/v1/strategy/dry-runs/mixed-run/mixed-sequence/mixed-r42",
  );
  rerender(mixedMonitor(readyView));
  expect(
    screen.queryByText(/최상위 Workflow · parent v1/),
  ).not.toBeInTheDocument();
  fireEvent.click(button());
  expect(await screen.findByText(/invoke · child v1/)).toBeInTheDocument();
  for (let i = 0; i < 4; i++) {
    fireEvent.click(button());
    expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
    expect(
      screen.queryByRole("region", { name: "과거 평가 경로 감사" }),
    ).not.toBeInTheDocument();
  }
});

function historyBrowser(lane: "mixed" | "group" = "mixed") {
  const { pinned, readyView, ready, root } = mixedFixture();
  const group = lane === "group";
  const label = group ? "그룹" : "혼합";
  const run = group ? "group-run" : ready.run_id;
  const definition: GraphRecord = group
    ? {
        approval_hash: "b".repeat(64),
        data: {
          ...pinned.data,
          workflow_id: "group-parent",
          nodes: [
            {
              node_id: "condition",
              node_type: "group_condition",
              node_schema_version: 1,
              config: {
                group_id: "recorded-group",
                group_version: 1,
                group_checksum: "c".repeat(64),
                policy_checksum: "d".repeat(64),
                metric: "GROUP_AVG_RETURN",
                freshness_seconds: 10,
                operator: "GTE",
                threshold: "0",
                trigger: "level",
              },
            },
          ],
        },
      }
    : pinned;
  const ref = (ordinal: number) => ({
    ordinal,
    request_id: "request-" + ordinal,
    frame_hash: ordinal.toString(16).repeat(64),
    reason: (group && ordinal === 4 ? "unknown" : "ready") as
      "unknown" | "ready",
    as_of: new Date(Date.UTC(2026, 10, 25, 16, 0, ordinal)).toISOString(),
  });
  const head = ref(12);
  const page = {
    run_id: run,
    workflow_id: definition.data.workflow_id,
    workflow_version: 1,
    approval_hash: definition.approval_hash,
    data: Array.from({ length: 10 }, (_, i) => ref(12 - i)),
    next_cursor: 3,
  };
  const view = {
    ...readyView,
    ...head,
    evaluated_at: head.as_of,
  };
  const nodes = {
    condition: {
      raw: "UNKNOWN",
      effective: "UNKNOWN",
      reason: "refresh_rejected",
      hits: 0,
      input_refs: [],
      value: null,
    },
  };
  const result = {
    ...ready,
    ...ref(4),
    run_id: run,
    result_hash: "a".repeat(64),
    mode: group
      ? "committed_group_condition_sequence"
      : "committed_mixed_condition_sequence",
    ...(group
      ? {
          source_quality_ok: false,
          refresh_generation: "f".repeat(64),
          refresh_reason: "unsupported_group_transport",
          nodes,
          paths: [
            {
              ...root,
              workflow_id: definition.data.workflow_id,
              approval_hash: definition.approval_hash,
              nodes,
            },
          ],
        }
      : {}),
  };
  const fetcher = vi.fn();
  vi.stubGlobal("fetch", fetcher);
  const respond = (data: unknown) =>
    fetcher.mockResolvedValueOnce({ ok: true, json: async () => data });
  const monitor = (next: typeof view) => (
    <GroupMonitor runId={run} view={next} lane={lane} pinned={definition} />
  );
  const { rerender } = render(monitor(view));
  const list = () =>
    fireEvent.click(screen.getByText(label + " 평가 목록 조회"));
  const select = async (ordinal: number) => {
    const control = await screen.findByLabelText("과거 " + label + " 평가");
    fireEvent.change(control, { target: { value: String(ordinal) } });
  };
  const read = () => screen.getByText("원본 검증 및 상세 조건 조회");
  return {
    respond,
    page,
    ref,
    fetcher,
    list,
    select,
    read,
    result,
    advance: () =>
      rerender(monitor({ ...view, ...ref(13), evaluated_at: ref(13).as_of })),
    revoke: () => rerender(monitor({ ...view, status: "authority_changed" })),
  };
}

test("mixed list pages backward without replay until the selected row is verified", async () => {
  const { respond, page, ref, fetcher, list, select, read, result } =
    historyBrowser();
  respond(page);
  respond({ ...page, data: [ref(2), ref(1)], next_cursor: null });
  respond({
    ...result,
    ...ref(2),
    paths: result.paths.map((row) =>
      row.path.length === 1
        ? { ...row, condition_counts: { fulfilled: 0, total: 1 } }
        : row,
    ),
  });
  expect(fetcher).not.toHaveBeenCalled();
  list();
  await select(4);
  fireEvent.click(screen.getByText("더 이전 평가"));
  expect(await screen.findByLabelText("과거 혼합 평가")).toHaveValue("");
  expect(screen.queryByText("더 이전 평가")).not.toBeInTheDocument();
  expect(read()).toBeDisabled();
  await select(2);
  expect(fetcher).toHaveBeenCalledTimes(2);
  fireEvent.click(read());
  expect(await screen.findByText(/선택한 평가 #2 · ready/)).toBeInTheDocument();
  fireEvent.click(screen.getByText(/invoke · child v1/));
  expect(
    screen.getByRole("group", { name: "직접 호출 감사 노드 집계" }),
  ).toHaveTextContent("유효 TRUE 0 / 감사 노드 1");
  expect(
    screen.getByRole("group", { name: "직접 호출 감사 조건식 집계" }),
  ).toHaveTextContent("유효 충족 0 / 조건식 1");
  await select(1);
  expect(
    screen.queryByRole("group", { name: "직접 호출 감사 조건식 집계" }),
  ).toBeNull();
  expect(
    screen.queryByRole("group", { name: "직접 호출 감사 노드 집계" }),
  ).toBeNull();
  expect(screen.queryByText(/invoke · child/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByText("최신 평가로 돌아가기"));
  expect(screen.queryByLabelText("과거 혼합 평가")).not.toBeInTheDocument();
  expect(read()).toBeEnabled();
  const base = "/api/v1/strategy/dry-runs/mixed-run/mixed-sequence";
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    base + "?limit=10",
    base + "?limit=10&before=3",
    base + "/request-2?condition_counts=true",
  ]);
  for (const [, options] of fetcher.mock.calls)
    expect(options).toMatchObject({
      method: "GET",
      cache: "no-store",
      credentials: "same-origin",
    });
});

test("invalid mixed pages never expose a selection or silently fall back to the live head", async () => {
  const { respond, page, ref, list, read } = historyBrowser();
  for (const mismatch of [
    { run_id: "another" },
    { workflow_id: "another" },
    { workflow_version: 2 },
    { approval_hash: "f".repeat(64) },
    { next_cursor: 4 },
    { data: [ref(13), ...page.data.slice(1)] },
    { data: [{ ...ref(12), request_id: "another" }, ...page.data.slice(1)] },
    { data: [ref(12), ref(12), ...page.data.slice(2)] },
    { data: [...page.data, ref(2)] },
    { data: [...page.data.slice(0, 9), { ...ref(3), request_id: ".." }] },
  ]) {
    respond({ ...page, ...mismatch });
    list();
    expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
    expect(screen.queryByLabelText("과거 혼합 평가")).not.toBeInTheDocument();
    expect(read()).toBeDisabled();
  }
});

test("mixed selection rejects mismatched replay or denial and clears prior detail and metadata", async () => {
  const { respond, page, fetcher, list, select, read, result } =
    historyBrowser();
  for (const mismatch of [
    { run_id: "another" },
    { ordinal: 3 },
    { request_id: "another" },
    { frame_hash: "e".repeat(64) },
    { reason: "clock" },
    { as_of: "2026-11-25T16:00:05Z" },
    { mode: "wrong" },
    { paths: undefined },
    { execution_allowed: true },
    null,
  ]) {
    respond(page);
    list();
    await select(4);
    if (mismatch) respond({ ...result, ...mismatch });
    else {
      respond(result);
      fireEvent.click(read());
      await screen.findByText(/invoke · child v1/);
      fetcher.mockResolvedValueOnce({ ok: false, status: 403 });
    }
    fireEvent.click(read());
    expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
    expect(screen.queryByText(/invoke · child/)).not.toBeInTheDocument();
    expect(
      screen.queryByRole("group", { name: "직접 호출 감사 노드 집계" }),
    ).toBeNull();
    expect(screen.queryByLabelText("과거 혼합 평가")).not.toBeInTheDocument();
    expect(read()).toBeDisabled();
  }
});

test.each(["new frame", "authority change"])(
  "late mixed replay cannot restore old metadata after %s",
  async (change) => {
    const {
      respond,
      page,
      fetcher,
      list,
      select,
      read,
      result,
      advance,
      revoke,
    } = historyBrowser();
    respond(page);
    list();
    await select(4);
    let finish!: (data: unknown) => void;
    const late = new Promise((resolve) => {
      finish = resolve;
    });
    fetcher.mockResolvedValueOnce({ ok: true, json: () => late });
    fireEvent.click(read());
    expect(read()).toBeDisabled();
    expect(screen.getByLabelText("과거 혼합 평가")).toBeDisabled();
    if (change === "new frame") advance();
    else revoke();
    await act(async () => {
      finish(result);
      await late;
    });
    expect(screen.queryByText(/invoke · child/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("과거 혼합 평가")).not.toBeInTheDocument();
    if (change === "authority change")
      expect(screen.queryByRole("button")).not.toBeInTheDocument();
  },
);

test("Group history pages explicitly and renders only a bound Group root and rejection", async () => {
  const { respond, page, ref, fetcher, list, select, read, result, revoke } =
    historyBrowser("group");
  respond(page);
  respond({ ...page, data: [ref(2), ref(1)], next_cursor: null });
  respond(page);
  respond(result);
  expect(fetcher).not.toHaveBeenCalled();
  list();
  await select(4);
  expect(read()).toBeEnabled();
  fireEvent.click(screen.getByText("더 이전 평가"));
  const picker = await screen.findByLabelText("과거 그룹 평가");
  expect(picker).toHaveValue("");
  expect(screen.queryByText("더 이전 평가")).not.toBeInTheDocument();
  expect(read()).toBeDisabled();
  list();
  await select(4);
  expect(fetcher).toHaveBeenCalledTimes(3);
  expect(screen.queryByText(/최상위 Workflow/)).not.toBeInTheDocument();
  fireEvent.click(read());
  expect(
    await screen.findByText(/갱신 차단 · unsupported_group_transport/),
  ).toBeInTheDocument();
  expect(screen.getByText(/선택한 평가 #4 · unknown/)).toBeInTheDocument();
  expect(
    screen.getByText(/최상위 Workflow · group-parent v1/),
  ).toBeInTheDocument();
  expect(screen.getByText(/그룹 평가 #12 · ready/)).toBeInTheDocument();
  expect(screen.getByText("UNKNOWN / UNKNOWN")).toBeInTheDocument();
  expect(screen.queryByText("혼합 평가 목록 조회")).not.toBeInTheDocument();
  const base = "/api/v1/strategy/dry-runs/group-run/group-sequence";
  expect(fetcher.mock.calls.map(([url]) => url)).toEqual([
    base + "?limit=10",
    base + "?limit=10&before=3",
    base + "?limit=10",
    base + "/request-4",
  ]);
  revoke();
  expect(screen.queryByLabelText("과거 그룹 평가")).not.toBeInTheDocument();
  expect(screen.queryByText(/갱신 차단/)).not.toBeInTheDocument();
  expect(fetcher).toHaveBeenCalledTimes(4);
});

test("Group exact selection fails closed on foreign mode, child path, pins or unverified refresh", async () => {
  const { respond, page, list, select, read, result } = historyBrowser("group");
  const root = result.paths[0]!;
  for (const mismatch of [
    { mode: "committed_mixed_condition_sequence" },
    { paths: undefined },
    { paths: [{ ...root, workflow_id: "other" }] },
    { paths: [{ ...root, workflow_version: 2 }] },
    { paths: [{ ...root, approval_hash: "1".repeat(64) }] },
    { paths: [root, { ...root, path: ["condition"] }] },
    { action_decisions: [] },
    { refresh_generation: undefined },
    { refresh_reason: "unknown_transport" },
    { source_quality_ok: true },
  ]) {
    respond(page);
    respond({ ...result, ...mismatch });
    list();
    await select(4);
    fireEvent.click(read());
    expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
    expect(screen.queryByText(/갱신 차단/)).not.toBeInTheDocument();
    expect(screen.queryByText(/최상위 Workflow/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("과거 그룹 평가")).not.toBeInTheDocument();
    expect(read()).toBeDisabled();
  }
});

test("group refresh audit distinguishes a rejected generation from an executable signal", async () => {
  const view: NonNullable<RunLiveView["committed_group"]> = {
    status: "managed",
    ordinal: 5,
    request_id: "rejected",
    frame_hash: "a".repeat(64),
    frame_kind: "unknown",
    checkpoint_ordinal: 4,
    execution_allowed: false,
    poll_recent_seconds: 120,
    polls: [],
    refresh: {
      generation: "b".repeat(64),
      parent_ordinal: 4,
      status: "rejected",
      reason: "unsupported_group_transport",
      followup_ordinal: 5,
      created_at: "2026-11-25T16:00:00Z",
      deadline_at: "2026-11-25T16:00:30Z",
      target_count: 2,
      deadline_elapsed: false,
      execution_allowed: false,
    },
  };
  const response = {
    run_id: "run",
    request_id: "rejected",
    ordinal: 5,
    frame_hash: view.frame_hash,
    reason: "unknown",
    execution_allowed: false,
    source_quality_ok: false,
    refresh_generation: view.refresh!.generation,
    refresh_reason: view.refresh!.reason,
    nodes: {
      cross: {
        raw: "UNKNOWN",
        effective: "UNKNOWN",
        value: null,
        reason: "refresh_rejected",
        hits: 0,
        input_refs: [],
      },
    },
  };
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce({ ok: true, json: async () => response })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({ ...response, source_quality_ok: true }),
      }),
  );
  const { rerender } = render(<GroupMonitor runId="run" view={view} />);
  expect(
    screen.getByRole("region", { name: "갱신 세대 감사" }),
  ).toBeInTheDocument();
  expect(screen.getByText("rejected · 대상 2개")).toBeInTheDocument();
  const button = screen.getByRole("button", {
    name: "원본 검증 및 상세 조건 조회",
  });
  fireEvent.click(button);
  expect(
    await screen.findByText(/갱신 차단 · unsupported_group_transport/),
  ).toBeInTheDocument();
  fireEvent.click(button);
  expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
  expect(
    screen.queryByText(/갱신 차단 · unsupported_group_transport/),
  ).not.toBeInTheDocument();
  rerender(
    <GroupMonitor
      runId="run"
      view={{
        ...view,
        status: "authority_changed",
        request_id: null,
        ordinal: 0,
      }}
    />,
  );
  expect(
    screen.queryByRole("region", { name: "갱신 세대 감사" }),
  ).not.toBeInTheDocument();
});

test("mixed action audit shows a historical rejection and rejects executable metadata", async () => {
  const view: NonNullable<RunLiveView["committed_mixed"]> = {
    status: "managed",
    ordinal: 5,
    request_id: "followup",
    frame_hash: "a".repeat(64),
    frame_kind: "ready",
    execution_allowed: false,
    checkpoint_ordinal: 0,
    poll_recent_seconds: 120,
    polls: [],
  };
  const action = {
    node_id: "order",
    activation_id: "b".repeat(64),
    generation: "c".repeat(64),
    parent_ordinal: 4,
    action_ordinal: 0,
    status: "rejected",
    reason: "source_trading_denied",
    intent_id: null,
    external_order_allowed: false,
  };
  const response = {
    run_id: "run",
    request_id: "followup",
    ordinal: 5,
    frame_hash: view.frame_hash,
    execution_allowed: false,
    source_quality_ok: true,
    nodes: {
      order: {
        raw: "TRUE",
        effective: "TRUE",
        reason: "condition_result",
        hits: 0,
        value: null,
      },
    },
    action_decisions: [action],
  };
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce({ ok: true, json: async () => response })
      .mockResolvedValueOnce({
        ok: true,
        json: async () => ({
          ...response,
          action_decisions: [{ ...action, external_order_allowed: true }],
        }),
      }),
  );
  render(<GroupMonitor runId="run" view={view} lane="mixed" />);
  const button = screen.getByRole("button", {
    name: "원본 검증 및 상세 조건 조회",
  });
  fireEvent.click(button);
  expect(await screen.findByText("source_trading_denied")).toBeInTheDocument();
  expect(screen.getByText("order · rejected")).toBeInTheDocument();
  fireEvent.click(button);
  expect(await screen.findByText(/상세 조회 불가/)).toBeInTheDocument();
  expect(screen.queryByText("source_trading_denied")).not.toBeInTheDocument();
});

test("normal RunLiveMonitor explains only last-result retention of a uniquely pinned latch", () => {
  class FixtureStream extends EventTarget {
    static instances: FixtureStream[] = [];
    constructor() {
      super();
      FixtureStream.instances.push(this);
    }
    close() {}
  }
  vi.stubGlobal("EventSource", FixtureStream);
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const time = "2026-12-01T01:02:03.456789Z";
  const pinned: GraphRecord = {
    approval_hash: "a".repeat(64),
    data: {
      workflow_id: "synthetic-latch",
      workflow_version: 1,
      name: "Latch example",
      schema_version: 2,
      fixture_only: true,
      mode: "DRY_RUN",
      priority: 50,
      reset_policy: {
        business_days: 1,
        calendar_id: "XNYS",
        calendar_version: "fixture-1",
        timezone: "America/New_York",
      },
      nodes: [
        {
          node_id: "hold",
          node_type: "latch",
          node_schema_version: 1,
          config: { hits: 1 },
        },
        {
          node_id: "other",
          node_type: "condition_result",
          node_schema_version: 1,
          config: {},
        },
      ],
      edges: [],
    },
  };
  const result = (
    raw: NodeResult["raw"],
    extras: Partial<NodeResult> = {},
  ): NodeResult => ({
    raw,
    effective: "TRUE",
    reason: "latched",
    hits: 1,
    input_refs: [],
    ...extras,
  });
  const latch: NodeView = {
    node_id: "hold",
    kind: "latch",
    operator: null,
    required_hits: 1,
    expires_at: null,
    result: result("FALSE"),
  };
  const view: RunLiveView = {
    as_of: time,
    mode: "DRY_RUN",
    workflow_id: pinned.data.workflow_id,
    workflow_version: 1,
    approval_hash: pinned.approval_hash,
    run_id: "normal-fixture",
    clock: { status: "manual", due_now: false },
    committed_enrolled: false,
    stopped: false,
    stop_reason: null,
    evaluation_seq: 2,
    evaluation_at: time,
    next_reset_at: null,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
    nodes: [latch],
    condition_summary: [{ node_id: "hold", inputs: [], edges: [] }],
  };
  const { rerender } = render(
    <RunLiveMonitor runId={view.run_id} pinned={pinned} />,
  );
  let sequence = -1;
  function show(payload: unknown) {
    sequence++;
    act(() =>
      FixtureStream.instances[0]!.dispatchEvent(
        new MessageEvent(
          sequence === 0 ? "workflow.snapshot" : "workflow.delta",
          {
            data: JSON.stringify({
              schema_version: 1,
              mode: "DRY_RUN",
              sequence,
              as_of: time,
              data: payload,
              ...(sequence ? { base_sequence: sequence - 1 } : {}),
            }),
          },
        ),
      ),
    );
  }
  const notes = () => screen.queryAllByText(/달성 후 유지/);
  show({ ...view, nodes: [latch, { ...latch, node_id: "other" }] });
  expect(notes()).toHaveLength(1);
  expect(notes()[0]).toHaveTextContent(/^달성 후 유지$/);
  expect(
    within(
      screen.getByRole("region", { name: "연결 조건식 요약" }),
    ).queryByText(/달성 후 유지/),
  ).not.toBeInTheDocument();
  show({ ...view, nodes: [{ ...latch, result: result("UNKNOWN") }] });
  expect(notes()).toHaveLength(1);
  expect(notes()[0]).toHaveTextContent(/^달성 후 유지 · 원본 확인 불가$/);
  expect(
    screen.getByText("UNKNOWN / TRUE", { exact: true }),
  ).toBeInTheDocument();

  const unsupported = [
    { ...view, nodes: [{ ...latch, result: result("TRUE") }] },
    { ...view, nodes: [{ ...latch, result: result("SKIPPED") }] },
    {
      ...view,
      nodes: [
        {
          ...latch,
          result: result("FALSE", {
            reason: "latch_absolute_expired",
            hits: 99,
          }),
        },
      ],
    },
    {
      ...view,
      nodes: [
        {
          ...latch,
          result: result("UNKNOWN", { effective: "UNKNOWN", hits: 99 }),
        },
      ],
    },
    { ...view, nodes: [{ ...latch, result: null }] },
    { ...view, nodes: [{ ...latch, kind: "controlled_loop" }] },
    { ...view, stopped: true },
    { ...view, stopped: undefined },
    { ...view, committed_enrolled: true },
    { ...view, committed_enrolled: undefined },
    { ...view, evaluation_seq: 0 },
    { ...view, workflow_version: 2 },
    { ...view, approval_hash: "b".repeat(64) },
    { ...view, run_id: "unrelated-run" },
  ];
  for (const payload of unsupported) {
    show(payload);
    expect(notes()).toHaveLength(0);
  }
  show(view);
  expect(notes()).toHaveLength(1);
  rerender(<RunLiveMonitor runId={view.run_id} />);
  expect(notes()).toHaveLength(0);
  expect(screen.getByText("FALSE / TRUE", { exact: true })).toBeInTheDocument();
  rerender(<RunLiveMonitor runId="new-run" pinned={pinned} />);
  expect(notes()).toHaveLength(0);
  expect(fetch).not.toHaveBeenCalled();
});

test("run overview binds each evaluation timestamp to only that exact accepted REST row", async () => {
  vi.stubGlobal("EventSource", undefined);
  const snapshotAt = "2026-12-01T01:10:00Z";
  const firstAt = "2026-12-01T01:02:01.123456Z";
  const secondAt = "2026-11-30T20:02:03.654321-05:00";
  const wire = [
    ["same-name-a", "MANUAL", 1, firstAt, firstAt],
    ["same-name-b", "STOPPED", 7, secondAt, secondAt],
    [
      "committed-state",
      "COMMITTED_BLOCKED",
      Number.MAX_SAFE_INTEGER,
      firstAt,
      firstAt,
    ],
    ["committed-no-state", "COMMITTED", 0, null, "none"],
    ["no-eval", "MANUAL", 0, null, "none"],
    ["with-null", "WAITING", 2, null, "unknown"],
    ["wire-field-omitted", "RUNNING", 3, undefined, "unknown"],
    ["malformed", "MONITORING", 5, "2026-02-30T01:02:03Z", "unknown"],
    ["zone-less", "MANUAL", 2, "2026-12-01T01:02:03", "unknown"],
    ["false-zero", "MANUAL", 0, firstAt, null],
    ["missing-zero", "MANUAL", 0, undefined, null],
    ["fraction", "MANUAL", 0.5, secondAt, null],
    ["negative", "MANUAL", -1, secondAt, null],
    ["unsafe", "MANUAL", Number.MAX_SAFE_INTEGER + 1, secondAt, null],
    ["string", "MANUAL", "1", firstAt, null],
  ] as const;
  const data = wire.map(([run_id, status, evaluation_seq, evaluation_at]) => ({
    run_id,
    status,
    evaluation_seq,
    evaluation_at,
    name: "Same definition",
    workflow_id: "same-definition",
    workflow_version: 1,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
    next_due: snapshotAt,
  }));
  const fetch = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({
      mode: "DRY_RUN",
      as_of: snapshotAt,
      active_definitions: 1,
      active_runs: 1,
      clock_pool_healthy: false,
      inbox_pool_healthy: false,
      data,
      next_cursor: null,
    }),
  });
  vi.stubGlobal("fetch", fetch);

  const select = vi.fn();
  render(
    <MemoryRouter>
      <RunMonitor onSelect={select} disabled={false} />
    </MemoryRouter>,
  );
  const button = (id: string) =>
    screen.getByRole("button", {
      name: "Same definition v1 · " + id,
    });
  await screen.findByRole("button", {
    name: "Same definition v1 · same-name-a",
  });
  for (const [id, , , , expected] of wire) {
    const row = button(id).parentElement!;
    const indicator = row.querySelector("time");
    const text = within(row);
    if (expected === "none") {
      expect(text.getByText("실행 상태 평가 기록 없음")).toBeInTheDocument();
      expect(indicator).toBeNull();
    } else if (expected === "unknown") {
      expect(
        text.getByText("실행 상태 평가 시각 확인 불가"),
      ).toBeInTheDocument();
      expect(indicator).toBeNull();
    } else if (expected === null) {
      expect(text.queryByText(/실행 상태 평가/)).not.toBeInTheDocument();
      expect(indicator).toBeNull();
    } else {
      expect(indicator).toHaveAttribute("datetime", expected);
      expect(indicator).toHaveTextContent(expected);
    }
  }
  expect(screen.getByText(/활성 집계 스냅샷 수신 기준/)).toHaveTextContent(
    snapshotAt,
  );
  expect(select).not.toHaveBeenCalled();
  fireEvent.click(button("same-name-a"));
  expect(select).toHaveBeenCalledExactlyOnceWith(data[0]);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    "/api/v1/strategy/dry-runs?after=&limit=20",
  ]);
});

test("active RunMonitor rejects unfiltered wire rows and uses its own first-page REST query", async () => {
  vi.stubGlobal("EventSource", undefined);
  const at = "2026-12-01T01:02:03Z";
  const row = (id: string, status: string) => ({
    run_id: id,
    status,
    workflow_id: "run-monitor-fixture",
    workflow_version: 1,
    name: "Saved",
    evaluation_seq: 0,
    evaluation_at: null,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
    next_due: null,
  });
  const page = (
    data: ReturnType<typeof row>[],
    next_cursor: string | null = null,
  ) => ({
    mode: "DRY_RUN",
    as_of: at,
    active_definitions: 1,
    active_runs: 2,
    clock_pool_healthy: false,
    inbox_pool_healthy: false,
    data,
    next_cursor,
  });
  const stopped = row("stopped", "STOPPED");
  const fetch = vi
    .fn()
    .mockResolvedValueOnce({ ok: true, json: async () => page([stopped]) })
    .mockResolvedValueOnce({
      ok: true,
      json: async () => page([stopped], "stopped"),
    })
    .mockResolvedValueOnce({
      ok: true,
      json: async () => page([row("queued", "QUEUED")]),
    })
    .mockResolvedValueOnce({
      ok: true,
      json: async () => page([row("waiting", "WAITING")]),
    });
  vi.stubGlobal("fetch", fetch);

  const select = vi.fn();
  render(
    <MemoryRouter initialEntries={["/workflows?active_only=true#run-monitor"]}>
      <RunMonitor onSelect={select} disabled={false} />
    </MemoryRouter>,
  );
  const active = () => screen.getByRole("button", { name: "활성 실행만" });
  const all = () => screen.getByRole("button", { name: "전체 실행" });
  expect(active()).toHaveAttribute("aria-pressed", "true");
  expect(
    await screen.findByText("조회 불가 (인증 또는 저장소 확인 필요)"),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "Saved v1 · stopped" }),
  ).not.toBeInTheDocument();

  fireEvent.click(all());
  expect(all()).toHaveAttribute("aria-pressed", "true");
  expect(
    await screen.findByRole("button", { name: "Saved v1 · stopped" }),
  ).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "다음 실행 페이지" }));
  expect(
    await screen.findByRole("button", { name: "Saved v1 · queued" }),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "첫 페이지" })).toBeInTheDocument();
  fireEvent.click(active());
  expect(
    screen.queryByRole("button", { name: "Saved v1 · queued" }),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "첫 페이지" }),
  ).not.toBeInTheDocument();
  expect(
    await screen.findByRole("button", { name: "Saved v1 · waiting" }),
  ).toBeInTheDocument();
  expect(screen.getByText("활성 정의 1개 · 활성 실행 2개")).toBeInTheDocument();
  expect(select).not.toHaveBeenCalled();
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    "/api/v1/strategy/dry-runs?after=&limit=20&active_only=true",
    "/api/v1/strategy/dry-runs?after=&limit=20",
    "/api/v1/strategy/dry-runs?after=stopped&limit=20",
    "/api/v1/strategy/dry-runs?after=&limit=20&active_only=true",
  ]);
});

test("run monitor marks only the exact visible opened row without activating it", async () => {
  vi.stubGlobal("EventSource", undefined);
  const row = (id: string, status: "RUNNING" | "STOPPED") => ({
    run_id: id,
    workflow_id: "same-definition",
    workflow_version: 1,
    name: "Saved run",
    status,
    evaluation_seq: 0,
    evaluation_at: null,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
    next_due: null,
  });
  const a = row("first", "RUNNING");
  const b = row("second", "STOPPED");
  const fetch = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({
      mode: "DRY_RUN",
      as_of: "2026-12-01T01:02:03Z",
      active_definitions: 1,
      active_runs: 1,
      clock_pool_healthy: false,
      inbox_pool_healthy: false,
      data: [a, b],
      next_cursor: null,
    }),
  });
  vi.stubGlobal("fetch", fetch);
  const select = vi.fn();
  const ui = (
    openedRun?: Pick<typeof a, "run_id" | "workflow_id" | "workflow_version">,
  ) => (
    <MemoryRouter>
      <RunMonitor onSelect={select} disabled={false} openedRun={openedRun} />
    </MemoryRouter>
  );
  const { rerender } = render(ui());
  const first = await screen.findByRole("button", {
    name: "Saved run v1 · first",
  });
  const second = screen.getByRole("button", { name: "Saved run v1 · second" });
  expect(first).not.toHaveAttribute("aria-current");
  expect(second).not.toHaveAttribute("aria-current");
  rerender(ui(a));
  expect(first).toHaveAttribute("aria-current", "true");
  expect(second).not.toHaveAttribute("aria-current");
  expect(screen.getAllByText("상세 열림")).toHaveLength(1);

  for (const wrong of [
    { ...a, workflow_id: "other-definition" },
    { ...a, workflow_version: 2 },
    { ...a, run_id: "not-on-page" },
    undefined,
  ]) {
    rerender(ui(wrong));
    expect(first).not.toHaveAttribute("aria-current");
    expect(second).not.toHaveAttribute("aria-current");
    expect(screen.queryByText("상세 열림")).not.toBeInTheDocument();
  }
  rerender(ui(b));
  expect(second).toHaveAttribute("aria-current", "true");
  expect(first).not.toHaveAttribute("aria-current");
  expect(screen.getAllByText("상세 열림")).toHaveLength(1);
  expect(select).not.toHaveBeenCalled();
  expect(fetch).toHaveBeenCalledTimes(1);
});

test("opened exact stopped monitor shows only allowlisted durable reason evidence", () => {
  const streams: EventTarget[] = [];
  class FixtureStream extends EventTarget {
    constructor() {
      super();
      streams.push(this);
    }
    close() {}
  }
  vi.stubGlobal("EventSource", FixtureStream);
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const at = "2026-12-01T01:00:00Z";
  const pin: GraphRecord = {
    approval_hash: "e".repeat(64),
    data: {
      workflow_id: "stop-proof",
      workflow_version: 1,
      name: "Stopped Graph",
      schema_version: 2,
      mode: "DRY_RUN",
      fixture_only: true,
      priority: 50,
      reset_policy: {
        business_days: 1,
        calendar_id: "XNYS",
        calendar_version: "fixture-1",
        timezone: "America/New_York",
      },
      nodes: [
        {
          node_id: "out",
          node_type: "condition_result",
          node_schema_version: 1,
          config: {},
        },
      ],
      edges: [],
    },
  };
  const view: RunLiveView = {
    run_id: "stop-proof-run",
    workflow_id: pin.data.workflow_id,
    workflow_version: 1,
    approval_hash: pin.approval_hash,
    mode: "DRY_RUN",
    as_of: at,
    clock: { status: "stopped", due_now: false },
    committed_enrolled: false,
    evaluation_seq: 0,
    evaluation_at: null,
    next_reset_at: null,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
    condition_summary: [],
    nodes: [],
    stopped: true,
    stop_reason: "operator",
  };
  const { rerender } = render(
    <RunLiveMonitor runId={view.run_id} pinned={pin} />,
  );
  const reason = () => screen.queryByText(/^중단 사유 · /);
  let sequence = -1;
  function show(data: unknown) {
    sequence++;
    act(() =>
      streams[0]!.dispatchEvent(
        new MessageEvent(sequence ? "workflow.delta" : "workflow.snapshot", {
          data: JSON.stringify({
            schema_version: 1,
            mode: "DRY_RUN",
            sequence,
            as_of: at,
            data,
            ...(sequence ? { base_sequence: sequence - 1 } : {}),
          }),
        }),
      ),
    );
  }
  expect(reason()).not.toBeInTheDocument();
  show(view);
  expect(reason()).toHaveTextContent("중단 사유 · 명시적 중단 요청");
  show({
    ...view,
    evaluation_seq: 3,
    committed_enrolled: true,
    stop_reason: "interrupt",
  });
  expect(reason()).toHaveTextContent("중단 사유 · 중단 조건 충족");
  for (const value of [
    null,
    undefined,
    "OPERATOR",
    "operator ",
    "private-reason-marker",
    { code: "interrupt" },
  ]) {
    show({ ...view, stop_reason: value });
    expect(reason()).toHaveTextContent("중단 사유 · 확인 불가");
    expect(screen.queryByText(/private-reason-marker/)).not.toBeInTheDocument();
  }
  for (const data of [
    { ...view, stopped: false },
    { ...view, stopped: "true" },
    { ...view, stopped: 1 },
    { ...view, run_id: "other-run" },
    { ...view, workflow_id: "other-workflow" },
    { ...view, workflow_version: 2 },
    { ...view, approval_hash: "a".repeat(64) },
  ]) {
    show(data);
    expect(reason()).not.toBeInTheDocument();
  }

  show(view);
  expect(reason()).toBeInTheDocument();
  rerender(<RunLiveMonitor runId={view.run_id} />);
  expect(reason()).not.toBeInTheDocument();
  expect(screen.getByText(/리셋 주기 0 · 중단/)).toBeInTheDocument();

  const malformedPin = { ...pin, approval_hash: pin.approval_hash + "\n" };
  rerender(<RunLiveMonitor runId={view.run_id} pinned={malformedPin} />);
  show({ ...view, approval_hash: malformedPin.approval_hash });
  expect(reason()).not.toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
});

test("level comparisons use only exact accepted recent fixture observations and pinned operands", () => {
  class FixtureStream extends EventTarget {
    static instances: FixtureStream[] = [];
    constructor() {
      super();
      FixtureStream.instances.push(this);
    }
    close() {}
  }
  vi.stubGlobal("EventSource", FixtureStream);
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  const at = "2026-12-01T01:02:03.456789Z";
  const samples = [
    ["GTE", "≥", "0", "10", "FALSE"],
    ["LTE", "≤", "-0.125000000000000000000000001", "-0.125", "TRUE"],
    ["GT", ">", "12345678901234567890.1", "12345678901234567890", "TRUE"],
    ["LT", "<", "1", "2", "TRUE"],
    ["EQ", "=", "2", "2", "TRUE"],
  ] as const;
  const graphNodes = samples.map(
    ([operator, , , threshold], i) =>
      ({
        node_id: "indicator-" + i,
        node_type: "indicator",
        node_schema_version: 1,
        config: {
          series_id: "fixture-" + i,
          unit: "index",
          threshold,
          operator,
          trigger: "level",
          freshness_seconds: 60,
        },
      }) as const,
  );
  const pinned: GraphRecord = {
    approval_hash: "a".repeat(64),
    data: {
      workflow_id: "level-workflow",
      workflow_version: 1,
      name: "Level example",
      schema_version: 2,
      mode: "DRY_RUN",
      fixture_only: true,
      priority: 50,
      reset_policy: {
        business_days: 1,
        calendar_id: "XNYS",
        calendar_version: "fixture-1",
        timezone: "America/New_York",
      },
      nodes: graphNodes,
      edges: [],
    },
  };
  const nodes: NodeView[] = samples.map(([, , value, , truth], i) => ({
    node_id: "indicator-" + i,
    kind: "indicator",
    operator: null,
    required_hits: null,
    expires_at: null,
    result: {
      raw: truth,
      effective: truth,
      value,
      reason: "evaluated",
      hits: 0,
      input_refs: ["unshown-fixture-proof-" + i],
    },
  }));
  const view: RunLiveView = {
    as_of: at,
    mode: "DRY_RUN",
    workflow_id: pinned.data.workflow_id,
    workflow_version: 1,
    approval_hash: pinned.approval_hash,
    run_id: "normal-level-frame",
    clock: { status: "manual", due_now: false },
    committed_enrolled: false,
    stopped: false,
    stop_reason: null,
    evaluation_seq: 7,
    evaluation_at: at,
    next_reset_at: null,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
    nodes,
    condition_summary: [{ node_id: "indicator-0", inputs: [], edges: [] }],
  };
  const { rerender } = render(
    <RunLiveMonitor runId={view.run_id} pinned={pinned} />,
  );
  let sequence = -1;
  function show(data: unknown) {
    sequence++;
    act(() =>
      FixtureStream.instances[0]!.dispatchEvent(
        new MessageEvent(sequence ? "workflow.delta" : "workflow.snapshot", {
          data: JSON.stringify({
            schema_version: 1,
            mode: "DRY_RUN",
            sequence,
            as_of: at,
            ...(sequence ? { base_sequence: sequence - 1 } : {}),
            data,
          }),
        }),
      ),
    );
  }
  const found = () =>
    screen.queryAllByRole("group", { name: "합성 지표 평가 근거" });
  expect(found()).toHaveLength(0);
  show(view);
  expect(found()).toHaveLength(5);
  for (const [, symbol, value, threshold] of samples) {
    const observed = screen.getByText(
      "마지막 합성 평가 관측값 · " + value + " index",
    );
    expect(observed.parentElement).toHaveTextContent(
      "고정 비교 기준 · " + symbol + " " + threshold + " index",
    );
  }
  expect(screen.queryByText(/unshown-fixture-proof/)).not.toBeInTheDocument();
  expect(
    within(
      screen.getByRole("region", { name: "연결 조건식 요약" }),
    ).queryByRole("group", { name: "합성 지표 평가 근거" }),
  ).not.toBeInTheDocument();

  const node = nodes[0]!;
  const saved = graphNodes[0]!;
  const single = { ...view, nodes: [node] };
  for (const patch of [
    { stopped: true },
    { stopped: undefined },
    { committed_enrolled: true },
    { committed_enrolled: undefined },
    { clock: { ...view.clock, status: "failed" } },
    { evaluation_seq: 0 },
    { evaluation_at: "2026-02-30T01:00:00Z" },
    { evaluation_at: null },
    { workflow_id: "foreign-workflow" },
    { workflow_version: 2 },
    { approval_hash: "b".repeat(64) },
    { run_id: "other-run" },
  ]) {
    show({ ...single, ...patch });
    expect(found()).toHaveLength(0);
  }

  for (const patch of [
    { raw: "UNKNOWN" },
    { raw: "SKIPPED" },
    { effective: "TRUE" },
    { reason: "same_observation" },
    { reason: "invalid_input" },
    { input_refs: [] },
    { input_refs: ["unshown-fixture-proof-0", "ambiguous"] },
    { input_refs: ["invalid ref"] },
    { value: null },
    { value: 0 },
    { value: "0.00" },
    { value: "-0" },
    { value: "1e2" },
    { value: "0\n" },
    { value: "1".repeat(129) },
  ]) {
    show({
      ...single,
      nodes: [{ ...node, result: { ...node.result, ...patch } }],
    });
    expect(found()).toHaveLength(0);
  }
  show({ ...single, nodes: [{ ...node, kind: "latch" }] });
  expect(found()).toHaveLength(0);
  show({ ...single, nodes: [{ ...node, node_id: "different" }] });
  expect(found()).toHaveLength(0);

  show({ ...single, clock: { ...view.clock, status: "active" } });
  expect(found()).toHaveLength(1);
  for (const patch of [
    { trigger: "cross_up" },
    { trigger: "cross_down" },
    { trigger: "change_pct" },
    { trigger: "reverse_down" },
    { trigger: "reverse_up" },
    { operator: "BETWEEN", upper: "11" },
    { operator: "constructor" },
    { operator: ["GTE"] },
    { operator: 1 },
    { operator: { toString: "malformed" } },
    { series_id: "malformed series" },
    { unit: "different unit" },
    { unit: null },
    { threshold: "10 " },
    { threshold: 10 },
    { reversal: "1" },
  ]) {
    const wrongGraph = {
      ...pinned,
      data: {
        ...pinned.data,
        nodes: [{ ...saved, config: { ...saved.config, ...patch } }],
      },
    };
    rerender(
      <RunLiveMonitor runId={view.run_id} pinned={wrongGraph as GraphRecord} />,
    );
    expect(found()).toHaveLength(0);
  }
  rerender(
    <RunLiveMonitor
      runId={view.run_id}
      pinned={{ ...pinned, data: { ...pinned.data, nodes: [saved, saved] } }}
    />,
  );
  expect(found()).toHaveLength(0);
  rerender(
    <RunLiveMonitor
      runId={view.run_id}
      pinned={pinned}
      suppressLevelComparison
    />,
  );
  expect(found()).toHaveLength(0);
  rerender(<RunLiveMonitor runId={view.run_id} />);
  expect(found()).toHaveLength(0);
  expect(
    screen.getAllByText("FALSE / FALSE", { exact: true }).length,
  ).toBeGreaterThan(0);
  rerender(<RunLiveMonitor runId={view.run_id} pinned={pinned} />);
  expect(found()).toHaveLength(1);
  rerender(<RunLiveMonitor runId="new-exact-run" pinned={pinned} />);
  expect(found()).toHaveLength(0);
  expect(fetch).not.toHaveBeenCalled();
});
