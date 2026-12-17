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

const blockerScope = "/run-reservations?blocking_workflow_id=saved%3Aroot";
const blockerRow = {
  run_id: "old:pin",
  workflow_id: id,
  workflow_version: 1,
  status: "reserved",
  created_at: "2026-12-17T00:00:00Z",
  imported_at: null,
  released_at: null,
};
const blockerPage = { data: [blockerRow], next_cursor: null };
const blockerRegion = () =>
  screen.queryByRole("region", { name: "저장본 실행 예약 차단 근거" });
const blocker = () => within(blockerRegion()!);
const openBlocker = () =>
  blocker().getByRole("button", { name: "내 미해제 실행 예약 조회" });
const closeBlocker = () =>
  blocker().getByRole("button", { name: "예약 차단 근거 닫기" });

test("only a locked exact advisory shows the explicit scoped reservation lookup", async () => {
  const p = props();
  render(<WorkflowReferences {...p} />);
  expect(blockerRegion()).toBeNull();
  await refresh(available);
  expect(blockerRegion()).toBeNull();
  await refresh({ ...locked, versions: [{ ...latest, version: 102 }] });
  expect(blockerRegion()).toBeNull();
  await refresh(locked);
  expect(openBlocker()).toHaveAttribute("aria-expanded", "false");
  expect(call.mock.calls).toEqual([[refs], [refs], [refs]]);

  call.mockResolvedValueOnce({
    ...blockerPage,
    next_cursor: blockerRow.run_id,
  });
  fireEvent.click(openBlocker());
  expect(await blocker().findByRole("listitem")).toHaveTextContent(
    "old:pin · saved:root v1 · reserved",
  );
  expect(closeBlocker()).toHaveAttribute("aria-expanded", "true");

  call.mockResolvedValueOnce({
    data: [
      {
        ...blockerRow,
        run_id: "new:pin",
        status: "imported",
        workflow_version: 44,
      },
    ],
    next_cursor: null,
  });
  fireEvent.click(
    blocker().getByRole("button", { name: "다음 미해제 예약 페이지" }),
  );
  expect(await blocker().findByRole("listitem")).toHaveTextContent(
    "new:pin · saved:root v44 · imported",
  );
  expect(blocker().queryByText("old:pin")).toBeNull();
  expect(blocker().queryByRole("button", { name: /복구|해제$/ })).toBeNull();

  fireEvent.click(closeBlocker());
  call.mockResolvedValueOnce({ data: [], next_cursor: null });
  fireEvent.click(openBlocker());
  expect(
    await blocker().findByText(
      /이 페이지에 표시할 내 미해제 실행 예약이 없습니다/,
    ),
  ).toHaveTextContent("보관 잠금이 해제되지는 않습니다");
  expect(retire()).toBeDisabled();
  expect(call.mock.calls).toEqual([
    [refs],
    [refs],
    [refs],
    [blockerScope],
    [blockerScope + "&after=old%3Apin"],
    [blockerScope],
  ]);
  expect(p.onRetired).not.toHaveBeenCalled();
  expect(p.onRetirementPending).not.toHaveBeenCalled();
});

test("malformed, foreign, terminal and non-progressing reservation pages fail as a whole", async () => {
  render(<WorkflowReferences {...props()} />);
  await refresh(locked);
  for (const value of [
    null,
    { data: [], next_cursor: "invented" },
    { data: [blockerRow] },
    { ...blockerPage, next_cursor: false },
    { ...blockerPage, next_cursor: "wrong-tail" },
    { ...blockerPage, data: [blockerRow, blockerRow] },
    {
      ...blockerPage,
      data: Array.from({ length: 21 }, (_, i) => ({
        ...blockerRow,
        run_id: "reservation-" + i,
      })),
    },
    ...[
      { run_id: "private value\n" },
      { run_id: "a".repeat(129) },
      { run_id: { id: "bad" } },
      { workflow_id: "foreign" },
      { workflow_version: 0 },
      { workflow_version: Number.MAX_SAFE_INTEGER + 1 },
      { workflow_version: "1" },
      { status: "released" },
      { status: "abandoned" },
      { status: "IMPORTED" },
      { released_at: blockerRow.created_at },
      { released_at: undefined },
    ].map((patch) => ({
      ...blockerPage,
      data: [blockerRow, { ...blockerRow, run_id: "bad-row", ...patch }],
    })),
  ]) {
    call.mockResolvedValueOnce(value);
    fireEvent.click(openBlocker());
    expect(await blocker().findByRole("alert")).toHaveTextContent(
      "내 미해제 실행 예약을 조회할 수 없습니다",
    );
    expect(blocker().queryByRole("listitem")).toBeNull();
    expect(retire()).toBeDisabled();
    fireEvent.click(closeBlocker());
  }

  call.mockResolvedValueOnce({
    ...blockerPage,
    next_cursor: blockerRow.run_id,
  });
  fireEvent.click(openBlocker());
  const next = await blocker().findByRole("button", {
    name: "다음 미해제 예약 페이지",
  });
  call.mockResolvedValueOnce(blockerPage);
  fireEvent.click(next);
  expect(await blocker().findByRole("alert")).toHaveTextContent(
    "조회할 수 없습니다",
  );
  expect(blocker().queryByRole("listitem")).toBeNull();
  expect(call).toHaveBeenLastCalledWith(blockerScope + "&after=old%3Apin");
});

test("closing, refreshing and reopening the editor reject pending or late reservation responses", async () => {
  const p = props();
  const { rerender } = render(<WorkflowReferences key="first-a" {...p} />);
  await refresh(locked);
  function defer() {
    let finish!: (value: unknown) => void;
    call.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    return finish;
  }
  const finishingClosed = defer();
  const open = openBlocker();
  act(() => {
    fireEvent.click(open);
    fireEvent.click(open);
  });
  expect(blocker().getByRole("status")).toHaveTextContent("조회 중");
  expect(call.mock.calls).toEqual([[refs], [blockerScope]]);
  fireEvent.click(closeBlocker());
  call.mockRejectedValueOnce(new StrategyError(403));
  fireEvent.click(openBlocker());
  expect(await blocker().findByRole("alert")).toBeVisible();
  await act(async () => finishingClosed(blockerPage));
  expect(blocker().queryByRole("listitem")).toBeNull();

  fireEvent.click(closeBlocker());
  const finishingRefresh = defer();
  fireEvent.click(openBlocker());
  await refresh(locked);
  await act(async () => finishingRefresh(blockerPage));
  expect(openBlocker()).toHaveAttribute("aria-expanded", "false");
  expect(blocker().queryByRole("listitem")).toBeNull();

  const finishingOldEditor = defer();
  fireEvent.click(openBlocker());
  rerender(<WorkflowReferences key="b" {...p} workflowId="different" />);
  expect(blockerRegion()).toBeNull();
  rerender(<WorkflowReferences key="second-a" {...p} />);
  await refresh(locked);
  await act(async () => finishingOldEditor(blockerPage));
  expect(openBlocker()).toBeVisible();
  expect(blocker().queryByRole("listitem")).toBeNull();
  expect(call.mock.calls).toEqual([
    [refs],
    [blockerScope],
    [blockerScope],
    [blockerScope],
    [refs],
    [blockerScope],
    [refs],
  ]);
  expect(retire()).toBeDisabled();
});
