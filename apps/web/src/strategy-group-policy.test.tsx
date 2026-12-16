import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { GroupPolicyEditor, policyIssue } from "./strategy-group-policy";

const frame = {
  version: 2,
  policy: {
    as_of: "2026-11-27T15:00:00Z",
    reference_at: "2026-11-27T14:00:00Z",
    session_id: "fixture",
  },
  samples: [{ observation_id: "original" }],
  previous: { policy: { max_age_seconds: 60 }, samples: [] },
};

test("structured policy fields preserve explicit root and historical frame boundaries", () => {
  const changed = vi.fn();
  render(<GroupPolicyEditor text={JSON.stringify(frame)} onChange={changed} />);
  expect(
    (screen.getByLabelText("최소 종목 coverage (%)") as HTMLInputElement).value,
  ).toBe("100");
  fireEvent.click(screen.getByLabelText("부분 집계 허용"));
  const next = JSON.parse(changed.mock.calls[0]![0] as string);
  expect(next.policy).toEqual({ ...frame.policy, partial: true });
  expect(next.previous).toEqual(frame.previous);
  expect(next.samples).toEqual(frame.samples);
  expect(next.version).toBe(2);
  fireEvent.change(screen.getByLabelText("최대 관측 나이 (초)"), {
    target: { value: "120" },
  });
  expect(
    JSON.parse(changed.mock.calls[1]![0] as string).policy.max_age_seconds,
  ).toBe(120);
});

test("policy validation uses exact decimal bounds and strict integer fields", () => {
  expect(policyIssue(frame.policy)).toBeNull();
  expect(
    policyIssue({ ...frame.policy, min_coverage: "100.00000000000000001" }),
  ).toBeTruthy();
  expect(
    policyIssue({ ...frame.policy, min_coverage: "99.99999999999999999" }),
  ).toBeNull();
  expect(policyIssue({ ...frame.policy, max_age_seconds: "60" })).toBeTruthy();
  expect(
    policyIssue({ ...frame.policy, max_skew_seconds: 86401 }),
  ).toBeTruthy();
  expect(policyIssue({ ...frame.policy, min_count: 0 })).toBeTruthy();
  expect(policyIssue({ ...frame.policy, epsilon: "-0.01" })).toBeTruthy();
  expect(policyIssue({ ...frame.policy, threshold: "-2.5" })).toBeNull();
  expect(
    policyIssue({ ...frame.policy, threshold_operator: "GT" }),
  ).toBeTruthy();
  expect(policyIssue({ ...frame.policy, partial: "false" })).toBeTruthy();
});
