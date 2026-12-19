import type { GraphRecord, RunLiveView } from "./strategy-api";
import {
  validSavedWorkflowPin,
  type SavedWorkflowPin,
} from "./strategy-node-drag";

type OrdinaryRun = SavedWorkflowPin & { editor: number; runId: string };
type StopObservation = Pick<
  RunLiveView,
  | "mode"
  | "run_id"
  | "workflow_id"
  | "workflow_version"
  | "approval_hash"
  | "stopped"
  | "committed_enrolled"
>;

export function ordinaryRunContext(
  editor: number,
  runId: string | undefined,
  saved: GraphRecord | null,
  bound: { id: string; definition: GraphRecord } | null,
): OrdinaryRun | null {
  if (
    !runId ||
    !/^[A-Za-z0-9_.:-]{1,128}$/.test(runId) ||
    !saved ||
    bound?.id !== runId
  )
    return null;
  const pin = {
    workflow_id: saved.data.workflow_id,
    workflow_version: saved.data.workflow_version,
    approval_hash: saved.approval_hash,
  };
  if (
    saved.data.mode !== "DRY_RUN" ||
    saved.data.fixture_only !== true ||
    !validSavedWorkflowPin(pin) ||
    bound.definition.data.mode !== "DRY_RUN" ||
    bound.definition.data.fixture_only !== true ||
    bound.definition.data.workflow_id !== pin.workflow_id ||
    bound.definition.data.workflow_version !== pin.workflow_version ||
    bound.definition.approval_hash !== pin.approval_hash
  )
    return null;
  return { ...pin, editor, runId };
}

function sameRun(a: OrdinaryRun | null, b: OrdinaryRun): boolean {
  return (
    a !== null &&
    a.editor === b.editor &&
    a.runId === b.runId &&
    a.workflow_id === b.workflow_id &&
    a.workflow_version === b.workflow_version &&
    a.approval_hash === b.approval_hash
  );
}

export function createOrdinaryStopFence() {
  let stopped: OrdinaryRun | null = null;
  return {
    observe(
      context: OrdinaryRun | null,
      view: StopObservation | null,
      editor: number,
      runId: string | null,
    ) {
      if (
        !context ||
        context.editor !== editor ||
        context.runId !== runId ||
        view?.mode !== "DRY_RUN" ||
        view.stopped !== true ||
        view.committed_enrolled !== false ||
        view.run_id !== context.runId ||
        view.workflow_id !== context.workflow_id ||
        view.workflow_version !== context.workflow_version ||
        view.approval_hash !== context.approval_hash ||
        sameRun(stopped, context)
      )
        return false;
      // A terminal fact outlives a transport purge or an older active reply, not this selection.
      stopped = context;
      return true;
    },
    blocks(
      context: OrdinaryRun | null,
      editor: number,
      runId: string | null,
      generation?: string,
    ) {
      return (
        !generation &&
        context !== null &&
        (context.editor !== editor ||
          context.runId !== runId ||
          sameRun(stopped, context))
      );
    },
    reset() {
      stopped = null;
    },
  };
}
