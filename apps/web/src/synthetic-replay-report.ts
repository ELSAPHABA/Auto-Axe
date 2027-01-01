import { z } from "zod";
import type { paths } from "../../../packages/contracts/generated/api";

export const approvedReplayReportUrl =
  "/api/v1/dashboard/authorized/synthetic-replay-report/approved";

export const truthLabels = {
  TRUE: "참 (TRUE)",
  FALSE: "거짓 (FALSE)",
  UNKNOWN: "알 수 없음 (UNKNOWN)",
  SKIPPED: "건너뜀 (SKIPPED)",
  UNEVALUATED: "평가하지 않음 (UNEVALUATED)",
} as const;

const coverageCount = z.number().int().min(0).max(256);
const resultCount = z
  .number()
  .int()
  .min(0)
  .max(256 * 99);
const data = z
  .strictObject({
    format_version: z.literal("synthetic-replay-report-v1"),
    scope: z.literal("SYNTHETIC_CONDITION_REPLAY"),
    external_order_allowed: z.literal(false),
    cut_count: coverageCount.min(1),
    condition_result_count: z.number().int().min(1).max(99),
    offered_cut_count: coverageCount,
    missing_offer_cut_count: coverageCount,
    source_quality_ok_cut_count: coverageCount,
    source_quality_not_ok_cut_count: coverageCount,
    effective_truth_counts: z.strictObject({
      TRUE: resultCount,
      FALSE: resultCount,
      UNKNOWN: resultCount,
      SKIPPED: resultCount,
      UNEVALUATED: resultCount,
    }),
    definite_support_count: resultCount,
  })
  .refine((r) => {
    const t = r.effective_truth_counts;
    return (
      r.offered_cut_count + r.missing_offer_cut_count === r.cut_count &&
      r.source_quality_ok_cut_count + r.source_quality_not_ok_cut_count ===
        r.cut_count &&
      r.source_quality_ok_cut_count <= r.offered_cut_count &&
      Object.values(t).reduce((sum, value) => sum + value, 0) ===
        r.cut_count * r.condition_result_count &&
      r.definite_support_count === t.TRUE + t.FALSE
    );
  });
export const approvedReplayReportSchema = z.strictObject({
  data,
  meta: z.strictObject({
    request_id: z.string().min(1).max(128),
    schema_version: z.literal(1),
    source: z.literal("synthetic_fixture"),
    permission: z.literal("fixture_only"),
    report_kind: z.literal("approved_registry"),
  }),
});
export type ApprovedReplayReport = z.infer<typeof data>;
type Wire =
  paths[typeof approvedReplayReportUrl]["get"]["responses"][200]["content"]["application/json"];

export class ReplayReportError extends Error {
  constructor(
    public readonly kind:
      "session" | "owner" | "not-configured" | "unavailable",
  ) {
    super("Synthetic replay report unavailable");
  }
}

// Fixed owner-only BFF read. No client-supplied report selectors, URLs, pins or
// owner IDs. Treat even an unexpected success payload as unavailable.
export async function readApprovedReplayReport(
  signal: AbortSignal,
): Promise<ApprovedReplayReport> {
  const response = await fetch(approvedReplayReportUrl, {
    method: "GET",
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    signal,
  });
  if (!response.ok) {
    throw new ReplayReportError(
      response.status === 401
        ? "session"
        : response.status === 403
          ? "owner"
          : response.status === 404
            ? "not-configured"
            : "unavailable",
    );
  }
  const parsed = approvedReplayReportSchema.safeParse(await response.json());
  if (!parsed.success) throw new ReplayReportError("unavailable");
  // Statically pair the exact runtime schema with the generated BFF contract.
  const checked = parsed.data satisfies Wire;
  return checked.data;
}
