import { z } from "zod";
import type { paths } from "../../../packages/contracts/generated/api";

export const approvedSplitExitReportUrl =
  "/api/v1/dashboard/authorized/synthetic-split-exit-report/approved";

export const splitExitStatusLabels = {
  CLOSED: "가상 청산 완료 (CLOSED)",
  NO_SIGNAL: "진입 조건 불충족 (NO_SIGNAL)",
  INDETERMINATE: "조건 판정 불가 (INDETERMINATE)",
  ENTRY_UNFILLED: "가상 진입 미체결 (ENTRY_UNFILLED)",
  OPEN_UNVALUED: "미청산·평가 불가 (OPEN_UNVALUED)",
  PARTIALLY_CLOSED: "가상 분할 부분청산 (PARTIALLY_CLOSED)",
} as const;
export const activityLabels = {
  ACTIVE: "확인된 청산 있음",
  CONFIRMED_IDLE: "확인된 청산 없음",
  UNKNOWN: "알 수 없음",
} as const;
export const sharpeLabels = {
  OK: "산출 가능",
  INCOMPLETE_COVERAGE: "미확정 주차로 산출 불가",
  NONPOSITIVE_OPENING: "양의 기초 잔액 조건 미충족",
  INSUFFICIENT_WEEKS: "주차 수 부족",
  ZERO_VARIANCE: "분산이 0이므로 산출 불가",
} as const;

const count = z.number().int().min(0).max(32);
const stamp = z.iso
  .datetime({ precision: 6, offset: false })
  .refine(
    (value) =>
      value.length === 27 && value.endsWith("Z") && !value.startsWith("0000-"),
  );
// Display the server's exact decimal text. Never convert money or ratios to
// Number, never recompute strategy economics, and never impute a missing value.
const decimal = z
  .string()
  .min(1)
  .max(1024)
  .regex(/^-?(0|[1-9][0-9]*)(\.[0-9]+)?(e-?(0|[1-9][0-9]*))?$/)
  .refine((value) => !/[\r\n]/.test(value));
const zero = (value: string) => /^-?0(?:\.0+)?(?:e-?\d+)?$/.test(value);
const positive = (value: string) => !value.startsWith("-") && !zero(value);
const nonnegative = decimal.refine(
  (value) => !value.startsWith("-") || zero(value),
);
const coverage = z.enum(["COMPLETE", "INCOMPLETE_COVERAGE"]);
const week = z.strictObject({
  start_at: stamp,
  end_at: stamp,
  supplied_complete: z.boolean(),
  effective_complete: z.boolean(),
  activity_status: z.enum(["ACTIVE", "CONFIRMED_IDLE", "UNKNOWN"]),
  trade_count: count.nullable(),
  net: decimal.nullable(),
  opening_balance: decimal.nullable(),
  ending_balance: decimal.nullable(),
  return_fraction: decimal.nullable(),
});
const data = z
  .strictObject({
    format_version: z.literal("synthetic-split-exit-job-report-v1"),
    scope: z.literal("HYPOTHETICAL_SYNTHETIC_REPLAY"),
    external_order_allowed: z.literal(false),
    currency: z.literal("USD"),
    coverage_status: coverage,
    start_at: stamp,
    end_at: stamp,
    opening_balance: decimal.refine(positive),
    job_count: count.min(1),
    job_status_counts: z.strictObject({
      CLOSED: count,
      NO_SIGNAL: count,
      INDETERMINATE: count,
      ENTRY_UNFILLED: count,
      OPEN_UNVALUED: count,
      PARTIALLY_CLOSED: count,
    }),
    weeks: z.array(week).min(1).max(256),
    trade_log: z
      .array(z.strictObject({ closed_at: stamp, net: decimal }))
      .max(32),
    equity: z
      .strictObject({
        ending_balance: decimal,
        max_absolute_drawdown_amount: nonnegative,
        max_relative_drawdown_fraction: nonnegative,
      })
      .nullable(),
    payoff: z
      .strictObject({
        win_count: count,
        loss_count: count,
        zero_count: count,
        net: decimal,
        payoff_ratio: decimal.refine(positive).nullable(),
      })
      .nullable(),
    sharpe: z.strictObject({
      status: z.enum([
        "OK",
        "INCOMPLETE_COVERAGE",
        "NONPOSITIVE_OPENING",
        "INSUFFICIENT_WEEKS",
        "ZERO_VARIANCE",
      ]),
      weekly_risk_free: decimal,
      periods_per_year: z.number().int().min(1).max(366),
      weekly_sharpe: decimal.nullable(),
      annualized_sharpe: decimal.nullable(),
    }),
  })
  .refine((report) => {
    // Verify structural partitions and masking, not financial calculations.
    const complete = report.coverage_status === "COMPLETE";
    if (
      Object.values(report.job_status_counts).reduce((n, x) => n + x, 0) !==
        report.job_count ||
      complete !== report.weeks.every((w) => w.effective_complete) ||
      (complete &&
        report.job_status_counts.INDETERMINATE +
          report.job_status_counts.ENTRY_UNFILLED +
          report.job_status_counts.OPEN_UNVALUED +
          report.job_status_counts.PARTIALLY_CLOSED >
          0) ||
      complete !== (report.equity !== null) ||
      complete !== (report.payoff !== null) ||
      complete === (report.sharpe.status === "INCOMPLETE_COVERAGE") ||
      (report.sharpe.status === "OK") !==
        (report.sharpe.weekly_sharpe !== null) ||
      (report.sharpe.status === "OK") !==
        (report.sharpe.annualized_sharpe !== null)
    )
      return false;
    let from = report.start_at;
    let balance: string | null = report.opening_balance;
    let lastTrade = report.start_at;
    for (const trade of report.trade_log) {
      if (trade.closed_at <= lastTrade || trade.closed_at > report.end_at)
        return false;
      lastTrade = trade.closed_at;
    }
    let disclosedCount = 0;
    for (const w of report.weeks) {
      if (
        w.start_at !== from ||
        !sevenDays(w.start_at, w.end_at) ||
        (w.effective_complete && !w.supplied_complete)
      )
        return false;
      from = w.end_at;
      const rows = report.trade_log.filter(
        (t) => w.start_at < t.closed_at && t.closed_at <= w.end_at,
      );
      if (!w.effective_complete) {
        if (
          rows.length !== 0 ||
          w.activity_status !== "UNKNOWN" ||
          [
            w.trade_count,
            w.net,
            w.opening_balance,
            w.ending_balance,
            w.return_fraction,
          ].some((v) => v !== null)
        )
          return false;
        balance = null;
        continue;
      }
      if (
        w.trade_count !== rows.length ||
        w.net === null ||
        w.activity_status !== (rows.length ? "ACTIVE" : "CONFIRMED_IDLE") ||
        (rows.length === 0 && !zero(w.net))
      )
        return false;
      disclosedCount += rows.length;
      if (balance === null) {
        if (
          w.opening_balance !== null ||
          w.ending_balance !== null ||
          w.return_fraction !== null
        )
          return false;
      } else {
        if (
          w.opening_balance !== balance ||
          w.ending_balance === null ||
          positive(balance) !== (w.return_fraction !== null)
        )
          return false;
        balance = w.ending_balance;
      }
    }
    if (
      from !== report.end_at ||
      disclosedCount !== report.trade_log.length ||
      disclosedCount > report.job_status_counts.CLOSED ||
      (complete && disclosedCount !== report.job_status_counts.CLOSED)
    )
      return false;
    if (report.equity !== null && report.equity.ending_balance !== balance)
      return false;
    if (report.payoff !== null) {
      const zeroCount = report.trade_log.filter((t) => zero(t.net)).length;
      const winCount = report.trade_log.filter((t) => positive(t.net)).length;
      const lossCount = disclosedCount - zeroCount - winCount;
      if (
        report.payoff.zero_count !== zeroCount ||
        report.payoff.win_count !== winCount ||
        report.payoff.loss_count !== lossCount ||
        (winCount > 0 && lossCount > 0) !==
          (report.payoff.payoff_ratio !== null)
      )
        return false;
    }
    return true;
  });

function sevenDays(start: string, end: string) {
  // Date is used only for UTC civil dates; the six-digit time suffix remains
  // exact text, so a one-microsecond change cannot pass a seven-day boundary.
  return (
    start.slice(10) === end.slice(10) &&
    Date.parse(end.slice(0, 10) + "T00:00:00Z") -
      Date.parse(start.slice(0, 10) + "T00:00:00Z") ===
      7 * 24 * 60 * 60 * 1000
  );
}

export const approvedSplitExitReportSchema = z.strictObject({
  data,
  meta: z.strictObject({
    request_id: z.string().min(1).max(128),
    schema_version: z.literal(1),
    source: z.literal("synthetic_fixture"),
    permission: z.literal("fixture_only"),
    report_kind: z.literal("approved_registry"),
  }),
});
export type ApprovedSplitExitReport = z.infer<typeof data>;
type Wire =
  paths[typeof approvedSplitExitReportUrl]["get"]["responses"][200]["content"]["application/json"];

export class SplitExitReportError extends Error {
  constructor(
    public readonly kind:
      "session" | "owner" | "not-configured" | "unavailable",
  ) {
    super("Synthetic split-exit report unavailable");
  }
}

// Fixed BFF endpoint only. No per-job selector, report ID, path, pin or caller
// owner ever leaves this page. Error payload and metadata never enter the DOM.
export async function readApprovedSplitExitReport(
  signal: AbortSignal,
): Promise<ApprovedSplitExitReport> {
  const response = await fetch(approvedSplitExitReportUrl, {
    method: "GET",
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    signal,
  });
  if (!response.ok) {
    throw new SplitExitReportError(
      response.status === 401
        ? "session"
        : response.status === 403
          ? "owner"
          : response.status === 404
            ? "not-configured"
            : "unavailable",
    );
  }
  const parsed = approvedSplitExitReportSchema.safeParse(await response.json());
  if (!parsed.success) throw new SplitExitReportError("unavailable");
  const checked = parsed.data satisfies Wire;
  return checked.data;
}
