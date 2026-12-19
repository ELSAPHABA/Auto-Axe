import type { Graph } from "./strategy-api";
import { workflowPorts } from "./strategy-connections";

type Draft = Pick<Graph, "nodes" | "edges">;

export function configuredInputs({ nodes, edges }: Draft, nodeId: string) {
  const incoming = edges.filter((edge) => edge?.target_node_id === nodeId);
  const sources = new Map(nodes.map((node) => [node.node_id, node]));
  if (sources.size !== nodes.length) return null;
  const edgeIds = new Set<string>();
  const portsSeen = new Set<string>();
  for (const edge of incoming) {
    const source = sources.get(edge.source_node_id);
    if (
      !source ||
      edge.source_node_id === nodeId ||
      edge.target_port !== "condition" ||
      typeof edge.edge_id !== "string" ||
      !edge.edge_id
    )
      return null;

    const ports = workflowPorts(
      source.node_type,
      source.node_type === "switch" ? source.config?.case_count : undefined,
    );
    const key = JSON.stringify([edge.source_node_id, edge.source_port]);
    if (
      (source.node_type === "switch" && !ports.inputs.length) ||
      !ports.outputs.includes(edge.source_port) ||
      edgeIds.has(edge.edge_id) ||
      portsSeen.has(key)
    )
      return null;
    edgeIds.add(edge.edge_id);
    portsSeen.add(key);
  }
  return incoming;
}

export const sequenceInputOrderNote =
  "설정된 연결 순서입니다. 평가 결과가 아닙니다.";

export function SequenceInputList({
  inputs,
  label,
}: {
  inputs: Graph["edges"];
  label: string;
}) {
  return (
    <ol aria-label={label} className="list-decimal pl-5">
      {inputs.map((edge) => (
        <li key={edge.edge_id}>
          <code>{edge.source_node_id}</code> · <code>{edge.source_port}</code>
        </li>
      ))}
    </ol>
  );
}

export function SequenceInputOrder({
  definition,
  nodeId,
}: {
  definition: Draft;
  nodeId: string;
}) {
  const inputs = configuredInputs(definition, nodeId);
  return (
    <div className="strategy-stack">
      <h4>순차 입력 순서</h4>
      {inputs?.length ? (
        <>
          <SequenceInputList inputs={inputs} label="순차 입력 순서" />
          <small>{sequenceInputOrderNote}</small>
        </>
      ) : (
        <small>
          {inputs
            ? "연결된 조건 입력이 없습니다."
            : "입력 연결을 확인하면 순서를 표시합니다."}
        </small>
      )}
    </div>
  );
}
