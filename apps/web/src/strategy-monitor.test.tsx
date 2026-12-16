import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { GraphRecord, RunLiveView } from "./strategy-api";
import {
  CommittedMonitor,
  ConditionOverview,
  GroupMonitor,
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

test("mixed monitor binds the frame, parent and recorded child to the imported definition", async () => {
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
