import { expect, test } from "vitest";
import type { Graph, GraphNode } from "./strategy-api";
import {
  captureSelection,
  pasteSelection,
  removeSelection,
  replaceConfig,
} from "./strategy-draft-edit";

const n = (node_id: string, node_type: GraphNode["node_type"], config = {}) =>
  ({ node_id, node_type, config, node_schema_version: 1 }) as GraphNode;
const graph: Graph = {
  workflow_id: "workflow",
  workflow_version: 1,
  schema_version: 2,
  name: "Draft",
  priority: 50,
  reset_policy: {
    business_days: 1,
    calendar_id: "XNYS",
    calendar_version: "xnys_regular_2024_2028_reviewed_20261129",
    timezone: "America/New_York",
  },
  fixture_only: true,
  mode: "DRY_RUN",
  nodes: [
    n("a", "indicator"),
    n("b", "switch", { case_count: 3 }),
    n("c", "condition_result"),
  ],
  edges: [
    {
      edge_id: "ab",
      source_node_id: "a",
      target_node_id: "b",
      source_port: "result",
      target_port: "case_3",
    },
    {
      edge_id: "bc",
      source_node_id: "b",
      target_node_id: "c",
      source_port: "case_3",
      target_port: "condition",
    },
  ],
  presentation: {
    a: { x: 10, y: 20 },
    b: { x: 30, y: 40 },
    c: { x: 50, y: 60 },
  },
};

test("copy and paste remap only internal edges and preserve pins without editing the source", () => {
  const selected = captureSelection(graph, ["a", "b"]);
  let id = 0;
  const result = pasteSelection(
    graph,
    selected,
    (prefix) => prefix + "-" + ++id,
  );
  expect(result.ids).toEqual(["n-1", "n-2"]);
  expect(result.graph.nodes).toHaveLength(5);
  expect(result.graph.edges).toHaveLength(3);
  expect(result.graph.edges.at(-1)).toEqual({
    ...graph.edges[0],
    edge_id: "edge-3",
    source_node_id: "n-1",
    target_node_id: "n-2",
  });
  expect(result.graph.nodes.at(-1)?.config).toEqual({ case_count: 3 });
  expect(result.graph.presentation?.["n-1"]).toEqual({ x: 40, y: 50 });
  expect(graph.nodes).toHaveLength(3);
  expect(graph.edges).toHaveLength(2);
});

test("atomic deletion removes all selected nodes, positions and incident edges", () => {
  const result = removeSelection(graph, ["a", "b"]);
  expect(result.nodes.map((n) => n.node_id)).toEqual(["c"]);
  expect(result.edges).toEqual([]);
  expect(result.presentation).toEqual({ c: { x: 50, y: 60 } });
});

test("configuration cannot invalidate existing connections or introduce a self reference", () => {
  expect(() => replaceConfig(graph, "b", { case_count: 2 })).toThrow();
  expect(replaceConfig(graph, "b", { case_count: 4 }).nodes[1]?.config).toEqual(
    { case_count: 4 },
  );
  const ref = {
    ...graph,
    nodes: [
      n("r", "workflow_condition", {
        workflow_id: "other",
        workflow_version: 1,
        approval_hash: "a".repeat(64),
      }),
    ],
    edges: [],
  };
  expect(() =>
    replaceConfig(ref, "r", {
      workflow_id: "workflow",
      workflow_version: 1,
      approval_hash: "a".repeat(64),
    }),
  ).toThrow();
});

test("pasting refuses capacity overflow instead of partially copying", () => {
  const crowded = {
    ...graph,
    nodes: Array.from({ length: 99 }, (_, i) => n("n" + i, "indicator")),
    edges: [],
    presentation: {},
  };
  expect(() =>
    pasteSelection(crowded, captureSelection(graph, ["a", "b"]), () => "new"),
  ).toThrow();
});
