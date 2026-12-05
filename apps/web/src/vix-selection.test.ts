import { describe, expect, it } from "vitest";
import type { SnapshotPoint } from "./api";
import { selectVix } from "./vix-selection";

function point(
  id: string,
  value: string | null,
  time: string | null,
  quality = "stale",
  collector_status: string | null = null,
): SnapshotPoint {
  return {
    series_id: id,
    source_id: "yfinance",
    unit: "index_point",
    version: 1,
    value,
    quality,
    source_event_at: time,
    received_at: time,
    collector_status,
    collector_checked_at: null,
  };
}

describe("VIX source selection", () => {
  const prior = "2026-12-04T21:15:01Z";
  const later = "2026-12-07T15:00:00Z";
  const history = point("VIX_YAHOO_HISTORY", "21.67", prior);
  it("shows last close when the socket is closed and empty", () => {
    const ws = point("VIX_YAHOO_WS", null, null, "no_data", "session_closed");
    expect(selectVix([ws, history])).toEqual({ point: history, closed: true });
  });
  it("prefers newer WS at reopening, without promoting its quality", () => {
    const ws = point("VIX_YAHOO_WS", "22", later, "unknown", "unknown");
    expect(selectVix([ws, history])).toEqual({ point: ws, closed: false });
  });
  it("does not replace a more recent stale observation by an older close", () => {
    const ws = point("VIX_YAHOO_WS", "22", later);
    expect(selectVix([ws, history]).point).toEqual(ws);
  });
  it("falls back to a newer HTTP quote if WS is stale", () => {
    const ws = point("VIX_YAHOO_WS", "20", prior);
    const http = point("VIX_YAHOO_HISTORY", "22", later, "unknown");
    expect(selectVix([ws, http]).point).toEqual(http);
  });
});
