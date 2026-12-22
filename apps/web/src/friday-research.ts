import { z } from "zod";

export const fridayReportUrl =
  "/api/v1/dashboard/authorized/friday-research-report";

export const approvedFridayReportUrl =
  "/api/v1/dashboard/authorized/friday-research-report/approved";

export const countLabels = {
  validation_count: "검증 대상",
  not_yet_issued_count: "예측 시점 전",
  feature_dropped_count: "입력 자료 부족",
  baseline_abstained_count: "기준 모델 예측 보류",
  knn_abstained_count: "이웃 모델 예측 보류",
  paired_count: "두 모델 모두 예측",
  unresolved_count: "실제 결과 미확정",
  scored_count: "채점 완료",
} as const;

export const reasonLabels = {
  incomplete_features: "입력 자료 부족",
  no_training_rows: "학습 표본 없음",
  insufficient_training_rows: "이웃 선택에 필요한 표본 부족",
  training_numeric_limit: "학습 계산 범위 초과",
  validation_numeric_limit: "검증 계산 범위 초과",
  distance_numeric_limit: "이웃 거리 계산 범위 초과",
  target_unavailable_at_score: "평가 시각까지 결과 미확정",
  target_basis_mismatch: "결과의 가격 기준 불일치",
} as const;

export const targetLabels = {
  MONDAY_CLOSE: "금요일 종가 대비 월요일 종가",
  MONDAY_GAP: "금요일 종가 대비 월요일 시가",
  MONDAY_INTRADAY: "월요일 시가 대비 월요일 종가",
} as const;

const total = z.number().int().min(0).max(4096);
const counts = z.strictObject({
  validation_count: total,
  not_yet_issued_count: total,
  feature_dropped_count: total,
  baseline_abstained_count: total,
  knn_abstained_count: total,
  paired_count: total,
  unresolved_count: total,
  scored_count: total,
});
const reasons = z.partialRecord(z.enum(reasonLabelsKeys()), total.min(1));
function reasonLabelsKeys() {
  return Object.keys(reasonLabels) as [
    keyof typeof reasonLabels,
    ...(keyof typeof reasonLabels)[],
  ];
}
const stamp = z.iso.datetime({ offset: false }).refine((v) => v.endsWith("Z"));
// Metrics are bounded unitless scores supplied by the report, not a new client calculation.
const decimal = z
  .string()
  .max(128)
  .regex(/^(?:0(?:\.\d*[1-9])?|1)$/);
const exact = z
  .string()
  .max(1024)
  .regex(/^(?:0|[1-9]\d*)\/[1-9]\d*$/)
  .pipe(
    z.string().refine((v) => {
      const [n, d] = v.split("/").map(BigInt) as [bigint, bigint];
      return n === 0n || n === d ? d === 1n : n < d;
    }),
  );
const metrics = z
  .strictObject({
    brier: decimal,
    brier_exact: exact,
    accuracy: decimal,
    accuracy_exact: exact,
  })
  .or(
    z.strictObject({
      brier: z.null(),
      brier_exact: z.null(),
      accuracy: z.null(),
      accuracy_exact: z.null(),
    }),
  );
const summaryShape = {
  counts,
  reason_counts: reasons,
  baseline: metrics,
  knn: metrics,
};
const summary = z.strictObject(summaryShape);
export type FridaySummary = z.infer<typeof summary>;
const supported = (s: FridaySummary) => {
  const c = s.counts;
  const abstentions =
    c.validation_count -
    c.not_yet_issued_count -
    c.feature_dropped_count -
    c.paired_count;
  return (
    c.paired_count === c.scored_count + c.unresolved_count &&
    Math.max(c.baseline_abstained_count, c.knn_abstained_count) <=
      abstentions &&
    abstentions <= c.baseline_abstained_count + c.knn_abstained_count &&
    [s.baseline, s.knn].every((m) => (m.brier !== null) === c.scored_count > 0)
  );
};

const envelope = z.strictObject({
  data: z.strictObject({
    schema: z.literal("friday-research-report-v1"),
    scope: z.literal("synthetic-development"),
    mode: z.literal("RESEARCH_EOD"),
    external_order_allowed: z.literal(false),
    series_id: z.literal("DEMO"),
    target: z.literal("MONDAY_GAP"),
    calendar_version: z.literal("xnys_regular_2024_2028_reviewed_20261129"),
    score_at: stamp,
    holdout_start: stamp,
    folds: z
      .array(
        z
          .strictObject({
            ...summaryShape,
            fit_at: stamp,
            validation_end: stamp,
          })
          .refine(supported),
      )
      .min(1)
      .max(32),
    pooled: summary.refine(supported),
  }),
  meta: z.strictObject({
    request_id: z.string().min(1).max(128),
    schema_version: z.literal(1),
    source: z.literal("synthetic_fixture"),
    permission: z.literal("fixture_only"),
    report_id: z.literal("friday-demo-v1"),
  }),
});
// This browser view is deliberately narrower than offline S62: render printable
// identifiers only. Python str.isprintable accepts ASCII space inside text.
const seriesText = z
  .string()
  .min(1)
  .max(512)
  .refine(
    (s) =>
      s.trim() === s &&
      [...s].length <= 256 &&
      !/[\p{C}\p{Z}]/u.test(s.replaceAll(" ", "")),
  );
const registeredId = z
  .string()
  .min(1)
  .max(64)
  .regex(/^[a-z0-9][a-z0-9_-]*$/)
  .refine((id) => id !== "friday-demo-v1");
const approvedEnvelope = z.strictObject({
  data: envelope.shape.data.extend({
    series_id: seriesText,
    target: z.enum(["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"]),
  }),
  meta: envelope.shape.meta.extend({
    report_id: registeredId,
    report_kind: z.literal("approved_registry"),
  }),
});
export type FridayReport = z.infer<typeof envelope>["data"];
export type ApprovedFridayReport = z.infer<typeof approvedEnvelope>["data"];
export class FridayReportError extends Error {
  constructor(
    public readonly kind:
      "session" | "owner" | "unavailable" | "not-configured",
  ) {
    super("Friday report unavailable");
  }
}

// URL and schema are paired locally; callers cannot supply a selector, owner,
// pin, path or arbitrary URL. Never render an error payload or metadata as HTML.
async function requestReport<T>(
  endpoint: typeof fridayReportUrl | typeof approvedFridayReportUrl,
  schema: z.ZodType<T>,
  signal: AbortSignal,
): Promise<T> {
  const response = await fetch(endpoint, {
    method: "GET",
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    signal,
  });
  if (!response.ok)
    throw new FridayReportError(
      response.status === 401
        ? "session"
        : response.status === 403
          ? "owner"
          : response.status === 404 && endpoint === approvedFridayReportUrl
            ? "not-configured"
            : "unavailable",
    );
  const parsed = schema.safeParse(await response.json());
  if (!parsed.success) throw new FridayReportError("unavailable");
  return parsed.data;
}
export async function readFridayReport(
  signal: AbortSignal,
): Promise<FridayReport> {
  return (await requestReport(fridayReportUrl, envelope, signal)).data;
}
export async function readApprovedFridayReport(
  signal: AbortSignal,
): Promise<{ data: ApprovedFridayReport; reportId: string }> {
  const result = await requestReport(
    approvedFridayReportUrl,
    approvedEnvelope,
    signal,
  );
  return { data: result.data, reportId: result.meta.report_id };
}
