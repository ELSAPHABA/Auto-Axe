import { expect, test } from "vitest";
import type { GroupRecord, StockGroup, GroupSnapshot } from "./strategy-api";
import {
  groupIssue,
  moveGroupMember,
  aggregateInput,
  assertAggregateResult,
} from "./strategy-group-editor";

const group: StockGroup = {
  schema_version: 1,
  group_id: "group",
  version: 2,
  name: "Group",
  description: "",
  tags: ["tag"],
  weighting_method: "fixed",
  members: [
    {
      instrument_id: "XNAS:NVDA:equity",
      exchange: "XNAS",
      currency: "USD",
      instrument_type: "equity",
      weight: "1",
    },
    {
      instrument_id: "ARCX:QLD:etf",
      exchange: "ARCX",
      currency: "USD",
      instrument_type: "etf",
      weight: "2",
    },
  ],
};
const record: GroupRecord = { data: group, checksum: "a".repeat(64) };
test("group contract catches invalid/duplicate members, tags and exact weight bounds", () => {
  expect(groupIssue(group)).toBeNull();
  expect(groupIssue({ ...group, members: [] })).toBeTruthy();
  expect(
    groupIssue({ ...group, members: [group.members[0], group.members[0]] }),
  ).toBeTruthy();
  expect(groupIssue({ ...group, tags: ["tag", "tag"] })).toBeTruthy();
  expect(
    groupIssue({
      ...group,
      members: group.members.map((m) => ({ ...m, weight: "0" })),
    }),
  ).toBeTruthy();
  expect(
    groupIssue({
      ...group,
      members: [{ ...group.members[0]!, weight: "1000000000000.0000000001" }],
    }),
  ).toBeTruthy();
  expect(
    groupIssue({
      ...group,
      members: [{ ...group.members[0]!, instrument_type: "etf" }],
    }),
  ).toBeTruthy();
  expect(groupIssue({ ...group, weighting_method: "equal" })).toBeTruthy();
  expect(groupIssue({ ...group, weighting_method: "market_cap" })).toBeTruthy();
});
test("reordering preserves immutable member objects and source group", () => {
  const reordered = moveGroupMember(group, 1, -1);
  expect(reordered.members).toEqual([group.members[1], group.members[0]]);
  expect(group.members[0]?.instrument_id).toBe("XNAS:NVDA:equity");
  expect(moveGroupMember(group, 0, -1)).toBe(group);
});
const input = {
  version: 2,
  policy: {
    as_of: "2026-11-27T15:00:00.123456Z",
    reference_at: "2026-11-27T14:00:00Z",
    session_id: "fixture",
  },
  samples: [],
};
const result = {
  group_id: "group",
  version: 2,
  group_checksum: record.checksum,
  policy_checksum: "b".repeat(64),
  policy: {
    ...input.policy,
    adjustment: "unadjusted",
    max_age_seconds: 60,
    max_skew_seconds: 5,
    partial: false,
    min_count: 1,
    min_coverage: "100",
    min_weight_coverage: "100",
    epsilon: "0",
    threshold: "0",
    threshold_operator: "GTE",
  },
  quality: "UNKNOWN",
  reason: "missing",
  valid_count: 0,
  total_count: 2,
  coverage: "0",
  weight_coverage: "0",
  excluded: {},
  input_refs: {},
  returns: {},
  metrics: { GROUP_AVG_RETURN: null },
} as GroupSnapshot;
test("aggregate requests and response are bound to the explicitly saved group/version and policy", () => {
  const request = aggregateInput(record, JSON.stringify(input));
  expect(request).toEqual(input);
  expect(() =>
    aggregateInput(record, JSON.stringify({ ...input, version: 1 })),
  ).toThrow();
  expect(() => aggregateInput(record, "[]")).toThrow();
  expect(() => assertAggregateResult(record, request, result)).not.toThrow();
  expect(() =>
    assertAggregateResult(record, request, { ...result, version: 1 }),
  ).toThrow();
  expect(() =>
    assertAggregateResult(record, request, {
      ...result,
      group_checksum: "wrong",
    }),
  ).toThrow();
  expect(() =>
    assertAggregateResult(record, request, {
      ...result,
      policy: { ...result.policy, as_of: "2026-11-27T15:00:00.123457Z" },
    }),
  ).toThrow();
  expect(() =>
    assertAggregateResult(record, request, {
      ...result,
      policy: { ...result.policy, max_age_seconds: 120 },
    }),
  ).toThrow();
  expect(() =>
    assertAggregateResult(record, request, { ...result, valid_count: 3 }),
  ).toThrow();
});
