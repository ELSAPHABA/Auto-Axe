import type { GraphNode } from "./strategy-api";
import { validSavedWorkflowPin } from "./strategy-node-drag";

export type WorkflowReference = { id: string; version: number };

export function appliedWorkflowReference(
  parentWorkflowId: string,
  node: GraphNode,
): WorkflowReference | null | undefined {
  if (node.node_type !== "workflow_condition") return undefined;
  const pin = node.config;
  return validSavedWorkflowPin(pin) && pin.workflow_id !== parentWorkflowId
    ? { id: pin.workflow_id, version: pin.workflow_version }
    : null;
}

export function WorkflowReferenceBadge({
  value,
  name,
}: {
  value: WorkflowReference | null;
  name?: string;
}) {
  const text = value
    ? "고정 v" + value.version + " · " + value.id
    : "고정 참조 미완성";
  const verifiedName = value && name;
  return (
    <span
      className="workflow-reference-badge"
      role="group"
      aria-label="적용된 Workflow 참조"
      title={
        text +
        (verifiedName ? " · " + verifiedName : "") +
        " · 편집본의 표시이며 참조 권한이나 실행 승인을 뜻하지 않습니다."
      }
    >
      <span>{text}</span>
      {verifiedName && <bdi>{verifiedName}</bdi>}
    </span>
  );
}
