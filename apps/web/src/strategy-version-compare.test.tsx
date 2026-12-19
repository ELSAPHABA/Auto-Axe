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
import {
  strategyRequest,
  type Graph,
  type GraphEdge,
  type GraphRecord,
} from "./strategy-api";
import {
  compareSequenceInputOrders,
  compareVersions,
  VersionCompare,
} from "./strategy-version-compare";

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

const branchSequence: Graph = {
  ...graph,
  nodes: [
    { ...graph.nodes[0]!, node_id: "guard" },
    {
      node_id: "branch",
      node_type: "branch",
      node_schema_version: 1,
      config: {},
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
  edges: [
    {
      edge_id: "branch-input",
      source_node_id: "guard",
      source_port: "result",
      target_node_id: "branch",
      target_port: "condition",
    },
    {
      edge_id: "from-false",
      source_node_id: "branch",
      source_port: "false",
      target_node_id: "sequence",
      target_port: "condition",
    },
    {
      edge_id: "sequence-output",
      source_node_id: "sequence",
      source_port: "result",
      target_node_id: "out",
      target_port: "condition",
    },
    {
      edge_id: "from-true",
      source_node_id: "branch",
      source_port: "true",
      target_node_id: "sequence",
      target_port: "condition",
    },
  ],
  presentation: {},
};
const [guardEdge, falseEdge, terminalEdge, trueEdge] = branchSequence.edges as [
  GraphEdge,
  GraphEdge,
  GraphEdge,
  GraphEdge,
];
const reordered: Graph = {
  ...branchSequence,
  workflow_version: 2,
  edges: [guardEdge, trueEdge, terminalEdge, falseEdge],
};

test("compares two typed output ports of the same source in exact configured order", () => {
  const old = structuredClone(branchSequence);
  const next = structuredClone(reordered);
  expect(compareSequenceInputOrders(old, next)).toEqual([
    {
      nodeId: "sequence",
      before: [falseEdge, trueEdge],
      after: [trueEdge, falseEdge],
    },
  ]);
  expect(compareSequenceInputOrders(next, old)).toEqual([
    {
      nodeId: "sequence",
      before: [trueEdge, falseEdge],
      after: [falseEdge, trueEdge],
    },
  ]);
  expect(compareVersions(old, next)).toEqual({
    execution: ["연결 순서 변경"],
    metadata: [],
    layout: [],
  });
  expect(old).toEqual(branchSequence);
  expect(next).toEqual(reordered);
});

test("keeps a generic global reorder when a Sequence's internal order did not change", () => {
  const interleaved = {
    ...reordered,
    edges: [falseEdge, guardEdge, trueEdge, terminalEdge],
  };
  expect(compareVersions(branchSequence, interleaved).execution).toEqual([
    "연결 순서 변경",
  ]);
  expect(compareSequenceInputOrders(branchSequence, interleaved)).toEqual([]);
});

test("does not describe added, removed or differently typed/in-keyed inputs as reorder only", () => {
  const extra: GraphEdge = {
    ...falseEdge,
    edge_id: "from-unknown",
    source_port: "unknown",
  };
  for (const edges of [
    [guardEdge, trueEdge, terminalEdge],
    [guardEdge, trueEdge, terminalEdge, falseEdge, extra],
    [
      guardEdge,
      trueEdge,
      terminalEdge,
      { ...falseEdge, source_port: "unknown" },
    ],
    [guardEdge, trueEdge, terminalEdge, { ...falseEdge, edge_id: "renamed" }],
  ] satisfies GraphEdge[][])
    expect(
      compareSequenceInputOrders(branchSequence, { ...reordered, edges }),
    ).toEqual([]);
  expect(
    compareSequenceInputOrders(branchSequence, {
      ...reordered,
      nodes: reordered.nodes.map((n) =>
        n.node_type === "sequence"
          ? { ...n, node_type: "join", config: { policy: "ALL" } }
          : n,
      ),
    }),
  ).toEqual([]);
});

test.each<GraphEdge>([
  { ...falseEdge, source_node_id: "unresolved" },
  { ...falseEdge, source_node_id: "out", source_port: "result" },
  { ...falseEdge, source_node_id: "sequence", source_port: "result" },
  { ...falseEdge, source_port: "case_2" },
  { ...falseEdge, target_port: "activation" },
  { ...falseEdge, source_port: "true" },
  { ...falseEdge, edge_id: trueEdge.edge_id },
])(
  "does not render an ambiguous per-Sequence order even with matching bad wires",
  (invalid) => {
    const before = {
      ...branchSequence,
      edges: [guardEdge, invalid, terminalEdge, trueEdge],
    };
    const after = {
      ...reordered,
      edges: [guardEdge, trueEdge, terminalEdge, invalid],
    };
    expect(compareSequenceInputOrders(before, after)).toEqual([]);
  },
);

test("excludes an unrecognized source kind rather than assuming a generic result port", () => {
  const nodes = branchSequence.nodes.map((n) =>
    n.node_id === "branch"
      ? ({
          ...n,
          node_type: "unknown-producer",
        } as unknown as Graph["nodes"][number])
      : n,
  );
  const resultEdge: GraphEdge = { ...falseEdge, source_port: "result" };
  // Without the known-kind guard the generic result port would pass the shared editor helper.
  const otherEdge = {
    ...trueEdge,
    source_node_id: "guard",
    source_port: "result",
  } as const;
  expect(
    compareSequenceInputOrders(
      {
        ...branchSequence,
        nodes,
        edges: [guardEdge, resultEdge, terminalEdge, otherEdge],
      },
      {
        ...reordered,
        nodes,
        edges: [guardEdge, otherEdge, terminalEdge, resultEdge],
      },
    ),
  ).toEqual([]);
});

test("retains generic differences if a producer changes type despite the same result-port wire", () => {
  const branchResult: GraphEdge = { ...falseEdge, source_port: "result" };
  const guardResult: GraphEdge = {
    ...trueEdge,
    source_node_id: "guard",
    source_port: "result",
  };
  const before = {
    ...branchSequence,
    edges: [guardEdge, branchResult, terminalEdge, guardResult],
  };
  const after = {
    ...reordered,
    edges: [guardEdge, guardResult, terminalEdge, branchResult],
  };
  expect(compareSequenceInputOrders(before, after)).toHaveLength(1);
  const indicator: Graph["nodes"][number] = {
    node_id: "guard",
    node_type: "indicator",
    node_schema_version: 1,
    config: {
      series_id: "fixture-guard",
      unit: "index",
      operator: "GTE",
      threshold: "10",
      freshness_seconds: 5,
      trigger: "level",
    },
  };
  const retyped = {
    ...after,
    nodes: after.nodes.map((n) => (n.node_id === "guard" ? indicator : n)),
  };
  expect(compareVersions(before, retyped).execution).toContain(
    "연결 순서 변경",
  );
  expect(compareSequenceInputOrders(before, retyped)).toEqual([]);
});

test("renders configured prior/next lists only after the exact retained compare", async () => {
  call
    .mockResolvedValueOnce({ ...v1, data: branchSequence })
    .mockResolvedValueOnce({ ...v2, data: reordered });
  setup();
  expect(
    screen.queryByRole("region", { name: "순차 입력 순서 변경" }),
  ).toBeNull();
  fireEvent.click(compare());
  const panel = await screen.findByRole("region", {
    name: "순차 입력 순서 변경",
  });
  const order = (label: string) =>
    within(
      within(panel).getByRole("list", {
        name: label + " 순차 입력 순서 · sequence",
      }),
    )
      .getAllByRole("listitem")
      .map((li) => li.textContent);
  expect(order("기준")).toEqual(["branch · false", "branch · true"]);
  expect(order("대상")).toEqual(["branch · true", "branch · false"]);
  expect(
    within(panel).getByText("설정된 연결 순서입니다. 평가 결과가 아닙니다."),
  ).toBeVisible();
  expect(screen.getByText("연결 순서 변경")).toBeVisible();
  expect(call.mock.calls).toEqual([
    ["/workflows/saved%3Aroot?version=1"],
    ["/workflows/saved%3Aroot?version=2"],
  ]);
});
