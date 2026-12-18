import type { Graph, GraphNode, GraphEdge } from "./strategy-api";
import { connectionIssue } from "./strategy-connections";

type Position = { x: number; y: number };

export function clonedWorkflowName(name: string): string {
  const suffix = " 복제";
  const prefixLimit = 128 - [...suffix].length;
  if ([...name].length <= prefixLimit) return name + suffix;
  // Graph strips Unicode White_Space, including NEL but not BOM.
  const prefix = [...name.replace(/^\p{White_Space}+/u, "")]
    .slice(0, prefixLimit)
    .join("")
    .replace(/\p{White_Space}+$/u, "");
  return prefix + suffix;
}

export function draftNodePosition(
  presentation: Graph["presentation"],
  id: string,
  index: number,
): Position {
  const saved =
    presentation && Object.hasOwn(presentation, id)
      ? presentation[id]
      : undefined;
  return saved ?? { x: index * 180, y: 50 };
}

export function alignSelection(
  graph: Graph,
  ids: readonly string[],
  axis: "x" | "y",
): Graph {
  const chosen = new Set(ids);
  if (chosen.size < 2) return graph;

  const selected = new Map<string, Position>();
  let anchor = Infinity;
  for (const [index, { node_id }] of graph.nodes.entries()) {
    if (!chosen.has(node_id)) continue;
    const position = draftNodePosition(graph.presentation, node_id, index);
    if (
      selected.has(node_id) ||
      !Number.isFinite(position.x) ||
      !Number.isFinite(position.y)
    )
      return graph;
    selected.set(node_id, position);
    anchor = Math.min(anchor, position[axis]);
  }
  if (selected.size < 2) return graph;

  const moved: [string, Position][] = [];
  for (const [id, position] of selected)
    if (position[axis] !== anchor)
      moved.push([id, { ...position, [axis]: anchor }]);

  return moved.length
    ? {
        ...graph,
        presentation: { ...graph.presentation, ...Object.fromEntries(moved) },
      }
    : graph;
}

export type DraftSelection = {
  nodes: GraphNode[];
  edges: GraphEdge[];
  presentation: Record<string, Position>;
};

export function captureSelection(
  graph: Graph,
  ids: readonly string[],
): DraftSelection {
  const chosen = new Set(ids);
  const nodes = graph.nodes.filter((n) => chosen.has(n.node_id));
  return structuredClone({
    nodes,
    edges: graph.edges.filter(
      (e) => chosen.has(e.source_node_id) && chosen.has(e.target_node_id),
    ),
    presentation: Object.fromEntries(
      nodes.map((n) => [
        n.node_id,
        draftNodePosition(
          graph.presentation,
          n.node_id,
          graph.nodes.indexOf(n),
        ),
      ]),
    ),
  });
}

export function pasteSelection(
  graph: Graph,
  selection: DraftSelection,
  newId: (prefix: string) => string,
) {
  if (
    graph.nodes.length + selection.nodes.length > 100 ||
    graph.edges.length + selection.edges.length > 300
  )
    throw new Error("노드 100개 또는 연결 300개 제한을 초과합니다.");
  const used = new Set([
    ...graph.nodes.map((n) => n.node_id),
    ...graph.edges.map((e) => e.edge_id),
  ]);
  function fresh(prefix: string) {
    const id = newId(prefix);
    if (used.has(id)) throw new Error("새 식별자가 기존 식별자와 충돌합니다.");
    used.add(id);
    return id;
  }
  const remap = new Map(selection.nodes.map((n) => [n.node_id, fresh("n")]));
  const nodes = selection.nodes.map((n) => ({
    ...structuredClone(n),
    node_id: remap.get(n.node_id)!,
  }));
  const presentation = { ...graph.presentation };
  for (const [oldId, id] of remap) {
    const pos = selection.presentation[oldId] ?? { x: 0, y: 0 };
    presentation[id] = { x: pos.x + 30, y: pos.y + 30 };
  }
  let next: Graph = {
    ...graph,
    nodes: [...graph.nodes, ...nodes],
    edges: [...graph.edges],
    presentation,
  };
  for (const original of selection.edges) {
    const source = remap.get(original.source_node_id),
      target = remap.get(original.target_node_id);
    if (!source || !target)
      throw new Error("복사된 연결의 노드가 누락되었습니다.");
    const edge = {
      ...original,
      edge_id: fresh("edge"),
      source_node_id: source,
      target_node_id: target,
    };
    const issue = connectionIssue(next, edge);
    if (issue) throw new Error(issue);
    next = { ...next, edges: [...next.edges, edge] };
  }
  return { graph: next, ids: nodes.map((n) => n.node_id) };
}

export function removeSelection(
  graph: Graph,
  ids: readonly string[],
  edgeIds: readonly string[] = [],
): Graph {
  const chosen = new Set(ids),
    chosenEdges = new Set(edgeIds);
  const presentation = { ...graph.presentation };
  for (const id of chosen) delete presentation[id];
  return {
    ...graph,
    presentation,
    nodes: graph.nodes.filter((n) => !chosen.has(n.node_id)),
    edges: graph.edges.filter(
      (e) =>
        !chosen.has(e.source_node_id) &&
        !chosen.has(e.target_node_id) &&
        !chosenEdges.has(e.edge_id),
    ),
  };
}

/** Retain draft incompleteness, but don't silently invalidate existing wires. */
export function replaceConfig(
  graph: Graph,
  id: string,
  config: GraphNode["config"],
): Graph {
  const current = graph.nodes.find((n) => n.node_id === id);
  if (!current) throw new Error("선택된 노드가 없습니다.");
  const updated = { ...current, config } as GraphNode;
  if (
    (updated.node_type === "workflow_condition" ||
      updated.node_type === "controlled_loop") &&
    updated.config.workflow_id === graph.workflow_id
  )
    throw new Error("자기 Workflow 참조는 허용되지 않습니다.");
  const next = {
    ...graph,
    nodes: graph.nodes.map((n) => (n.node_id === id ? updated : n)),
  };
  for (const edge of next.edges.filter(
    (e) => e.source_node_id === id || e.target_node_id === id,
  )) {
    const issue = connectionIssue(
      { ...next, edges: next.edges.filter((e) => e.edge_id !== edge.edge_id) },
      edge,
    );
    if (issue) throw new Error("기존 연결을 먼저 수정하세요: " + issue);
  }
  return next;
}
