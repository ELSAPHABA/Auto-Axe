import { getDashboardPage, type IndicatorView } from "./api";

export type CatalogOrder = "registry" | "name-asc" | "name-desc";
const MAX_CATALOG_PAGES = 20;
const labelOrder = new Intl.Collator("ko", {
  sensitivity: "base",
  numeric: true,
});

// The catalog endpoint contains definitions/fixture markers, not protected
// historical observations. Finish paging before applying global UI filters.
export async function getCompleteIndicatorCatalog(
  category?: string,
  signal?: AbortSignal,
): Promise<IndicatorView[]> {
  const rows: IndicatorView[] = [];
  const seenIds = new Set<string>();
  const seenCursors = new Set<string>();
  let cursor: string | null = null;
  for (let i = 0; i < MAX_CATALOG_PAGES; i++) {
    signal?.throwIfAborted();
    const page = await getDashboardPage({ category, cursor, signal });
    signal?.throwIfAborted();
    if (
      page.meta?.environment !== "fixture" ||
      page.meta.schema_version !== 1 ||
      page.meta.live_enabled !== false ||
      page.meta.external_mcp_enabled !== false ||
      !Array.isArray(page.data) ||
      page.data.length > 100 ||
      (cursor !== null && page.data.length === 0)
    ) {
      throw new Error("지표 목록 계약 불일치");
    }
    for (const row of page.data) {
      if (
        !row ||
        typeof row.indicator_id !== "string" ||
        !row.indicator_id ||
        ![
          row.label,
          row.category,
          row.source_id,
          row.unit,
          row.cadence,
          row.source_note,
        ].every((value) => typeof value === "string") ||
        (category && row.category !== category) ||
        seenIds.has(row.indicator_id) ||
        row.source_event_at !== null ||
        row.observed_at !== null ||
        row.available_at !== null ||
        (row.source_id === "fixture"
          ? row.quality !== "synthetic_fixture" ||
            row.permission !== "fixture_only" ||
            typeof row.value !== "string"
          : row.quality !== "permission_required" ||
            row.permission !== "unverified" ||
            row.value !== null)
      ) {
        throw new Error("지표 목록 중복 또는 범위 불일치");
      }
      seenIds.add(row.indicator_id);
      rows.push(row);
    }
    const next = page.meta.next_cursor;
    if (next === null) return rows;
    if (
      typeof next !== "string" ||
      next !== page.data.at(-1)?.indicator_id ||
      seenCursors.has(next)
    ) {
      throw new Error("지표 목록 페이지 불일치");
    }
    seenCursors.add(next);
    cursor = next;
  }
  throw new Error("지표 목록 조회 한도 초과");
}

const normalize = (value: string) => value.normalize("NFKC").toLowerCase();

export function filterIndicatorCatalog(
  rows: readonly IndicatorView[],
  search: string,
  order: CatalogOrder,
  favoritesOnly: boolean,
  favorites: readonly string[],
): IndicatorView[] {
  const terms = normalize(search.trim()).split(/\s+/).filter(Boolean);
  const ids = new Set(favorites);
  const filtered = rows.filter((row) => {
    if (favoritesOnly && !ids.has(row.indicator_id)) return false;
    const metadata = normalize(
      [row.label, row.indicator_id, row.source_id, row.unit].join(" "),
    );
    return terms.every((term) => metadata.includes(term));
  });
  if (order !== "registry") {
    filtered.sort((a, b) => {
      const comparison = labelOrder.compare(a.label, b.label);
      return (
        (order === "name-asc" ? comparison : -comparison) ||
        (a.indicator_id < b.indicator_id
          ? -1
          : a.indicator_id > b.indicator_id
            ? 1
            : 0)
      );
    });
  }
  return filtered;
}
