import { expect, test } from "@playwright/test";
import type { Graph } from "../src/strategy-api";

test("Phase 3 group and graph editing fixture UI", async ({ page }) => {
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/groups**", (route) =>
    route.fulfill({ json: { data: [], next_cursor: null } }),
  );
  await page.route("**/api/v1/strategy/workflows**", (route) =>
    route.fulfill({ json: { data: [], next_cursor: null } }),
  );
  await page.goto("/groups");
  await expect(
    page.getByRole("heading", { name: "주식 그룹", exact: true }),
  ).toBeVisible();
  await page.getByLabel("그룹 이름").fill("테스트 그룹");
  await expect(page.getByLabel("그룹 이름")).toHaveValue("테스트 그룹");
  await page.goto("/workflows");
  await expect(
    page.getByRole("heading", { name: "워크플로", exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("실행 정책")).toHaveValue("once");
  await page.getByLabel("실행 정책").selectOption("repeat_per_activation");
  await expect(page.getByLabel("실행 정책")).toHaveValue(
    "repeat_per_activation",
  );
  const nodes = page.locator(".react-flow__node");
  const count = await nodes.count();
  await page.getByLabel("노드 종류").selectOption("workflow_condition");
  await page.getByRole("button", { name: "노드 추가", exact: true }).click();
  await expect(nodes).toHaveCount(count + 1);
  await page.getByLabel("노드 종류").selectOption("switch");
  await page.getByRole("button", { name: "노드 추가", exact: true }).click();
  await expect(nodes).toHaveCount(count + 2);
  await expect(page.locator('[title="입력 case_1"]')).toBeVisible();
  await expect(page.locator('[title="출력 default"]')).toBeVisible();
  await expect(page.locator('[title="출력 unknown"]')).toBeVisible();
  await page.getByLabel("노드 종류").selectOption("controlled_loop");
  await page.getByRole("button", { name: "노드 추가", exact: true }).click();
  await expect(nodes).toHaveCount(count + 3);
  await expect(
    page.getByRole("button", { name: "합성 실행 시작" }),
  ).toBeDisabled();
});

test("filtered palette drag and typed draft settings survive export and undo", async ({
  page,
}) => {
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) =>
    route.fulfill({ json: { data: [], next_cursor: null } }),
  );
  await page.goto("/workflows");
  const nodes = page.locator(".react-flow__node");
  const count = await nodes.count();
  const search = page.getByLabel("노드 검색");
  const add = page.getByRole("button", { name: "노드 추가", exact: true });
  await search.fill("not-a-node-kind");
  await expect(add).toBeDisabled();
  await search.fill("SWITCH");
  await expect(page.getByLabel("노드 종류")).toHaveValue("switch");
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page
    .getByText("캔버스로 끌기", { exact: true })
    .dragTo(page.locator(".react-flow__pane"), {
      targetPosition: { x: 120, y: 100 },
    });
  await expect(nodes).toHaveCount(count + 1);
  const cases = page.getByLabel("분기 수");
  await expect(cases).toHaveValue("2");
  await cases.fill("9");
  const apply = page.getByRole("button", { name: "설정 적용", exact: true });
  await expect(apply).toBeDisabled();
  await cases.fill("4");
  await apply.click();
  await expect(page.locator('[title="입력 case_4"]')).toBeVisible();
  const exported = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const exportButton = page.getByRole("button", { name: "JSON 내보내기" });
  await exportButton.click();
  let draft = JSON.parse(await exported.inputValue()) as Graph;
  expect(draft.nodes.find((n) => n.node_type === "switch")?.config).toEqual({
    case_count: 4,
  });
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  await exportButton.click();
  draft = JSON.parse(await exported.inputValue()) as Graph;
  expect(draft.nodes.find((n) => n.node_type === "switch")?.config).toEqual({
    case_count: 2,
  });
});

test("multi-selection copies internal wiring, deletes atomically and undoes movement", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) =>
    route.fulfill({ json: { data: [], next_cursor: null } }),
  );
  await page.goto("/workflows");
  const nodes = page.locator(".react-flow__node");
  await expect(nodes).toHaveCount(2);
  const exportButton = page.getByRole("button", { name: "JSON 내보내기" });
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  async function readDraft(): Promise<Graph> {
    await exportButton.click();
    return JSON.parse(await json.inputValue()) as Graph;
  }
  const original = await readDraft();
  await nodes.nth(0).click();
  await nodes.nth(1).click({ modifiers: ["Control"] });
  await expect(page.getByText(/선택 2개/)).toBeVisible();
  await page.getByRole("button", { name: "선택 복사", exact: true }).click();
  await page.getByRole("button", { name: "붙여넣기", exact: true }).click();
  await expect(nodes).toHaveCount(4);
  const pasted = await readDraft();
  expect(pasted.edges).toHaveLength(2);
  const copied = pasted.nodes.slice(2).map((n) => n.node_id);
  expect(pasted.edges.at(-1)?.source_node_id).toBe(copied[0]);
  expect(pasted.edges.at(-1)?.target_node_id).toBe(copied[1]);
  await page.getByRole("button", { name: "노드 삭제", exact: true }).click();
  await expect(nodes).toHaveCount(2);
  expect((await readDraft()).edges).toEqual(original.edges);
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  await expect(nodes).toHaveCount(4);
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  await expect(nodes).toHaveCount(2);
  const first = nodes.nth(0);
  const box = await first.boundingBox();
  if (!box) throw Error("node bounding box missing");
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down();
  await page.mouse.move(
    box.x + box.width / 2 + 35,
    box.y + box.height / 2 + 70,
    { steps: 8 },
  );
  await page.mouse.up();
  const moved = await readDraft();
  expect(moved.presentation).not.toEqual(original.presentation);
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  expect((await readDraft()).presentation).toEqual(original.presentation);
});
