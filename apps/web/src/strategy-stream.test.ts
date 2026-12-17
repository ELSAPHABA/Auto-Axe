import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, test, vi } from "vitest";
import { acceptFrame, useWorkflowStream } from "./strategy-stream";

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

const firstAt = "2026-11-29T01:23:45.123456Z";
const pulseAt = "2026-11-29T01:23:47.654321Z";
const replacedAt = "2026-11-29T10:23:49.987654+09:00";
type Payload = { label: string; as_of?: unknown };
function validate(raw: unknown): Payload {
  const view = raw as Payload | null;
  if (!view || typeof view.label !== "string") throw Error("invalid fixture");
  return view;
}

class FixtureStream extends EventTarget {
  static instances: FixtureStream[] = [];
  close = vi.fn();
  onerror: (() => void) | null = null;
  constructor(readonly url: string) {
    super();
    FixtureStream.instances.push(this);
  }
  emit(name: string, payload: string) {
    this.dispatchEvent(new MessageEvent(name, { data: payload }));
  }
  snapshot(label: string, as_of = firstAt) {
    this.emit("workflow.snapshot", frame(0, { data: { label }, as_of }));
  }
}
const empty = { data: null, asOf: null, viewAsOf: null };
const response = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), { status });
const advance = async (ms: number) =>
  act(async () => vi.advanceTimersByTimeAsync(ms));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
  FixtureStream.instances = [];
});

test("only data-bearing Workflow frames replace the view timestamp", () => {
  const fetch = vi.fn();
  vi.stubGlobal("EventSource", FixtureStream);
  vi.stubGlobal("fetch", fetch);
  const { result } = renderHook(() =>
    useWorkflowStream("/stream", "/rest", validate),
  );
  const source = FixtureStream.instances[0]!;
  expect(result.current).toEqual({ ...empty, status: "connecting" });
  act(() => source.snapshot("first"));
  expect(result.current).toEqual({
    data: { label: "first", as_of: firstAt },
    asOf: firstAt,
    viewAsOf: firstAt,
    status: "live",
  });
  const first = result.current.data;
  act(() => source.emit("heartbeat", frame(0, { as_of: pulseAt })));
  expect(result.current.data).toBe(first);
  expect(result.current.asOf).toBe(pulseAt);
  expect(result.current.viewAsOf).toBe(firstAt);

  act(() =>
    source.emit(
      "workflow.delta",
      frame(1, {
        base_sequence: 0,
        data: { label: "second" },
        as_of: replacedAt,
      }),
    ),
  );
  expect(result.current).toEqual({
    data: { label: "second", as_of: replacedAt },
    asOf: replacedAt,
    viewAsOf: replacedAt,
    status: "live",
  });
  // Existing transport grammar accepts Date.parse-compatible forms; don't
  // treat a date without a qualified wire instant as display evidence.
  act(() => source.emit("heartbeat", frame(1, { as_of: "2026-11-29" })));
  expect(result.current.asOf).toBeNull();
  expect(result.current.viewAsOf).toBe(replacedAt);
  expect(fetch).not.toHaveBeenCalled();
});

test("a sequence failure clears both timestamps before REST, then reconnects with no old rows", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", FixtureStream);
  let rest!: (value: Response) => void;
  const fetch = vi
    .fn()
    .mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          rest = resolve;
        }),
    )
    .mockResolvedValueOnce(response({}, 403));
  vi.stubGlobal("fetch", fetch);
  const { result } = renderHook(() =>
    useWorkflowStream("/stream", "/rest", validate),
  );
  const source = FixtureStream.instances[0]!;
  act(() => source.snapshot("first"));
  act(() =>
    source.emit(
      "workflow.delta",
      frame(2, {
        base_sequence: 0,
        data: { label: "gap" },
      }),
    ),
  );
  expect(result.current).toEqual({ ...empty, status: "unavailable" });
  expect(source.close).toHaveBeenCalledTimes(1);
  act(() => source.emit("heartbeat", frame(0, { as_of: pulseAt })));
  expect(result.current).toEqual({ ...empty, status: "unavailable" });
  await act(async () => rest(response({ label: "rest", as_of: replacedAt })));
  expect(result.current).toEqual({
    data: { label: "rest", as_of: replacedAt },
    asOf: replacedAt,
    viewAsOf: replacedAt,
    status: "polling",
  });

  await advance(3999);
  expect(FixtureStream.instances).toHaveLength(1);
  await advance(1);
  expect(FixtureStream.instances).toHaveLength(2);
  expect(result.current).toEqual({ ...empty, status: "connecting" });
  const next = FixtureStream.instances[1]!;
  act(() => source.snapshot("obsolete"));
  expect(result.current).toEqual({ ...empty, status: "connecting" });
  act(() => next.snapshot("fresh", pulseAt));
  expect(result.current.viewAsOf).toBe(pulseAt);
  await act(async () => next.emit("resync", "{}"));
  expect(next.close).toHaveBeenCalledTimes(1);
  expect(result.current).toEqual({ ...empty, status: "unavailable" });
  await advance(60_000);
  expect(fetch.mock.calls.map(([url]) => url)).toEqual([
    "/api/v1/strategy/rest",
    "/api/v1/strategy/rest",
  ]);
  expect(FixtureStream.instances).toHaveLength(2);
});

test("path, validator and repeated context transitions never expose an older observable view", async () => {
  vi.stubGlobal("EventSource", FixtureStream);
  let obsolete!: (value: Response) => void;
  const fetch = vi.fn(
    () =>
      new Promise<Response>((resolve) => {
        obsolete = resolve;
      }),
  );
  vi.stubGlobal("fetch", fetch);
  const rendered: [
    path: string,
    label: string | undefined,
    asOf: string | null,
    viewAsOf: string | null,
  ][] = [];
  const { result, rerender } = renderHook(
    ({ path, decode }) => {
      const current = useWorkflowStream(
        path + "/stream",
        path + "/rest",
        decode,
      );
      rendered.push([
        path,
        current.data?.label,
        current.asOf,
        current.viewAsOf,
      ]);
      return current;
    },
    { initialProps: { path: "/a", decode: validate } },
  );
  const a = FixtureStream.instances[0]!;
  act(() => a.snapshot("old-a"));
  rendered.length = 0;
  rerender({ path: "/b", decode: validate });
  expect(rendered.length).toBeGreaterThan(0);
  for (const entry of rendered)
    expect(entry).toEqual(["/b", undefined, null, null]);
  const b = FixtureStream.instances[1]!;
  act(() => b.snapshot("old-b"));
  act(() => b.onerror?.());
  expect(fetch).toHaveBeenCalledTimes(1);

  rerender({ path: "/a", decode: validate });
  const reentered = FixtureStream.instances[2]!;
  act(() => a.snapshot("obsolete-a"));
  await act(async () =>
    obsolete(response({ label: "late-b", as_of: replacedAt })),
  );
  expect(result.current).toEqual({ ...empty, status: "connecting" });
  act(() => reentered.snapshot("new-a"));
  expect(result.current.data?.label).toBe("new-a");
  rendered.length = 0;
  rerender({ path: "/a", decode: (raw) => validate(raw) });
  for (const entry of rendered)
    expect(entry).toEqual(["/a", undefined, null, null]);
  expect(result.current).toEqual({ ...empty, status: "connecting" });
});

test("REST preserves accepted unstamped payloads and purges evidence on denial", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", undefined);
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(response({ label: "legacy" }))
    .mockResolvedValueOnce(
      response({ label: "not qualified", as_of: "2026-02-30T10:15:20Z" }),
    )
    .mockResolvedValueOnce(response({ label: "valid", as_of: firstAt }))
    .mockResolvedValueOnce(response({}, 401));
  vi.stubGlobal("fetch", fetch);
  const { result } = renderHook(() =>
    useWorkflowStream("/stream", "/rest", validate),
  );
  await advance(0);
  expect(result.current).toEqual({
    data: { label: "legacy" },
    status: "polling",
    asOf: null,
    viewAsOf: null,
  });
  await advance(5000);
  expect(result.current).toEqual({
    data: { label: "not qualified", as_of: "2026-02-30T10:15:20Z" },
    status: "polling",
    asOf: null,
    viewAsOf: null,
  });
  await advance(5000);
  expect(result.current.viewAsOf).toBe(firstAt);
  expect(result.current.asOf).toBe(firstAt);
  await advance(5000);
  expect(result.current).toEqual({ ...empty, status: "unavailable" });
  await advance(15000);
  expect(fetch).toHaveBeenCalledTimes(4);
});
