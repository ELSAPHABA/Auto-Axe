import "@testing-library/jest-dom/vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { strategyRequest, type Graph, type GraphRecord } from "./strategy-api";
import {
  canDropNodeDrag,
  startNodeDrag,
  takeNodeDrag,
  type ActiveNodeDrag,
  type NodeDragPayload,
} from "./strategy-node-drag";
import {
  retainedInsertPins,
  SavedWorkflowInsert,
} from "./strategy-saved-insert";

vi.mock("./strategy-api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./strategy-api")>()),
  strategyRequest: vi.fn(),
}));
const request = vi.mocked(strategyRequest);
const pin = {
  workflow_id: "stored:child",
  workflow_version: 1,
  approval_hash: "a".repeat(64),
};
const graph: Graph = {
  schema_version: 2,
  workflow_id: pin.workflow_id,
  workflow_version: pin.workflow_version,
  name: "고정 하위",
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
      node_id: "out",
      node_type: "condition_result",
      node_schema_version: 1,
      config: {},
    },
  ],
  edges: [],
};
const older: GraphRecord = { data: graph, approval_hash: pin.approval_hash };
const newer: GraphRecord = {
  data: { ...graph, workflow_version: 2, name: "최신 하위" },
  approval_hash: "b".repeat(64),
};
const host = {
  ...older,
  data: { ...graph, workflow_id: "parent", name: "부모" },
};
const refs = "/workflows/stored%3Achild/references";
const exact = "/workflows/stored%3Achild?version=1";
const rows = {
  versions: [
    {
      version: 2,
      archived: false,
      blocked: false,
      approval_hash: newer.approval_hash,
    },
    {
      version: 1,
      archived: false,
      blocked: true,
      approval_hash: older.approval_hash,
    },
    {
      version: 3,
      archived: true,
      blocked: false,
      approval_hash: "c".repeat(64),
    },
  ],
};

afterEach(() => {
  cleanup();
  request.mockReset();
});

function transfer() {
  const data = new Map<string, string>();
  return {
    get types() {
      return [...data.keys()];
    },
    effectAllowed: "all",
    getData: (mime: string) => data.get(mime) ?? "",
    setData: (mime: string, value: string) => data.set(mime, value),
  } as unknown as DataTransfer;
}

test("local drag tokens are class-specific, context-bound and consumed once", () => {
  const dt = transfer();
  const payload: NodeDragPayload = { kind: "saved", pin };
  const state: { current: ActiveNodeDrag | null } = { current: null };
  expect(takeNodeDrag(state, dt, "A")).toBeNull();
  state.current = startNodeDrag(dt, "A", payload);
  expect(dt.types).toEqual(["application/autoaxe-workflow-pin"]);
  expect(dt.getData(dt.types[0]!)).not.toContain(pin.workflow_id);
  expect(canDropNodeDrag(state.current, dt, "B")).toBe(false);
  expect(canDropNodeDrag(state.current, dt, "A")).toBe(true);
  expect(takeNodeDrag(state, dt, "A")).toEqual(payload);
  expect(takeNodeDrag(state, dt, "A")).toBeNull();

  const second = transfer();
  state.current = startNodeDrag(second, "A", {
    kind: "palette",
    nodeType: "switch",
  });
  expect(canDropNodeDrag(state.current, dt, "A")).toBe(false);
  expect(takeNodeDrag(state, second, "B")).toBeNull();
  expect(state.current).toBeNull();

  state.current = startNodeDrag(second, "A", {
    kind: "palette",
    nodeType: "switch",
  });
  const foreign = transfer();
  foreign.setData("application/autoaxe-node", "unrelated-gesture");
  expect(takeNodeDrag(state, foreign, "A")).toBeNull();
  expect(takeNodeDrag(state, second, "A")).toBeNull();
});

test("retained copies need exact safe versions; reference locks do not restrict reads", () => {
  expect(retainedInsertPins(rows, pin.workflow_id)).toEqual([
    { ...pin, workflow_version: 2, approval_hash: newer.approval_hash },
    pin,
  ]);
  expect(
    retainedInsertPins(
      { versions: [{ ...rows.versions[1], version: Number.MAX_SAFE_INTEGER }] },
      "__proto__",
    ),
  ).toEqual([
    {
      ...pin,
      workflow_id: "__proto__",
      workflow_version: Number.MAX_SAFE_INTEGER,
    },
  ]);
  for (const malformed of [
    { versions: [...rows.versions, rows.versions[0]] },
    { versions: [{ ...rows.versions[0], approval_hash: "0".repeat(64) }] },
    { versions: [{ ...rows.versions[0], version: 0 }] },
    { versions: [{ ...rows.versions[0], archived: "false" }] },
    {
      versions: [{ ...rows.versions[0], version: Number.MAX_SAFE_INTEGER + 1 }],
    },
    {},
  ])
    expect(retainedInsertPins(malformed, pin.workflow_id)).toBeNull();
});

const catalog = [host, newer];
const select = (name: string, value: string) =>
  fireEvent.change(screen.getByRole("combobox", { name }), {
    target: { value },
  });
const press = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name }));
const insert = () =>
  screen.queryByRole("button", { name: "고정 WorkflowCondition 추가" });
const props = () => ({
  items: catalog,
  parentId: host.data.workflow_id,
  disabled: false,
  onInsert: vi.fn(),
  onDrag: vi.fn(() => true),
  onFinishDrag: vi.fn(),
});

async function selectOlder() {
  select("삽입할 Workflow", pin.workflow_id);
  request.mockResolvedValueOnce(rows);
  press("삽입 후보 버전 조회");
  await screen.findByLabelText("삽입할 저장 버전");
  select("삽입할 저장 버전", "1");
}

test("search selection, explicit availability and exact verification are separate from adding", async () => {
  const p = props();
  render(<SavedWorkflowInsert {...p} />);
  expect(screen.queryByRole("option", { name: /부모/ })).toBeNull();
  expect(request).not.toHaveBeenCalled();
  await selectOlder();
  expect(screen.queryByRole("option", { name: "v3" })).toBeNull();
  expect(request).toHaveBeenCalledExactlyOnceWith(refs);
  expect(insert()).toBeNull();
  request.mockResolvedValueOnce(older);
  press("삽입 버전 확인");
  const enabled = await screen.findByRole("button", {
    name: "고정 WorkflowCondition 추가",
  });
  expect(p.onInsert).not.toHaveBeenCalled();
  const drag = screen.getByText("저장 Workflow를 캔버스로 끌기");
  const dt = transfer();
  fireEvent.dragStart(drag, { dataTransfer: dt });
  expect(p.onDrag).toHaveBeenCalledExactlyOnceWith(dt, pin);
  fireEvent.click(enabled);
  expect(p.onInsert).toHaveBeenCalledExactlyOnceWith(pin);
  expect(request.mock.calls).toEqual([[refs], [exact]]);
});

test("wrong hash, wrong revision and denied reads never enable insertion", async () => {
  const p = props();
  render(<SavedWorkflowInsert {...p} />);
  await selectOlder();
  for (const value of [
    { ...older, approval_hash: "c".repeat(64) },
    newer,
    null,
  ]) {
    request.mockResolvedValueOnce(value);
    press("삽입 버전 확인");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "고정 버전을 확인",
    );
    expect(insert()).toBeNull();
  }
  request.mockRejectedValueOnce(Error("private API detail"));
  press("삽입 버전 확인");
  expect(await screen.findByRole("alert")).not.toHaveTextContent(
    "private API detail",
  );
  expect(insert()).toBeNull();
  expect(p.onInsert).not.toHaveBeenCalled();
  expect(request.mock.calls).toEqual([
    [refs],
    [exact],
    [exact],
    [exact],
    [exact],
  ]);
});

test("a superseded verify cannot enable an older selection after switch-back or editor reset", async () => {
  const p = props();
  const { rerender } = render(<SavedWorkflowInsert key="A" {...p} />);
  await selectOlder();
  let finish!: (value: GraphRecord) => void;
  request.mockReturnValueOnce(
    new Promise<GraphRecord>((resolve) => {
      finish = resolve;
    }),
  );
  press("삽입 버전 확인");
  select("삽입할 저장 버전", "2");
  select("삽입할 저장 버전", "1");
  await act(async () => finish(older));
  expect(insert()).toBeNull();
  request.mockResolvedValueOnce(older);
  press("삽입 버전 확인");
  await screen.findByRole("button", { name: "고정 WorkflowCondition 추가" });
  rerender(<SavedWorkflowInsert key="A-reopened" {...p} />);
  expect(insert()).toBeNull();
  expect(request.mock.calls).toEqual([[refs], [exact], [exact]]);
  expect(p.onInsert).not.toHaveBeenCalled();
});
