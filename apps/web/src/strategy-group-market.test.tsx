import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { GroupMarketPreview } from "./strategy-group-market";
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
