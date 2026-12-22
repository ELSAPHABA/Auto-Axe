import type {
  ApprovedFridayReport,
  FridayReport,
  FridaySummary,
} from "../src/friday-research";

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

// Exact aggregate of the real, two-fold S62/S64 synthetic test package. This is
// test data only; production never imports it or substitutes it for the registry.
export function approvedReportFixture() {
  const data: ApprovedFridayReport = {
    calendar_version: "xnys_regular_2024_2028_reviewed_20261129",
    external_order_allowed: false,
    folds: [
      {
        baseline: {
          accuracy: "1",
          accuracy_exact: "1/1",
          brier: "0.25",
          brier_exact: "1/4",
        },
        counts: {
          baseline_abstained_count: 0,
          feature_dropped_count: 0,
          knn_abstained_count: 0,
          not_yet_issued_count: 0,
          paired_count: 1,
          scored_count: 1,
          unresolved_count: 0,
          validation_count: 1,
        },
        fit_at: "2024-04-19T20:00:00Z",
        knn: {
          accuracy: "0",
          accuracy_exact: "0/1",
          brier: "0.4444444444444444444444444444444444",
          brier_exact: "4/9",
        },
        reason_counts: {},
        validation_end: "2024-05-03T20:00:00Z",
      },
      {
        baseline: {
          accuracy: "0.6666666666666666666666666666666667",
          accuracy_exact: "2/3",
          brier: "0.2222222222222222222222222222222222",
          brier_exact: "2/9",
        },
        counts: {
          baseline_abstained_count: 0,
          feature_dropped_count: 0,
          knn_abstained_count: 0,
          not_yet_issued_count: 0,
          paired_count: 3,
          scored_count: 3,
          unresolved_count: 0,
          validation_count: 3,
        },
        fit_at: "2024-05-03T20:00:00Z",
        knn: {
          accuracy: "0.6666666666666666666666666666666667",
          accuracy_exact: "2/3",
          brier: "0.2222222222222222222222222222222222",
          brier_exact: "2/9",
        },
        reason_counts: {},
        validation_end: "2024-06-28T20:00:00Z",
      },
    ],
    holdout_start: "2024-07-26T20:00:00Z",
    mode: "RESEARCH_EOD",
    pooled: {
      baseline: {
        accuracy: "0.75",
        accuracy_exact: "3/4",
        brier: "0.2291666666666666666666666666666667",
        brier_exact: "11/48",
      },
      counts: {
        baseline_abstained_count: 0,
        feature_dropped_count: 0,
        knn_abstained_count: 0,
        not_yet_issued_count: 0,
        paired_count: 4,
        scored_count: 4,
        unresolved_count: 0,
        validation_count: 4,
      },
      knn: {
        accuracy: "0.5",
        accuracy_exact: "1/2",
        brier: "0.2777777777777777777777777777777778",
        brier_exact: "5/18",
      },
      reason_counts: {},
    },
    schema: "friday-research-report-v1",
    scope: "synthetic-development",
    score_at: "2024-07-26T19:59:59.999999Z",
    series_id: "fixture-series",
    target: "MONDAY_GAP",
  };
  return {
    data,
    meta: {
      request_id: "private-approved-request",
      schema_version: 1,
      source: "synthetic_fixture",
      permission: "fixture_only",
      report_id: "weekly_2026-01",
      report_kind: "approved_registry",
    },
  };
}
