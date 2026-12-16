import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { useState } from "react";
import { NodeSettings, configIssue } from "./strategy-node-settings";
import type { GraphNode } from "./strategy-api";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function Harness({
  node,
  onApply,
}: {
  node: Pick<GraphNode, "node_id" | "node_type"> & { config: unknown };
  onApply: (value: unknown) => void;
}) {
  const [value, setValue] = useState(JSON.stringify(node.config));
  return (
    <NodeSettings
      kind={node.node_type}
      value={value}
      onChange={setValue}
      onApply={onApply}
    />
  );
}

test("indicator uses exact decimal text and removes inactive conditional parameters", () => {
  const apply = vi.fn();
  render(
    <Harness
      node={{
        node_id: "a",
        node_type: "indicator",
        config: {
          series_id: "fixture-signal",
          unit: "index",
          threshold: "10",
          operator: "BETWEEN",
          upper: "20",
          trigger: "reverse_up",
          reversal: "2",
        },
      }}
      onApply={apply}
    />,
  );
  fireEvent.change(screen.getByLabelText("임계값"), {
    target: { value: "0.12345678901234567890123456789" },
  });
  fireEvent.change(screen.getByLabelText("비교 연산"), {
    target: { value: "GTE" },
  });
  fireEvent.change(screen.getByLabelText("평가 방식"), {
    target: { value: "level" },
  });
  expect(screen.queryByLabelText("상한값")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("반전 폭")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "설정 적용" }));
  expect(apply).toHaveBeenCalledWith({
    series_id: "fixture-signal",
    unit: "index",
    threshold: "0.12345678901234567890123456789",
    operator: "GTE",
    trigger: "level",
  });
});

test("latch validates strict bounds and explicit reset-only expiry", () => {
  const apply = vi.fn();
  render(
    <Harness
      node={{
        node_id: "l",
        node_type: "latch",
        config: { hits: 2, expires_seconds: 60 },
      }}
      onApply={apply}
    />,
  );
  fireEvent.change(screen.getByLabelText("필요 달성 횟수"), {
    target: { value: "101" },
  });
  expect(screen.getByRole("button", { name: "설정 적용" })).toBeDisabled();
  expect(screen.getByRole("alert")).toHaveTextContent("필요 달성 횟수");
  fireEvent.change(screen.getByLabelText("필요 달성 횟수"), {
    target: { value: "3" },
  });
  fireEvent.change(screen.getByLabelText("유효 기한 (초, 비우면 리셋까지)"), {
    target: { value: "" },
  });
  fireEvent.click(screen.getByRole("button", { name: "설정 적용" }));
  expect(apply).toHaveBeenCalledWith({ hits: 3, expires_seconds: null });
});

test("latch accepts one explicit UTC or business session deadline and rejects ambiguous forms", () => {
  expect(
    configIssue("latch", '{"hits":1,"expires_at":"2026-11-27T18:00:00Z"}'),
  ).toBeNull();
  expect(
    configIssue("latch", '{"expires_at":"2026-11-27T18:00:00"}'),
  ).toBeTruthy();
  expect(
    configIssue("latch", '{"expires_at":"2026-02-30T18:00:00Z"}'),
  ).toBeTruthy();
  expect(configIssue("latch", '{"expires_business_days":2}')).toBeNull();
  expect(configIssue("latch", '{"expires_business_days":251}')).toBeTruthy();
  expect(
    configIssue("latch", '{"expires_business_days":2,"expires_seconds":1}'),
  ).toBeTruthy();
  const apply = vi.fn();
  render(
    <Harness
      node={{ node_id: "l", node_type: "latch", config: { hits: 1 } }}
      onApply={apply}
    />,
  );
  fireEvent.change(screen.getByLabelText("유효 기한 (영업일)"), {
    target: { value: "2" },
  });
  fireEvent.click(screen.getByRole("button", { name: "설정 적용" }));
  expect(apply).toHaveBeenCalledWith({ hits: 1, expires_business_days: 2 });
  fireEvent.change(screen.getByLabelText("절대 만료 시각 (UTC/오프셋)"), {
    target: { value: "2026-11-27T18:00:00Z" },
  });
  expect(screen.getByRole("button", { name: "설정 적용" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("유효 기한 (영업일)"), {
    target: { value: "" },
  });
  fireEvent.click(screen.getByRole("button", { name: "설정 적용" }));
  expect(apply).toHaveBeenLastCalledWith({
    hits: 1,
    expires_business_days: null,
    expires_at: "2026-11-27T18:00:00Z",
  });
});

test("rejects malformed raw JSON, wrong integer types and missing explicit bounds", () => {
  expect(configIssue("wait", "null")).toBeTruthy();
  expect(configIssue("wait", '{"seconds":"5"}')).toBeTruthy();
  expect(configIssue("wait", '{"seconds":5}')).toBeNull();
  expect(
    configIssue(
      "indicator",
      '{"series_id":"a","unit":"index","threshold":"1","operator":"BETWEEN"}',
    ),
  ).toBeTruthy();
  expect(
    configIssue(
      "workflow_condition",
      '{"workflow_id":"a","workflow_version":1,"approval_hash":"bad"}',
    ),
  ).toBeTruthy();
});

test("advanced JSON remains editable and invalid JSON cannot be applied", () => {
  const apply = vi.fn();
  render(
    <Harness
      node={{ node_id: "w", node_type: "wait", config: { seconds: 5 } }}
      onApply={apply}
    />,
  );
  fireEvent.change(screen.getByLabelText("노드 설정 JSON"), {
    target: { value: "{" },
  });
  expect(screen.getByRole("button", { name: "설정 적용" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("노드 설정 JSON"), {
    target: { value: '{"seconds":8}' },
  });
  expect(screen.getByLabelText("대기 시간 (초)")).toHaveValue(8);
  fireEvent.click(screen.getByRole("button", { name: "설정 적용" }));
  expect(apply).toHaveBeenCalledWith({ seconds: 8 });
});

test("advanced JSON enforces the same exact comparison and node contract", () => {
  const base = {
    series_id: "s",
    unit: "index",
    threshold: "1.00000000000000000001",
  };
  const issue = (config: object) =>
    configIssue("indicator", JSON.stringify({ ...base, ...config }));
  expect(
    issue({ operator: "BETWEEN", upper: "1.00000000000000000000" }),
  ).toBeTruthy();
  expect(
    issue({ operator: "BETWEEN", upper: "1.00000000000000000002" }),
  ).toBeNull();
  expect(issue({ trigger: "reverse_up", reversal: "0.0" })).toBeTruthy();
  expect(
    issue({ trigger: "reverse_up", reversal: "0.00000000000000000001" }),
  ).toBeNull();
  expect(issue({ satisfaction_policy: "LATCHED" })).toBeTruthy();
  expect(configIssue("stop", '{"extra":true}')).toBeTruthy();
  expect(
    configIssue(
      "intent",
      '{"instrument_id":"a","price_series_id":"b","side":"BUY","quantity":"1000000000.0000000001"}',
    ),
  ).toBeTruthy();
});

test("group benchmark identity and nested unknown fields are rejected", () => {
  const pin = {
    group_id: "g",
    group_version: 1,
    group_checksum: "a".repeat(64),
    policy_checksum: "b".repeat(64),
  };
  const config = {
    ...pin,
    metric: "GROUP_AVG_RETURN",
    threshold: "1",
    benchmark: pin,
  };
  expect(configIssue("group_comparison", JSON.stringify(config))).toBeTruthy();
  expect(
    configIssue(
      "group_comparison",
      JSON.stringify({ ...config, benchmark: { ...pin, group_version: 2 } }),
    ),
  ).toBeNull();
  expect(
    configIssue(
      "group_comparison",
      JSON.stringify({
        ...config,
        benchmark: { ...pin, group_version: 2, extra: true },
      }),
    ),
  ).toBeTruthy();
  expect(
    configIssue(
      "group_member_condition",
      JSON.stringify({
        ...pin,
        threshold: "1",
        percentage: "100.000000000000000001",
      }),
    ),
  ).toBeTruthy();
});

test("saved group lookup pins the selected version without reusing a different policy", async () => {
  const fetcher = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({
      data: [
        {
          data: { group_id: "new-group", version: 3, name: "Saved group" },
          checksum: "c".repeat(64),
        },
      ],
      next_cursor: null,
    }),
  });
  vi.stubGlobal("fetch", fetcher);
  const apply = vi.fn();
  render(
    <Harness
      node={{
        node_id: "g",
        node_type: "group_condition",
        config: {
          group_id: "old",
          group_version: 1,
          group_checksum: "a".repeat(64),
          policy_checksum: "b".repeat(64),
          metric: "GROUP_AVG_RETURN",
          threshold: "1",
        },
      }}
      onApply={apply}
    />,
  );
  fireEvent.click(screen.getByText("그룹 선택", { exact: true }));
  fireEvent.change(screen.getByLabelText("그룹 검색"), {
    target: { value: "Saved" },
  });
  fireEvent.click(screen.getByRole("button", { name: "그룹 목록 조회" }));
  const choice = await screen.findByRole("button", {
    name: "Saved group v3 (new-group) 선택",
  });
  expect(fetcher).toHaveBeenCalledWith(
    "/api/v1/strategy/groups?search=Saved&after=",
    expect.objectContaining({ method: "GET" }),
  );
  expect(screen.getByLabelText("그룹 ID")).toHaveValue("old");
  fireEvent.click(choice);
  expect(screen.getByLabelText("그룹 버전")).toHaveValue(3);
  expect(screen.getByLabelText("그룹 체크섬")).toHaveValue("c".repeat(64));
  expect(screen.getByLabelText("그룹 정책 체크섬")).toHaveValue("");
  expect(screen.getByRole("button", { name: "설정 적용" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("그룹 정책 체크섬"), {
    target: { value: "d".repeat(64) },
  });
  fireEvent.click(screen.getByRole("button", { name: "설정 적용" }));
  expect(apply).toHaveBeenCalledWith(
    expect.objectContaining({
      group_id: "new-group",
      group_version: 3,
      group_checksum: "c".repeat(64),
      policy_checksum: "d".repeat(64),
    }),
  );
});

test("exact workflow version lookup never silently accepts a different registry key", async () => {
  const fetcher = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({
      data: {
        workflow_id: "child",
        workflow_version: 8,
        name: "Wrong version",
      },
      approval_hash: "c".repeat(64),
    }),
  });
  vi.stubGlobal("fetch", fetcher);
  render(
    <Harness
      node={{
        node_id: "r",
        node_type: "workflow_condition",
        config: {
          workflow_id: "child",
          workflow_version: 7,
          approval_hash: "a".repeat(64),
        },
      }}
      onApply={vi.fn()}
    />,
  );
  fireEvent.click(screen.getByText("참조 Workflow 선택", { exact: true }));
  fireEvent.click(
    screen.getByRole("button", { name: "참조 Workflow 고정 버전 조회" }),
  );
  await screen.findByText("요청한 고정 버전을 확인할 수 없습니다.");
  expect(fetcher).toHaveBeenCalledWith(
    "/api/v1/strategy/workflows/child?version=7",
    expect.objectContaining({ method: "GET" }),
  );
  expect(screen.getByLabelText("고정 Workflow 버전")).toHaveValue(7);
  expect(screen.getByLabelText("고정 승인 해시")).toHaveValue("a".repeat(64));
});
