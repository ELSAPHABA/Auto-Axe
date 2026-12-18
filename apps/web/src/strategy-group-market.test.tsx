import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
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

test("intraday table uses the saved roster and fails closed for conflicting or incomplete rows", async () => {
  const call = vi.mocked(strategyRequest);
  const [original] = group.data.members;
  if (!original) throw Error("missing fixture member");
  const ids = [
    original.instrument_id,
    "ARCX:QLD:etf",
    "XNAS:XXX:equity",
  ] as const;
  const saved = {
    ...group,
    data: {
      ...group.data,
      weighting_method: "fixed" as const,
      members: ids.map((instrument_id, i) => ({
        ...original,
        instrument_id,
        weight: String(i),
      })),
    },
  };
  render(<IntradayGroupMarketPreview group={saved} disabled={false} />);
  const reference = "2026-11-25T15:55:00Z";
  fireEvent.change(screen.getByLabelText("장중 기준 시각 (ISO 8601)"), {
    target: { value: reference },
  });
  const pair = {
    baseline_price: "100",
    current_price: "100",
    return_pct: "0",
    baseline: {
      observation_id: "baseline",
      revision: 1,
      source_event_at: reference,
      available_at: reference,
    },
    current: {
      observation_id: "current",
      revision: 2,
      source_event_at: "2026-11-25T15:59:58Z",
      available_at: "2026-11-25T15:59:59Z",
    },
  };
  call.mockResolvedValueOnce({
    mode: "committed_intraday_group_preview",
    execution_allowed: false,
    price_basis: "unadjusted",
    group_id: group.data.group_id,
    version: group.data.version,
    group_checksum: group.checksum,
    reference_at: reference,
    as_of: "2026-11-25T16:00:00Z",
    quality: "UNKNOWN",
    valid_count: 1,
    total_count: 3,
    weight_coverage: "0",
    metrics: { GROUP_AVG_RETURN: null },
    snapshot_hash: "a".repeat(64),
    excluded: { [ids[1]]: "source_permission_denied" },
    pairs: {
      [ids[0]]: pair,
      [ids[1]]: { ...pair, current_price: "777" },
      [ids[2]]: { ...pair, current: undefined, current_price: "888" },
      unpinned: { ...pair, current_price: "999" },
    },
  });
  fireEvent.click(screen.getByRole("button", { name: "확정 장중 가격 조회" }));
  const table = within(
    await screen.findByRole("table", { name: "장중 구성종목별 품질" }),
  );
  expect(table.getAllByRole("rowheader").map((row) => row.textContent)).toEqual(
    ids,
  );
  const cells = (id: string) =>
    within(
      table.getByRole("rowheader", { name: id }).closest("tr")!,
    ).getAllByRole("cell");
  expect(cells(ids[0])[0]).toHaveTextContent(/^0$/); // A configured zero weight is not missing.
  expect(cells(ids[0])[1]).toHaveTextContent(/^유효$/);
  expect(cells(ids[0])[4]).toHaveTextContent(/^0%$/); // A genuine flat return is not missing.
  expect(cells(ids[1])[1]).toHaveTextContent("제외 · source_permission_denied");
  expect(cells(ids[2])[1]).toHaveTextContent(/^UNKNOWN$/);
  for (const id of ids.slice(1))
    expect(
      cells(id)
        .slice(2)
        .map((cell) => cell.textContent),
    ).toEqual(["UNKNOWN", "UNKNOWN", "UNKNOWN"]);
  expect(screen.queryByText(/777 USD|888 USD|999 USD/)).not.toBeInTheDocument();
});
