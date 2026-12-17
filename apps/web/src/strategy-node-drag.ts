import { newId, type GraphNode } from "./strategy-api";

export type SavedWorkflowPin = Extract<
  GraphNode,
  { node_type: "workflow_condition" }
>["config"];
export type NodeDragPayload =
  | { kind: "palette"; nodeType: GraphNode["node_type"] }
  | { kind: "saved"; pin: SavedWorkflowPin };
export type ActiveNodeDrag = {
  context: string;
  token: string;
  payload: NodeDragPayload;
};

function mime(payload: NodeDragPayload): string {
  return payload.kind === "palette"
    ? "application/autoaxe-node"
    : "application/autoaxe-workflow-pin";
}

export function validSavedWorkflowPin(
  value: unknown,
): value is SavedWorkflowPin {
  if (!value || typeof value !== "object") return false;
  const pin = value as Partial<SavedWorkflowPin>;
  return (
    typeof pin.workflow_id === "string" &&
    /^[A-Za-z0-9_.:-]{1,128}$/.test(pin.workflow_id) &&
    typeof pin.workflow_version === "number" &&
    Number.isSafeInteger(pin.workflow_version) &&
    pin.workflow_version > 0 &&
    typeof pin.approval_hash === "string" &&
    /^[0-9a-f]{64}$/.test(pin.approval_hash) &&
    pin.approval_hash !== "0".repeat(64)
  );
}

export function startNodeDrag(
  transfer: DataTransfer,
  context: string,
  payload: NodeDragPayload,
): ActiveNodeDrag {
  const token = newId("canvas-drag");
  // Drag data carries a gesture identifier, never a node, pin or graph.
  transfer.setData(mime(payload), token);
  transfer.effectAllowed = "copy";
  return { context, token, payload };
}

export function canDropNodeDrag(
  active: ActiveNodeDrag | null,
  transfer: DataTransfer,
  context: string,
): boolean {
  // Chromium protects getData until the drop event.
  return (
    !!active &&
    active.context === context &&
    transfer.types.includes(mime(active.payload))
  );
}

export function takeNodeDrag(
  state: { current: ActiveNodeDrag | null },
  transfer: DataTransfer,
  context: string,
): NodeDragPayload | null {
  const active = state.current;
  state.current = null;
  return active &&
    canDropNodeDrag(active, transfer, context) &&
    transfer.getData(mime(active.payload)) === active.token
    ? active.payload
    : null;
}
