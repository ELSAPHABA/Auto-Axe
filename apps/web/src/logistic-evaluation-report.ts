import { z } from "zod";
import type { paths } from "../../../packages/contracts/generated/api";

export const approvedLogisticEvaluationReportUrl =
  "/api/v1/dashboard/authorized/weekly-logistic-evaluation-report/approved";

export const logisticTargetLabels = {
  MONDAY_CLOSE: "금요일 종가 대비 월요일 종가",
  MONDAY_GAP: "금요일 종가 대비 월요일 시가",
  MONDAY_INTRADAY: "월요일 시가 대비 월요일 종가",
} as const;
export const logisticCountLabels = {
  validation_count: "검증 대상",
  not_yet_issued_count: "미발행",
  feature_dropped_count: "입력 자료 누락",
  baseline_abstained_count: "기준 모형 예측 보류",
  logistic_abstained_count: "로지스틱 예측 보류",
  paired_count: "두 모형 공통 예측",
  unresolved_count: "결과 미확인",
  scored_count: "채점 완료",
} as const;
export const fitReasonLabels = {
  insufficient_training_rows: "학습 표본 부족",
  single_training_class: "학습 결과가 한 종류뿐임",
  constant_training_feature: "학습 입력값에 변동 없음",
  unsupported_projection: "수치 변환 불가",
  unsupported_arithmetic: "수치 계산 불가",
  not_converged: "고정된 최적화 수렴 기준 미충족",
} as const;
export const baselineReasonLabels = {
  no_training_rows: "학습 표본 없음",
  single_training_class: "학습 결과가 한 종류뿐임",
} as const;

const count = z.number().int().min(0).max(1024);
const stamp = z.iso
  .datetime({ offset: false })
  .refine(
    (value) =>
      !value.startsWith("0000-") &&
      value.endsWith("Z") &&
      (value.length === 20 ||
        (value.length === 27 &&
          value[19] === "." &&
          value.slice(20, 26) !== "000000")),
  );

// Only UTC comparison is normalized. The wire text stays exact.
const orderedStamp = (value: string) =>
  value.length === 20 ? value.slice(0, -1) + ".000000Z" : value;

const digits = /^(?:0|[1-9][0-9]*)$(?![\s\S])/;
const integerText = z.string().min(1).max(700).regex(digits);

function gcd(a: bigint, b: bigint): bigint {
  while (b !== 0n) [a, b] = [b, a % b];
  return a;
}
function validRational([n, d]: [string, string]): boolean {
  // Explicit guards prevent BigInt parsing or allocation on malformed input.
  if (
    n.length > 700 ||
    d.length > 700 ||
    !digits.test(n) ||
    !digits.test(d) ||
    d === "0"
  )
    return false;
  const numerator = BigInt(n);
  const denominator = BigInt(d);
  return numerator <= denominator && gcd(numerator, denominator) === 1n;
}
const rational = z.tuple([integerText, integerText]).refine(validRational);
type Rational = z.infer<typeof rational>;

const interior = (value: Rational) => value[0] !== "0" && value[0] !== value[1];

// S95 Decimal34 coefficient/exponent text is compact and value-canonical.
// Never coerce exact metric or prevalence digits to JS Number.
const compactPattern =
  /^(?:0|[1-9](?:[0-9]{0,32}[1-9])?e(?:0|-?[1-9][0-9]{0,3}))$(?![\s\S])/;
const compact = z
  .string()
  .min(1)
  .max(40)
  .regex(compactPattern)
  .refine((value) => {
    if (value === "0") return true;
    if (!compactPattern.test(value)) return false;
    const exponent = BigInt(value.split("e")[1]!);
    return -1000n <= exponent && exponent <= 1000n;
  });
function atMostOne(value: string) {
  if (value === "0") return true;
  // A positive canonical scientific coefficient with adjusted exponent zero
  // is <=1 only if the coefficient is exactly 1 and exponent exactly 0.
  if (!compactPattern.test(value)) return false;
  const [c, e] = value.split("e") as [string, string];
  return BigInt(e) + BigInt(c.length - 1) < 0n || (c === "1" && e === "0");
}

const metrics = z.strictObject({
  brier_exact: rational.nullable(),
  accuracy_exact: rational.nullable(),
  brier: compact.nullable(),
  accuracy: compact.nullable(),
  log_loss: compact.nullable(),
});
const countShape = z.strictObject({
  validation_count: count,
  not_yet_issued_count: count,
  feature_dropped_count: count,
  baseline_abstained_count: count,
  logistic_abstained_count: count,
  paired_count: count,
  unresolved_count: count,
  scored_count: count,
});
const fitReason = z
  .enum([
    "insufficient_training_rows",
    "single_training_class",
    "constant_training_feature",
    "unsupported_projection",
    "unsupported_arithmetic",
    "not_converged",
  ])
  .nullable();
const baselineReason = z
  .enum(["no_training_rows", "single_training_class"])
  .nullable();

const data = z
  .strictObject({
    schema: z.literal("weekly-logistic-evaluation-report-v1"),
    scope: z.literal("synthetic-development"),
    mode: z.literal("RESEARCH_EOD"),
    external_order_allowed: z.literal(false),
    model_version: z.literal("weekly-logistic-l2-c1-v1"),
    target: z.enum(["MONDAY_CLOSE", "MONDAY_GAP", "MONDAY_INTRADAY"]),
    window: z.strictObject({ fit_at: stamp, validation_end: stamp }),
    holdout_start: stamp,
    issued_as_of: stamp,
    score_at: stamp,
    n_train: count,
    up_count: count,
    fit_reason: fitReason,
    baseline_reason: baselineReason,
    baseline_probability_exact: rational.nullable(),
    counts: countShape,
    baseline: metrics,
    logistic: metrics,
  })
  .refine((report) => {
    const { n_train: n, up_count: up, counts: c } = report;
    // Zod may continue refinements after a scalar issue; never throw on
    // invalid digit strings, fractional counts or a zero denominator.
    if (
      [n, up, ...Object.values(c)].some(
        (value) => !Number.isInteger(value) || value < 0 || value > 1024,
      )
    )
      return false;
    const fit = orderedStamp(report.window.fit_at);
    const end = orderedStamp(report.window.validation_end);
    const holdout = orderedStamp(report.holdout_start);
    const issue = orderedStamp(report.issued_as_of);
    const score = orderedStamp(report.score_at);
    if (
      !(
        fit < end &&
        end <= holdout &&
        fit < issue &&
        issue <= score &&
        score < holdout
      ) ||
      up > n ||
      n + c.validation_count > 1024 ||
      c.not_yet_issued_count !== 0 ||
      c.validation_count !==
        c.feature_dropped_count + c.logistic_abstained_count + c.paired_count ||
      c.paired_count !== c.scored_count + c.unresolved_count
    )
      return false;

    const single = up === 0 || up === n;
    const base = report.baseline_probability_exact;
    if (
      report.baseline_reason !==
        (n === 0
          ? "no_training_rows"
          : single
            ? "single_training_class"
            : null) ||
      (base === null) !== single ||
      (n < 2
        ? report.fit_reason !== "insufficient_training_rows"
        : single
          ? report.fit_reason !== "single_training_class"
          : report.fit_reason === "insufficient_training_rows" ||
            report.fit_reason === "single_training_class")
    )
      return false;
    if (
      base !== null &&
      (!validRational(base) ||
        !interior(base) ||
        BigInt(base[0]) * BigInt(n) !== BigInt(base[1]) * BigInt(up))
    )
      return false;

    const fitted = report.fit_reason === null;
    if (
      fitted
        ? c.baseline_abstained_count !== 0
        : c.feature_dropped_count !== 0 ||
          c.logistic_abstained_count !== c.validation_count ||
          c.baseline_abstained_count !== c.validation_count ||
          c.paired_count !== 0
    )
      return false;

    for (const m of [report.baseline, report.logistic]) {
      if (c.scored_count === 0) {
        if (Object.values(m).some((value) => value !== null)) return false;
        continue;
      }
      if (
        m.brier_exact === null ||
        m.accuracy_exact === null ||
        m.brier === null ||
        m.accuracy === null ||
        m.log_loss === null ||
        !validRational(m.brier_exact) ||
        !validRational(m.accuracy_exact) ||
        !interior(m.brier_exact) ||
        (BigInt(m.accuracy_exact[0]) * BigInt(c.scored_count)) %
          BigInt(m.accuracy_exact[1]) !==
          0n ||
        m.brier === "0" ||
        !atMostOne(m.brier) ||
        !atMostOne(m.accuracy) ||
        m.log_loss === "0"
      )
        return false;
    }
    // This is a strict structural transport check, not a client-side model
    // evaluator. Actual matching and Decimal34 metric recomputation are S95.
    return true;
  });

export const approvedLogisticEvaluationReportSchema = z.strictObject({
  data,
  meta: z.strictObject({
    request_id: z.string().min(1).max(128),
    schema_version: z.literal(1),
    source: z.literal("synthetic_fixture"),
    permission: z.literal("fixture_only"),
    report_kind: z.literal("approved_registry"),
  }),
});
export type ApprovedLogisticEvaluationReport = z.infer<typeof data>;
type Wire =
  paths[typeof approvedLogisticEvaluationReportUrl]["get"]["responses"][200]["content"]["application/json"];

export class LogisticEvaluationReportError extends Error {
  constructor(
    public readonly kind:
      "session" | "owner" | "not-configured" | "unavailable",
  ) {
    super("Synthetic logistic evaluation report unavailable");
  }
}

// Fixed same-origin read, no caller-selected report/owner/path/pin and no demo fallback.
export async function readApprovedLogisticEvaluationReport(
  signal: AbortSignal,
): Promise<ApprovedLogisticEvaluationReport> {
  const response = await fetch(approvedLogisticEvaluationReportUrl, {
    method: "GET",
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    signal,
  });
  if (!response.ok)
    throw new LogisticEvaluationReportError(
      response.status === 401
        ? "session"
        : response.status === 403
          ? "owner"
          : response.status === 404
            ? "not-configured"
            : "unavailable",
    );
  const parsed = approvedLogisticEvaluationReportSchema.safeParse(
    await response.json(),
  );
  if (!parsed.success) throw new LogisticEvaluationReportError("unavailable");
  const checked = parsed.data satisfies Wire;
  return checked.data;
}
