import { useEffect, useState } from "react";
import { StrategyError, strategyRequest } from "./strategy-api";

export type StreamStatus = "connecting" | "live" | "polling" | "unavailable";
type Frame = {
  schema_version: 1;
  mode: "DRY_RUN";
  sequence: number;
  as_of: string;
  base_sequence?: number;
  data?: unknown;
};

export function acceptFrame(
  raw: string,
  name: string,
  sequence: number,
): Frame {
  const f = JSON.parse(raw) as Frame;
  if (
    !f ||
    f.schema_version !== 1 ||
    f.mode !== "DRY_RUN" ||
    !Number.isSafeInteger(f.sequence) ||
    f.sequence < 0 ||
    typeof f.as_of !== "string" ||
    !Number.isFinite(Date.parse(f.as_of))
  )
    throw Error("invalid workflow envelope");
  if (name === "workflow.snapshot") {
    if (sequence !== -1 || f.sequence !== 0 || !f.data)
      throw Error("snapshot required");
  } else if (name === "workflow.delta") {
    if (
      sequence < 0 ||
      f.base_sequence !== sequence ||
      f.sequence !== sequence + 1 ||
      !f.data
    )
      throw Error("workflow sequence gap");
  } else if (name !== "heartbeat" || sequence < 0 || f.sequence !== sequence) {
    throw Error("invalid workflow heartbeat");
  }
  return f;
}

// Each connection begins with a fresh full view. Sequence numbers are local to
// that connection, not durable ledger cursors. Delta replaces the bounded view.
export function useWorkflowStream<T>(
  streamPath: string,
  restPath: string,
  validate: (raw: unknown) => T,
) {
  const [data, setData] = useState<T | null>(null);
  const [asOf, setAsOf] = useState<string | null>(null);
  const [status, setStatus] = useState<StreamStatus>("connecting");
  useEffect(() => {
    let disposed = false;
    let source: EventSource | undefined;
    let generation = 0;
    let timer: number | undefined;
    let watchdog: number | undefined;
    let failures = 0;
    let polling = false;
    const clear = () => {
      window.clearTimeout(timer);
      window.clearTimeout(watchdog);
      source?.close();
      source = undefined;
    };
    const purge = () => {
      setData(null);
      setAsOf(null);
    };
    const schedule = (fn: () => void, ms: number) => {
      window.clearTimeout(timer);
      timer = window.setTimeout(fn, ms);
    };
    async function fallback() {
      if (disposed || polling) return;
      polling = true;
      const attempt = generation;
      try {
        const value = validate(await strategyRequest<unknown>(restPath));
        if (disposed || generation !== attempt) return;
        setData(value);
        const stamp = (value as { as_of?: unknown }).as_of;
        setAsOf(typeof stamp === "string" ? stamp : null);
        setStatus("polling");
      } catch (e) {
        if (disposed || generation !== attempt) return;
        purge();
        setStatus("unavailable");
        if (
          e instanceof StrategyError &&
          (e.status === 401 || e.status === 403 || e.status === 404)
        )
          return;
      } finally {
        polling = false;
      }
      if (!disposed && generation === attempt) {
        if (typeof EventSource === "undefined")
          schedule(() => void fallback(), 5000);
        else
          schedule(connect, Math.min(30000, 2000 * 2 ** Math.min(failures, 4)));
      }
    }
    function disconnect(current?: EventSource) {
      if (disposed || (current && current !== source)) return;
      generation++;
      clear();
      purge();
      setStatus("unavailable");
      failures++;
      void fallback();
    }
    function connect() {
      if (disposed) return;
      generation++;
      clear();
      // Never keep a previous view across a connection generation.
      purge();
      setStatus("connecting");
      let current: EventSource;
      try {
        current = new EventSource("/api/v1/strategy" + streamPath, {
          withCredentials: true,
        });
      } catch {
        disconnect();
        return;
      }
      source = current;
      let sequence = -1;
      const watch = () => {
        window.clearTimeout(watchdog);
        watchdog = window.setTimeout(() => disconnect(current), 15000);
      };
      for (const name of ["workflow.snapshot", "workflow.delta", "heartbeat"]) {
        current.addEventListener(name, (event) => {
          if (disposed || source !== current) return;
          try {
            const frame = acceptFrame(
              (event as MessageEvent<string>).data,
              name,
              sequence,
            );
            if (name !== "heartbeat") {
              if (
                typeof frame.data !== "object" ||
                !frame.data ||
                Array.isArray(frame.data)
              )
                throw Error("invalid workflow data");
              const value = validate({ ...frame.data, as_of: frame.as_of });
              setData(value);
              sequence = frame.sequence;
            }
            setAsOf(frame.as_of);
            setStatus("live");
            failures = 0;
            watch();
          } catch {
            disconnect(current);
          }
        });
      }
      current.addEventListener("resync", () => disconnect(current));
      current.onerror = () => disconnect(current);
      watch();
    }
    purge();
    setStatus("connecting");
    if (typeof EventSource === "undefined") void fallback();
    else connect();
    return () => {
      disposed = true;
      generation++;
      clear();
    };
  }, [streamPath, restPath, validate]);
  return { data, asOf, status };
}
