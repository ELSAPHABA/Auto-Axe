import { act, cleanup, renderHook } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { marketEvent, useAuthorizedStream } from "./authorized-live";

const envelope = { schema_version: 1, mode: "market_read" };

class SyntheticStream extends EventTarget {
  static instances: SyntheticStream[] = [];
  close = vi.fn();
  onerror: (() => void) | null = null;

  constructor() {
    super();
    SyntheticStream.instances.push(this);
  }

  emit(name: string, payload: object = envelope) {
    this.dispatchEvent(
      new MessageEvent(name, { data: JSON.stringify(payload) }),
    );
  }
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  SyntheticStream.instances = [];
});

test("market envelopes reject unsupported mode, schema, and malformed JSON", () => {
  expect(
    marketEvent(new MessageEvent("ready", { data: JSON.stringify(envelope) })),
  ).toEqual(envelope);
  for (const data of [
    "null",
    "{",
    "{}",
    JSON.stringify({ ...envelope, mode: "LIVE" }),
    JSON.stringify({ ...envelope, schema_version: 2 }),
  ]) {
    expect(() => marketEvent(new MessageEvent("ready", { data }))).toThrow();
  }
});

test("heartbeat timeout closes stale stream, reopens once, ignores old messages", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", SyntheticStream);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => ({
      ok: true,
      json: async () =>
        url.includes("/auth/session")
          ? { meta: { authenticated: true } }
          : { data: [], meta: { ...envelope, versions: {} } },
    })),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  client.setQueryData(["auth", "session"], true);
  function Wrapper({ children }: { children: ReactNode }) {
    return (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
  }
  const hook = renderHook(() => useAuthorizedStream(), { wrapper: Wrapper });
  const advance = async (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  await advance(1);
  const first = SyntheticStream.instances[0];
  if (!first) throw new Error("expected first stream");
  await act(async () => first.emit("ready"));
  await advance(10);
  expect(hook.result.current).toBe("ready");
  await advance(10_000);
  await act(async () => first.emit("heartbeat"));
  await advance(14_900);
  expect(first.close).not.toHaveBeenCalled();
  await advance(200);
  expect(first.close).toHaveBeenCalledTimes(1);
  expect(hook.result.current).toBe("reconnecting");
  await advance(3_001);
  expect(SyntheticStream.instances).toHaveLength(2);
  const second = SyntheticStream.instances[1];
  if (!second) throw new Error("expected second stream");
  await act(async () => first.emit("ready"));
  expect(second.close).not.toHaveBeenCalled();
  await act(async () => second.emit("ready", { ...envelope, mode: "LIVE" }));
  expect(second.close).toHaveBeenCalledTimes(1);
  await advance(5_999);
  expect(SyntheticStream.instances).toHaveLength(2);
  await advance(2);
  expect(SyntheticStream.instances).toHaveLength(3);
  hook.unmount();
  await advance(60_000);
  expect(SyntheticStream.instances).toHaveLength(3);
  client.clear();
});

test("failed initial snapshot closes stream and retries synchronization on new ready", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", SyntheticStream);
  let failSnapshot = true;
  const fetcher = vi.fn(async (url: string) => ({
    ok: url.includes("/auth/session") || !failSnapshot,
    json: async () =>
      url.includes("/auth/session")
        ? { meta: { authenticated: true } }
        : { data: [], meta: { ...envelope, versions: {} } },
  }));
  vi.stubGlobal("fetch", fetcher);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  client.setQueryData(["auth", "session"], true);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const hook = renderHook(() => useAuthorizedStream(), { wrapper });
  const advance = async (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  await advance(1);
  const first = SyntheticStream.instances[0]!;
  await act(async () => first.emit("ready"));
  await advance(10);
  expect(first.close).toHaveBeenCalledTimes(1);
  expect(hook.result.current).toBe("reconnecting");
  failSnapshot = false;
  await advance(3001);
  const second = SyntheticStream.instances[1]!;
  expect(second).toBeDefined();
  await act(async () => second.emit("ready"));
  await advance(10);
  expect(hook.result.current).toBe("ready");
  expect(
    fetcher.mock.calls.filter(([url]) => url.includes("/snapshot")).length,
  ).toBeGreaterThanOrEqual(2);
  hook.unmount();
  client.clear();
});

test("terminal authority resync immediately denies cached session and purges protected queries", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", SyntheticStream);
  let revoked = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.includes("/auth/session") && revoked) {
        // Simulate a slow authority check: the previous true must not survive.
        await new Promise<void>((resolve) => window.setTimeout(resolve, 5000));
      }
      return {
        ok: true,
        json: async () =>
          url.includes("/auth/session")
            ? { meta: { authenticated: !revoked } }
            : { data: [], meta: { ...envelope, versions: {} } },
      };
    }),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  client.setQueryData(["auth", "session"], true);
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const hook = renderHook(() => useAuthorizedStream(), { wrapper });
  const advance = async (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  await advance(1);
  const first = SyntheticStream.instances[0]!;
  await act(async () => first.emit("ready"));
  await advance(10);
  expect(hook.result.current).toBe("ready");
  client.setQueryData(["authorized", "history", "VIX"], { data: ["private"] });
  client.setQueryData(["official-events", "approved"], { data: ["private"] });
  revoked = true;
  await act(async () =>
    first.emit("resync", { reason: "authority_unavailable" }),
  );
  await advance(10);
  expect(client.getQueryData(["auth", "session"])).toBe(false);
  expect(client.getQueryData(["authorized", "history", "VIX"])).toBeUndefined();
  expect(client.getQueryData(["official-events", "approved"])).toBeUndefined();
  expect(hook.result.current).toBe("stale");
  await advance(5001);
  expect(SyntheticStream.instances).toHaveLength(1);
  hook.unmount();
  client.clear();
});
