import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { Graph, GraphEdge } from "./strategy-api";
import {
  WorkflowPortConnection,
  WorkflowPortDisconnection,
} from "./strategy-port-connection";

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

test("one-edge disconnection uses exact peer IDs and never rearms on a newer draft revision", () => {
  const original: GraphEdge = {
    edge_id: "condition-link",
    source_node_id: "from",
    source_port: "result",
    target_node_id: "to",
    target_port: "condition",
  };
  const activation: GraphEdge = {
    ...original,
    edge_id: "activation-link",
    target_port: "activation",
  };
  const peers = [
    original,
    activation,
    { ...original, edge_id: "ambiguous" },
    { ...activation, edge_id: "ambiguous" },
    { ...original, edge_id: "" },
  ];
  const onDisconnect = vi.fn((edgeId: string) => ({
    status: "removed" as const,
    edgeId,
  }));
  function widget(edges: GraphEdge[], draftRevision: number, disabled = false) {
    return (
      <WorkflowPortDisconnection
        edges={edges}
        draftRevision={draftRevision}
        disabled={disabled}
        onDisconnect={onDisconnect}
      />
    );
  }
  const { rerender } = render(widget(peers, 0));
  const select = screen.getByLabelText<HTMLSelectElement>("삭제할 연결");
  const remove = screen.getByRole<HTMLButtonElement>("button", {
    name: "선택한 연결 삭제",
  });
  expect([...select.options].map((option) => option.value)).toEqual([
    "",
    "condition-link",
    "activation-link",
  ]);
  expect(select.options[1]?.text).toBe(
    "from/result → to/condition · 연결 ID condition-link",
  );
  expect(select.options[2]?.text).toBe(
    "from/result → to/activation · 연결 ID activation-link",
  );
  expect(remove.disabled).toBe(true);
  fireEvent.change(select, { target: { value: "activation-link" } });
  fireEvent.keyDown(select, { key: "Enter" });
  expect(onDisconnect).not.toHaveBeenCalled();
  fireEvent.click(remove);
  expect(onDisconnect).toHaveBeenCalledExactlyOnceWith("activation-link");

  rerender(
    widget(
      peers.filter((edge) => edge !== activation),
      1,
    ),
  );
  expect(remove.disabled).toBe(true);
  expect(screen.getByRole("status").textContent).toBe(
    "현재 초안에서 선택한 연결을 삭제했습니다.",
  );
  rerender(widget(peers, 2));
  expect(select.value).toBe("");
  expect(remove.disabled).toBe(true);
  expect(screen.queryByRole("status")).toBeNull();
  fireEvent.change(select, { target: { value: "condition-link" } });
  expect(remove.disabled).toBe(false);
  rerender(widget(peers, 3, true));
  expect(select.value).toBe("");
  expect(remove.disabled).toBe(true);
  fireEvent.click(remove);
  expect(onDisconnect).toHaveBeenCalledTimes(1);
});
