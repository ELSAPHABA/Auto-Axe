import { useState } from "react";
import {
  strategyRequest,
  type Graph,
  type GraphEdge,
  type GraphRecord,
  type ReferenceView,
} from "./strategy-api";
import { activationKinds } from "./strategy-connections";
import {
  configuredInputs,
  SequenceInputList,
  sequenceInputOrderNote,
} from "./strategy-sequence-input-order";

type Pin = ReferenceView["versions"][number];
type Changes = { execution: string[]; metadata: string[]; layout: string[] };
type SequenceOrder = {
  nodeId: string;
  before: GraphEdge[];
  after: GraphEdge[];
};

function object(value: unknown): value is object {
  return value !== null && typeof value === "object";
}

// Compare JSON field names without relying on object key order. Arrays keep order.
function fields(before: object, after: object): string[] {
  const left = new Map(Object.entries(before));
  const right = new Map(Object.entries(after));
  return [...new Set([...left.keys(), ...right.keys()])]
    .sort()
    .flatMap((key) => {
      const a: unknown = left.get(key);
      const b: unknown = right.get(key);
      if (a === b) return [];
      if (object(a) && object(b) && Array.isArray(a) === Array.isArray(b)) {
        const nested = fields(a, b);
        if (!nested.length) return [];
        if (!Array.isArray(a)) return nested.map((part) => key + "." + part);
      }
      return [key];
    });
}

function byId<T extends object>(
  before: T[],
  after: T[],
  id: (row: T) => string,
  label: string,
): string[] {
  const left = new Map(before.map((row) => [id(row), row]));
  const right = new Map(after.map((row) => [id(row), row]));
  if (left.size !== before.length || right.size !== after.length)
    throw Error("duplicate IDs");
  const changes: string[] = [];
  const common = [...left.keys()].filter((key) => right.has(key));
  if (
    [...right.keys()]
      .filter((key) => left.has(key))
      .some((key, i) => key !== common[i])
  )
    changes.push(label + " 순서 변경");
  for (const key of new Set([...left.keys(), ...right.keys()])) {
    const a = left.get(key);
    const b = right.get(key);
    const prefix = label + " " + key;
    if (!a) changes.push(prefix + " 추가");
    else if (!b) changes.push(prefix + " 삭제");
    else {
      const changed = fields(a, b);
      if (changed.length)
        changes.push(prefix + " 변경 · " + changed.join(", "));
    }
  }
  return changes;
}

export function compareVersions(before: Graph, after: Graph): Changes {
  const settings = (graph: Graph) => ({
    ...graph,
    workflow_id: undefined,
    workflow_version: undefined,
    name: undefined,
    nodes: undefined,
    edges: undefined,
    presentation: undefined,
  });
  // IDs can contain dots. Keep them separate from x/y field paths.
  const positions = ({ presentation = {} }: Graph) =>
    Object.keys(presentation)
      .sort()
      .map((node_id) => ({ ...presentation[node_id], node_id }));
  return {
    execution: [
      ...fields(settings(before), settings(after)).map(
        (key) => "설정 변경 · " + key,
      ),
      ...byId(before.nodes, after.nodes, (node) => node.node_id, "노드"),
      ...byId(before.edges, after.edges, (edge) => edge.edge_id, "연결"),
    ],
    metadata: before.name === after.name ? [] : ["Workflow 이름 변경"],
    layout: byId(
      positions(before),
      positions(after),
      (node) => node.node_id,
      "노드",
    ),
  };
}

function validId(value: unknown) {
  return typeof value === "string" && /^[A-Za-z0-9_.:-]{1,128}$/.test(value);
}

// Only recognized condition-producing node types qualify for the extra comparison detail.
const sequenceSourceKinds = new Set([
  ...activationKinds,
  "logic",
  "sequence",
  "branch",
  "switch",
  "fork",
  "join",
]);

export function compareSequenceInputOrders(
  before: Graph,
  after: Graph,
): SequenceOrder[] {
  const nodesById = (graph: Graph) =>
    new Map(graph.nodes.map((node) => [node.node_id, node]));
  const previous = nodesById(before);
  const next = nodesById(after);
  const usable = (edge: GraphEdge, nodes: ReturnType<typeof nodesById>) => {
    const source = nodes.get(edge.source_node_id);
    return (
      validId(edge.edge_id) &&
      !!source &&
      validId(source.node_id) &&
      source.node_schema_version === 1 &&
      sequenceSourceKinds.has(source.node_type)
    );
  };
  return before.nodes.flatMap((node) => {
    const nodeId = node.node_id;
    const peer = next.get(nodeId);
    if (
      node.node_type !== "sequence" ||
      node.node_schema_version !== 1 ||
      !validId(nodeId) ||
      peer?.node_type !== "sequence" ||
      fields(node, peer).length
    )
      return [];
    const left = configuredInputs(before, nodeId);
    const right = configuredInputs(after, nodeId);
    if (
      !left ||
      !right ||
      left.length < 2 ||
      left.length !== right.length ||
      left.some((edge) => !usable(edge, previous)) ||
      right.some((edge) => !usable(edge, next))
    )
      return [];
    const original = new Map(left.map((edge) => [edge.edge_id, edge]));
    if (
      right.some((edge) => {
        const prior = original.get(edge.edge_id);
        return (
          !prior ||
          fields(prior, edge).length > 0 ||
          previous.get(edge.source_node_id)?.node_type !==
            next.get(edge.source_node_id)?.node_type
        );
      }) ||
      right.every((edge, i) => edge.edge_id === left[i]?.edge_id)
    )
      return [];
    return [{ nodeId, before: left, after: right }];
  });
}

function record(value: unknown) {
  return object(value) && !Array.isArray(value);
}

async function read(workflowId: string, pin: Pin) {
  const { data, approval_hash } = await strategyRequest<GraphRecord>(
    "/workflows/" + encodeURIComponent(workflowId) + "?version=" + pin.version,
  );
  if (
    data.workflow_id !== workflowId ||
    data.workflow_version !== pin.version ||
    approval_hash !== pin.approval_hash ||
    data.schema_version !== 2 ||
    data.mode !== "DRY_RUN" ||
    data.fixture_only !== true ||
    typeof data.name !== "string" ||
    !Number.isSafeInteger(data.priority) ||
    !record(data.reset_policy) ||
    (data.risk !== undefined && !record(data.risk)) ||
    (data.presentation !== undefined && !record(data.presentation)) ||
    !Array.isArray(data.nodes) ||
    !data.nodes.length ||
    data.nodes.length > 100 ||
    !Array.isArray(data.edges) ||
    data.edges.length > 300 ||
    data.nodes.some(
      (n) => !validId(n.node_id) || !validId(n.node_type) || !record(n.config),
    ) ||
    data.edges.some(
      (e) =>
        !validId(e.edge_id) ||
        !validId(e.source_node_id) ||
        !validId(e.target_node_id),
    )
  )
    throw Error("invalid revision");
  return data;
}

function ChangeList({ title, changes }: { title: string; changes: string[] }) {
  return (
    <div>
      <h5>
        {title} 변경{!changes.length && " 없음"}
      </h5>
      {changes.length > 0 && (
        <ul>
          {changes.slice(0, 20).map((line) => (
            <li key={line}>
              <code>{line}</code>
            </li>
          ))}
        </ul>
      )}
      {changes.length > 20 && <small>총 {changes.length}건 중 20건 표시</small>}
    </div>
  );
}

function ComparePair({
  workflowId,
  from,
  to,
}: {
  workflowId: string;
  from?: Pin;
  to?: Pin;
}) {
  const [result, setResult] = useState<
    (Changes & { sequenceOrders: SequenceOrder[] }) | "pending" | "error" | null
  >(null);
  async function compare() {
    if (!from || !to || from.version === to.version || result === "pending")
      return;
    setResult("pending");
    try {
      const [a, b] = await Promise.all([
        read(workflowId, from),
        read(workflowId, to),
      ]);
      setResult({
        ...compareVersions(a, b),
        sequenceOrders: compareSequenceInputOrders(a, b),
      });
    } catch {
      setResult("error");
    }
  }
  return (
    <>
      <button
        disabled={
          !from || !to || from.version === to.version || result === "pending"
        }
        onClick={() => void compare()}
      >
        두 버전 비교
      </button>
      {result === "pending" && <small role="status">저장 버전 조회 중</small>}
      {result === "error" && (
        <p role="alert">
          비교할 수 없습니다. 권한과 보관 상태를 확인하고 참조 및 버전을 다시
          조회하세요.
        </p>
      )}
      {from && to && object(result) && (
        <section className="strategy-stack" aria-label="버전 비교 결과">
          <h4>
            <code>{workflowId}</code> · v{from.version} → v{to.version}
          </h4>
          <code>
            v{from.version} · {from.approval_hash}
          </code>
          <code>
            v{to.version} · {to.approval_hash}
          </code>
          <small>
            해시는 버전 번호와 이름을 포함하며 배치는 제외합니다. 비교는 실행
            승인이 아닙니다.
          </small>
          <ChangeList title="실행 정의" changes={result.execution} />
          <ChangeList title="메타데이터" changes={result.metadata} />
          <ChangeList title="배치" changes={result.layout} />
          {result.sequenceOrders.length > 0 && (
            <section
              className="strategy-stack"
              aria-label="순차 입력 순서 변경"
            >
              <h5>순차 입력 순서 변경</h5>
              <small>{sequenceInputOrderNote}</small>
              {result.sequenceOrders.map(({ nodeId, before, after }) => (
                <div key={nodeId} className="strategy-stack">
                  <strong>
                    Sequence <code>{nodeId}</code>
                  </strong>
                  <small>기준 v{from.version}</small>
                  <SequenceInputList
                    inputs={before}
                    label={"기준 순차 입력 순서 · " + nodeId}
                  />
                  <small>대상 v{to.version}</small>
                  <SequenceInputList
                    inputs={after}
                    label={"대상 순차 입력 순서 · " + nodeId}
                  />
                </div>
              ))}
            </section>
          )}
        </section>
      )}
    </>
  );
}

export function VersionCompare({
  workflowId,
  versions,
}: {
  workflowId: string;
  versions: Pin[];
}) {
  const [base, setBase] = useState("");
  const [target, setTarget] = useState("");
  const retained = versions.filter(
    (v) =>
      v.archived === false &&
      Number.isSafeInteger(v.version) &&
      v.version > 0 &&
      typeof v.approval_hash === "string" &&
      /^[0-9a-f]{64}$/.test(v.approval_hash) &&
      versions.filter((pin) => pin.version === v.version).length === 1,
  );
  const from = retained.find((v) => String(v.version) === base);
  const to = retained.find((v) => String(v.version) === target);
  if (retained.length < 2)
    return (
      <small>비교하려면 보관하지 않은 저장 버전이 두 개 이상 필요합니다.</small>
    );
  const options = retained.map((v) => (
    <option key={v.version} value={v.version}>
      v{v.version}
    </option>
  ));
  return (
    <section className="strategy-stack" aria-label="저장 버전 비교">
      <h4>저장 버전 비교</h4>
      <small>
        선택한 두 버전을 각각 조회합니다. 편집 중인 초안은 비교하지 않습니다.
      </small>
      <div className="strategy-toolbar">
        <label>
          비교 기준 버전
          <select value={base} onChange={(e) => setBase(e.target.value)}>
            <option value="">선택</option>
            {options}
          </select>
        </label>
        <label>
          비교 대상 버전
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="">선택</option>
            {options}
          </select>
        </label>
      </div>
      {/* Replacing either pin unmounts the old request, even across A → B → A. */}
      <ComparePair
        key={JSON.stringify([workflowId, from, to])}
        workflowId={workflowId}
        from={from}
        to={to}
      />
    </section>
  );
}
