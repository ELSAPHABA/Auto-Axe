import type { Graph, GraphEdge, GraphNode } from "./strategy-api";

export const sourceKinds = [
  "indicator",
  "group_condition",
  "group_member_condition",
  "group_comparison",
  "workflow_condition",
  "controlled_loop",
];
export const terminalKinds = ["condition_result", "stop", "intent"];
export const activationKinds = [
  ...sourceKinds,
  "latch",
  "wait",
  "timeout",
  "cooldown",
];
const stopForbiddenKinds = [
  "sequence",
  "branch",
  "join",
  "switch",
  "controlled_loop",
];

const casePorts = [
  "case_1",
  "case_2",
  "case_3",
  "case_4",
  "case_5",
  "case_6",
  "case_7",
  "case_8",
] as const;

function cases(count?: number) {
  return typeof count === "number" &&
    Number.isInteger(count) &&
    count >= 2 &&
    count <= casePorts.length
    ? casePorts.slice(0, count)
    : [];
}

export function workflowPorts(
  kind: GraphNode["node_type"],
  caseCount?: number,
): {
  inputs: GraphEdge["target_port"][];
  outputs: GraphEdge["source_port"][];
} {
  if (kind === "switch") {
    const inputs = cases(caseCount);
    return { inputs, outputs: [...inputs, "default", "unknown"] };
  }
  const inputs: GraphEdge["target_port"][] = [];
  const outputs: GraphEdge["source_port"][] = [];
  if (!sourceKinds.includes(kind)) inputs.push("condition");
  if (activationKinds.includes(kind)) inputs.push("activation");
  if (!terminalKinds.includes(kind)) outputs.push("result");
  if (kind === "branch") outputs.push("true", "false", "unknown");
  return { inputs, outputs };
}

/** Incremental editor guard; the backend still validates the complete graph. */
export function connectionIssue(graph: Graph, edge: GraphEdge): string | null {
  const {
    source_node_id: from,
    target_node_id: to,
    source_port: output,
    target_port: input,
  } = edge;
  const nodes = new Map(graph.nodes.map((n) => [n.node_id, n]));
  const src = nodes.get(from),
    dst = nodes.get(to);
  if (!src || !dst || from === to) return "연결할 노드가 유효하지 않습니다.";
  if (graph.edges.length >= 300) return "연결은 최대 300개입니다.";
  if (terminalKinds.includes(src.node_type))
    return "종료 노드는 출력 연결을 가질 수 없습니다.";
  if (src.node_type === "switch") {
    if (
      ![...cases(src.config.case_count), "default", "unknown"].includes(output)
    )
      return "Switch 출력 포트가 유효하지 않습니다.";
  } else if (
    output !== "result" &&
    (src.node_type !== "branch" ||
      !["true", "false", "unknown"].includes(output))
  ) {
    return "출력 포트가 노드 유형과 호환되지 않습니다.";
  }
  if (dst.node_type === "switch") {
    if (!cases(dst.config.case_count).some((port) => port === input))
      return "Switch 입력 포트가 유효하지 않습니다.";
  } else if (input === "activation") {
    if (!activationKinds.includes(dst.node_type))
      return "활성화 입력을 지원하지 않는 노드입니다.";
  } else if (input !== "condition" || sourceKinds.includes(dst.node_type)) {
    return "입력 포트가 노드 유형과 호환되지 않습니다.";
  }
  if (
    graph.edges.some(
      (e) =>
        e.edge_id === edge.edge_id ||
        (e.source_node_id === from &&
          e.target_node_id === to &&
          e.source_port === output &&
          e.target_port === input),
    )
  )
    return "이미 존재하는 연결입니다.";
  const multiple =
    input === "condition" &&
    (dst.node_type === "sequence" ||
      dst.node_type === "join" ||
      (dst.node_type === "logic" && dst.config.operator !== "NOT"));
  if (
    !multiple &&
    graph.edges.some((e) => e.target_node_id === to && e.target_port === input)
  )
    return "이미 연결된 단일 입력 포트입니다.";

  const outgoing = new Map<string, string[]>();
  const incoming = new Map<string, GraphEdge[]>();
  for (const e of [...graph.edges, edge]) {
    outgoing.set(e.source_node_id, [
      ...(outgoing.get(e.source_node_id) ?? []),
      e.target_node_id,
    ]);
    incoming.set(e.target_node_id, [
      ...(incoming.get(e.target_node_id) ?? []),
      e,
    ]);
  }
  const reachable = [to],
    visited = new Set<string>();
  while (reachable.length) {
    const id = reachable.pop()!;
    if (id === from) return "순환 연결은 허용되지 않습니다.";
    if (visited.has(id)) continue;
    visited.add(id);
    reachable.push(...(outgoing.get(id) ?? []));
  }
  // Match the server's independent Stop ancestry check, including edges added
  // upstream after an existing Stop was wired. Missing arity is allowed in drafts.
  for (const n of graph.nodes) {
    if (n.node_type !== "stop") continue;
    const pending = [n.node_id],
      seen = new Set<string>();
    while (pending.length) {
      const id = pending.pop()!;
      if (seen.has(id)) continue;
      seen.add(id);
      for (const e of incoming.get(id) ?? []) {
        if (
          e.source_port !== "result" ||
          e.target_port !== "condition" ||
          stopForbiddenKinds.includes(
            nodes.get(e.source_node_id)?.node_type ?? "",
          )
        )
          return "중단 경로는 실행 분기·활성화 연결과 독립적이어야 합니다.";
        pending.push(e.source_node_id);
      }
    }
  }
  return null;
}
