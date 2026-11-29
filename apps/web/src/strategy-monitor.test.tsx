import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import type { RunLiveView } from "./strategy-api";
import { CommittedMonitor, ConditionOverview } from "./strategy-monitor";

afterEach(cleanup);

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
