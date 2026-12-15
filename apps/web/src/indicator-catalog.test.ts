import { afterEach, expect, test, vi } from "vitest";
import type { IndicatorView } from "./api";
import {
  filterIndicatorCatalog,
  getCompleteIndicatorCatalog,
} from "./indicator-catalog";

function row(id: string, label = id, category = "market"): IndicatorView {
  return {
    indicator_id: id,
    label,
    category,
    source_id: "test_source",
    unit: "USD",
    cadence: "1m",
    source_note: "",
    value: null,
    quality: "permission_required",
    source_event_at: null,
    observed_at: null,
    available_at: null,
    permission: "unverified",
  };
}

function page(data: IndicatorView[], next_cursor: string | null) {
  return {
    ok: true,
    json: async () => ({
      data,
      meta: {
        environment: "fixture",
        schema_version: 1,
        live_enabled: false,
        external_mcp_enabled: false,
        next_cursor,
      },
    }),
  };
}

afterEach(() => vi.unstubAllGlobals());

test("complete catalog reads every page using the existing bounded cursor and abort signal", async () => {
  const fetch = vi
    .fn()
    .mockResolvedValueOnce(page([row("A")], "A"))
    .mockResolvedValueOnce(page([row("B")], null));
  vi.stubGlobal("fetch", fetch);
  const signal = new AbortController().signal;
  expect(await getCompleteIndicatorCatalog("market", signal)).toEqual([
    row("A"),
    row("B"),
  ]);
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(fetch.mock.calls[1]![0]).toContain("category=market&cursor=A");
  expect(fetch.mock.calls[1]![1]).toMatchObject({
    signal,
    cache: "no-store",
    credentials: "same-origin",
  });
});

test("a failed later page never produces an apparently complete partial result", async () => {
  vi.stubGlobal(
    "fetch",
    vi
      .fn()
      .mockResolvedValueOnce(page([row("A")], "A"))
      .mockResolvedValueOnce({ ok: false }),
  );
  await expect(getCompleteIndicatorCatalog()).rejects.toThrow();
});

test("aborted catalog traversal cannot start another page or return a partial result", async () => {
  const controller = new AbortController();
  const fetch = vi.fn(async () => {
    controller.abort();
    return page([row("A")], "A");
  });
  vi.stubGlobal("fetch", fetch);
  await expect(
    getCompleteIndicatorCatalog(undefined, controller.signal),
  ).rejects.toThrow();
  expect(fetch).toHaveBeenCalledTimes(1);
});

test.each([
  [page([row("A")], "A"), page([row("A")], null)],
  [page([row("A")], "A"), page([row("B")], "A")],
  [page([], "A"), page([], null)],
  [page([row("A", "A", "rates")], null), page([], null)],
  [page([row("A")], "A"), page([], null)],
  [page([row("A")], undefined as unknown as null), page([], null)],
  [page([{ ...row("A"), value: "123.45" }], null), page([], null)],
])(
  "rejects duplicate, invalid cursor or out-of-scope pages",
  async (first, second) => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValueOnce(first).mockResolvedValueOnce(second),
    );
    await expect(getCompleteIndicatorCatalog("market")).rejects.toThrow();
  },
);

test("complete catalog fails closed at its page budget", async () => {
  let count = 0;
  const fetch = vi.fn(async () => {
    const id = String(++count);
    return page([row(id)], id);
  });
  vi.stubGlobal("fetch", fetch);
  await expect(getCompleteIndicatorCatalog()).rejects.toThrow(
    "지표 목록 조회 한도 초과",
  );
  expect(fetch).toHaveBeenCalledTimes(20);
});

test("search combines normalized terms, stable name order and local favorites without changing source metadata", () => {
  const rows = [row("B", "Index 2"), row("A", "Index 2"), row("C", "Index 10")];
  expect(
    filterIndicatorCatalog(rows, "ＩＮＤＥＸ usd", "name-asc", false, []),
  ).toEqual([rows[1], rows[0], rows[2]]);
  expect(
    filterIndicatorCatalog(rows, "test_source", "name-desc", true, ["B", "C"]),
  ).toEqual([rows[2], rows[0]]);
  expect(
    filterIndicatorCatalog(rows, "unmatched", "registry", false, []),
  ).toEqual([]);
  expect(rows.map((entry) => entry.indicator_id)).toEqual(["B", "A", "C"]);
});
