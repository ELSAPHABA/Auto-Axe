import "@testing-library/jest-dom/vitest";
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, expect, test } from "vitest";
import type { GraphNode } from "./strategy-api";
import {
  appliedWorkflowReference,
  WorkflowReferenceBadge,
} from "./strategy-workflow-ref-badge";

const pin = {
  workflow_id: "child.fixed:ref",
  workflow_version: 1,
  approval_hash: "a".repeat(64),
};
const condition: GraphNode = {
  node_id: "saved-invocation",
  node_type: "workflow_condition",
  node_schema_version: 1,
  config: pin,
};
const marker = () =>
  screen.getByRole("group", { name: "적용된 Workflow 참조" });

afterEach(cleanup);

test("the badge projects only the applied ID/version, not the hash or a name", () => {
  const changed = {
    ...condition,
    config: { ...pin, workflow_version: 2, approval_hash: "b".repeat(64) },
  };
  expect(appliedWorkflowReference("parent", condition)).toEqual({
    id: pin.workflow_id,
    version: 1,
  });
  const { rerender } = render(
    <WorkflowReferenceBadge value={{ id: pin.workflow_id, version: 1 }} />,
  );
  expect(marker()).toHaveTextContent("고정 v1 · child.fixed:ref");
  expect(marker()).not.toHaveTextContent(pin.approval_hash);
  rerender(
    <WorkflowReferenceBadge
      value={appliedWorkflowReference("parent", changed) ?? null}
    />,
  );
  expect(marker()).toHaveTextContent("고정 v2 · child.fixed:ref");
  expect(marker()).not.toHaveTextContent("고정 v1");
  expect(marker().title).toContain("권한이나 실행 승인을 뜻하지 않습니다");
});

test("incomplete, unsafe and recursive references do not show a fixed badge", () => {
  for (const config of [
    { ...pin, workflow_id: "parent" },
    { ...pin, workflow_id: "bad child" },
    { ...pin, workflow_id: "a".repeat(129) },
    { ...pin, workflow_version: 0 },
    { ...pin, workflow_version: 1.5 },
    { ...pin, workflow_version: Number.MAX_SAFE_INTEGER + 1 },
    {
      ...pin,
      workflow_id: "choose-saved-workflow",
      approval_hash: "0".repeat(64),
    },
    { ...pin, approval_hash: "short" },
    null,
  ])
    expect(
      appliedWorkflowReference("parent", { ...condition, config } as GraphNode),
    ).toBeNull();
  render(<WorkflowReferenceBadge value={null} />);
  expect(marker()).toHaveTextContent("고정 참조 미완성");
  expect(marker()).not.toHaveTextContent(pin.workflow_id);
});

test("full long exact ID and version remain available in the bounded badge text and title", () => {
  const workflowId = "a".repeat(127) + ":";
  const reference = appliedWorkflowReference("parent", {
    ...condition,
    config: {
      ...pin,
      workflow_id: workflowId,
      workflow_version: Number.MAX_SAFE_INTEGER,
    },
  });
  const text = "고정 v" + Number.MAX_SAFE_INTEGER + " · " + workflowId;
  render(<WorkflowReferenceBadge value={reference ?? null} />);
  expect(marker()).toHaveTextContent(text);
  expect(marker().title).toContain(text);
});

test("non-WorkflowCondition nodes have no saved reference projection", () => {
  const loop: GraphNode = {
    node_id: "loop",
    node_type: "controlled_loop",
    node_schema_version: 1,
    config: { ...pin, iterations: 2, timeout_seconds: 30 },
  };
  expect(appliedWorkflowReference("parent", loop)).toBeUndefined();
  expect(
    appliedWorkflowReference("parent", {
      node_id: "out",
      node_type: "condition_result",
      node_schema_version: 1,
      config: {},
    }),
  ).toBeUndefined();
});

test("the transient verified name keeps the fixed ID and version and is hidden without a pin", () => {
  const name = "🔹".repeat(128);
  const value = { id: pin.workflow_id, version: 1 };
  const { rerender } = render(
    <WorkflowReferenceBadge value={value} name={name} />,
  );
  expect(marker()).toHaveTextContent("고정 v1 · " + pin.workflow_id);
  expect(marker()).toHaveTextContent(name);
  expect(marker().title).toContain(name);
  expect(marker().title).toContain(pin.workflow_id);
  rerender(<WorkflowReferenceBadge value={value} />);
  expect(marker()).not.toHaveTextContent(name);
  rerender(<WorkflowReferenceBadge value={null} name={name} />);
  expect(marker()).toHaveTextContent("고정 참조 미완성");
  expect(marker()).not.toHaveTextContent(name);
});
