import type { SnapshotPoint } from "./api";

// VIX REST observations are informational, never a verified live tick.
// Prefer an actual WS quote unless History is the only or newer available value.
export function selectVix(points: SnapshotPoint[] = []) {
  const ws = points.find((p) => p.series_id === "VIX_YAHOO_WS");
  const history = points.find((p) => p.series_id === "VIX_YAHOO_HISTORY");
  const legacy = points.find((p) => p.series_id === "VIX");
  const closed = ws?.collector_status === "session_closed";
  const time = (p: SnapshotPoint | undefined) =>
    p?.source_event_at ? Date.parse(p.source_event_at) : -Infinity;
  const point =
    history?.value != null &&
    (ws?.value == null ||
      (ws.quality === "stale" && time(history) >= time(ws)) ||
      (closed && time(history) >= time(ws)))
      ? history
      : ws?.value != null
        ? ws
        : legacy?.value != null
          ? legacy
          : (ws ?? history ?? legacy);
  return { point, closed };
}
