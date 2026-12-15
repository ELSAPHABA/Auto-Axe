import type { paths } from "../../../packages/contracts/generated/api";

export type Health =
  paths["/api/v1/system/health"]["get"]["responses"][200]["content"]["application/json"];
export type QuotePage =
  paths["/api/v1/fixtures/quotes"]["get"]["responses"][200]["content"]["application/json"];

export type DashboardPage =
  paths["/api/v1/dashboard/indicators"]["get"]["responses"][200]["content"]["application/json"];
export type IndicatorView = DashboardPage["data"][number];
export type OfficialEventsPage =
  paths["/api/v1/dashboard/official-events"]["get"]["responses"][200]["content"]["application/json"];
export type ApprovedMarketPage =
  paths["/api/v1/dashboard/authorized/market/{series_id}"]["get"]["responses"][200]["content"]["application/json"];
export type AuthorizedSnapshot =
  paths["/api/v1/dashboard/authorized/snapshot"]["get"]["responses"][200]["content"]["application/json"];
export type SnapshotPoint = AuthorizedSnapshot["data"][number];
export type GuidancePage =
  paths["/api/v1/dashboard/corporate-guidance"]["get"]["responses"][200]["content"]["application/json"];
export type ExpiryPage =
  paths["/api/v1/dashboard/expiry-calendar"]["get"]["responses"][200]["content"]["application/json"];
export type BinanceOptionsPage =
  paths["/api/v1/dashboard/binance-options-expirations"]["get"]["responses"][200]["content"]["application/json"];
export type SeibroPage =
  paths["/api/v1/dashboard/authorized/seibro"]["get"]["responses"][200]["content"]["application/json"];
export type CnnGraphPage =
  paths["/api/v1/dashboard/authorized/cnn"]["get"]["responses"][200]["content"]["application/json"];
export type ManualReferencePage =
  paths["/api/v1/dashboard/authorized/manual/{series_id}"]["get"]["responses"][200]["content"]["application/json"];

export async function getManualReference(
  series: string,
): Promise<ManualReferencePage> {
  const response = await fetch(
    "/api/v1/dashboard/authorized/manual/" + encodeURIComponent(series),
    {
      credentials: "same-origin",
      cache: "no-store",
    },
  );
  if (!response.ok) throw new Error("수동 검수 자료 조회 불가");
  const result = (await response.json()) as ManualReferencePage;
  if (
    !Array.isArray(result.data) ||
    result.meta.series_id !== series ||
    result.data.some((row) => row.details.kind !== series)
  )
    throw new Error("수동 자료 계약 불일치");
  return result;
}

export async function getCnnGraphs(): Promise<CnnGraphPage> {
  const response = await fetch("/api/v1/dashboard/authorized/cnn", {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) throw new Error("CNN 검수 데이터 조회 불가");
  return (await response.json()) as CnnGraphPage;
}

export async function getSeibroTop50(
  country: string,
  period: string,
  basis: string,
): Promise<SeibroPage> {
  const params = new URLSearchParams({
    country_code: country,
    period_code: period,
    rank_basis: basis,
  });
  const response = await fetch(
    "/api/v1/dashboard/authorized/seibro?" + params,
    { credentials: "same-origin", cache: "no-store" },
  );
  if (!response.ok) throw new Error("SEIBro 결제 자료 조회 실패");
  return (await response.json()) as SeibroPage;
}

export async function getCorporateGuidance(): Promise<GuidancePage> {
  const response = await fetch(
    "/api/v1/dashboard/corporate-guidance?limit=30",
    {
      credentials: "same-origin",
      cache: "no-store",
    },
  );
  if (!response.ok) throw new Error("기업 가이던스 조회 실패");
  const result = (await response.json()) as GuidancePage;
  if (!Array.isArray(result.data)) throw new Error("가이던스 계약 불일치");
  return result;
}

export async function getExpiryCalendar(date?: string): Promise<ExpiryPage> {
  if (date && !/^\d{4}-\d{2}-\d{2}$/.test(date))
    throw new Error("잘못된 조회일");
  const response = await fetch(
    "/api/v1/dashboard/expiry-calendar" +
      (date ? "?candidate_date=" + encodeURIComponent(date) : ""),
    {
      credentials: "same-origin",
      cache: "no-store",
    },
  );
  if (!response.ok) throw new Error("만기 일정 조회 실패");
  const result = (await response.json()) as ExpiryPage;
  if (!Array.isArray(result.sessions) || !Array.isArray(result.evidence))
    throw new Error("만기 일정 계약 불일치");
  return result;
}

export async function getBinanceOptions(
  underlying: string,
  page: {
    offset?: number;
    asOf?: string;
    snapshotId?: string;
    contentHash?: string;
    total?: number;
    signal?: AbortSignal;
  } = {},
): Promise<BinanceOptionsPage> {
  const offset = page.offset ?? 0;
  if (
    !Number.isInteger(offset) ||
    offset < 0 ||
    offset > 10000 ||
    (underlying && !/^[A-Z0-9_.-]{1,64}$/.test(underlying)) ||
    (page.asOf !== undefined &&
      (!page.snapshotId || !page.contentHash || page.total === undefined)) ||
    (offset > 0 && !page.asOf)
  )
    throw new Error("옵션 계약 조회 조건 불일치");
  const params = new URLSearchParams({ limit: "50", offset: String(offset) });
  if (underlying) params.set("underlying", underlying);
  if (page.asOf) params.set("as_of", page.asOf);
  const response = await fetch(
    "/api/v1/dashboard/binance-options-expirations?" + params,
    {
      credentials: "same-origin",
      cache: "no-store",
      signal: page.signal,
    },
  );
  if (!response.ok) throw new Error("Binance 옵션 만기 조회 실패");
  const result = (await response.json()) as BinanceOptionsPage;
  if (
    !Array.isArray(result.data) ||
    result.meta?.source_id !== "binance_options" ||
    result.meta.offset !== offset ||
    result.meta.limit !== 50 ||
    !Number.isSafeInteger(result.meta.total) ||
    result.meta.total < 0 ||
    typeof result.meta.as_of !== "string" ||
    !Number.isFinite(Date.parse(result.meta.as_of)) ||
    result.data.length !==
      Math.min(50, Math.max(0, result.meta.total - offset)) ||
    (result.meta.total > 0 && !result.snapshot) ||
    (result.snapshot &&
      (!Number.isSafeInteger(result.snapshot.contract_count) ||
        result.snapshot.contract_count < result.meta.total ||
        !result.snapshot.snapshot_id ||
        !/^[a-f0-9]{64}$/.test(result.snapshot.content_hash) ||
        !/^[a-f0-9]{64}$/.test(result.snapshot.raw_sha256))) ||
    result.data.some(
      (row) => !row.symbol || (underlying && row.underlying !== underlying),
    ) ||
    new Set(result.data.map((row) => row.symbol)).size !== result.data.length ||
    (page.asOf !== undefined &&
      (result.meta.as_of !== page.asOf ||
        result.snapshot?.snapshot_id !== page.snapshotId ||
        result.snapshot?.content_hash !== page.contentHash ||
        result.meta.total !== page.total))
  )
    throw new Error("옵션 계약 불일치");
  return result;
}

export async function getAuthorizedSnapshot(): Promise<AuthorizedSnapshot> {
  const response = await fetch("/api/v1/dashboard/authorized/snapshot", {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) throw new Error("승인된 시장 데이터 조회 실패");
  const data = (await response.json()) as AuthorizedSnapshot;
  if (
    data.meta?.mode !== "market_read" ||
    data.meta.schema_version !== 1 ||
    !Array.isArray(data.data) ||
    !data.meta.versions ||
    typeof data.meta.versions !== "object" ||
    Array.isArray(data.meta.versions) ||
    Object.values(data.meta.versions).some(
      (version) => !Number.isSafeInteger(version) || version < 0,
    )
  )
    throw new Error("시장 데이터 계약 불일치");
  return data;
}

export async function getApprovedMarketSeries(
  seriesId: string,
  limit = 200,
): Promise<ApprovedMarketPage> {
  if (!/^[A-Za-z0-9_:.-]{1,128}$/.test(seriesId))
    throw new Error("잘못된 지표 ID");
  if (!Number.isInteger(limit) || limit < 1 || limit > 200)
    throw new Error("잘못된 조회 건수");
  const response = await fetch(
    "/api/v1/dashboard/authorized/market/" +
      encodeURIComponent(seriesId) +
      "?limit=" +
      limit,
    { credentials: "same-origin", cache: "no-store" },
  );
  if (!response.ok)
    throw new Error("해당 시계열의 제공 권한 또는 연결을 확인할 수 없습니다.");
  return (await response.json()) as ApprovedMarketPage;
}

type MarketMeta = ApprovedMarketPage["meta"];
export type HistoryQuality = NonNullable<MarketMeta["quality_filter"]>;
export const historyQualities = [
  "valid",
  "no_data",
  "no_update",
  "stale",
  "disconnected",
  "unknown",
  "session_closed",
  "manual_unverified",
  "manual_checked",
] as const satisfies readonly HistoryQuality[];

export type PagedMarketPage = ApprovedMarketPage & {
  meta: Required<
    Pick<
      MarketMeta,
      "next_cursor" | "range_start" | "range_end" | "quality_filter"
    >
  > & {
    snapshot_version: NonNullable<MarketMeta["snapshot_version"]>;
    time_basis: NonNullable<MarketMeta["time_basis"]>;
    scanned_count: NonNullable<MarketMeta["scanned_count"]>;
  };
};

export async function getPagedMarketSeries(
  seriesId: string,
  {
    rangeDays,
    quality,
    cursor,
    signal,
  }: {
    rangeDays?: number;
    quality?: HistoryQuality;
    cursor?: string | null;
    signal?: AbortSignal;
  } = {},
): Promise<PagedMarketPage> {
  if (!/^[A-Za-z0-9_:.-]{1,128}$/.test(seriesId))
    throw new Error("잘못된 지표 ID");
  if (
    rangeDays !== undefined &&
    (!Number.isInteger(rangeDays) || rangeDays < 1 || rangeDays > 3650)
  )
    throw new Error("잘못된 조회 기간");
  if (quality !== undefined && !historyQualities.includes(quality))
    throw new Error("잘못된 품질 조건");
  if (
    cursor != null &&
    (typeof cursor !== "string" || !cursor || cursor.length > 2048)
  )
    throw new Error("잘못된 페이지 커서");
  const params = new URLSearchParams({ limit: "200", paged: "true" });
  if (rangeDays !== undefined) params.set("range_days", String(rangeDays));
  if (quality !== undefined) params.set("quality", quality);
  if (cursor) params.set("cursor", cursor);
  const response = await fetch(
    "/api/v1/dashboard/authorized/market/" +
      encodeURIComponent(seriesId) +
      "?" +
      params,
    { credentials: "same-origin", cache: "no-store", signal },
  );
  if (!response.ok)
    throw new Error("해당 시계열의 제공 권한 또는 연결을 확인할 수 없습니다.");
  const page = (await response.json()) as PagedMarketPage;
  const meta = page?.meta;
  // The server owns the cutoff and range. Date.parse truncates sub-millisecond
  // precision, so tolerate at most one millisecond in the duration comparison.
  const rangeMatches =
    meta &&
    (rangeDays === undefined
      ? meta.range_start === null && meta.range_end === null
      : typeof meta.range_start === "string" &&
        typeof meta.range_end === "string" &&
        meta.range_end === meta.as_of &&
        Math.abs(
          Date.parse(meta.range_end) -
            Date.parse(meta.range_start) -
            rangeDays * 86_400_000,
        ) <= 1);
  if (
    !meta ||
    meta.series_id !== seriesId ||
    !Array.isArray(page.data) ||
    typeof meta.as_of !== "string" ||
    !Number.isFinite(Date.parse(meta.as_of)) ||
    (meta.next_cursor !== null &&
      (typeof meta.next_cursor !== "string" ||
        !meta.next_cursor ||
        meta.next_cursor.length > 2048 ||
        meta.next_cursor === cursor)) ||
    typeof meta.snapshot_version !== "string" ||
    !/^(0|[1-9][0-9]*)$/.test(meta.snapshot_version) ||
    meta.snapshot_version.trim() !== meta.snapshot_version ||
    !rangeMatches ||
    meta.quality_filter !== (quality ?? null) ||
    !["source_event_at", "received_at", "session_date"].includes(
      meta.time_basis ?? "",
    ) ||
    !Number.isSafeInteger(meta.scanned_count) ||
    meta.scanned_count < page.data.length ||
    meta.scanned_count > 1000 ||
    page.data.length > 200 ||
    page.data.some(
      (row) =>
        !row ||
        typeof row.event_key !== "string" ||
        !row.event_key ||
        (quality !== undefined && row.quality !== quality),
    ) ||
    new Set(page.data.map((row) => row.event_key)).size !== page.data.length
  )
    throw new Error("시계열 페이지 계약 불일치");
  return page;
}

export async function hasAuthorizedSession(): Promise<boolean> {
  const response = await fetch("/api/v1/auth/session", {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (
    response.status === 401 ||
    response.status === 403 ||
    response.status === 503
  ) {
    return false;
  }
  if (!response.ok) return false;
  const payload: { meta?: { authenticated?: boolean } } = await response.json();
  return payload.meta?.authenticated === true;
}

export async function getOfficialEvents(
  source?: string,
  signal?: AbortSignal,
): Promise<OfficialEventsPage> {
  const params = new URLSearchParams({ limit: "30" });
  if (source) params.set("source_id", source);
  const response = await fetch("/api/v1/dashboard/official-events?" + params, {
    credentials: "same-origin",
    cache: "no-store",
    signal,
  });
  if (!response.ok)
    throw new Error("공식 데이터 권한 또는 연결을 확인할 수 없습니다.");
  return (await response.json()) as OfficialEventsPage;
}

export async function getHealth(): Promise<Health> {
  const response = await fetch("/api/v1/system/health", {
    credentials: "same-origin",
    cache: "no-store",
  });
  if (!response.ok) throw new Error("fixture API unavailable");
  return (await response.json()) as Health;
}

export async function getDashboardPage({
  category,
  cursor,
  signal,
}: {
  category?: string;
  cursor?: string | null;
  signal?: AbortSignal;
} = {}): Promise<DashboardPage> {
  const params = new URLSearchParams({ limit: "100" });
  if (category) params.set("category", category);
  if (cursor) params.set("cursor", cursor);
  const response = await fetch("/api/v1/dashboard/indicators?" + params, {
    credentials: "same-origin",
    cache: "no-store",
    signal,
  });
  if (!response.ok) throw new Error("대시보드 API에 연결할 수 없습니다.");
  return (await response.json()) as DashboardPage;
}
