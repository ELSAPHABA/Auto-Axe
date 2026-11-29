import { describe, expect, it } from "vitest";
import { acceptFrame } from "./strategy-stream";

const frame = (sequence: number, fields: Record<string, unknown> = {}) =>
  JSON.stringify({
    schema_version: 1,
    mode: "DRY_RUN",
    as_of: "2026-11-29T00:00:00Z",
    sequence,
    ...fields,
  });
describe("workflow SSE envelope", () => {
  it("accepts snapshot, sequential replacement, heartbeat", () => {
    expect(
      acceptFrame(frame(0, { data: {} }), "workflow.snapshot", -1).sequence,
    ).toBe(0);
    expect(
      acceptFrame(frame(1, { base_sequence: 0, data: {} }), "workflow.delta", 0)
        .sequence,
    ).toBe(1);
    expect(acceptFrame(frame(1), "heartbeat", 1).sequence).toBe(1);
  });
  it("rejects duplicates, gaps and wrong base", () => {
    expect(() =>
      acceptFrame(frame(0, { data: {} }), "workflow.snapshot", 0),
    ).toThrow();
    expect(() =>
      acceptFrame(
        frame(3, { base_sequence: 1, data: {} }),
        "workflow.delta",
        1,
      ),
    ).toThrow();
    expect(() =>
      acceptFrame(
        frame(2, { base_sequence: 0, data: {} }),
        "workflow.delta",
        1,
      ),
    ).toThrow();
    expect(() => acceptFrame(frame(0), "heartbeat", -1)).toThrow();
  });
  it("rejects foreign mode and malformed frame", () => {
    expect(() =>
      acceptFrame(
        frame(0, { mode: "LIVE", data: {} }),
        "workflow.snapshot",
        -1,
      ),
    ).toThrow();
    expect(() =>
      acceptFrame(
        frame(0, { as_of: "bad", data: {} }),
        "workflow.snapshot",
        -1,
      ),
    ).toThrow();
    expect(() => acceptFrame("null", "heartbeat", 0)).toThrow();
  });
});
