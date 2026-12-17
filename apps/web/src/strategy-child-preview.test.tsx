import "@testing-library/jest-dom/vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { strategyRequest, type Graph, type GraphRecord } from "./strategy-api";
import { WorkflowChildPreview } from "./strategy-child-preview";

vi.mock("./strategy-api", () => ({ strategyRequest: vi.fn() }));

const request = vi.mocked(strategyRequest);
const pin = {
  workflow_id: "stored:child",
  workflow_version: 1,
  approval_hash: "a".repeat(64),
};
const pin2 = { ...pin, workflow_version: 2, approval_hash: "b".repeat(64) };
const parents = { parentWorkflowId: "parent", disabled: false };
const exact = "/workflows/stored%3Achild?version=";
const graph: Graph = {
  schema_version: 2,
  workflow_id: pin.workflow_id,
  workflow_version: pin.workflow_version,
  name: "정확한 고정 하위",
  mode: "DRY_RUN",
  fixture_only: true,
  priority: 50,
  reset_policy: {
    business_days: 1,
    calendar_id: "XNYS",
    calendar_version: "fixture-1",
    timezone: "America/New_York",
  },
  nodes: [
    {
      node_id: "__proto__",
      node_type: "indicator",
      node_schema_version: 1,
      config: {
        series_id: "not-a-preview-field",
        unit: "index",
        freshness_seconds: 60,
        operator: "GTE",
        threshold: "10",
        trigger: "level",
      },
    },
    {
      node_id: "a.x",
      node_type: "condition_result",
      node_schema_version: 1,
      config: {},
    },
  ],
  edges: [
    {
      edge_id: "constructor",
      source_node_id: "__proto__",
      source_port: "result",
      target_node_id: "a.x",
      target_port: "condition",
    },
  ],
};
const child: GraphRecord = { data: graph, approval_hash: pin.approval_hash };

afterEach(() => {
  cleanup();
  request.mockReset();
});
const button = () => screen.getByRole("button", { name: /^하위 그래프 조회$/ });
const result = () =>
  screen.queryByRole("region", { name: "하위 그래프 조회 결과" });

test("valid pin opens one exact owner read, not a fallback or an evaluation", async () => {
  request.mockResolvedValueOnce(child);
  const { rerender } = render(
    <WorkflowChildPreview {...parents} pin={pin} disabled />,
  );
  expect(button()).toBeDisabled();
  expect(request).not.toHaveBeenCalled();
  rerender(<WorkflowChildPreview {...parents} pin={pin} />);
  expect(request).not.toHaveBeenCalled();
  fireEvent.click(button());
  const shown = await screen.findByRole("region", {
    name: "하위 그래프 조회 결과",
  });
  expect(shown).toHaveTextContent(pin.workflow_id + " · v1");
  expect(shown).toHaveTextContent(pin.approval_hash);
  expect(shown).toHaveTextContent(graph.name);
  expect(shown).toHaveTextContent("__proto__ · indicator");
  expect(shown).toHaveTextContent(
    "constructor · __proto__ [result] → a.x [condition]",
  );
  expect(shown).not.toHaveTextContent("not-a-preview-field");
  expect(request).toHaveBeenCalledExactlyOnceWith(exact + "1");
});

test("malformed, placeholder and parent pins do not trigger a request", () => {
  const { rerender } = render(<WorkflowChildPreview {...parents} pin={pin} />);
  for (const invalid of [
    { ...pin, workflow_id: "parent" },
    { ...pin, workflow_id: "../child" },
    { ...pin, workflow_version: 0 },
    { ...pin, workflow_version: 1.5 },
    { ...pin, workflow_version: Number.MAX_SAFE_INTEGER + 1 },
    { ...pin, approval_hash: "0".repeat(64) },
    { ...pin, approval_hash: "bad" },
  ]) {
    rerender(<WorkflowChildPreview {...parents} pin={invalid} />);
    expect(button()).toBeDisabled();
    fireEvent.click(button());
    expect(result()).toBeNull();
  }
  expect(request).not.toHaveBeenCalled();
});

test("wrong pin, malformed topology, stale success or denied access never shows a fallback", async () => {
  const { rerender } = render(<WorkflowChildPreview {...parents} pin={pin} />);
  for (const invalid of [
    { ...child, data: { ...graph, workflow_id: "not-child" } },
    { ...child, data: { ...graph, workflow_version: 2 } },
    { ...child, approval_hash: pin2.approval_hash },
    { ...child, data: { ...graph, fixture_only: false } },
    { ...child, data: { ...graph, mode: "LIVE" } },
    { ...child, data: { ...graph, nodes: [graph.nodes[0], graph.nodes[0]] } },
    {
      ...child,
      data: {
        ...graph,
        edges: [{ ...graph.edges[0], target_node_id: "missing" }],
      },
    },
    {
      ...child,
      data: { ...graph, edges: [{ ...graph.edges[0], source_port: "case_9" }] },
    },
    null,
  ]) {
    request.mockResolvedValueOnce(child);
    fireEvent.click(button());
    expect(
      await screen.findByRole("region", { name: "하위 그래프 조회 결과" }),
    ).toBeInTheDocument();
    request.mockResolvedValueOnce(invalid);
    fireEvent.click(button());
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "고정 하위 버전을 조회할 수 없습니다",
    );
    expect(result()).toBeNull();
  }
  rerender(<WorkflowChildPreview {...parents} pin={pin2} />);
  expect(screen.queryByRole("alert")).toBeNull();
  request.mockRejectedValueOnce(Error("sensitive API envelope"));
  fireEvent.click(button());
  expect(await screen.findByRole("alert")).not.toHaveTextContent(
    "sensitive API envelope",
  );
  expect(result()).toBeNull();
  expect(request.mock.calls).toEqual([
    ...Array.from({ length: 18 }, () => [exact + "1"]),
    [exact + "2"],
  ]);
});

test("publishes a name only after the exact read and clears it during retry and denial", async () => {
  const publish = vi.fn();
  render(<WorkflowChildPreview {...parents} pin={pin} onExactName={publish} />);
  expect(publish).not.toHaveBeenCalled();
  request.mockResolvedValueOnce(child);
  fireEvent.click(button());
  await screen.findByRole("region", { name: "하위 그래프 조회 결과" });
  expect(publish.mock.calls).toEqual([[null], [child.data.name]]);
  let reject!: (error: Error) => void;
  request.mockReturnValueOnce(
    new Promise<GraphRecord>((_, fail) => {
      reject = fail;
    }),
  );
  act(() => {
    button().click();
    button().click();
  });
  expect(publish.mock.calls).toEqual([[null], [child.data.name], [null]]);
  expect(result()).toBeNull();
  await act(async () => reject(Error("denied")));
  expect(screen.getByRole("alert")).toBeVisible();
  expect(publish.mock.calls).toEqual([[null], [child.data.name], [null]]);
  request.mockResolvedValueOnce({
    ...child,
    approval_hash: pin2.approval_hash,
  });
  fireEvent.click(button());
  await screen.findByRole("alert");
  expect(publish.mock.calls).toEqual([
    [null],
    [child.data.name],
    [null],
    [null],
  ]);
  expect(request.mock.calls).toEqual([
    [exact + "1"],
    [exact + "1"],
    [exact + "1"],
  ]);
});

test("replacing the viewer across A → B → A cannot publish the older request", async () => {
  const publish = vi.fn();
  let finish!: (value: GraphRecord) => void;
  const { rerender } = render(
    <WorkflowChildPreview {...parents} pin={pin} onExactName={publish} />,
  );
  request.mockReturnValueOnce(
    new Promise<GraphRecord>((resolve) => {
      finish = resolve;
    }),
  );
  fireEvent.click(button());
  expect(button()).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("조회 중");
  rerender(
    <WorkflowChildPreview {...parents} pin={pin2} onExactName={publish} />,
  );
  rerender(
    <WorkflowChildPreview {...parents} pin={pin} onExactName={publish} />,
  );
  expect(button()).toBeEnabled();
  request.mockRejectedValueOnce(Error("denied"));
  fireEvent.click(button());
  await screen.findByRole("alert");
  await act(async () => finish(child));
  expect(result()).toBeNull();
  expect(screen.getByRole("alert")).toBeInTheDocument();
  expect(publish.mock.calls).toEqual([[null], [null]]);
  expect(request.mock.calls).toEqual([[exact + "1"], [exact + "1"]]);
});

test("large saved topology displays bounded lists with the original totals", async () => {
  const tail = Array.from({ length: 22 }, (_, i) => ({
    node_id: "node-" + i,
    node_type: "latch" as const,
    node_schema_version: 1 as const,
    config: { hits: 1 },
  }));
  const connected = [graph.nodes[0]!, ...tail, graph.nodes[1]!];
  const wiring = connected.slice(1).map((node, i) => ({
    edge_id: "wire-" + i,
    source_node_id: connected[i]!.node_id,
    source_port: "result" as const,
    target_node_id: node.node_id,
    target_port: "condition" as const,
  }));
  request.mockResolvedValueOnce({
    ...child,
    data: { ...graph, nodes: connected, edges: wiring },
  });
  render(<WorkflowChildPreview {...parents} pin={pin} />);
  fireEvent.click(button());
  const shown = await screen.findByRole("region", {
    name: "하위 그래프 조회 결과",
  });
  const list = within(shown);
  expect(shown).toHaveTextContent("노드 24개 · 연결 23개");
  expect(shown).toHaveTextContent("노드 24개 중 20개 표시");
  expect(shown).toHaveTextContent("연결 23개 중 20개 표시");
  for (const name of ["하위 노드", "하위 연결"])
    expect(
      within(list.getByRole("list", { name })).getAllByRole("listitem"),
    ).toHaveLength(20);
});
