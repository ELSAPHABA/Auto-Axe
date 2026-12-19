import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import type { Graph, GraphEdge } from "./strategy-api";
import { SequenceInputOrder } from "./strategy-sequence-input-order";

const branch: GraphEdge = {
  edge_id: "z",
  source_node_id: "branch-a",
  source_port: "false",
  target_node_id: "sequence",
  target_port: "condition",
};
const switchCase: GraphEdge = {
  ...branch,
  edge_id: "a",
  source_node_id: "switch-b",
  source_port: "case_2",
};
const outgoing: GraphEdge = {
  ...branch,
  edge_id: "exit",
  source_node_id: "sequence",
  source_port: "result",
  target_node_id: "out",
};
const draft: Pick<Graph, "nodes" | "edges"> = {
  nodes: [
    {
      node_id: "branch-a",
      node_type: "branch",
      node_schema_version: 1,
      config: {},
    },
    {
      node_id: "switch-b",
      node_type: "switch",
      node_schema_version: 1,
      config: { case_count: 2 },
    },
    {
      node_id: "sequence",
      node_type: "sequence",
      node_schema_version: 1,
      config: {},
    },
    {
      node_id: "out",
      node_type: "condition_result",
      node_schema_version: 1,
      config: {},
    },
  ],
  edges: [switchCase, outgoing, branch],
};
const label = "순차 입력 순서";

afterEach(cleanup);

test("shows typed incoming ports in stored order and follows the current draft", () => {
  const current = structuredClone(draft);
  const { rerender } = render(
    <SequenceInputOrder definition={current} nodeId="sequence" />,
  );
  const items = () =>
    within(screen.getByRole("list", { name: label }))
      .getAllByRole("listitem")
      .map((item) => item.textContent);
  expect(items()).toEqual(["switch-b · case_2", "branch-a · false"]);
  expect(
    screen.getByText("설정된 연결 순서입니다. 평가 결과가 아닙니다."),
  ).toBeVisible();
  expect(current).toEqual(draft);

  rerender(
    <SequenceInputOrder
      definition={{ ...current, edges: [branch, outgoing, switchCase] }}
      nodeId="sequence"
    />,
  );
  expect(items()).toEqual(["branch-a · false", "switch-b · case_2"]);
  expect(current).toEqual(draft);
});

test("a Sequence without connected inputs shows no ordinal", () => {
  render(
    <SequenceInputOrder
      definition={{ ...draft, edges: [outgoing] }}
      nodeId="sequence"
    />,
  );
  expect(screen.getByText("연결된 조건 입력이 없습니다.")).toBeVisible();
  expect(screen.queryByRole("list", { name: label })).not.toBeInTheDocument();
});

test.each<GraphEdge>([
  { ...switchCase, source_node_id: "missing" },
  { ...switchCase, source_node_id: "sequence", source_port: "result" },
  { ...switchCase, source_node_id: "out", source_port: "result" },
  { ...switchCase, source_port: "case_3" },
  { ...switchCase, target_port: "activation" },
  { ...switchCase, edge_id: branch.edge_id },
  { ...branch, edge_id: "duplicate-wire" },
])(
  "does not renumber other inputs when an incoming wire is invalid: $edge_id/$source_node_id/$source_port/$target_port",
  (invalid) => {
    render(
      <SequenceInputOrder
        definition={{ ...draft, edges: [branch, invalid, outgoing] }}
        nodeId="sequence"
      />,
    );
    expect(
      screen.getByText("입력 연결을 확인하면 순서를 표시합니다."),
    ).toBeVisible();
    expect(screen.queryByRole("list", { name: label })).not.toBeInTheDocument();
  },
);
