import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { MarketCapture } from "./strategy-capture";
import { strategyRequest } from "./strategy-api";

vi.mock("./strategy-api", () => ({
  newId: () => "capture-1",
  strategyRequest: vi.fn(),
}));
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.mocked(strategyRequest).mockReset();
});

const response = {
  run_id: "run",
  request_id: "capture-1",
  status: "queued",
  refresh_requested: false,
  deadline_at: "2026-11-29T00:00:30Z",
  evaluation_seq: 0,
  reset_epoch: 0,
  dispatches: [],
  manifest: null,
};

test("read-only request is default, refresh requires confirmation, ID is retained", async () => {
  const call = vi.mocked(strategyRequest);
  call.mockResolvedValue(response);
  render(<MarketCapture runId="run" stopped={false} disabled={false} />);
  expect(call).not.toHaveBeenCalled();
  fireEvent.click(
    screen.getByText("시장 스냅샷 및 갱신 요청", { exact: true }),
  );
  fireEvent.click(screen.getByRole("button", { name: "읽기 전용 스냅샷" }));
  await screen.findByText(/스냅샷: queued/);
  expect(call).toHaveBeenLastCalledWith(
    "/dry-runs/run/market-captures/capture-1?refresh=false",
    "POST",
  );
  expect(screen.getByLabelText("스냅샷 요청 ID")).toHaveValue("capture-1");
  expect(
    screen.getByRole("button", { name: "승인된 갱신 요청" }),
  ).toBeDisabled();
  fireEvent.change(screen.getByLabelText("스냅샷 요청 ID"), {
    target: { value: "capture-2" },
  });
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  fireEvent.click(screen.getByRole("button", { name: "승인된 갱신 요청" }));
  expect(call).toHaveBeenCalledTimes(1);
  confirm.mockReturnValue(true);
  call.mockResolvedValueOnce({
    ...response,
    request_id: "capture-2",
    refresh_requested: true,
  });
  fireEvent.click(screen.getByRole("button", { name: "승인된 갱신 요청" }));
  await screen.findByText(/queued · 갱신 요청/);
  expect(call).toHaveBeenLastCalledWith(
    "/dry-runs/run/market-captures/capture-2?refresh=true",
    "POST",
  );
  call.mockRejectedValueOnce(Error("권한 철회"));
  fireEvent.click(screen.getByRole("button", { name: "스냅샷 상태 조회" }));
  await screen.findByRole("alert");
  expect(screen.queryByText(/스냅샷: queued/)).not.toBeInTheDocument();
});

test("a stopped run can read history but cannot submit another capture", async () => {
  render(<MarketCapture runId="run" stopped disabled={false} />);
  fireEvent.click(
    screen.getByText("시장 스냅샷 및 갱신 요청", { exact: true }),
  );
  expect(
    screen.getByRole("button", { name: "읽기 전용 스냅샷" }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "승인된 갱신 요청" }),
  ).toBeDisabled();
  fireEvent.change(screen.getByLabelText("스냅샷 요청 ID"), {
    target: { value: "capture-1" },
  });
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "스냅샷 상태 조회" }),
    ).toBeEnabled(),
  );
});

test("sequence append is explicit, generation followup is read-only, mismatched results purge", async () => {
  const call = vi.mocked(strategyRequest);
  const captured = {
    ...response,
    status: "captured",
    manifest: {
      complete: true,
      execution_allowed: false,
      as_of: "2026-11-29T00:00:00Z",
      snapshot_hash: "a".repeat(64),
      approval_hash: "b".repeat(64),
      points: [],
      unsupported: [],
    },
  };
  const result = {
    mode: "committed_condition_sequence",
    run_id: "run",
    request_id: "capture-1",
    ordinal: 1,
    reset_epoch: 0,
    as_of: captured.manifest.as_of,
    snapshot_hash: captured.manifest.snapshot_hash,
    approval_hash: captured.manifest.approval_hash,
    execution_allowed: false,
    source_quality_ok: true,
    result_hash: "c".repeat(64),
    nodes: {
      c: { raw: "TRUE", effective: "TRUE", hits: 1, reason: "evaluated" },
    },
    auto_refresh_requested: true,
    generation: {
      status: "queued",
      reason: null,
      trigger_nodes: ["c"],
      target_series: ["UST_5Y"],
      followup_request_id: "seq-refresh:" + "f".repeat(64),
    },
  };
  call.mockResolvedValueOnce(captured);
  render(<MarketCapture runId="run" stopped={false} disabled={false} />);
  fireEvent.click(
    screen.getByText("시장 스냅샷 및 갱신 요청", { exact: true }),
  );
  fireEvent.click(screen.getByRole("button", { name: "읽기 전용 스냅샷" }));
  await screen.findByText(/스냅샷: captured/);
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  fireEvent.click(
    screen.getByRole("button", { name: "조건 달성 시 1회 자동 갱신" }),
  );
  expect(call).toHaveBeenCalledTimes(1);
  confirm.mockReturnValue(true);
  call.mockResolvedValueOnce(captured).mockResolvedValueOnce(result);
  fireEvent.click(
    screen.getByRole("button", { name: "조건 달성 시 1회 자동 갱신" }),
  );
  await screen.findByText(/상태형 조건 평가 #1/);
  expect(call).toHaveBeenLastCalledWith(
    "/dry-runs/run/market-captures/capture-1/sequence?auto_refresh=true",
    "POST",
  );
  expect(screen.getByText(/갱신 generation: queued/)).toBeInTheDocument();
  expect(
    screen.getByRole("button", { name: "상태형 조건 평가 추가" }),
  ).toBeDisabled();
  call
    .mockResolvedValueOnce(captured)
    .mockResolvedValueOnce({ ...result, snapshot_hash: "bad" });
  fireEvent.click(
    screen.getByRole("button", { name: "상태형 평가 및 갱신 조회" }),
  );
  await screen.findByRole("alert");
  expect(screen.queryByText(/상태형 조건 평가 #1/)).not.toBeInTheDocument();
  call.mockResolvedValueOnce(captured).mockResolvedValueOnce(result);
  fireEvent.click(
    screen.getByRole("button", { name: "상태형 평가 및 갱신 조회" }),
  );
  await screen.findByText(/갱신 generation: queued/);
  fireEvent.click(screen.getByRole("button", { name: "후속 스냅샷 ID 선택" }));
  expect(screen.getByLabelText("스냅샷 요청 ID")).toHaveValue(
    result.generation.followup_request_id,
  );
  expect(
    screen.getByRole("button", { name: "읽기 전용 스냅샷" }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "조건 달성 시 1회 자동 갱신" }),
  ).toBeDisabled();
  expect(
    screen.getByRole("button", { name: "상태형 평가 및 갱신 조회" }),
  ).toBeEnabled();
});
