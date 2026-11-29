import { expect, test } from "@playwright/test";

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
