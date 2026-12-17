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

export type PortDisconnectionOutcome =
  | { status: "removed"; edgeId: string }
  | { status: "rejected"; reason: string };

export function WorkflowPortDisconnection({
  edges,
  draftRevision,
  disabled,
  onDisconnect,
}: {
  edges: Graph["edges"];
  draftRevision: number;
  disabled: boolean;
  onDisconnect: (edgeId: string) => PortDisconnectionOutcome;
}) {
  const [choice, setChoice] = useState<{ id: string; revision: number } | null>(
    null,
  );
  const [feedback, setFeedback] = useState<{
    outcome: PortDisconnectionOutcome;
    revision: number;
  } | null>(null);
  const counts = new Map<string, number>();
  for (const edge of edges)
    counts.set(edge.edge_id, (counts.get(edge.edge_id) ?? 0) + 1);
  const choices = edges.filter(
    ({ edge_id }) =>
      typeof edge_id === "string" &&
      edge_id.trim() &&
      counts.get(edge_id) === 1,
  );
  const selected =
    choice?.revision === draftRevision
      ? choices.find((edge) => edge.edge_id === choice.id)
      : undefined;
  const outcome =
    feedback?.revision === draftRevision ? feedback.outcome : null;

  return (
    <section aria-label="편집기 연결 분리" className="strategy-stack">
      <small>선택한 연결 하나만 현재 편집 초안에서 삭제합니다.</small>
      <label>
        삭제할 연결
        <select
          disabled={disabled || !choices.length}
          value={selected?.edge_id ?? ""}
          onChange={(event) => {
            setChoice({ id: event.target.value, revision: draftRevision });
            setFeedback(null);
          }}
        >
          <option value="">삭제할 연결 선택</option>
          {choices.map((edge) => (
            <option key={edge.edge_id} value={edge.edge_id}>
              {edge.source_node_id}/{edge.source_port} → {edge.target_node_id}/
              {edge.target_port} · 연결 ID {edge.edge_id}
            </option>
          ))}
        </select>
      </label>
      <button
        type="button"
        disabled={disabled || !selected}
        onClick={() => {
          if (disabled || !selected) return;
          const result = onDisconnect(selected.edge_id);
          if (result.status === "removed") setChoice(null);
          // The single accepted edit advances the draft revision once.
          setFeedback({
            outcome: result,
            revision: draftRevision + (result.status === "removed" ? 1 : 0),
          });
        }}
      >
        선택한 연결 삭제
      </button>
      {outcome?.status === "removed" &&
        !edges.some((edge) => edge.edge_id === outcome.edgeId) && (
          <small role="status">현재 초안에서 선택한 연결을 삭제했습니다.</small>
        )}
      {outcome?.status === "rejected" && (
        <small className="strategy-error" role="alert">
          {outcome.reason}
        </small>
      )}
    </section>
  );
}
