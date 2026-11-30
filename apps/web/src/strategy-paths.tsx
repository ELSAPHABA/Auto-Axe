import type { components } from "../../../packages/contracts/generated/api";
import type { Graph, GraphEdge } from "./strategy-api";

type Invocation = components["schemas"]["InvocationAudit"];
type Result = components["schemas"]["NodeResult"];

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
  const src = nodes?.[edge.source_node_id];
  const dst = nodes?.[edge.target_node_id];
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
    const r = nodes?.[e.source_node_id];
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

export function validPaths(
  paths: Invocation[] | undefined,
  nodes: Record<string, Result>,
  approval?: string,
): boolean {
  if (paths === undefined) return true;
  if (!Array.isArray(paths) || paths.length === 0 || paths.length > 301)
    return false;
  const seen = new Map<string, Invocation>();
  const truth = ["TRUE", "FALSE", "UNKNOWN", "SKIPPED", "UNEVALUATED"];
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

export function PathAudit({ paths }: { paths?: Invocation[] }) {
  if (!paths?.length) return null;
  return (
    <section className="strategy-stack" aria-label="과거 평가 경로 감사">
      <h4>과거 평가 경로 감사</h4>
      <small>당시 입력 경로 · 실행 허가 아님</small>
      {paths.map((p) => (
        <details key={JSON.stringify(p.path)} open={p.path.length === 0}>
          <summary>
            {p.path.length ? p.path.join(" / ") : "최상위 Workflow"} ·{" "}
            {p.workflow_id} v{p.workflow_version}
          </summary>
          <small>
            리셋 주기 {p.reset_epoch} · {p.approval_hash}
          </small>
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
      ))}
    </section>
  );
}
