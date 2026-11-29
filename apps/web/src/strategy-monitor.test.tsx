import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import type { RunLiveView } from "./strategy-api";
import { ConditionOverview } from "./strategy-monitor";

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
