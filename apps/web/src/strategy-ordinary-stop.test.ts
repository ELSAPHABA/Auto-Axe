import { describe, expect, test } from "vitest";
import type { GraphRecord } from "./strategy-api";
import {
  createOrdinaryStopFence,
  ordinaryRunContext,
} from "./strategy-ordinary-stop";

const saved = {
  data: {
    workflow_id: "ordinary-root",
    workflow_version: 1,
    mode: "DRY_RUN",
    fixture_only: true,
  },
  approval_hash: "a".repeat(64),
} as GraphRecord;
const terminal = {
  mode: "DRY_RUN",
  run_id: "run-a",
  workflow_id: saved.data.workflow_id,
  workflow_version: saved.data.workflow_version,
  approval_hash: saved.approval_hash,
  stopped: true,
  committed_enrolled: false,
} as const;

function context(editor = 4, runId = "run-a", record = saved) {
  return ordinaryRunContext(editor, runId, record, {
    id: runId,
    definition: record,
  });
}

describe("ordinary terminal evaluation controls", () => {
  test("requires a valid selected saved fixture and matching current run pin", () => {
    expect(
      ordinaryRunContext(4, "run-a", saved, {
        id: "run-a",
        definition: { ...saved },
      }),
    ).toEqual({
      editor: 4,
      runId: "run-a",
      workflow_id: "ordinary-root",
      workflow_version: 1,
      approval_hash: saved.approval_hash,
    });
    expect(
      ordinaryRunContext(4, "foreign run", saved, {
        id: "foreign run",
        definition: saved,
      }),
    ).toBeNull();
    expect(
      ordinaryRunContext(4, "run-a", saved, { id: "run-b", definition: saved }),
    ).toBeNull();
    expect(
      ordinaryRunContext(4, "run-a", null, { id: "run-a", definition: saved }),
    ).toBeNull();
    expect(ordinaryRunContext(4, "run-a", saved, null)).toBeNull();
    expect(
      ordinaryRunContext(4, "run-a", saved, {
        id: "run-a",
        definition: { ...saved, approval_hash: "b".repeat(64) },
      }),
    ).toBeNull();
    expect(
      ordinaryRunContext(4, "run-a", saved, {
        id: "run-a",
        definition: {
          ...saved,
          data: { ...saved.data, workflow_id: "foreign" },
        },
      }),
    ).toBeNull();
    expect(
      ordinaryRunContext(4, "run-a", saved, {
        id: "run-a",
        definition: { ...saved, data: { ...saved.data, workflow_version: 2 } },
      }),
    ).toBeNull();
    expect(context(4, "run-a", { ...saved, approval_hash: "bad" })).toBeNull();
    expect(
      context(4, "run-a", {
        ...saved,
        data: { ...saved.data, fixture_only: false },
      } as unknown as GraphRecord),
    ).toBeNull();
  });

  test.each([
    { mode: "LIVE" },
    { run_id: "run-b" },
    { workflow_id: "different-root" },
    { workflow_version: 2 },
    { approval_hash: "b".repeat(64) },
    { stopped: false },
    { stopped: undefined },
    { stopped: "true" },
    { committed_enrolled: true },
    { committed_enrolled: undefined },
  ])(
    "does not latch an unrelated or nonterminal observation %j",
    (override) => {
      const fence = createOrdinaryStopFence();
      const a = context();
      expect(
        fence.observe(
          a,
          { ...terminal, ...override } as typeof terminal,
          4,
          "run-a",
        ),
      ).toBe(false);
      expect(fence.blocks(a, 4, "run-a")).toBe(false);
    },
  );

  test("keeps a matching terminal fact across missing views and older active replies", () => {
    const fence = createOrdinaryStopFence();
    const a = context();
    expect(fence.blocks(a, 4, "run-a")).toBe(false);
    expect(fence.observe(a, terminal, 4, "run-a")).toBe(true);
    expect(fence.blocks(a, 4, "run-a")).toBe(true);
    expect(fence.blocks(a, 4, "run-a", "")).toBe(true);
    expect(fence.observe(a, terminal, 4, "run-a")).toBe(false);
    expect(fence.observe(a, null, 4, "run-a")).toBe(false);
    expect(fence.observe(a, { ...terminal, stopped: false }, 4, "run-a")).toBe(
      false,
    );
    expect(fence.blocks(context(4, "run-a", { ...saved }), 4, "run-a")).toBe(
      true,
    );
    // Generational Refresh routes continue to use their existing checks.
    expect(fence.blocks(a, 4, "run-a", "normal-refresh-generation")).toBe(
      false,
    );
  });

  test("does not transfer terminal state to another accepted run, pin or same-run new editor", () => {
    const fence = createOrdinaryStopFence();
    const a = context();
    const b = context(4, "run-b");
    const reopen = context(5);
    expect(fence.observe(a, terminal, 4, "run-b")).toBe(false);
    expect(fence.observe(a, terminal, 5, "run-a")).toBe(false);
    expect(fence.observe(null, terminal, 4, "run-a")).toBe(false);
    // A stale plain closure is fenced even before any terminal view is known.
    expect(fence.blocks(a, 5, "run-a")).toBe(true);
    expect(fence.blocks(a, 4, "run-b")).toBe(true);
    expect(fence.blocks(a, 5, "run-a", "refresh")).toBe(false);
    expect(fence.observe(a, terminal, 4, "run-a")).toBe(true);
    expect(fence.blocks(b, 4, "run-b")).toBe(false);
    expect(fence.blocks(reopen, 5, "run-a")).toBe(false);
    expect(
      fence.blocks(
        context(4, "run-a", { ...saved, approval_hash: "c".repeat(64) }),
        4,
        "run-a",
      ),
    ).toBe(false);
    expect(fence.observe(a, terminal, 5, "run-a")).toBe(false);
    expect(fence.blocks(reopen, 5, "run-a")).toBe(false);
    fence.reset();
    expect(fence.blocks(a, 4, "run-a")).toBe(false);
  });
});
