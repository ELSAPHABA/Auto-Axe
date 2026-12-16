import "@testing-library/jest-dom/vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { strategyRequest, type Graph } from "./strategy-api";
import { WorkflowValidation } from "./strategy-validation";

vi.mock("./strategy-api", () => ({ strategyRequest: vi.fn() }));

const call = vi.mocked(strategyRequest);
const verify = () => screen.getByRole("button", { name: /^검증$/ });
const draft: Graph = {
  schema_version: 2,
  workflow_id: "local",
  workflow_version: 1,
  name: "미저장 합성 초안",
  mode: "DRY_RUN",
  fixture_only: true,
  priority: 50,
  reset_policy: {
    business_days: 1,
    calendar_id: "XNYS",
    calendar_version: "fixture-1",
    timezone: "America/New_York",
  },
  nodes: [
    {
      node_id: "out",
      node_type: "condition_result",
      node_schema_version: 1,
      config: {},
    },
  ],
  edges: [],
};

afterEach(() => {
  cleanup();
  call.mockReset();
});

test("explicit verification sends only the local graph and disables duplicate requests", async () => {
  let resolve!: (report: unknown) => void;
  const pending = new Promise((done) => {
    resolve = done;
  });
  call.mockReturnValueOnce(pending);
  const { rerender } = render(
    <WorkflowValidation definition={draft} disabled />,
  );
  fireEvent.click(verify());
  expect(call).not.toHaveBeenCalled();
  rerender(<WorkflowValidation definition={draft} disabled={false} />);
  expect(call).not.toHaveBeenCalled();
  fireEvent.click(verify());
  expect(verify()).toBeDisabled();
  expect(screen.getByRole("status")).toHaveTextContent("그래프 구조 검증 중");
  fireEvent.click(verify());
  expect(call).toHaveBeenCalledExactlyOnceWith("/workflows/validate", "POST", {
    definition: draft,
  });
  await act(async () => {
    resolve({ code: "invalid_input_arity" });
    await pending;
  });
  expect(screen.getByRole("status")).toHaveTextContent(
    "필수 입력 연결 수를 확인하세요",
  );
  expect(verify()).toBeEnabled();
});

test.each([
  ["valid", "그래프 구조 검증 통과"],
  ["invalid_graph", "노드 설정과 연결을 확인하세요"],
])(
  "the allowlisted %s response renders a fixed result",
  async (code, expected) => {
    call.mockResolvedValueOnce({ code });
    render(<WorkflowValidation definition={draft} disabled={false} />);
    fireEvent.click(verify());
    expect(await screen.findByText(new RegExp(expected))).toBeInTheDocument();
    if (code === "valid")
      expect(screen.getByRole("status")).toHaveTextContent(
        "실행 승인과는 별개",
      );
  },
);

test("malformed, inherited and denied results never display arbitrary server text", async () => {
  const raw = "RAW SERVER VALIDATION DETAIL";
  render(<WorkflowValidation definition={draft} disabled={false} />);
  for (const response of [
    { code: raw },
    { code: "valid", input: raw },
    { code: "constructor" },
    Object.assign(Object.create({ code: "valid" }), { input: raw }),
    null,
  ]) {
    call.mockResolvedValueOnce(response);
    fireEvent.click(verify());
    expect(
      await screen.findByText(/그래프 검증을 완료하지 못했습니다/),
    ).toBeInTheDocument();
    expect(screen.queryByText(raw)).not.toBeInTheDocument();
    expect(screen.queryByText(/그래프 구조 검증 통과/)).not.toBeInTheDocument();
  }
  call.mockRejectedValueOnce(Error(raw));
  fireEvent.click(verify());
  expect(
    await screen.findByText(/그래프 검증을 완료하지 못했습니다/),
  ).toBeInTheDocument();
  expect(screen.queryByText(raw)).not.toBeInTheDocument();
});

test("remounting a draft discards an obsolete response without rechecking", async () => {
  let resolve!: (report: unknown) => void;
  const pending = new Promise((done) => {
    resolve = done;
  });
  call.mockReturnValueOnce(pending);
  const { rerender } = render(
    <WorkflowValidation key="before" definition={draft} disabled={false} />,
  );
  fireEvent.click(verify());
  rerender(
    <WorkflowValidation key="after" definition={draft} disabled={false} />,
  );
  await act(async () => {
    resolve({ code: "valid" });
    await pending;
  });
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
  expect(verify()).toBeEnabled();
  expect(call).toHaveBeenCalledTimes(1);
});
