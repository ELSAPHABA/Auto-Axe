import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import type { components } from "../../../packages/contracts/generated/api";
import type { Graph, GraphEdge } from "./strategy-api";
import {
  canvasBranchLabel,
  directAuditNodeTotals,
  edgeStatus,
  PathAudit,
  sameDefinition,
  validPaths,
} from "./strategy-paths";

afterEach(cleanup);
type Result = components["schemas"]["NodeResult"];
type Invocation = components["schemas"]["InvocationAudit"];
const result = (
  effective: Result["effective"],
  selected_port?: string,
): Result => ({
  raw: effective,
  effective,
  reason: "fixture",
  hits: 0,
  input_refs: [],
  selected_port,
});
const hash = "a".repeat(64);
test("separates repeated child invocations and refuses unbound or raw-value audit payloads", () => {
  const nodes = { left: result("TRUE"), right: result("FALSE") };
  const root: Invocation = {
    path: [],
    workflow_id: "parent",
    workflow_version: 1,
    approval_hash: hash,
    reset_epoch: 0,
    nodes,
    edges: [],
  };
  const child = (id: string, truth: Result["effective"]): Invocation => ({
    ...root,
    path: [id],
    workflow_id: "child",
    nodes: { out: result(truth) },
  });
  const left = child("left", "TRUE");
  const paths = [root, left, child("right", "FALSE")];
  expect(validPaths(paths, nodes, hash)).toBe(true);
  expect(validPaths([...paths, left], nodes, hash)).toBe(false);
  expect(validPaths([root, child("absent", "TRUE")], nodes, hash)).toBe(false);
  expect(validPaths(paths, nodes, "b".repeat(64))).toBe(false);
  expect(
    validPaths(
      [root, { ...left, nodes: { out: { ...result("TRUE"), value: "12" } } }],
      nodes,
    ),
  ).toBe(false);
  render(<PathAudit paths={paths} />);
  expect(screen.getByText(/left · child v1/)).toBeInTheDocument();
  expect(screen.getByText(/right · child v1/)).toBeInTheDocument();
  expect(
    screen.getByText("당시 입력 경로 · 실행 허가 아님"),
  ).toBeInTheDocument();
});

test("edge presentation distinguishes selected, skipped and unevaluated paths", () => {
  const e = (
    id: string,
    source: string,
    target: string,
    source_port: GraphEdge["source_port"],
    target_port: GraphEdge["target_port"] = "condition",
  ): GraphEdge => ({
    edge_id: id,
    source_node_id: source,
    target_node_id: target,
    source_port,
    target_port,
  });
  const a = e("a", "branch", "yes", "true");
  const b = e("b", "branch", "no", "false");
  const c = e("c", "branch", "unknown", "unknown");
  const first = e("first", "yes", "switch", "result", "case_1");
  const second = e("second", "no", "switch", "result", "case_2");
  const graph = {
    nodes: [
      { node_id: "branch", node_type: "branch" },
      { node_id: "switch", node_type: "switch" },
    ],
    edges: [a, b, c, first, second],
    presentation: {},
  } as Graph;
  const nodes = {
    branch: result("TRUE"),
    yes: result("TRUE"),
    no: result("FALSE"),
    unknown: result("UNEVALUATED"),
    switch: result("TRUE", "case_1"),
  };
  expect(edgeStatus(graph, a, nodes)).toBe("evaluated");
  expect(edgeStatus(graph, b, nodes)).toBe("skipped");
  expect(edgeStatus(graph, c, nodes)).toBe("unevaluated");
  expect(edgeStatus(graph, first, nodes)).toBe("evaluated");
  expect(edgeStatus(graph, second, nodes)).toBe("skipped");
  expect(edgeStatus(graph, a)).toBe("unevaluated");
  expect(
    sameDefinition(graph, { ...graph, presentation: { yes: { x: 1, y: 2 } } }),
  ).toBe(true);
  expect(sameDefinition(graph, { ...graph, edges: [] })).toBe(false);
});

test("canvas text keeps source and ordered case names separate from path status", () => {
  const base: GraphEdge = {
    edge_id: "link",
    source_node_id: "constructor",
    source_port: "unknown",
    target_node_id: "switch",
    target_port: "case_2",
  };
  expect(canvasBranchLabel(base, "evaluated")).toBe(
    "UNKNOWN → case_2 · 평가 경로",
  );
  expect(canvasBranchLabel({ ...base, source_port: "result" }, "skipped")).toBe(
    "case_2 · 미선택 · SKIPPED",
  );
  expect(
    canvasBranchLabel(
      { ...base, source_port: "default", target_port: "condition" },
      "unevaluated",
    ),
  ).toBe("default · 미평가 · UNEVALUATED");
  expect(
    canvasBranchLabel(
      { ...base, source_port: "result", target_port: "condition" },
      "evaluated",
    ),
  ).toBeUndefined();

  const graph = {
    nodes: [
      { node_id: "constructor", node_type: "branch" },
      { node_id: "switch", node_type: "switch" },
    ],
    edges: [base],
    presentation: {},
  } as Graph;
  const nodes = { switch: result("TRUE", "case_2") };
  expect(edgeStatus(graph, base, nodes)).toBe("unevaluated");
  expect(
    edgeStatus(graph, base, { ...nodes, constructor: result("UNKNOWN") }),
  ).toBe("evaluated");
  expect(
    edgeStatus(graph, base, {
      ...nodes,
      constructor: result("CORRUPT" as Result["effective"]),
    }),
  ).toBe("unevaluated");
});

test("direct audit totals use every recorded state and only effective TRUE, without guessing kinds", () => {
  const entry: Invocation = {
    path: ["nested.call"],
    workflow_id: "archived-child",
    workflow_version: 1,
    approval_hash: hash,
    reset_epoch: 2,
    nodes: {
      held: { ...result("TRUE"), raw: "FALSE", hits: 8 },
      off: { ...result("FALSE"), raw: "TRUE", hits: 21 },
      missing: result("UNKNOWN"),
      skipped: result("SKIPPED"),
      unreached: result("UNEVALUATED"),
    },
    edges: [],
  };
  expect(directAuditNodeTotals(entry)).toEqual({ trueCount: 1, nodeCount: 5 });
  expect(
    directAuditNodeTotals({ ...entry, nodes: { off: entry.nodes.off! } }),
  ).toEqual({ trueCount: 0, nodeCount: 1 });
  for (const candidate of [
    { ...entry, path: [] },
    { ...entry, path: ["parent", "child"] },
    { ...entry, path: ["bad caller"] },
    { ...entry, nodes: {} },
    { ...entry, nodes: [result("TRUE")] },
    {
      ...entry,
      nodes: { invalid: { ...result("TRUE"), effective: "CORRUPT" } },
    },
    { ...entry, nodes: { invalid: { ...result("TRUE"), value: "7" } } },
    {
      ...entry,
      nodes: Object.fromEntries(
        Array.from({ length: 101 }, (_, i) => ["node-" + i, result("TRUE")]),
      ),
    },
  ])
    expect(directAuditNodeTotals(candidate as Invocation)).toBeNull();
});

test("path summaries are opt-in, exclude deeper/root and require an own direct caller row", () => {
  const root: Invocation = {
    path: [],
    workflow_id: "parent",
    workflow_version: 1,
    approval_hash: hash,
    reset_epoch: 1,
    nodes: { direct: result("TRUE") },
    edges: [],
  };
  const direct: Invocation = {
    ...root,
    path: ["direct"],
    workflow_id: "child",
    nodes: { grand: result("FALSE") },
  };
  const grand: Invocation = {
    ...root,
    path: ["direct", "grand"],
    workflow_id: "grandchild",
    nodes: { out: result("TRUE") },
  };
  const unbound: Invocation = { ...direct, path: ["constructor"] };
  const paths = [root, direct, grand, unbound];
  const group = () =>
    screen.queryByRole("group", { name: "직접 호출 감사 노드 집계" });
  const { rerender } = render(<PathAudit paths={paths} />);
  fireEvent.click(screen.getByText("direct · child v1", { exact: true }));
  expect(group()).toBeNull();
  rerender(<PathAudit paths={paths} countDirectAuditNodes />);
  expect(group()).toHaveTextContent("유효 TRUE 0 / 감사 노드 1");
  fireEvent.click(
    screen.getByText("direct / grand · grandchild v1", { exact: true }),
  );
  fireEvent.click(screen.getByText("constructor · child v1", { exact: true }));
  expect(
    screen.getAllByRole("group", { name: "직접 호출 감사 노드 집계" }),
  ).toHaveLength(1);
});
