import { expect, test } from "vitest";
import type { Graph, GraphNode } from "./strategy-api";
import {
  alignSelection,
  captureSelection,
  clonedWorkflowName,
  draftNodePosition,
  pasteSelection,
  removeSelection,
  replaceConfig,
} from "./strategy-draft-edit";
import { sameDefinition } from "./strategy-paths";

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

test("Workflow clone reserves the suffix without splitting a code point", () => {
  const retained = "가".repeat(124) + "🧪";
  const full = retained + "끝한값";
  const cloned = clonedWorkflowName(full);
  expect([...full]).toHaveLength(128);
  expect(cloned).toBe(retained + " 복제");
  expect([...cloned]).toHaveLength(128);
  expect(cloned).toHaveLength(129);
  expect(clonedWorkflowName(" 짧은 이름 ")).toBe(" 짧은 이름  복제");
});

test("overlong Workflow clone prefixes respect Graph whitespace", () => {
  const retained = "가".repeat(124) + "🧪";
  expect(clonedWorkflowName("\u0085".repeat(130) + retained + "끝한값")).toBe(
    retained + " 복제",
  );
  expect(clonedWorkflowName("가".repeat(124) + "\u0085끝한값")).toBe(
    "가".repeat(124) + " 복제",
  );
  const bom = "\uFEFF" + "가".repeat(123) + "🧪";
  expect(clonedWorkflowName(bom + "끝한값")).toBe(bom + " 복제");
  const cutBom = "가".repeat(124) + "\uFEFF";
  expect(clonedWorkflowName(cutBom + "끝한값")).toBe(cutBom + " 복제");
});

test("alignment uses only selected minima and changes only the requested coordinate", () => {
  const original: Graph = {
    ...graph,
    presentation: {
      a: { x: 10, y: 70 },
      b: { x: 30, y: 40 },
      c: { x: -90, y: -80 },
    },
  };
  const left = alignSelection(original, ["b", "missing", "a", "b"], "x");
  const top = alignSelection(original, ["b", "a"], "y");
  expect(left.presentation).toEqual({
    a: { x: 10, y: 70 },
    b: { x: 10, y: 40 },
    c: { x: -90, y: -80 },
  });
  expect(top.presentation).toEqual({
    a: { x: 10, y: 40 },
    b: { x: 30, y: 40 },
    c: { x: -90, y: -80 },
  });
  expect(left.presentation?.["a"]).toBe(original.presentation?.["a"]);
  expect(left.presentation?.["c"]).toBe(original.presentation?.["c"]);
  expect(left.nodes).toBe(original.nodes);
  expect(left.edges).toBe(original.edges);
  expect(sameDefinition(left, original)).toBe(true);
  expect(sameDefinition(top, original)).toBe(true);
  expect(original.presentation?.["b"]).toEqual({ x: 30, y: 40 });
  expect(alignSelection(left, ["a", "b"], "x")).toBe(left);
  expect(alignSelection(top, ["b", "a"], "y")).toBe(top);
});

test("canvas and clipboard fallbacks align without materializing unmoved coordinates", () => {
  const original: Graph = { ...graph, presentation: { c: { x: -9, y: -8 } } };
  expect(draftNodePosition(original.presentation, "b", 1)).toEqual({
    x: 180,
    y: 50,
  });
  expect(captureSelection(original, ["b"]).presentation).toEqual({
    b: { x: 180, y: 50 },
  });
  expect(alignSelection(original, ["a", "b"], "y")).toBe(original);
  expect(alignSelection(original, ["a", "b"], "x").presentation).toEqual({
    b: { x: 0, y: 50 },
    c: { x: -9, y: -8 },
  });
  expect(alignSelection(original, [], "x")).toBe(original);
  expect(alignSelection(original, ["b", "b", "missing"], "x")).toBe(original);
});

test("alignment leaves the whole edit unchanged when a selected coordinate is not finite", () => {
  const original: Graph = {
    ...graph,
    presentation: {
      ...graph.presentation,
      b: { x: 30, y: Number.POSITIVE_INFINITY },
    },
  };
  expect(alignSelection(original, ["a", "b"], "x")).toBe(original);
  expect(alignSelection(original, ["a", "b"], "y")).toBe(original);
});

test("alignment leaves ambiguous imported selections untouched", () => {
  const ambiguous: Graph = {
    ...graph,
    nodes: [...graph.nodes, graph.nodes[0]!],
  };
  expect(alignSelection(ambiguous, ["a", "b"], "x")).toBe(ambiguous);
});

test("alignment materializes valid map keys as own coordinates", () => {
  const original: Graph = {
    ...graph,
    nodes: [n("constructor", "indicator"), n("__proto__", "condition_result")],
    edges: [],
    presentation: {},
  };
  const aligned = alignSelection(original, ["constructor", "__proto__"], "x");
  expect(draftNodePosition(original.presentation, "constructor", 0)).toEqual({
    x: 0,
    y: 50,
  });
  expect(Object.keys(aligned.presentation ?? {})).toEqual(["__proto__"]);
  expect(aligned.presentation?.["__proto__"]).toEqual({ x: 0, y: 50 });
  expect(Object.getPrototypeOf(aligned.presentation)).toBe(Object.prototype);
});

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
