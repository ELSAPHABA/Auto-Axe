import { useState } from "react";
import type { Connection } from "@xyflow/react";
import type { Graph } from "./strategy-api";
import { workflowPorts } from "./strategy-connections";

export type PortConnectionOutcome =
  { status: "added"; edgeId: string } | { status: "rejected"; reason: string };

export function WorkflowPortConnection({
  definition,
  draftRevision,
  disabled,
  onConnect,
}: {
  definition: Pick<Graph, "nodes" | "edges">;
  draftRevision: number;
  disabled: boolean;
  onConnect: (connection: Connection) => PortConnectionOutcome;
}) {
  const [choice, setChoice] = useState({
    from: "",
    output: "",
    to: "",
    input: "",
  });
  const [feedback, setFeedback] = useState<{
    outcome: PortConnectionOutcome;
    draftRevision: number;
  } | null>(null);
  const seen = new Set<string>();
  const ambiguous = new Set<string>();
  for (const node of definition.nodes) {
    if (seen.has(node.node_id)) ambiguous.add(node.node_id);
    seen.add(node.node_id);
  }
  const ports = definition.nodes
    .filter((node) => !ambiguous.has(node.node_id))
    .map((node) => ({
      node,
      ...workflowPorts(
        node.node_type,
        node.node_type === "switch" ? node.config.case_count : undefined,
      ),
    }));
  const sources = ports.filter(({ outputs }) => outputs.length);
  const targets = ports.filter(({ inputs }) => inputs.length);
  const source = sources.find(({ node }) => node.node_id === choice.from);
  const target = targets.find(({ node }) => node.node_id === choice.to);
  const output = source?.outputs.find((port) => port === choice.output);
  const input = target?.inputs.find((port) => port === choice.input);

  function choose(next: Partial<typeof choice>) {
    setChoice((old) => ({ ...old, ...next }));
    setFeedback(null);
  }

  const outcome = feedback?.outcome;
  return (
    <section aria-label="편집기 포트 연결" className="strategy-stack">
      <small>출력과 입력을 선택해 현재 편집 초안에만 연결합니다.</small>
      <label>
        출발 노드
        <select
          disabled={disabled}
          value={source?.node.node_id ?? ""}
          onChange={(event) => choose({ from: event.target.value, output: "" })}
        >
          <option value="">출발 노드 선택</option>
          {sources.map(({ node }) => (
            <option key={node.node_id} value={node.node_id}>
              {node.node_id} · {node.node_type}
            </option>
          ))}
        </select>
      </label>
      <label>
        출력 포트
        <select
          disabled={disabled || !source}
          value={output ?? ""}
          onChange={(event) => choose({ output: event.target.value })}
        >
          <option value="">출력 포트 선택</option>
          {source?.outputs.map((port) => (
            <option key={port}>{port}</option>
          ))}
        </select>
      </label>
      <label>
        도착 노드
        <select
          disabled={disabled}
          value={target?.node.node_id ?? ""}
          onChange={(event) => choose({ to: event.target.value, input: "" })}
        >
          <option value="">도착 노드 선택</option>
          {targets.map(({ node }) => (
            <option key={node.node_id} value={node.node_id}>
              {node.node_id} · {node.node_type}
            </option>
          ))}
        </select>
      </label>
      <label>
        입력 포트
        <select
          disabled={disabled || !target}
          value={input ?? ""}
          onChange={(event) => choose({ input: event.target.value })}
        >
          <option value="">입력 포트 선택</option>
          {target?.inputs.map((port) => (
            <option key={port}>{port}</option>
          ))}
        </select>
      </label>
      <button
        type="button"
        disabled={disabled || !source || !output || !target || !input}
        onClick={() => {
          if (disabled || !source || !output || !target || !input) return;
          setFeedback({
            draftRevision,
            outcome: onConnect({
              source: source.node.node_id,
              sourceHandle: output,
              target: target.node.node_id,
              targetHandle: input,
            }),
          });
        }}
      >
        연결 추가
      </button>
      {outcome?.status === "added" &&
        definition.edges.some((edge) => edge.edge_id === outcome.edgeId) && (
          <small role="status">현재 초안에 연결을 추가했습니다.</small>
        )}
      {outcome?.status === "rejected" &&
        feedback?.draftRevision === draftRevision && (
          <small className="strategy-error" role="alert">
            {outcome.reason}
          </small>
        )}
    </section>
  );
}
