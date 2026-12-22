import type { FridayReport, FridaySummary } from "../src/friday-research";

export function reportFixture(scored = true) {
  const counts = {
    validation_count: 1,
    not_yet_issued_count: 0,
    feature_dropped_count: 0,
    baseline_abstained_count: 0,
    knn_abstained_count: 0,
    paired_count: 1,
    unresolved_count: scored ? 0 : 1,
    scored_count: scored ? 1 : 0,
  };
  const metrics = scored
    ? {
        brier: "0.1111111111111111111111111111111111",
        brier_exact: "1/9",
        accuracy: "1",
        accuracy_exact: "1/1",
      }
    : { brier: null, brier_exact: null, accuracy: null, accuracy_exact: null };
  const summary: FridaySummary = {
    counts,
    reason_counts: scored ? {} : { target_unavailable_at_score: 1 },
    baseline: { ...metrics },
    knn: { ...metrics },
  };
  const data: FridayReport = {
    schema: "friday-research-report-v1",
    scope: "synthetic-development",
    mode: "RESEARCH_EOD",
    external_order_allowed: false,
    series_id: "DEMO",
    target: "MONDAY_GAP",
    calendar_version: "xnys_regular_2024_2028_reviewed_20261129",
    score_at: "2025-05-05T13:30:00Z",
    holdout_start: "2025-05-12T20:00:00Z",
    folds: [
      {
        fit_at: "2025-05-02T20:00:00Z",
        validation_end: "2025-05-03T20:00:00Z",
        ...structuredClone(summary),
      },
    ],
    pooled: summary,
  };
  return {
    data,
    meta: {
      request_id: "private-request-fixture",
      schema_version: 1,
      source: "synthetic_fixture",
      permission: "fixture_only",
      report_id: "friday-demo-v1",
    },
  };
}
