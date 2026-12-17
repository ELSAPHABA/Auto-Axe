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
import { compareVersions, VersionCompare } from "./strategy-version-compare";

vi.mock("./strategy-api", () => ({ strategyRequest: vi.fn() }));
const call = vi.mocked(strategyRequest);
const graph: Graph = {
  schema_version: 2,
  workflow_id: "saved:root",
  workflow_version: 1,
  name: "저장 버전",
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
      node_id: "a",
      node_type: "workflow_condition",
      node_schema_version: 1,
      config: {
        workflow_id: "child",
        workflow_version: 1,
        approval_hash: "e".repeat(64),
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
      source_node_id: "a",
      source_port: "result",
      target_node_id: "a.x",
      target_port: "condition",
    },
  ],
  presentation: { a: { x: 1, y: 0 } },
};
const versions = ["a", "b", "c"].map((value, i) => ({
  approval_hash: value.repeat(64),
  version: i + 1,
  archived: false,
  blocked: i === 0,
  latest: i === 2,
  created_at: "2026-12-17T00:00:00Z",
}));
const v1: GraphRecord = {
  data: graph,
  approval_hash: versions[0]!.approval_hash,
};
const v2: GraphRecord = {
  data: { ...graph, workflow_version: 2 },
  approval_hash: versions[1]!.approval_hash,
};

afterEach(() => {
  cleanup();
  call.mockReset();
});

test("revision, name and positions do not count as execution changes, even for dotted node IDs", () => {
  const after: Graph = {
    ...v2.data,
    name: "새 이름",
    presentation: { "a.x": { x: 0, y: 0 }, a: { y: 0, x: 2 } },
  };
  expect(compareVersions(graph, after)).toEqual({
    execution: [],
    metadata: ["Workflow 이름 변경"],
    layout: ["노드 a 변경 · x", "노드 a.x 추가"],
  });
  expect(
    compareVersions(after, {
      ...after,
      presentation: { a: { x: 2, y: 0 }, "a.x": { x: 0, y: 0 } },
    }).layout,
  ).toEqual([]);
});

test("node/edge order, nested child pins, ports and policies are executable definition differences", () => {
  const next = structuredClone(v2.data);
  next.reset_policy.business_days = 2;
  next.execution_policy = "once";
  const child = next.nodes[0]!;
  if (child.node_type !== "workflow_condition") throw Error("missing fixture");
  child.config.workflow_version++;
  child.config.approval_hash = "f".repeat(64);
  next.nodes.reverse();
  next.edges[0]!.target_port = "activation";
  next.edges.push({ ...next.edges[0]!, edge_id: "__proto__" });
  const result = compareVersions(graph, next);
  expect(result.execution).toEqual([
    "설정 변경 · execution_policy",
    "설정 변경 · reset_policy.business_days",
    "노드 순서 변경",
    "노드 a 변경 · config.approval_hash, config.workflow_version",
    "연결 constructor 변경 · target_port",
    "연결 __proto__ 추가",
  ]);
  expect(compareVersions(next, graph).execution).toContain(
    "연결 __proto__ 삭제",
  );
  expect(
    compareVersions(next, { ...next, edges: [...next.edges].reverse() })
      .execution,
  ).toEqual(["연결 순서 변경"]);
});

function select(label: string, value: string) {
  fireEvent.change(screen.getByRole("combobox", { name: label }), {
    target: { value },
  });
}
function setup() {
  const view = render(
    <VersionCompare workflowId={graph.workflow_id} versions={versions} />,
  );
  select("비교 기준 버전", "1");
  select("비교 대상 버전", "2");
  return view;
}
const compare = () => screen.getByRole("button", { name: "두 버전 비교" });
const result = () => screen.queryByRole("region", { name: "버전 비교 결과" });

test("only distinct, unarchived, unambiguous pins can be compared, including locked pins", () => {
  const rows = [
    ...versions,
    { ...versions[2]! },
    { ...versions[0]!, version: 4, archived: true },
    { ...versions[0]!, version: 5, approval_hash: "" },
    { ...versions[0]!, version: 0 },
    { ...versions[0]!, version: Number.MAX_SAFE_INTEGER + 1 },
  ];
  render(<VersionCompare workflowId={graph.workflow_id} versions={rows} />);
  const base = screen.getByRole("combobox", { name: "비교 기준 버전" });
  expect(
    within(base)
      .getAllByRole("option")
      .map((el) => el.textContent),
  ).toEqual(["선택", "v1", "v2"]);
  select("비교 기준 버전", "1");
  select("비교 대상 버전", "1");
  expect(compare()).toBeDisabled();
  expect(call).not.toHaveBeenCalled();
});

test("late success after an A → B → A change cannot replace a newer rejection", async () => {
  let respond!: (record: GraphRecord) => void;
  const pending = new Promise<GraphRecord>((resolve) => {
    respond = resolve;
  });
  call.mockReturnValueOnce(pending).mockResolvedValueOnce(v2);
  setup();
  fireEvent.click(compare());
  expect(compare()).toBeDisabled();
  expect(call.mock.calls).toEqual([
    ["/workflows/saved%3Aroot?version=1"],
    ["/workflows/saved%3Aroot?version=2"],
  ]);
  select("비교 대상 버전", "3");
  select("비교 대상 버전", "2");
  call
    .mockResolvedValueOnce(v1)
    .mockRejectedValueOnce(Error("raw private response"));
  fireEvent.click(compare());
  expect(await screen.findByRole("alert")).not.toHaveTextContent(
    "raw private response",
  );
  await act(async () => respond(v1));
  expect(result()).toBeNull();
  expect(screen.getByRole("alert")).toBeInTheDocument();
  expect(call).toHaveBeenCalledTimes(4);
});

test("wrong workflow, revision, hash, mode or malformed graph clears prior success without fallback", async () => {
  const { rerender } = setup();
  for (const bad of [
    { ...v2, data: { ...v2.data, workflow_id: "different" } },
    { ...v2, data: { ...v2.data, workflow_version: 3 } },
    { ...v2, approval_hash: "9".repeat(64) },
    { ...v2, data: { ...v2.data, mode: "LIVE" } },
    { ...v2, data: { ...v2.data, fixture_only: false } },
    { ...v2, data: { ...v2.data, nodes: [] } },
    { ...v2, data: { ...v2.data, nodes: [graph.nodes[0], graph.nodes[0]] } },
    null,
  ]) {
    call.mockResolvedValueOnce(v1).mockResolvedValueOnce(v2);
    fireEvent.click(compare());
    expect(await screen.findByText("실행 정의 변경 없음")).toBeInTheDocument();
    call.mockResolvedValueOnce(v1).mockResolvedValueOnce(bad);
    fireEvent.click(compare());
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(result()).toBeNull();
    expect(call).toHaveBeenCalledTimes(4);
    call.mockClear();
  }
  call.mockResolvedValueOnce(v1).mockResolvedValueOnce(v2);
  fireEvent.click(compare());
  await screen.findByText("실행 정의 변경 없음");
  rerender(
    <VersionCompare
      workflowId={graph.workflow_id}
      versions={versions.map((v) => ({ ...v, approval_hash: "7".repeat(64) }))}
    />,
  );
  expect(result()).toBeNull();
  expect(call).toHaveBeenCalledTimes(2);
});

test("only the first 20 rows in each changed category are displayed, with an explicit total", async () => {
  const nodes = Array.from({ length: 21 }, (_, i) => ({
    ...graph.nodes[1]!,
    node_id: "new-" + i,
  }));
  call.mockResolvedValueOnce(v1).mockResolvedValueOnce({
    ...v2,
    data: { ...v2.data, nodes: [...graph.nodes, ...nodes] },
  });
  setup();
  fireEvent.click(compare());
  await screen.findByText("총 21건 중 20건 표시");
  expect(screen.getAllByRole("listitem")).toHaveLength(20);
  expect(screen.queryByText("노드 new-20 추가")).toBeNull();
});
