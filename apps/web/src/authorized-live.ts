import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { getAuthorizedSnapshot, hasAuthorizedSession } from "./api";
import { SnapshotGate, type Delta, type LiveStatus } from "./live";

export function marketEvent(event: Event): Record<string, unknown> {
  const payload: unknown = JSON.parse((event as MessageEvent<string>).data);
  if (
    !payload ||
    typeof payload !== "object" ||
    !("schema_version" in payload) ||
    payload.schema_version !== 1 ||
    !("mode" in payload) ||
    payload.mode !== "market_read"
  ) {
    throw new Error("invalid market stream envelope");
  }
  return payload as Record<string, unknown>;
}

export function useAuthorizedSession() {
  return useQuery({
    queryKey: ["auth", "session"],
    queryFn: hasAuthorizedSession,
    retry: false,
    refetchInterval: 10_000,
  });
}

export function useAuthorizedSnapshot() {
  const session = useAuthorizedSession();
  const authenticated = session.data === true && !session.isError;
  const snapshot = useQuery({
    queryKey: ["authorized", "snapshot", "market_read"],
    queryFn: getAuthorizedSnapshot,
    enabled: authenticated,
    retry: false,
    refetchInterval: 15_000,
  });
  return authenticated && !snapshot.isError ? snapshot.data : undefined;
}

// One subscription for the application shell, including route changes.
// Replay metadata is versioned per series; REST is the sole value authority.
export function useAuthorizedStream(): LiveStatus {
  const session = useAuthorizedSession();
  const authenticated = session.data === true && !session.isError;
  const client = useQueryClient();
  const [status, setStatus] = useState<LiveStatus>("connecting");
  useEffect(() => {
    const purge = () => {
      void client.resetQueries({ queryKey: ["authorized"] });
      void client.resetQueries({ queryKey: ["official-events"] });
    };
    if (!authenticated) {
      client.removeQueries({ queryKey: ["authorized"] });
      client.removeQueries({ queryKey: ["official-events"] });
      return;
    }
    let disposed = false;
    let source: EventSource | undefined;
    let timer: number | undefined;
    let generation = 0;
    let refreshTimer: number | undefined;
    let heartbeatTimer: number | undefined;
    let failures = 0;
    let synchronized = false;
    let refreshing = false;
    let refreshPending = false;
    const refresh = (checkExisting = true) => {
      if (disposed || client.getQueryData(["auth", "session"]) !== true) return;
      if (refreshing) {
        refreshPending = true;
        return;
      }
      // A coalesced invalidation can join an older REST request (including a
      // route mount or poll). Its response need not include the latest commit.
      // Preserve that request, but run one trailing refresh once it settles.
      refreshing = true;
      const refreshGeneration = generation;
      const joinedExisting =
        checkExisting &&
        (client.isFetching({ queryKey: ["authorized"], type: "active" }) > 0 ||
          client.isFetching({ queryKey: ["official-events"], type: "active" }) >
            0);
      const finish = () => {
        refreshing = false;
        if (refreshPending) {
          refreshPending = false;
          // A new signal arrived; a route may also have mounted meanwhile.
          refresh();
        } else if (joinedExisting && refreshGeneration === generation) {
          // One bounded retry for an older joined request, not a retry loop.
          refresh(false);
        }
      };
      void Promise.all([
        client.invalidateQueries(
          { queryKey: ["authorized"] },
          { cancelRefetch: false },
        ),
        client.invalidateQueries(
          { queryKey: ["official-events"] },
          { cancelRefetch: false },
        ),
      ]).then(finish, finish);
    };
    const coalesce = () => {
      if (refreshTimer !== undefined) return;
      refreshTimer = window.setTimeout(() => {
        refreshTimer = undefined;
        if (!disposed) refresh();
      }, 100);
    };
    const synchronize = async () => {
      const attempt = ++generation;
      synchronized = false;
      setStatus("reconnecting");
      try {
        await client.cancelQueries({ queryKey: ["authorized", "snapshot"] });
        if (disposed || generation !== attempt) return;
        const snapshot = await client.fetchQuery({
          queryKey: ["authorized", "snapshot", "market_read"],
          queryFn: getAuthorizedSnapshot,
          staleTime: 0,
        });
        if (!disposed && generation === attempt) {
          gate.snapshot(snapshot.meta.versions);
          if (generation === attempt) {
            synchronized = true;
            setStatus("ready");
            coalesce();
          }
        }
      } catch {
        if (!disposed && generation === attempt) {
          // A heartbeat alone cannot repair a failed initial snapshot. Start
          // a fresh bounded connection attempt rather than stay stale forever.
          if (source) disconnect(source);
          else setStatus("stale");
        }
      }
    };
    const newGate = () =>
      new SnapshotGate(coalesce, () => {
        void synchronize();
      });
    let gate = newGate();
    const disconnect = (current: EventSource) => {
      if (disposed || source !== current) return;
      generation += 1;
      synchronized = false;
      source = undefined;
      current.close();
      gate = newGate();
      if (heartbeatTimer !== undefined) window.clearTimeout(heartbeatTimer);
      if (refreshTimer !== undefined) {
        window.clearTimeout(refreshTimer);
        refreshTimer = undefined;
      }
      refreshPending = false;
      setStatus("reconnecting");
      purge();
      void client.invalidateQueries({ queryKey: ["auth", "session"] });
      failures = Math.min(failures + 1, 5);
      timer = window.setTimeout(
        connect,
        Math.min(30_000, 3000 * 2 ** (failures - 1)),
      );
    };
    const connect = () => {
      if (disposed) return;
      let current: EventSource;
      try {
        current = new EventSource("/api/v1/dashboard/authorized/stream", {
          withCredentials: true,
        });
        source = current;
      } catch {
        setStatus("stale");
        return; // polling fallback remains active
      }
      let ready = false;
      const watchdog = () => {
        if (heartbeatTimer !== undefined) window.clearTimeout(heartbeatTimer);
        heartbeatTimer = window.setTimeout(() => disconnect(current), 15_000);
      };
      const listen = (
        name: string,
        handler: (payload: Record<string, unknown>) => void,
      ) => {
        current.addEventListener(name, (event) => {
          if (disposed || source !== current) return;
          try {
            const payload = marketEvent(event);
            if (!ready && name !== "ready") throw new Error("ready required");
            handler(payload);
            watchdog();
          } catch {
            disconnect(current);
          }
        });
      };
      watchdog(); // includes a connection that never sends ready
      listen("ready", () => {
        if (ready) throw new Error("duplicate ready");
        ready = true;
        gate = newGate();
        void synchronize();
      });
      listen("market.invalidate", (payload) => {
        if (payload.event_type !== "market.observation.recorded")
          throw new Error("invalid event");
        gate.receive(payload as unknown as Delta);
      });
      listen("market.refresh", coalesce);
      listen("heartbeat", () => {
        if (synchronized) failures = 0;
      });
      current.addEventListener("resync", (event) => {
        if (disposed || source !== current) return;
        // The server's terminal authorization signal is stronger than the
        // last successful session poll. Hide protected views immediately,
        // cancel old authority queries and require a new session check.
        let reason: unknown;
        try {
          reason = JSON.parse((event as MessageEvent<string>).data)?.reason;
        } catch {
          reason = undefined;
        }
        if (
          reason === "authorization_changed" ||
          reason === "authority_unavailable"
        ) {
          void client.cancelQueries({ queryKey: ["auth", "session"] });
          client.setQueryData(["auth", "session"], false);
        }
        disconnect(current);
      });
      current.onerror = () => disconnect(current);
    };
    connect();
    const fallback = window.setInterval(refresh, 15_000);
    return () => {
      disposed = true;
      generation += 1;
      source?.close();
      if (timer !== undefined) window.clearTimeout(timer);
      if (refreshTimer !== undefined) window.clearTimeout(refreshTimer);
      if (heartbeatTimer !== undefined) window.clearTimeout(heartbeatTimer);
      window.clearInterval(fallback);
    };
  }, [authenticated, client]);
  return authenticated ? status : "stale";
}
