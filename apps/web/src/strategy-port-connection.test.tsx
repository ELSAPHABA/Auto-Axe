import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { Graph } from "./strategy-api";
import { WorkflowPortConnection } from "./strategy-port-connection";

afterEach(cleanup);

test("the native connection controls only offer current unambiguous typed ports and require four choices", () => {
  const definition: Pick<Graph, "nodes" | "edges"> = {
    nodes: [
      {
        node_id: "source",
        node_type: "branch",
        node_schema_version: 1,
        config: {},
      },
      {
        node_id: "target",
        node_type: "switch",
        node_schema_version: 1,
        config: { case_count: 3 },
      },
      {
        node_id: "both",
        node_type: "latch",
        node_schema_version: 1,
        config: { hits: 2 },
      },
      {
        node_id: "both",
        node_type: "condition_result",
        node_schema_version: 1,
        config: {},
      },
    ],
    edges: [],
  };
  const onConnect = vi.fn(() => ({
    status: "rejected" as const,
    reason: "테스트 연결 거절",
  }));
  const { rerender } = render(
    <WorkflowPortConnection
      definition={definition}
      draftRevision={0}
      disabled={false}
      onConnect={onConnect}
    />,
  );
  const from = screen.getByLabelText<HTMLSelectElement>("출발 노드");
  const to = screen.getByLabelText<HTMLSelectElement>("도착 노드");
  const output = screen.getByLabelText<HTMLSelectElement>("출력 포트");
  const input = screen.getByLabelText<HTMLSelectElement>("입력 포트");
  const add = screen.getByRole<HTMLButtonElement>("button", {
    name: "연결 추가",
  });
  expect([...from.options].map((option) => option.value)).toEqual([
    "",
    "source",
    "target",
  ]);
  expect([...to.options].map((option) => option.value)).toEqual([
    "",
    "source",
    "target",
  ]);
  expect(add.disabled).toBe(true);
  fireEvent.change(from, { target: { value: "source" } });
  fireEvent.change(to, { target: { value: "target" } });
  expect([...output.options].map((option) => option.value)).toEqual([
    "",
    "result",
    "true",
    "false",
    "unknown",
  ]);
  expect([...input.options].map((option) => option.value)).toEqual([
    "",
    "case_1",
    "case_2",
    "case_3",
  ]);
  fireEvent.change(output, { target: { value: "unknown" } });
  expect(add.disabled).toBe(true);
  fireEvent.change(input, { target: { value: "case_3" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onConnect).not.toHaveBeenCalled();
  fireEvent.click(add);
  expect(onConnect).toHaveBeenCalledExactlyOnceWith({
    source: "source",
    sourceHandle: "unknown",
    target: "target",
    targetHandle: "case_3",
  });
  expect(screen.getByRole("alert").textContent).toBe("테스트 연결 거절");

  const shrunk = {
    ...definition,
    nodes: definition.nodes.map((node) =>
      node.node_type === "switch"
        ? { ...node, config: { case_count: 2 } }
        : node,
    ),
    edges: [...definition.edges],
  };
  rerender(
    <WorkflowPortConnection
      definition={shrunk}
      draftRevision={1}
      disabled={false}
      onConnect={onConnect}
    />,
  );
  expect(input.value).toBe("");
  expect(add.disabled).toBe(true);
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.change(input, { target: { value: "case_2" } });
  rerender(
    <WorkflowPortConnection
      definition={definition}
      draftRevision={2}
      disabled
      onConnect={onConnect}
    />,
  );
  expect(add.disabled).toBe(true);
  expect(screen.queryByRole("alert")).toBeNull();
  fireEvent.click(add);
  expect(onConnect).toHaveBeenCalledTimes(1);
});
