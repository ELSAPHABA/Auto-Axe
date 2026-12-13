import { act, cleanup, renderHook } from "@testing-library/react";
import {
  isCancelledError,
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { getAuthorizedSnapshot } from "./api";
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

test("mixed scalar and review invalidations during slow REST refresh are not lost", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", SyntheticStream);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => ({
      ok: true,
      json: async () =>
        url.includes("/auth/session")
          ? { meta: { authenticated: true } }
          : { data: [], meta: { ...envelope, versions: { VIX: 1 } } },
    })),
  );
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  client.setQueryData(["auth", "session"], true);
  let revision = 1;
  let hold = false;
  const releases: (() => void)[] = [];
  const load = vi.fn(async () => {
    const captured = revision;
    if (hold) await new Promise<void>((resolve) => releases.push(resolve));
    return captured;
  });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const hook = renderHook(
    () => {
      const status = useAuthorizedStream();
      const manual = useQuery({
        queryKey: ["authorized", "manual", "EARNINGS_CONSENSUS"],
        queryFn: load,
      });
      const official = useQuery({
        queryKey: ["official-events", "approved"],
        queryFn: load,
      });
      return { status, manual: manual.data, official: official.data };
    },
    { wrapper },
  );
  const advance = async (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  const delta = (version: number) => ({
    ...envelope,
    aggregate_id: "VIX",
    aggregate_version: version,
    event_type: "market.observation.recorded",
  });
  try {
    await advance(1);
    const stream = SyntheticStream.instances[0]!;
    await act(async () => stream.emit("ready"));
    await advance(200);
    expect(hook.result.current).toEqual({
      status: "ready",
      manual: 1,
      official: 1,
    });
    revision = 2;
    hold = true;
    await act(async () => stream.emit("market.invalidate", delta(2)));
    await advance(150);
    expect(releases).toHaveLength(2);
    revision = 3;
    await act(async () => {
      stream.emit("market.invalidate", delta(3));
      stream.emit("market.refresh");
    });
    await advance(150);
    // Do not cancel/restart an in-flight fetch, but do not treat its old
    // response as satisfying a subsequent invalidation either.
    expect(releases).toHaveLength(2);
    hold = false;
    await act(async () => releases.splice(0).forEach((release) => release()));
    await advance(200);
    expect(hook.result.current).toEqual({
      status: "ready",
      manual: 3,
      official: 3,
    });
    // A route/poll can already be fetching when the first SSE signal arrives.
    revision = 4;
    hold = true;
    await act(async () => {
      void client.refetchQueries({ queryKey: ["authorized", "manual"] });
      void client.refetchQueries({ queryKey: ["official-events"] });
    });
    await advance(10);
    expect(releases).toHaveLength(2);
    revision = 5;
    await act(async () => stream.emit("market.refresh"));
    await advance(150);
    expect(releases).toHaveLength(2);
    hold = false;
    await act(async () => releases.splice(0).forEach((release) => release()));
    await advance(200);
    expect(hook.result.current).toEqual({
      status: "ready",
      manual: 5,
      official: 5,
    });
    // An obsolete effect must not run its queued refresh after unmount.
    hold = true;
    await act(async () => stream.emit("market.refresh"));
    await advance(150);
    expect(releases).toHaveLength(2);
    await act(async () => stream.emit("market.refresh"));
    await advance(150);
    hook.unmount();
    const calls = load.mock.calls.length;
    hold = false;
    await act(async () => releases.splice(0).forEach((release) => release()));
    await advance(200);
    expect(load.mock.calls).toHaveLength(calls);
  } finally {
    hook.unmount();
    client.clear();
  }
});

test("temporary market authority outage purges old data and requires fresh ready snapshot", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", SyntheticStream);
  let marketAvailable = true;
  let version = 1;
  let holdSession = false;
  let releaseSession: (() => void) | undefined;
  let releaseOldSnapshot: (() => void) | undefined;
  let holdOldSnapshot = false;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.includes("/auth/session")) {
        if (holdSession)
          await new Promise<void>((resolve) => {
            releaseSession = resolve;
          });
        return {
          ok: true,
          json: async () => ({ meta: { authenticated: true } }),
        };
      }
      const captured = version;
      const available = marketAvailable;
      if (holdOldSnapshot) {
        holdOldSnapshot = false;
        await new Promise<void>((resolve) => {
          releaseOldSnapshot = resolve;
        });
      }
      return {
        ok: available,
        status: available ? 200 : 503,
        json: async () => ({
          data: [],
          meta: { ...envelope, versions: { VIX: captured } },
        }),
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
  const key = ["authorized", "snapshot", "market_read"];
  let cancelled: unknown;
  try {
    await advance(1);
    const first = SyntheticStream.instances[0]!;
    await act(async () => first.emit("ready"));
    await advance(200);
    expect(hook.result.current).toBe("ready");
    expect(client.getQueryData(key)).toMatchObject({
      meta: { versions: { VIX: 1 } },
    });
    holdOldSnapshot = true;
    await act(async () => {
      void client
        .fetchQuery({
          queryKey: key,
          queryFn: getAuthorizedSnapshot,
          staleTime: 0,
        })
        .catch((error: unknown) => {
          cancelled = error;
        });
    });
    await advance(1);
    expect(releaseOldSnapshot).toBeDefined();
    marketAvailable = false;
    holdSession = true;
    await act(async () =>
      first.emit("resync", { reason: "authority_unavailable" }),
    );
    await advance(10);
    expect(hook.result.current).toBe("stale");
    expect(client.getQueryData(key)).toBeUndefined();
    expect(releaseSession).toBeDefined();
    expect(isCancelledError(cancelled)).toBe(true);
    await act(async () => releaseOldSnapshot?.());
    await advance(10);
    expect(client.getQueryData(key)).toBeUndefined();
    // Identity is still valid, but the market DB is not. A ready stream
    // cannot restore a normal view without a successful REST snapshot.
    holdSession = false;
    await act(async () => releaseSession?.());
    await advance(20);
    const second = SyntheticStream.instances[1]!;
    expect(second).toBeDefined();
    expect(hook.result.current).not.toBe("ready");
    await act(async () => second.emit("ready"));
    await advance(20);
    expect(second.close).toHaveBeenCalled();
    expect(hook.result.current).not.toBe("ready");
    expect(client.getQueryData(key)).toBeUndefined();
    version = 5;
    marketAvailable = true;
    await advance(3001);
    const recovered = SyntheticStream.instances[2]!;
    expect(recovered).toBeDefined();
    await act(async () => recovered.emit("ready"));
    await advance(200);
    expect(hook.result.current).toBe("ready");
    expect(client.getQueryData(key)).toMatchObject({
      meta: { versions: { VIX: 5 } },
    });
    await act(async () =>
      first.emit("resync", { reason: "authority_unavailable" }),
    );
    await advance(20);
    expect(hook.result.current).toBe("ready");
  } finally {
    hook.unmount();
    client.clear();
  }
});
