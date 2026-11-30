import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import type { components } from "../../../packages/contracts/generated/api";
import type { Graph, GraphEdge } from "./strategy-api";
import {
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
