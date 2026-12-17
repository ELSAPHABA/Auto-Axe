import { expect, test } from "vitest";
import type { Graph, GraphEdge, GraphNode } from "./strategy-api";
import { connectionIssue, workflowPorts } from "./strategy-connections";

const node = (
  node_id: string,
  node_type: GraphNode["node_type"],
  config = {},
) => ({ node_id, node_type, node_schema_version: 1, config }) as GraphNode;
const edge = (
  source_node_id: string,
  target_node_id: string,
  source_port: GraphEdge["source_port"] = "result",
  target_port: GraphEdge["target_port"] = "condition",
): GraphEdge => ({
  edge_id: `${source_node_id}-${source_port}-${target_node_id}-${target_port}`,
  source_node_id,
  target_node_id,
  source_port,
  target_port,
});
const graph = (edges: GraphEdge[] = []) =>
  ({
    nodes: [
      node("a", "indicator"),
      node("b", "indicator"),
      node("logic", "logic", { operator: "AND" }),
      node("not", "logic", { operator: "NOT" }),
      node("branch", "branch"),
      node("switch", "switch", { case_count: 2 }),
      node("loop", "controlled_loop"),
      node("stop", "stop"),
      node("out", "condition_result"),
    ],
    edges,
  }) as Graph;

test("permits valid incremental edits without requiring complete graph arity", () => {
  expect(connectionIssue(graph(), edge("a", "logic"))).toBeNull();
  expect(
    connectionIssue(graph([edge("a", "logic")]), edge("b", "logic")),
  ).toBeNull();
  expect(
    connectionIssue(graph(), edge("a", "switch", "result", "case_2")),
  ).toBeNull();
  expect(
    connectionIssue(graph(), edge("branch", "b", "true", "activation")),
  ).toBeNull();
  expect(connectionIssue(graph(), edge("a", "stop"))).toBeNull();
});

test("rejects missing references, terminal outputs, wrong ports and duplicate edges", () => {
  for (const invalid of [
    edge("missing", "logic"),
    edge("a", "a"),
    edge("stop", "logic"),
    edge("a", "logic", "true"),
    edge("switch", "logic"),
    edge("switch", "logic", "case_3"),
    edge("a", "switch"),
    edge("a", "switch", "result", "case_3"),
    edge("a", "b"),
    edge("a", "logic", "result", "activation"),
    edge("a", "logic", "result", "case_1"),
  ])
    expect(connectionIssue(graph(), invalid)).not.toBeNull();
  expect(
    connectionIssue(graph([edge("a", "logic")]), edge("a", "logic")),
  ).not.toBeNull();
});

test("rejects oversubscribed single inputs and cycles, permits fan-in", () => {
  for (const [existing, candidate] of [
    [edge("a", "not"), edge("b", "not")],
    [edge("a", "out"), edge("b", "out")],
    [
      edge("a", "switch", "result", "case_1"),
      edge("b", "switch", "result", "case_1"),
    ],
    [
      edge("a", "b", "result", "activation"),
      edge("logic", "b", "result", "activation"),
    ],
    [edge("a", "logic"), edge("logic", "a", "result", "activation")],
  ] as const)
    expect(connectionIssue(graph([existing]), candidate)).not.toBeNull();
  expect(
    connectionIssue(graph([edge("a", "logic")]), edge("b", "logic")),
  ).toBeNull();
});

test("independent Stop checks traverse upstream paths even when added in reverse order", () => {
  expect(
    connectionIssue(graph(), edge("branch", "stop", "true")),
  ).not.toBeNull();
  expect(
    connectionIssue(graph([edge("logic", "stop")]), edge("branch", "logic")),
  ).not.toBeNull();
  expect(
    connectionIssue(
      graph([edge("logic", "stop"), edge("a", "logic")]),
      edge("b", "a", "result", "activation"),
    ),
  ).not.toBeNull();
  expect(
    connectionIssue(
      graph([edge("a", "logic"), edge("b", "logic")]),
      edge("logic", "stop"),
    ),
  ).toBeNull();
});

test("shared port descriptions use the same strict case and kind bounds as the connection guard", () => {
  expect(workflowPorts("indicator")).toEqual({
    inputs: ["activation"],
    outputs: ["result"],
  });
  expect(workflowPorts("workflow_condition")).toEqual({
    inputs: ["activation"],
    outputs: ["result"],
  });
  expect(workflowPorts("branch")).toEqual({
    inputs: ["condition"],
    outputs: ["result", "true", "false", "unknown"],
  });
  expect(workflowPorts("latch")).toEqual({
    inputs: ["condition", "activation"],
    outputs: ["result"],
  });
  expect(workflowPorts("stop")).toEqual({ inputs: ["condition"], outputs: [] });
  expect(workflowPorts("condition_result")).toEqual({
    inputs: ["condition"],
    outputs: [],
  });
  expect(workflowPorts("switch", 2)).toEqual({
    inputs: ["case_1", "case_2"],
    outputs: ["case_1", "case_2", "default", "unknown"],
  });
  expect(workflowPorts("switch", 8).inputs).toHaveLength(8);
  for (const invalid of [undefined, NaN, -1, 1, 2.5, 9])
    expect(workflowPorts("switch", invalid)).toEqual({
      inputs: [],
      outputs: ["default", "unknown"],
    });
});
