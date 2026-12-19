import type { EvaluationPage } from "./strategy-api";

export function checkedOrdinaryHistoryPage(
  page: EvaluationPage,
  runId: string,
  after = 0,
): EvaluationPage {
  const unavailable = "실행 이력 확인 불가";
  if (!Array.isArray(page?.data) || page.data.length > 20)
    throw Error(unavailable);

  let last = after;
  for (const row of page.data) {
    const ordinal = row?.state?.evaluation_seq;
    if (
      row?.state?.run_id !== runId ||
      typeof ordinal !== "number" ||
      !Number.isSafeInteger(ordinal) ||
      ordinal <= last
    )
      throw Error(unavailable);
    last = ordinal;
  }

  const cursor = page.next_cursor;
  if (
    cursor !== null &&
    (page.data.length !== 20 ||
      !Number.isSafeInteger(cursor) ||
      cursor !== last)
  )
    throw Error(unavailable);
  return page;
}

// Only the most recently chosen history source may supply a page or its cursor.
export function createOrdinaryHistoryReads() {
  let request = 0;
  let cursor: number | null = null;
  let pendingNext: number | null = null;

  return {
    begin(after?: number) {
      if (after !== undefined && (cursor !== after || pendingNext !== null))
        return null;
      const id = ++request;
      pendingNext = after === undefined ? null : id;
      return id;
    },
    current(id: number) {
      return request === id;
    },
    accept(id: number, next: number | null) {
      if (request !== id) return false;
      cursor = next;
      return true;
    },
    finish(id: number) {
      if (pendingNext !== id) return false;
      pendingNext = null;
      return true;
    },
    invalidate() {
      request++;
      cursor = null;
      pendingNext = null;
    },
  };
}
