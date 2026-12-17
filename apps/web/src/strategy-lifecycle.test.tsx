import "@testing-library/jest-dom/vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import {
  strategyRequest,
  StrategyError,
  type ReferenceView,
} from "./strategy-api";
import { retirementStatus, WorkflowReferences } from "./strategy-lifecycle";

vi.mock("./strategy-api", async (original) => ({
  ...(await original<typeof import("./strategy-api")>()),
  strategyRequest: vi.fn(),
}));
const call = vi.mocked(strategyRequest);
const id = "saved:root";
const latest = {
  version: 101,
  approval_hash: "a".repeat(64),
  latest: true,
  archived: false,
  blocked: false,
  created_at: "2026-12-17T00:00:00Z",
};
const available: ReferenceView = {
  retirement_blocked: false,
  truncated: true,
  versions: [latest],
  incoming: [],
  outgoing: [],
  draft_incoming: [],
};
const locked: ReferenceView = { ...available, retirement_blocked: true };
const refs = "/workflows/saved%3Aroot/references";
const removal = "/workflows/saved%3Aroot?expected_version=101";

afterEach(() => {
  cleanup();
  call.mockReset();
  vi.restoreAllMocks();
});

function props() {
  return {
    workflowId: id,
    version: latest.version,
    approvalHash: latest.approval_hash,
    disabled: false,
    onRetired: vi.fn(),
    onRetirementPending: vi.fn(),
  };
}
const get = () => screen.getByRole("button", { name: /^참조 및 버전 조회$/ });
const retire = () =>
  within(screen.getByRole("region", { name: "Workflow 보관" })).getByRole(
    "button",
    {
      name: /^보관$/,
    },
  );
const status = () => screen.getByRole("status");

async function refresh(value: unknown) {
  call.mockResolvedValueOnce(value);
  fireEvent.click(get());
  await act(async () => {});
}

test("only an exact latest pin with a complete advisory yields an unlocked status", () => {
  const check = (view: unknown) =>
    retirementStatus(view, latest.version, latest.approval_hash);
  expect(check(available)).toBe("clear");
  expect(check(locked)).toBe("locked");
  expect(
    check({ ...available, versions: [{ ...latest, archived: true }] }),
  ).toBe("retired");
  expect(check({ ...available, versions: [{ ...latest, version: 102 }] })).toBe(
    "stale",
  );
  expect(
    check({
      ...available,
      versions: [{ ...latest, approval_hash: "f".repeat(64) }],
    }),
  ).toBe("stale");
  for (const bad of [
    null,
    { ...available, retirement_blocked: "false" },
    { ...available, retirement_blocked: undefined },
    { ...available, versions: [] },
    { ...available, versions: [latest, latest] },
    { ...available, versions: [{ ...latest, latest: false }] },
    { ...available, versions: [{ ...latest, archived: undefined }] },
    {
      ...available,
      versions: [latest, { ...latest, version: 102, latest: false }],
    },
  ])
    expect(check(bad)).toBe("unknown");
});

test("the initial and pending states never enable whole retirement or issue automatic reads", async () => {
  render(<WorkflowReferences {...props()} />);
  expect(retire()).toBeDisabled();
  expect(call).not.toHaveBeenCalled();
  let finish!: (view: ReferenceView) => void;
  call.mockReturnValueOnce(
    new Promise<ReferenceView>((resolve) => {
      finish = resolve;
    }),
  );
  fireEvent.click(get());
  expect(status()).toHaveTextContent("처리 중");
  expect(retire()).toBeDisabled();
  expect(get()).toBeDisabled();
  await act(async () => finish(locked));
  expect(status()).toHaveTextContent("보관 잠금");
  expect(status()).not.toHaveTextContent("보관 잠금 없음");
  expect(retire()).toBeDisabled();
  expect(call).toHaveBeenCalledExactlyOnceWith(refs);
});

test("the older references response still lists versions but cannot authorize retirement", async () => {
  render(<WorkflowReferences {...props()} />);
  await refresh({ ...available, retirement_blocked: undefined });
  expect(screen.getByText(/v101 · LATEST/)).toBeInTheDocument();
  expect(retire()).toBeDisabled();
  expect(status()).toHaveTextContent("보관 가능 여부를 확인");
});

test("cancel sends no request; only an exact confirmed completion calls the editor callback", async () => {
  const p = props();
  render(<WorkflowReferences {...p} />);
  await refresh(available);
  expect(retire()).toBeEnabled();
  const confirm = vi
    .spyOn(window, "confirm")
    .mockReturnValueOnce(false)
    .mockReturnValueOnce(true);
  fireEvent.click(retire());
  expect(call).toHaveBeenCalledTimes(1);
  let finish!: (value: undefined) => void;
  call.mockReturnValueOnce(
    new Promise<undefined>((resolve) => {
      finish = resolve;
    }),
  );
  fireEvent.click(retire());
  expect(retire()).toBeDisabled();
  expect(p.onRetirementPending).toHaveBeenCalledExactlyOnceWith(true);
  await act(async () => finish(undefined));
  expect(confirm).toHaveBeenCalledTimes(2);
  expect(call.mock.calls).toEqual([[refs], [removal, "DELETE"]]);
  expect(p.onRetirementPending.mock.calls).toEqual([[true], [false]]);
  expect(p.onRetired).toHaveBeenCalledTimes(1);
});

test("a conflict performs one new reference read and never retries or displays success", async () => {
  const p = props();
  render(<WorkflowReferences {...p} />);
  await refresh(available);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  call
    .mockRejectedValueOnce(new StrategyError(409))
    .mockResolvedValueOnce(locked);
  fireEvent.click(retire());
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "보관하지 못했습니다",
  );
  expect(status()).toHaveTextContent("등록 초안");
  expect(retire()).toBeDisabled();
  expect(call.mock.calls).toEqual([[refs], [removal, "DELETE"], [refs]]);
  expect(p.onRetired).not.toHaveBeenCalled();
});

test("a denial or malformed completion discards old clearance but does not close the editor", async () => {
  const p = props();
  render(<WorkflowReferences {...p} />);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  for (const outcome of [
    new StrategyError(403),
    { detail: "unexpected body" },
  ]) {
    await refresh(available);
    expect(retire()).toBeEnabled();
    if (outcome instanceof Error) call.mockRejectedValueOnce(outcome);
    else call.mockResolvedValueOnce(outcome);
    fireEvent.click(retire());
    expect(await screen.findByRole("alert")).toHaveTextContent("다시 조회");
    expect(screen.queryByText("unexpected body")).toBeNull();
    expect(retire()).toBeDisabled();
    expect(p.onRetired).not.toHaveBeenCalled();
  }
  expect(call.mock.calls).toEqual([
    [refs],
    [removal, "DELETE"],
    [refs],
    [removal, "DELETE"],
  ]);
});

test("a previous keyed editor cannot publish late clearance or reset the replacement editor", async () => {
  const p = props();
  const { rerender } = render(<WorkflowReferences key="old" {...p} />);
  let finishRead!: (value: ReferenceView) => void;
  call.mockReturnValueOnce(
    new Promise<ReferenceView>((resolve) => {
      finishRead = resolve;
    }),
  );
  fireEvent.click(get());
  rerender(<WorkflowReferences key="new" {...p} workflowId="replacement" />);
  await act(async () => finishRead(available));
  expect(retire()).toBeDisabled();
  expect(call).toHaveBeenCalledExactlyOnceWith(refs);

  rerender(<WorkflowReferences key="restored" {...p} />);
  await refresh(available);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  let finishDelete!: (value: undefined) => void;
  call.mockReturnValueOnce(
    new Promise<undefined>((resolve) => {
      finishDelete = resolve;
    }),
  );
  fireEvent.click(retire());
  rerender(
    <WorkflowReferences key="changed-again" {...p} workflowId="replacement" />,
  );
  await act(async () => finishDelete(undefined));
  expect(retire()).toBeDisabled();
  expect(p.onRetired).not.toHaveBeenCalled();
  expect(p.onRetirementPending.mock.calls).toEqual([[true], [false]]);
});
