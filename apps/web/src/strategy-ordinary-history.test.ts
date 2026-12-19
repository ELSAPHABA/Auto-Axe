import { expect, test } from "vitest";
import type { EvaluationPage, EvaluationResult } from "./strategy-api";
import {
  checkedOrdinaryHistoryPage,
  createOrdinaryHistoryReads,
} from "./strategy-ordinary-history";

function row(evaluation_seq: number, run_id = "run"): EvaluationResult {
  return { state: { evaluation_seq, run_id } } as EvaluationResult;
}

function page(ordinals: number[], next_cursor: number | null): EvaluationPage {
  return { data: ordinals.map((ordinal) => row(ordinal)), next_cursor };
}

const fullPage = Array.from({ length: 20 }, (_, index) => index + 1);

test("bare and exclusive ordinary history pages accept current run only and empty terminal pages", () => {
  const first = page(
    Array.from({ length: 20 }, (_, index) => index + 1),
    20,
  );
  expect(checkedOrdinaryHistoryPage(first, "run")).toBe(first);
  const next = page([21], null);
  expect(checkedOrdinaryHistoryPage(next, "run", 20)).toBe(next);
  const empty = page([], null);
  expect(checkedOrdinaryHistoryPage(empty, "run", 21)).toBe(empty);
});

test.each([
  page([1, 1], null),
  page([2, 1], null),
  page(fullPage, 1),
  page([1, 2], 2),
  page(fullPage, 2.5),
  page(fullPage, Number.NaN),
  page([0], null),
  page([1.25], null),
  page([Number.MAX_SAFE_INTEGER + 1], null),
  page([], 20),
  page(
    Array.from({ length: 21 }, (_, index) => index + 1),
    21,
  ),
  { data: [row(1, "other")], next_cursor: null },
  { data: fullPage.map((seq) => row(seq)), next_cursor: undefined },
])(
  "malformed, foreign or unbounded pages cannot become a paging source",
  (candidate) => {
    expect(() =>
      checkedOrdinaryHistoryPage(candidate as EvaluationPage, "run"),
    ).toThrow("실행 이력 확인 불가");
  },
);

test("a continuation rejects the cursor row itself rather than merging or duplicating", () => {
  expect(() =>
    checkedOrdinaryHistoryPage(page([20, 21], null), "run", 20),
  ).toThrow("실행 이력 확인 불가");
});

test("a newer explicit first supersedes a delayed next and retains its own next lock", () => {
  const reads = createOrdinaryHistoryReads();
  const first = reads.begin()!;
  expect(reads.accept(first, 20)).toBe(true);
  const oldNext = reads.begin(20)!;
  expect(reads.current(oldNext)).toBe(true);

  const freshFirst = reads.begin()!;
  expect(reads.current(oldNext)).toBe(false);
  expect(reads.accept(oldNext, null)).toBe(false);
  expect(reads.accept(freshFirst, 20)).toBe(true);

  const freshNext = reads.begin(20)!;
  expect(reads.finish(oldNext)).toBe(false);
  expect(reads.begin(20)).toBeNull();
  expect(reads.current(freshNext)).toBe(true);
  expect(reads.accept(freshNext, null)).toBe(true);
  expect(reads.finish(freshNext)).toBe(true);
  expect(reads.begin(20)).toBeNull();
});

test("a failed current read can retry, but replacing local history retires its cursor and responses", () => {
  const reads = createOrdinaryHistoryReads();
  expect(reads.begin(20)).toBeNull();
  expect(reads.accept(reads.begin()!, 20)).toBe(true);
  const failed = reads.begin(20)!;
  expect(reads.current(failed)).toBe(true);
  expect(reads.finish(failed)).toBe(true);
  const retried = reads.begin(20)!;
  expect(retried).not.toBe(failed);
  expect(reads.begin(21)).toBeNull();

  reads.invalidate();
  expect(reads.current(retried)).toBe(false);
  expect(reads.accept(retried, 21)).toBe(false);
  expect(reads.finish(retried)).toBe(false);
  expect(reads.begin(20)).toBeNull();
  expect(reads.begin(21)).toBeNull();
});
