import { useLayoutEffect, useRef, useState } from "react";
import {
  strategyRequest,
  type GraphEdge,
  type GraphNode,
  type GraphRecord,
} from "./strategy-api";

type Pin = Extract<GraphNode, { node_type: "workflow_condition" }>["config"];
type Topology = {
  name: string;
  nodeCount: number;
  edgeCount: number;
  nodes: Pick<GraphNode, "node_id" | "node_type">[];
  edges: GraphEdge[];
};
const visibleLimit = 20;
const graphKinds = new Set<GraphNode["node_type"]>([
  "indicator",
  "group_condition",
  "group_member_condition",
  "group_comparison",
  "workflow_condition",
  "controlled_loop",
  "logic",
  "latch",
  "sequence",
  "branch",
  "switch",
  "fork",
  "join",
  "wait",
  "timeout",
  "cooldown",
  "condition_result",
  "stop",
  "intent",
]);
const validId = (v: unknown) =>
  typeof v === "string" && /^[A-Za-z0-9_.:-]{1,128}$/.test(v);
const casePort = (v: unknown) =>
  typeof v === "string" && /^case_[1-8]$/.test(v);

function usable(pin: Pin, parentWorkflowId: string) {
  return (
    pin &&
    validId(pin.workflow_id) &&
    pin.workflow_id !== parentWorkflowId &&
    Number.isSafeInteger(pin.workflow_version) &&
    pin.workflow_version > 0 &&
    typeof pin.approval_hash === "string" &&
    /^[0-9a-f]{64}$/.test(pin.approval_hash) &&
    pin.approval_hash !== "0".repeat(64)
  );
}

async function readChild(pin: Pin): Promise<Topology> {
  const { data, approval_hash } = await strategyRequest<GraphRecord>(
    "/workflows/" +
      encodeURIComponent(pin.workflow_id) +
      "?version=" +
      pin.workflow_version,
  );
  if (
    data?.workflow_id !== pin.workflow_id ||
    data.workflow_version !== pin.workflow_version ||
    approval_hash !== pin.approval_hash ||
    data.schema_version !== 2 ||
    data.mode !== "DRY_RUN" ||
    data.fixture_only !== true ||
    typeof data.name !== "string" ||
    !data.name.trim() ||
    [...data.name].length > 128 ||
    !Array.isArray(data.nodes) ||
    data.nodes.length < 1 ||
    data.nodes.length > 100 ||
    !Array.isArray(data.edges) ||
    data.edges.length > 300 ||
    data.nodes.some(
      (node) =>
        !node ||
        !validId(node.node_id) ||
        !graphKinds.has(node.node_type) ||
        node.node_schema_version !== 1 ||
        !node.config ||
        typeof node.config !== "object" ||
        Array.isArray(node.config),
    )
  )
    throw Error("invalid pinned graph");
  const ids = new Set(data.nodes.map((n) => n.node_id));
  if (
    ids.size !== data.nodes.length ||
    data.edges.some(
      (edge) =>
        !edge ||
        !validId(edge.edge_id) ||
        !ids.has(edge.source_node_id) ||
        !ids.has(edge.target_node_id) ||
        (!["result", "true", "false", "unknown", "default"].includes(
          edge.source_port,
        ) &&
          !casePort(edge.source_port)) ||
        (!["condition", "activation"].includes(edge.target_port) &&
          !casePort(edge.target_port)),
    ) ||
    new Set(data.edges.map((e) => e.edge_id)).size !== data.edges.length
  )
    throw Error("invalid pinned graph wiring");
  return {
    name: data.name,
    nodeCount: data.nodes.length,
    edgeCount: data.edges.length,
    nodes: data.nodes
      .slice(0, visibleLimit)
      .map(({ node_id, node_type }) => ({ node_id, node_type })),
    edges: data.edges.slice(0, visibleLimit),
  };
}

function PinnedChild({
  pin,
  disabled,
  onExactName,
}: {
  pin: Pin | null;
  disabled: boolean;
  onExactName?: (name: string | null) => void;
}) {
  const mounted = useRef(false);
  const reading = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const [result, setResult] = useState<Topology | "reading" | "error" | null>(
    null,
  );
  async function inspect() {
    if (!pin || disabled || reading.current) return;
    reading.current = true;
    onExactName?.(null);
    setResult("reading");
    try {
      const next = await readChild(pin);
      if (!mounted.current) return;
      setResult(next);
      onExactName?.(next.name);
    } catch {
      if (mounted.current) setResult("error");
    } finally {
      reading.current = false;
    }
  }
  const versionLabel = pin
    ? pin.workflow_id + " · v" + pin.workflow_version
    : "";
  return (
    <>
      {pin ? (
        <code>적용된 참조 · {versionLabel}</code>
      ) : (
        <small>유효한 참조 Workflow 버전과 승인 해시를 먼저 적용하세요.</small>
      )}
      <button
        disabled={!pin || disabled || result === "reading"}
        onClick={() => void inspect()}
      >
        하위 그래프 조회
      </button>
      {result === "reading" && (
        <small role="status">고정 하위 버전 조회 중</small>
      )}
      {result === "error" && (
        <p role="alert">
          고정 하위 버전을 조회할 수 없습니다. 참조 버전과 보관 상태 및 조회
          권한을 확인하세요.
        </p>
      )}
      {pin && result && typeof result === "object" && (
        <section className="strategy-stack" aria-label="하위 그래프 조회 결과">
          <h5>
            <code>{result.name}</code>
          </h5>
          <code>{versionLabel}</code>
          <code>{pin.approval_hash}</code>
          <small>
            노드 {result.nodeCount}개 · 연결 {result.edgeCount}개
          </small>
          <h6>노드</h6>
          <ul aria-label="하위 노드">
            {result.nodes.map((node) => (
              <li key={node.node_id}>
                <code>
                  {node.node_id} · {node.node_type}
                </code>
              </li>
            ))}
          </ul>
          {result.nodeCount > visibleLimit && (
            <small>
              노드 {result.nodeCount}개 중 {visibleLimit}개 표시
            </small>
          )}
          <h6>연결</h6>
          {result.edges.length ? (
            <ul aria-label="하위 연결">
              {result.edges.map((edge) => (
                <li key={edge.edge_id}>
                  <code>
                    {edge.edge_id} · {edge.source_node_id} [{edge.source_port}]
                    → {edge.target_node_id} [{edge.target_port}]
                  </code>
                </li>
              ))}
            </ul>
          ) : (
            <small>연결 없음</small>
          )}
          {result.edgeCount > visibleLimit && (
            <small>
              연결 {result.edgeCount}개 중 {visibleLimit}개 표시
            </small>
          )}
        </section>
      )}
    </>
  );
}

export function WorkflowChildPreview({
  pin,
  parentWorkflowId,
  disabled,
  onExactName,
}: {
  pin: Pin;
  parentWorkflowId: string;
  disabled: boolean;
  onExactName?: (name: string | null) => void;
}) {
  const applied = usable(pin, parentWorkflowId) ? pin : null;
  return (
    <section className="strategy-stack" aria-label="고정 하위 Workflow">
      <h4>고정 하위 Workflow</h4>
      <small>
        적용된 참조의 저장 그래프를 읽습니다. 참조 검증, 편집 또는 실행 승인이
        아닙니다.
      </small>
      {/* A changed pin replaces the viewer, so late responses cannot set its result. */}
      <PinnedChild
        key={JSON.stringify([
          applied?.workflow_id,
          applied?.workflow_version,
          applied?.approval_hash,
        ])}
        pin={applied}
        disabled={disabled}
        onExactName={onExactName}
      />
    </section>
  );
}
