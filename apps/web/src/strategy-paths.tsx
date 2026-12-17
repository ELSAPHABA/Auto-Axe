import type { components } from "../../../packages/contracts/generated/api";
import {
  type Graph,
  type GraphEdge,
  qualifiedServerTime,
} from "./strategy-api";

type Invocation = components["schemas"]["InvocationAudit"];
type Result = components["schemas"]["NodeResult"];
const truth = ["TRUE", "FALSE", "UNKNOWN", "SKIPPED", "UNEVALUATED"];

// Display the last evaluated fixture graph only, never an edited definition.
export function sameDefinition(a: Graph, b: Graph): boolean {
  return (
    JSON.stringify({ ...a, presentation: {} }) ===
    JSON.stringify({ ...b, presentation: {} })
  );
}

export function edgeStatus(
  graph: Graph,
  edge: GraphEdge,
  nodes?: Record<string, Result>,
) {
  function nodeResult(id: string) {
    const result = nodes && Object.hasOwn(nodes, id) ? nodes[id] : undefined;
    return result && truth.includes(result.effective) ? result : undefined;
  }
  const src = nodeResult(edge.source_node_id);
  const dst = nodeResult(edge.target_node_id);
  if (
    !src ||
    !dst ||
    src.effective === "UNEVALUATED" ||
    dst.effective === "UNEVALUATED"
  )
    return "unevaluated";
  if (src.effective === "SKIPPED" || dst.effective === "SKIPPED")
    return "skipped";
  function output(e: GraphEdge) {
    const r = nodeResult(e.source_node_id);
    if (!r || r.effective === "UNEVALUATED") return "UNEVALUATED";
    if (r.effective === "SKIPPED") return "SKIPPED";
    const kind = graph.nodes.find(
      (n) => n.node_id === e.source_node_id,
    )?.node_type;
    if (kind === "switch")
      return r.selected_port === e.source_port ? "TRUE" : "SKIPPED";
    return e.source_port === "result"
      ? r.effective
      : r.effective.toLowerCase() === e.source_port
        ? "TRUE"
        : "SKIPPED";
  }
  const value = output(edge);
  if (
    edge.target_port === "activation"
      ? value !== "TRUE"
      : value === "SKIPPED" || value === "UNEVALUATED"
  )
    return "skipped";
  if (
    graph.nodes.find((n) => n.node_id === edge.target_node_id)?.node_type ===
      "switch" &&
    edge.target_port !== "activation"
  ) {
    const earlier = graph.edges.filter(
      (e) =>
        e.target_node_id === edge.target_node_id &&
        e.target_port !== "activation" &&
        e.target_port < edge.target_port,
    );
    if (earlier.some((e) => output(e) !== "FALSE")) return "skipped";
  }
  return "evaluated";
}

export function canvasEvaluationStamp(
  ordinal: unknown,
  evaluationAt: unknown,
): { ordinal: number; at: string | null } | null {
  if (
    typeof ordinal !== "number" ||
    !Number.isSafeInteger(ordinal) ||
    ordinal < 1
  )
    return null;
  return { ordinal, at: qualifiedServerTime(evaluationAt) };
}

export function canvasBranchLabel(
  edge: GraphEdge,
  status: ReturnType<typeof edgeStatus>,
) {
  const port = edge.source_port;
  const source =
    port === "result"
      ? ""
      : port === "true" || port === "false" || port === "unknown"
        ? port.toUpperCase()
        : port;
  const branch = [
    source,
    edge.target_port.startsWith("case_") ? edge.target_port : "",
  ]
    .filter(Boolean)
    .join(" → ");
  if (!branch) return undefined;
  const outcome =
    status === "evaluated"
      ? "평가 경로"
      : status === "skipped"
        ? "미선택 · SKIPPED"
        : "미평가 · UNEVALUATED";
  return branch + " · " + outcome;
}

export function validPaths(
  paths: Invocation[] | undefined,
  nodes: Record<string, Result>,
  approval?: string,
): boolean {
  if (paths === undefined) return true;
  if (!Array.isArray(paths) || paths.length === 0 || paths.length > 301)
    return false;
  const seen = new Map<string, Invocation>();
  for (const p of paths) {
    if (
      !p ||
      !Array.isArray(p.path) ||
      p.path.some((v) => typeof v !== "string" || !v) ||
      !p.workflow_id ||
      !Number.isSafeInteger(p.workflow_version) ||
      p.workflow_version < 1 ||
      !/^[a-f0-9]{64}$/.test(p.approval_hash) ||
      !Number.isSafeInteger(p.reset_epoch) ||
      p.reset_epoch < 0 ||
      !p.nodes ||
      !Array.isArray(p.edges) ||
      Object.values(p.nodes).some(
        (n) =>
          !n ||
          n.value != null ||
          !truth.includes(n.raw) ||
          !truth.includes(n.effective),
      )
    )
      return false;
    const key = JSON.stringify(p.path);
    if (seen.has(key)) return false;
    if (p.path.length) {
      const parent = seen.get(JSON.stringify(p.path.slice(0, -1)));
      const caller = p.path.at(-1);
      if (!parent || !caller || !(caller in parent.nodes)) return false;
    } else if (seen.size || (approval && p.approval_hash !== approval))
      return false;
    if (
      new Set(p.edges.map((e) => e.edge_id)).size !== p.edges.length ||
      p.edges.some(
        (e) =>
          !["evaluated", "skipped", "unevaluated"].includes(e.status) ||
          !(e.source_node_id in p.nodes) ||
          !(e.target_node_id in p.nodes),
      )
    )
      return false;
    seen.set(key, p);
  }
  const root = seen.get("[]");
  return (
    !!root &&
    Object.keys(root.nodes).length === Object.keys(nodes).length &&
    Object.entries(nodes).every(([id, n]) => {
      const v = root.nodes[id];
      return (
        v &&
        v.raw === n.raw &&
        v.effective === n.effective &&
        v.reason === n.reason &&
        v.hits === n.hits &&
        v.selected_port === n.selected_port &&
        JSON.stringify(v.input_refs ?? []) ===
          JSON.stringify(n.input_refs ?? [])
      );
    })
  );
}

/** Counts the audit rows, not guessed condition kinds or the caller's hits. */
export function directAuditNodeTotals(entry: Invocation): {
  trueCount: number;
  nodeCount: number;
} | null {
  if (
    !Array.isArray(entry.path) ||
    entry.path.length !== 1 ||
    !/^[A-Za-z0-9_.:-]{1,128}$/.test(entry.path[0] ?? "") ||
    !entry.nodes ||
    typeof entry.nodes !== "object" ||
    Array.isArray(entry.nodes)
  )
    return null;
  const rows = Object.entries(entry.nodes);
  if (
    rows.length < 1 ||
    rows.length > 100 ||
    rows.some(
      ([id, node]) =>
        !/^[A-Za-z0-9_.:-]{1,128}$/.test(id) ||
        !node ||
        node.value != null ||
        !truth.includes(node.raw) ||
        !truth.includes(node.effective),
    )
  )
    return null;
  return {
    trueCount: rows.filter(([, node]) => node.effective === "TRUE").length,
    nodeCount: rows.length,
  };
}

function verifiedDirectConditionCounts(
  invocation: Invocation,
  audited: NonNullable<ReturnType<typeof directAuditNodeTotals>>,
) {
  const counts = invocation.condition_counts;
  if (
    !counts ||
    typeof counts !== "object" ||
    Array.isArray(counts) ||
    !Object.hasOwn(counts, "fulfilled") ||
    !Object.hasOwn(counts, "total")
  )
    return null;
  const { fulfilled, total } = counts;
  if (
    !Number.isSafeInteger(fulfilled) ||
    !Number.isSafeInteger(total) ||
    total < 1 ||
    fulfilled < 0 ||
    fulfilled > total ||
    total > audited.nodeCount ||
    fulfilled > audited.trueCount ||
    total - fulfilled > audited.nodeCount - audited.trueCount
  )
    return null;
  return { fulfilled, total };
}

export function PathAudit({
  paths,
  countDirectAuditNodes = false,
  showDirectConditionCounts = false,
}: {
  paths?: Invocation[];
  countDirectAuditNodes?: boolean;
  showDirectConditionCounts?: boolean;
}) {
  if (!paths?.length) return null;
  const root = paths[0]?.path.length === 0 ? paths[0] : undefined;
  return (
    <section className="strategy-stack" aria-label="과거 평가 경로 감사">
      <h4>과거 평가 경로 감사</h4>
      <small>당시 입력 경로 · 실행 허가 아님</small>
      {paths.map((p) => {
        const totals =
          (countDirectAuditNodes || showDirectConditionCounts) &&
          root?.nodes &&
          Object.hasOwn(root.nodes, p.path[0] ?? "")
            ? directAuditNodeTotals(p)
            : null;
        const conditions =
          showDirectConditionCounts && totals
            ? verifiedDirectConditionCounts(p, totals)
            : null;
        return (
          <details key={JSON.stringify(p.path)} open={p.path.length === 0}>
            <summary>
              {p.path.length ? p.path.join(" / ") : "최상위 Workflow"} ·{" "}
              {p.workflow_id} v{p.workflow_version}
            </summary>
            <small>
              리셋 주기 {p.reset_epoch} · {p.approval_hash}
            </small>
            {countDirectAuditNodes && totals && (
              <div
                role="group"
                aria-label="직접 호출 감사 노드 집계"
                title="당시 직접 호출에 기록된 노드 결과의 집계이며, 조건 종류별 집계나 실행 허가가 아닙니다."
              >
                유효 TRUE {totals.trueCount} / 감사 노드 {totals.nodeCount}
              </div>
            )}
            {conditions && (
              <div
                role="group"
                aria-label="직접 호출 감사 조건식 집계"
                title="검증된 과거 직접 호출의 조건식 결과만 집계합니다. 현재 신호나 실행 허가가 아닙니다."
              >
                유효 충족 {conditions.fulfilled} / 조건식 {conditions.total}
              </div>
            )}
            {p.path.length > 0 && (
              <div className="strategy-metrics">
                {Object.entries(p.nodes).map(([id, n]) => (
                  <div key={id}>
                    <small>{id}</small>
                    <strong>
                      {n.raw} / {n.effective}
                    </strong>
                    <span>
                      {n.reason} · hit {n.hits}
                      {n.selected_port ? " · 선택 " + n.selected_port : ""}
                    </span>
                  </div>
                ))}
              </div>
            )}
            <div className="strategy-stack">
              {p.edges.map((e) => (
                <div key={e.edge_id} className={"workflow-path-" + e.status}>
                  <strong>
                    {e.status === "evaluated"
                      ? "평가 경로"
                      : e.status === "skipped"
                        ? "미선택 경로"
                        : "미평가 경로"}
                  </strong>{" "}
                  <small>
                    {e.source_node_id}:{e.source_port} → {e.target_node_id}:
                    {e.target_port}
                  </small>
                </div>
              ))}
            </div>
          </details>
        );
      })}
    </section>
  );
}
