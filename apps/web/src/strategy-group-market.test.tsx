import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import {
  GroupMarketPreview,
  IntradayGroupMarketPreview,
} from "./strategy-group-market";
import { strategyRequest, type GroupRecord } from "./strategy-api";

vi.mock("./strategy-api", () => ({ strategyRequest: vi.fn() }));
afterEach(() => {
  cleanup();
  vi.mocked(strategyRequest).mockReset();
});

const group: GroupRecord = {
  checksum: "b".repeat(64),
  data: {
    schema_version: 1,
    group_id: "daily",
    version: 1,
    name: "Daily",
    description: "",
    tags: [],
    weighting_method: "equal",
    members: [
      {
        instrument_id: "XNAS:NVDA:equity",
        exchange: "XNAS",
        instrument_type: "equity",
        currency: "USD",
        weight: "1",
      },
    ],
  },
};
test("daily comparison is explicit, version bound, and clears stale results on error", async () => {
  const call = vi.mocked(strategyRequest);
  render(<GroupMarketPreview group={group} disabled={false} />);
  expect(call).not.toHaveBeenCalled();
  expect(screen.getByRole("button", { name: "확정 일봉 조회" })).toBeDisabled();
  fireEvent.change(screen.getByLabelText("기준 거래일"), {
    target: { value: "2026-11-24" },
  });
  fireEvent.change(screen.getByLabelText("비교 거래일"), {
    target: { value: "2026-11-25" },
  });
  const report = {
    mode: "committed_daily_group_preview",
    execution_allowed: false,
    group_id: "daily",
    version: 1,
    group_checksum: group.checksum,
    current_session: "2026-11-25",
    baseline_session: "2026-11-24",
    quality: "UNKNOWN",
    valid_count: 0,
    total_count: 1,
    as_of: "2026-11-29T00:00:00Z",
    snapshot_hash: "a".repeat(64),
    metrics: { GROUP_AVG_RETURN: null },
    pairs: {},
    excluded: { "XNAS:NVDA:equity": "source_permission_denied" },
  };
  call.mockResolvedValueOnce(report);
  fireEvent.click(screen.getByRole("button", { name: "확정 일봉 조회" }));
  await screen.findByText(/일봉 품질: UNKNOWN/);
  expect(call).toHaveBeenLastCalledWith(
    "/groups/daily/daily-market-preview?version=1&current_session=2026-11-25&baseline_session=2026-11-24",
  );
  expect(
    screen.getByText("source_permission_denied", { exact: false }),
  ).toBeInTheDocument();
  call.mockResolvedValueOnce({ ...report, group_checksum: "wrong" });
  fireEvent.click(screen.getByRole("button", { name: "확정 일봉 조회" }));
  await screen.findByRole("alert");
  expect(screen.queryByText(/일봉 품질:/)).not.toBeInTheDocument();
});

test("intraday comparison requires an explicit offset and rejects mismatched or denied results", async () => {
  const call = vi.mocked(strategyRequest);
  render(<IntradayGroupMarketPreview group={group} disabled={false} />);
  const button = screen.getByRole("button", { name: "확정 장중 가격 조회" });
  expect(call).not.toHaveBeenCalled();
  fireEvent.change(screen.getByLabelText("장중 기준 시각 (ISO 8601)"), {
    target: { value: "2026-11-25T15:55:00" },
  });
  expect(button).toBeDisabled();
  fireEvent.change(screen.getByLabelText("장중 기준 시각 (ISO 8601)"), {
    target: { value: "2026-11-25T15:55:00Z" },
  });
  const report = {
    mode: "committed_intraday_group_preview",
    execution_allowed: false,
    price_basis: "unadjusted",
    group_id: "daily",
    version: 1,
    group_checksum: group.checksum,
    reference_at: "2026-11-25T15:55:00Z",
    as_of: "2026-11-25T16:00:00Z",
    quality: "UNKNOWN",
    valid_count: 0,
    total_count: 1,
    weight_coverage: "0",
    excluded: { "XNAS:NVDA:equity": "source_permission_denied" },
    pairs: {},
    metrics: { GROUP_AVG_RETURN: null },
    snapshot_hash: "a".repeat(64),
  };
  call.mockResolvedValueOnce(report);
  fireEvent.click(button);
  await screen.findByText(/장중 품질: UNKNOWN/);
  expect(call).toHaveBeenLastCalledWith(
    "/groups/daily/intraday-market-preview?version=1&reference_at=2026-11-25T15%3A55%3A00Z",
  );
  expect(screen.getByText(/source_permission_denied/)).toBeInTheDocument();
  call.mockResolvedValueOnce({ ...report, execution_allowed: true });
  fireEvent.click(button);
  await screen.findByRole("alert");
  expect(screen.queryByText(/장중 품질:/)).not.toBeInTheDocument();
});
