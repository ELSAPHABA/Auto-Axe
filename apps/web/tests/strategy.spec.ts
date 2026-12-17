import { expect, test, type Locator, type Page } from "@playwright/test";
import type {
  DraftRecord,
  EvaluationResult,
  Graph,
  GroupRecord,
  StockGroup,
} from "../src/strategy-api";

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

test("built-in workflow templates replace only the confirmed local draft", async ({
  page,
}) => {
  const mutations: string[] = [];
  const registered: DraftRecord[] = [];
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", { value: undefined });
  });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (route.request().method() !== "GET") {
      mutations.push(route.request().method() + " " + path);
      return route.fulfill({ status: 409, json: {} });
    }
    if (path.endsWith("/workflow-drafts/held-draft") && registered[0])
      return route.fulfill({ json: registered[0] });
    return route.fulfill({
      json: {
        data: path.endsWith("/workflow-drafts") ? registered : [],
        next_cursor: null,
      },
    });
  });
  await page.goto("/workflows");
  const exportButton = page.getByRole("button", {
    name: "JSON 내보내기",
    exact: true,
  });
  const graphJson = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  async function exported(): Promise<Graph> {
    await exportButton.click();
    return JSON.parse(await graphJson.inputValue()) as Graph;
  }
  registered.push({
    draft_id: "held-draft",
    status: "draft",
    revision: 7,
    base_version: 0,
    execution_allowed: false,
    definition: { ...(await exported()), name: "서버에 등록된 초안" },
    approval_hash: "c".repeat(64),
    content_hash: "d".repeat(64),
    created_at: "2026-11-25T16:00:00Z",
  });
  const name = page.getByLabel("Workflow 이름");
  const saved = page.getByRole("region", { name: "서버 초안 및 참조" });
  await saved.getByRole("button", { name: "서버 초안 조회" }).click();
  await saved.getByRole("button", { name: "초안 열기", exact: true }).click();
  await expect(saved.getByText(/등록 초안 held-draft · r7/)).toBeVisible();
  await name.fill("저장하지 않은 이름");
  const original = await exported();
  const localJson = await graphJson.inputValue();
  const risk = page.getByLabel("위험 정책 JSON");
  const unappliedRisk = '{ "editor_only": "not applied" }';
  await risk.fill(unappliedRisk);
  const start = page.getByRole("button", {
    name: "합성 실행 시작",
    exact: true,
  });
  const undo = page.getByRole("button", { name: "실행 취소", exact: true });
  const disclosure = page.getByText("Workflow 템플릿", { exact: true });
  await expect(disclosure).toBeVisible();
  await disclosure.click();
  const pick = page.getByLabel("기본 템플릿");
  const apply = page.getByRole("button", {
    name: "템플릿으로 새 초안 열기",
    exact: true,
  });
  await expect(apply).toBeDisabled();
  await pick.selectOption("and");
  await expect(name).toHaveValue(original.name);
  await expect(undo).toBeEnabled();
  async function answer(accept: boolean) {
    const dialog = page.waitForEvent("dialog");
    const click = apply.click();
    const prompt = await dialog;
    expect(prompt.type()).toBe("confirm");
    expect(prompt.message()).toContain("미저장 변경은 사라지며");
    if (accept) await prompt.accept();
    else await prompt.dismiss();
    await click;
  }
  await answer(false);
  await expect(name).toHaveValue(original.name);
  await expect(graphJson).toHaveValue(localJson);
  await expect(risk).toHaveValue(unappliedRisk);
  await expect(saved.getByText(/등록 초안 held-draft · r7/)).toBeVisible();
  await expect(pick).toHaveValue("and");
  expect(mutations).toEqual([]);

  await answer(true);
  await expect(name).toHaveValue("두 합성 조건 AND");
  await expect(graphJson).toHaveValue("");
  await expect(risk).toHaveValue("{}");
  await expect(undo).toBeDisabled();
  await expect(start).toBeDisabled();
  await expect(
    saved.getByRole("button", { name: "서버 초안 등록" }),
  ).toBeVisible();
  await expect(saved.getByText(/등록 초안 held-draft/)).toHaveCount(0);
  const and = await exported();
  expect(and).toMatchObject({
    schema_version: 2,
    workflow_version: 1,
    fixture_only: true,
    mode: "DRY_RUN",
  });
  expect(and.workflow_id).not.toBe(original.workflow_id);
  expect(and.risk).toBeUndefined();
  const [first, second, both, result] = and.nodes;
  expect(and.nodes.map((n) => n.node_type)).toEqual([
    "indicator",
    "indicator",
    "logic",
    "condition_result",
  ]);
  expect(first?.config).toMatchObject({ series_id: "fixture-signal" });
  expect(second?.config).toMatchObject({ series_id: "fixture-signal-b" });
  expect(both?.config).toMatchObject({ operator: "AND" });
  expect(
    and.edges.map(({ source_node_id, target_node_id }) => [
      source_node_id,
      target_node_id,
    ]),
  ).toEqual([
    [first?.node_id, both?.node_id],
    [second?.node_id, both?.node_id],
    [both?.node_id, result?.node_id],
  ]);

  await pick.selectOption("latch");
  await answer(true);
  await expect(name).toHaveValue("합성 조건 래치");
  const latch = await exported();
  expect(latch).toMatchObject({
    schema_version: 2,
    workflow_version: 1,
    fixture_only: true,
    mode: "DRY_RUN",
  });
  expect(latch.workflow_id).not.toBe(and.workflow_id);
  expect(latch.nodes.map((n) => n.node_type)).toEqual([
    "indicator",
    "latch",
    "condition_result",
  ]);
  expect(latch.nodes[1]?.config).toMatchObject({
    hits: 2,
    expires_seconds: 60,
  });
  expect(
    latch.edges.map(({ source_node_id, target_node_id }) => [
      source_node_id,
      target_node_id,
    ]),
  ).toEqual([
    [latch.nodes[0]?.node_id, latch.nodes[1]?.node_id],
    [latch.nodes[1]?.node_id, latch.nodes[2]?.node_id],
  ]);
  for (const graph of [and, latch]) {
    const positions = Object.keys(graph.presentation ?? {}).sort();
    expect(positions).toEqual(graph.nodes.map((n) => n.node_id).sort());
    expect(
      graph.edges.every(
        (e) => e.source_port === "result" && e.target_port === "condition",
      ),
    ).toBe(true);
  }
  const ids = [original, and, latch].flatMap((graph) => [
    graph.workflow_id,
    ...graph.nodes.map((n) => n.node_id),
    ...graph.edges.map((e) => e.edge_id),
  ]);
  expect(new Set(ids).size).toBe(ids.length);
  await expect(start).toBeDisabled();
  await saved.getByRole("button", { name: "서버 초안 조회" }).click();
  await expect(saved.getByText(/서버에 등록된 초안 · r7/)).toBeVisible();
  expect(mutations).toEqual([]);
});

test("workflow validation is explicit, structural and bound to the current applied draft", async ({
  page,
}) => {
  const bodies: { definition: Graph }[] = [];
  const tokens: (string | undefined)[] = [];
  const unexpected: string[] = [];
  const endpoint = "/api/v1/strategy/workflows/validate";
  const raw = "RAW VALIDATION TEXT MUST NOT RENDER";
  let resume!: () => void;
  const blocked = new Promise<void>((resolve) => {
    resume = resolve;
  });
  await page.addInitScript(() => {
    Object.defineProperty(document, "cookie", {
      configurable: true,
      get: () => "__Host-autoaxe-csrf=fixture-test",
    });
    Object.defineProperty(window, "EventSource", { value: undefined });
  });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() === "GET")
      return route.fulfill({ json: { data: [], next_cursor: null } });
    if (request.method() !== "POST" || path !== endpoint) {
      unexpected.push(request.method() + " " + path);
      return route.fulfill({ status: 409, json: {} });
    }
    bodies.push(request.postDataJSON() as { definition: Graph });
    tokens.push(request.headers()["x-csrf-token"]);
    const step = bodies.length;
    if (step === 2) await blocked;
    return route.fulfill({
      json: {
        code: step === 1 ? "invalid_input_arity" : step === 4 ? raw : "valid",
      },
    });
  });
  await page.goto("/workflows");
  const nodes = page.locator(".react-flow__node");
  await expect(nodes).toHaveCount(2);
  await page.getByLabel("노드 종류").selectOption("condition_result");
  await page.getByRole("button", { name: "노드 추가", exact: true }).click();
  await expect(nodes).toHaveCount(3);
  async function exported(): Promise<Graph> {
    await page
      .getByRole("button", { name: "JSON 내보내기", exact: true })
      .click();
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    return JSON.parse(await json.inputValue()) as Graph;
  }
  const withExtra = await exported();
  expect(withExtra.nodes.at(-1)?.node_type).toBe("condition_result");
  expect(
    withExtra.edges.some(
      (e) => e.target_node_id === withExtra.nodes.at(-1)?.node_id,
    ),
  ).toBe(false);
  const verify = page.getByRole("button", { name: "검증", exact: true });
  await expect(verify).toBeVisible();
  const arity = page.getByText(/필수 입력 연결 수를 확인하세요/);
  const passed = page.getByText(/그래프 구조 검증 통과/);
  const unavailable = page.getByText(/그래프 검증을 완료하지 못했습니다/);
  const start = page.getByRole("button", {
    name: "합성 실행 시작",
    exact: true,
  });
  const save = page.getByRole("button", { name: "버전 저장", exact: true });
  await page
    .getByLabel("위험 정책 JSON")
    .fill('{"unapplied":"must not leave the editor"}');
  expect(bodies).toEqual([]);
  await verify.click();
  await expect(arity).toBeVisible();
  expect(bodies).toEqual([{ definition: withExtra }]);
  expect(await exported()).toEqual(withExtra);
  await expect(save).toBeEnabled();
  await expect(start).toBeDisabled();

  await nodes.last().click();
  await page.getByRole("button", { name: "노드 삭제", exact: true }).click();
  await expect(nodes).toHaveCount(2);
  await expect(arity).toHaveCount(0);
  const corrected = await exported();
  expect(bodies).toHaveLength(1);

  const delayed = page.waitForResponse(
    (r) => r.request().method() === "POST" && r.url().endsWith(endpoint),
  );
  await verify.click();
  await expect(verify).toBeDisabled();
  await expect(page.getByText(/그래프 구조 검증 중/)).toBeVisible();
  await page.getByLabel("Workflow 이름").fill("검증 도중 수정");
  await page.getByRole("region", { name: "Workflow 캔버스" }).focus();
  await page.keyboard.press("Control+z");
  expect(await exported()).toEqual(corrected);
  resume();
  await (await delayed).finished();
  await page.evaluate(
    () =>
      new Promise<void>((resolve) => requestAnimationFrame(() => resolve())),
  );
  await expect(passed).toHaveCount(0);
  expect(bodies).toEqual([
    { definition: withExtra },
    { definition: corrected },
  ]);

  await verify.click();
  await expect(passed).toBeVisible();
  await expect(start).toBeDisabled();
  await nodes.first().click();
  await expect(passed).toHaveCount(0);
  expect(bodies).toHaveLength(3);

  await verify.click();
  await expect(unavailable).toBeVisible();
  await expect(page.getByText(raw, { exact: false })).toHaveCount(0);
  await expect(passed).toHaveCount(0);
  await page.getByRole("button", { name: "새 Workflow", exact: true }).click();
  await expect(unavailable).toHaveCount(0);
  expect(bodies).toEqual([
    { definition: withExtra },
    { definition: corrected },
    { definition: corrected },
    { definition: corrected },
  ]);
  expect(tokens).toEqual(Array.from({ length: 4 }, () => "fixture-test"));
  expect(unexpected).toEqual([]);
});

test("latch expiry settings are exclusive and survive export and undo", async ({
  page,
}) => {
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) =>
    route.fulfill({ json: { data: [], next_cursor: null } }),
  );
  await page.goto("/workflows");
  await page.getByLabel("노드 종류").selectOption("latch");
  await page.getByRole("button", { name: "노드 추가", exact: true }).click();
  const seconds = page.getByLabel("유효 기한 (초, 비우면 리셋까지)");
  const days = page.getByLabel("유효 기한 (영업일)");
  const absolute = page.getByLabel("절대 만료 시각 (UTC/오프셋)");
  const apply = page.getByRole("button", { name: "설정 적용", exact: true });
  await seconds.fill("");
  await days.fill("2");
  await apply.click();
  const exported = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const exportButton = page.getByRole("button", { name: "JSON 내보내기" });
  const readLatch = async () => {
    await exportButton.click();
    return (JSON.parse(await exported.inputValue()) as Graph).nodes.find(
      (node) => node.node_type === "latch",
    )?.config;
  };
  expect(await readLatch()).toMatchObject({ expires_business_days: 2 });
  await absolute.fill("2027-01-04T16:00:00Z");
  await expect(apply).toBeDisabled();
  await days.fill("");
  await apply.click();
  expect(await readLatch()).toMatchObject({
    expires_at: "2027-01-04T16:00:00Z",
  });
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  expect(await readLatch()).toMatchObject({ expires_business_days: 2 });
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
  // Retrying clicks can hide a transient loss of measured dimensions. Watch
  // the two existing nodes while unrelated editor and selection state change.
  await expect(nodes.filter({ visible: true })).toHaveCount(2);
  const hiddenNodes = await page.evaluateHandle(() => {
    const hidden = new Set<string>();
    const observer = new MutationObserver((changes) => {
      for (const change of changes) {
        const node = change.target as HTMLElement;
        if (
          node.style.visibility === "hidden" ||
          /(?:^|;)\s*visibility:\s*hidden(?:;|$)/.test(change.oldValue ?? "")
        )
          hidden.add(node.dataset.id!);
      }
    });
    for (const node of document.querySelectorAll(".react-flow__node"))
      observer.observe(node, {
        attributeFilter: ["style"],
        attributeOldValue: true,
      });
    return { hidden, observer };
  });
  const original = await test.step("export original graph", readDraft);
  expect(await hiddenNodes.evaluate(({ hidden }) => [...hidden])).toEqual([]);
  expect(original.nodes.some((node) => "measured" in node)).toBe(false);
  await test.step("select first node", async () => {
    await nodes.nth(0).click();
    await expect(page.getByText(/선택 1개/)).toBeVisible();
  });
  await test.step("extend selection using Control", async () => {
    await nodes.nth(1).click({ modifiers: ["Control"] });
    await expect(page.getByText(/선택 2개/)).toBeVisible();
  });
  expect(
    await hiddenNodes.evaluate(({ hidden, observer }) => {
      observer.disconnect();
      return [...hidden];
    }),
  ).toEqual([]);
  await test.step("copy and paste internal wiring", async () => {
    await page.getByRole("button", { name: "선택 복사", exact: true }).click();
    await page.getByRole("button", { name: "붙여넣기", exact: true }).click();
    await expect(nodes).toHaveCount(4);
    const pasted = await readDraft();
    expect(pasted.edges).toHaveLength(2);
    const copied = pasted.nodes.slice(2).map((n) => n.node_id);
    expect(pasted.edges.at(-1)?.source_node_id).toBe(copied[0]);
    expect(pasted.edges.at(-1)?.target_node_id).toBe(copied[1]);
  });
  await test.step("delete and undo both atomic edits", async () => {
    await page.getByRole("button", { name: "노드 삭제", exact: true }).click();
    await expect(nodes).toHaveCount(2);
    expect((await readDraft()).edges).toEqual(original.edges);
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    await expect(nodes).toHaveCount(4);
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    await expect(nodes).toHaveCount(2);
  });
  await test.step("drag node and undo its presentation change", async () => {
    const first = nodes.nth(0);
    // The JSON export control may have scrolled the measured node out of reach.
    await first.evaluate((node) =>
      node.scrollIntoView({ block: "center", inline: "nearest" }),
    );
    const start = await first.evaluate((node) => {
      const rect = node.getBoundingClientRect();
      const x = rect.x + rect.width / 2;
      const y = rect.y + rect.height / 2;
      const doc = node.ownerDocument;
      const origin = doc.elementFromPoint(x, y);
      const destination = doc.elementFromPoint(x + 35, y + 70);
      const canvas = node.closest(".workflow-canvas");
      return {
        x,
        y,
        ownsOrigin: !!origin && node.contains(origin),
        endsInCanvas:
          !!canvas && destination?.closest(".workflow-canvas") === canvas,
      };
    });
    expect(start, "physical drag geometry").toMatchObject({
      ownsOrigin: true,
      endsInCanvas: true,
    });
    await page.mouse.move(start.x, start.y);
    await page.mouse.down();
    await page.mouse.move(start.x + 35, start.y + 70, { steps: 8 });
    await page.mouse.up();
    const moved = await readDraft();
    expect(moved.presentation).not.toEqual(original.presentation);
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    expect((await readDraft()).presentation).toEqual(original.presentation);
  });
});

test("explicit exact child preview names only the current applied WorkflowCondition card", async ({
  page,
}) => {
  const workflows = "/api/v1/strategy/workflows";
  const childId = "badge:exact-child";
  const childGet = workflows + "/" + encodeURIComponent(childId) + "?version=1";
  const pinHash = "a".repeat(64);
  const newerHash = "b".repeat(64);
  const originalName = "고정 v1 하위 이름";
  const fixture: { parent?: Graph; exactChild?: Graph } = {};
  const calls: string[] = [];
  let deny = false;
  let finishDenial!: () => void;
  const waitingDenial = new Promise<void>((resolve) => {
    finishDenial = resolve;
  });
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (route) => {
    const req = route.request();
    const { pathname, search } = new URL(req.url());
    if (pathname.startsWith(workflows) || req.method() !== "GET")
      calls.push(req.method() + " " + pathname + search);
    if (req.method() !== "GET") return route.fulfill({ status: 403, json: {} });
    if (pathname + search === childGet && fixture.exactChild) {
      if (deny) {
        await waitingDenial;
        return route.fulfill({ status: 403, json: {} });
      }
      return route.fulfill({
        json: { data: fixture.exactChild, approval_hash: pinHash },
      });
    }
    return route.fulfill({
      json: {
        data:
          pathname === workflows && fixture.parent && fixture.exactChild
            ? [
                { data: fixture.parent, approval_hash: "c".repeat(64) },
                {
                  data: {
                    ...fixture.exactChild,
                    workflow_version: 2,
                    name: "카드에 나오면 안 되는 최신 이름",
                  },
                  approval_hash: newerHash,
                },
              ]
            : [],
        next_cursor: null,
      },
    });
  });
  await page.goto("/workflows");
  const exportButton = page.getByRole("button", {
    name: "JSON 내보내기",
    exact: true,
  });
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  async function readDraft(): Promise<Graph> {
    await exportButton.click();
    return JSON.parse(await json.inputValue()) as Graph;
  }
  const initial = await readDraft();
  const first = initial.nodes[0]!;
  const output = initial.nodes[1]!;
  fixture.exactChild = { ...initial, workflow_id: childId, name: originalName };
  fixture.parent = {
    ...initial,
    workflow_id: "name-parent",
    name: "검증 이름 부모",
    nodes: [
      {
        node_id: first.node_id,
        node_type: "workflow_condition",
        node_schema_version: 1,
        config: {
          workflow_id: childId,
          workflow_version: 1,
          approval_hash: pinHash,
        },
      },
      ...initial.nodes.slice(1),
    ],
  };
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await page
    .getByRole("button", { name: "검증 이름 부모 v1", exact: true })
    .click();
  await page
    .getByLabel("Workflow 이름", { exact: true })
    .fill("미저장 부모 이름");
  const dirty = await readDraft();
  const card = page.locator(
    '.react-flow__node[data-id="' + first.node_id + '"]',
  );
  const other = page.locator(
    '.react-flow__node[data-id="' + output.node_id + '"]',
  );
  const badge = card.getByRole("group", {
    name: "적용된 Workflow 참조",
    exact: true,
  });
  const name = badge.getByText(originalName, { exact: true });
  const peek = page.getByRole("button", {
    name: "하위 그래프 조회",
    exact: true,
  });
  calls.length = 0;
  await card.click();
  await expect(badge).toHaveText("고정 v1 · " + childId);
  expect(calls).toEqual([]);
  await peek.click();
  await expect(name).toBeVisible();
  await expect(badge).toContainText("고정 v1 · " + childId);
  await expect(card.getByText("UNEVALUATED", { exact: true })).toBeVisible();
  await expect(badge).not.toContainText("카드에 나오면 안 되는 최신 이름");
  expect(calls).toEqual(["GET " + childGet]);

  const version = page.getByLabel("고정 Workflow 버전", { exact: true });
  const hash = page.getByLabel("고정 승인 해시", { exact: true });
  await version.fill("2");
  await hash.fill(newerHash);
  await expect(name).toBeVisible();
  const parentName = page.getByLabel("Workflow 이름", { exact: true });
  await parentName.fill("부모의 다른 미저장 변경");
  await expect(name).toBeVisible();
  await parentName.fill("미저장 부모 이름");
  expect(await readDraft()).toEqual(dirty);
  await other.click();
  await card.click();
  await expect(badge).toHaveText("고정 v1 · " + childId);
  await expect(name).toHaveCount(0);
  expect(calls).toEqual(["GET " + childGet]);

  await peek.click();
  await expect(name).toBeVisible();
  deny = true;
  await peek.click();
  await expect(name).toHaveCount(0);
  await expect(badge).toHaveText("고정 v1 · " + childId);
  finishDenial();
  const panel = page.getByRole("region", { name: "고정 하위 Workflow" });
  await expect(panel.getByRole("alert")).toBeVisible();
  expect(await readDraft()).toEqual(dirty);

  deny = false;
  await peek.click();
  await expect(name).toBeVisible();
  await version.fill("2");
  await hash.fill(newerHash);
  await page.getByRole("button", { name: "설정 적용", exact: true }).click();
  await expect(badge).toHaveText("고정 v2 · " + childId);
  await expect(name).toHaveCount(0);
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  await expect(badge).toHaveText("고정 v1 · " + childId);
  expect(await readDraft()).toEqual(dirty);
  expect(calls).toEqual(Array(4).fill("GET " + childGet));
});

test("WorkflowCondition badge follows only the applied pin and uses no read or write", async ({
  page,
}) => {
  const workflows = "/api/v1/strategy/workflows";
  const fixture: { parent?: Graph; latestChild?: Graph } = {};
  const calls: string[] = [];
  const v1Hash = "a".repeat(64);
  const v2Hash = "b".repeat(64);
  const childId = "child.fixed:ref";
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const req = route.request();
    const { pathname, search } = new URL(req.url());
    if (pathname.startsWith(workflows) || req.method() !== "GET")
      calls.push(req.method() + " " + pathname + search);
    if (req.method() !== "GET") return route.fulfill({ status: 403, json: {} });
    return route.fulfill({
      json: {
        data:
          pathname === workflows && fixture.parent && fixture.latestChild
            ? [
                { data: fixture.parent, approval_hash: "c".repeat(64) },
                { data: fixture.latestChild, approval_hash: v2Hash },
              ]
            : [],
        next_cursor: null,
      },
    });
  });
  await page.goto("/workflows");
  const exportButton = page.getByRole("button", {
    name: "JSON 내보내기",
    exact: true,
  });
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  async function snapshot(): Promise<Graph> {
    await exportButton.click();
    return JSON.parse(await json.inputValue()) as Graph;
  }
  const original = await snapshot();
  const ref = original.nodes[0]!;
  const pinned: Graph["nodes"][number] = {
    node_id: ref.node_id,
    node_type: "workflow_condition",
    node_schema_version: 1,
    config: {
      workflow_id: childId,
      workflow_version: 1,
      approval_hash: v1Hash,
    },
  };
  fixture.parent = {
    ...original,
    workflow_id: "badge-parent",
    name: "고정 참조 부모",
    nodes: [pinned, ...original.nodes.slice(1)],
  };
  fixture.latestChild = {
    ...original,
    workflow_id: childId,
    workflow_version: 2,
    name: "최신 이름은 카드에 사용하지 않음",
  };
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await page
    .getByRole("button", { name: "고정 참조 부모 v1", exact: true })
    .click();
  await page
    .getByLabel("Workflow 이름", { exact: true })
    .fill("부모 미저장 편집");
  const dirty = await snapshot();
  const card = page.locator('.react-flow__node[data-id="' + ref.node_id + '"]');
  const badge = card.getByRole("group", {
    name: "적용된 Workflow 참조",
    exact: true,
  });
  calls.length = 0;
  await expect(badge).toHaveText("고정 v1 · " + childId);
  await expect(card.getByText("UNEVALUATED", { exact: true })).toBeVisible();
  await expect(card).not.toContainText("최신 이름은 카드에 사용하지 않음");
  await card.click();
  await page.getByLabel("고정 Workflow 버전", { exact: true }).fill("2");
  await page.getByLabel("고정 승인 해시", { exact: true }).fill(v2Hash);
  await expect(badge).toHaveText("고정 v1 · " + childId);
  expect(await snapshot()).toEqual(dirty);
  await page.getByRole("button", { name: "설정 적용", exact: true }).click();
  await expect(badge).toHaveText("고정 v2 · " + childId);
  const updated = await snapshot();
  expect(updated).toEqual({
    ...dirty,
    nodes: [
      {
        ...pinned,
        config: {
          workflow_id: childId,
          workflow_version: 2,
          approval_hash: v2Hash,
        },
      },
      ...dirty.nodes.slice(1),
    ],
  });
  await expect(card.getByText("UNEVALUATED", { exact: true })).toBeVisible();
  const undo = page.getByRole("button", { name: "실행 취소", exact: true });
  await undo.click();
  await expect(badge).toHaveText("고정 v1 · " + childId);
  expect(await snapshot()).toEqual(dirty);
  await page.getByRole("button", { name: "다시 실행", exact: true }).click();
  await expect(badge).toHaveText("고정 v2 · " + childId);
  expect(await snapshot()).toEqual(updated);
  await page
    .getByLabel("노드 종류", { exact: true })
    .selectOption("workflow_condition");
  await page.getByRole("button", { name: "노드 추가", exact: true }).click();
  const badges = page
    .locator(".workflow-canvas")
    .getByRole("group", { name: "적용된 Workflow 참조", exact: true });
  await expect(badges).toHaveCount(2);
  await expect(badges.filter({ hasText: "고정 참조 미완성" })).toBeVisible();
  await undo.click();
  await expect(badges).toHaveCount(1);
  expect(await snapshot()).toEqual(updated);
  expect(calls).toEqual([]);
});

test("saved Workflow drag places one exact retained child pin and preserves the parent", async ({
  page,
}) => {
  const workflows = "/api/v1/strategy/workflows";
  const childId = "drag:source";
  const childPath = workflows + "/" + encodeURIComponent(childId);
  const earlier = "a".repeat(64);
  const newer = "b".repeat(64);
  const catalog: { data: Graph; approval_hash: string }[] = [];
  const child: { retained?: Graph } = {};
  const reads: string[] = [];
  const writes: string[] = [];
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const req = route.request();
    const { pathname, search } = new URL(req.url());
    if (req.method() !== "GET") {
      writes.push(req.method() + " " + pathname);
      return route.fulfill({ status: 403, json: {} });
    }
    if (pathname === childPath + "/references") {
      reads.push(pathname + search);
      return route.fulfill({
        json: {
          retirement_blocked: false,
          truncated: false,
          incoming: [],
          outgoing: [],
          draft_incoming: [],
          versions: [3, 2, 1].map((version) => ({
            version,
            latest: version === 3,
            archived: version === 1,
            blocked: version === 2,
            approval_hash: version === 2 ? earlier : newer,
            created_at: "2026-12-17T00:00:00Z",
          })),
        },
      });
    }
    if (pathname === childPath) {
      reads.push(pathname + search);
      if (search === "?version=2" && child.retained)
        return route.fulfill({
          json: { data: child.retained, approval_hash: earlier },
        });
      return route.fulfill({ status: 404, json: {} });
    }
    return route.fulfill({
      json: { data: pathname === workflows ? catalog : [], next_cursor: null },
    });
  });
  await page.goto("/workflows");
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const exportButton = page.getByRole("button", {
    name: "JSON 내보내기",
    exact: true,
  });
  async function graph(): Promise<Graph> {
    await exportButton.click();
    return JSON.parse(await json.inputValue()) as Graph;
  }
  const root = {
    ...(await graph()),
    workflow_id: "drag-parent",
    name: "저장 부모",
  };
  child.retained = {
    ...root,
    workflow_id: childId,
    workflow_version: 2,
    name: "고정할 하위",
  };
  catalog.push(
    { data: root, approval_hash: "c".repeat(64) },
    {
      data: { ...child.retained, workflow_version: 3, name: "최신 하위" },
      approval_hash: newer,
    },
  );
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await page.getByRole("button", { name: "저장 부모 v1", exact: true }).click();
  await page.getByLabel("Workflow 이름", { exact: true }).fill("미저장 부모");
  const before = await graph();

  const panel = page.getByRole("region", { name: "저장 Workflow 삽입" });
  await expect(panel).toBeVisible();
  const pick = panel.getByRole("combobox", {
    name: "삽입할 Workflow",
    exact: true,
  });
  await expect(pick.locator('option[value="drag-parent"]')).toHaveCount(0);
  await pick.selectOption(childId);
  expect(reads).toEqual([]);
  await panel
    .getByRole("button", { name: "삽입 후보 버전 조회", exact: true })
    .click();
  const version = panel.getByRole("combobox", {
    name: "삽입할 저장 버전",
    exact: true,
  });
  await expect(version).toHaveValue("");
  await expect(version.locator('option[value="1"]')).toHaveCount(0);
  await version.selectOption("2");
  expect(reads).toEqual([childPath + "/references"]);
  await panel
    .getByRole("button", { name: "삽입 버전 확인", exact: true })
    .click();
  const drag = panel.getByText("저장 Workflow를 캔버스로 끌기", {
    exact: true,
  });
  await expect(drag).toHaveAttribute("draggable", "true");
  expect(await graph()).toEqual(before);

  await drag.dragTo(page.locator(".react-flow__pane"), {
    targetPosition: { x: 135, y: 100 },
  });
  const dropped = await graph();
  expect(dropped.nodes).toHaveLength(before.nodes.length + 1);
  const added = dropped.nodes.at(-1)!;
  expect(added).toEqual({
    node_type: "workflow_condition",
    node_schema_version: 1,
    node_id: expect.any(String),
    config: {
      workflow_id: childId,
      workflow_version: 2,
      approval_hash: earlier,
    },
  });
  expect(dropped).toEqual({
    ...before,
    nodes: [...before.nodes, added],
    presentation: {
      ...before.presentation,
      [added.node_id]: { x: expect.any(Number), y: expect.any(Number) },
    },
  });
  expect(reads).toEqual([childPath + "/references", childPath + "?version=2"]);
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  expect(await graph()).toEqual(before);
  await page.getByRole("button", { name: "다시 실행", exact: true }).click();
  expect(await graph()).toEqual(dropped);

  await panel
    .getByRole("button", { name: "고정 WorkflowCondition 추가", exact: true })
    .click();
  expect((await graph()).nodes).toHaveLength(before.nodes.length + 2);
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  expect(await graph()).toEqual(dropped);
  expect(reads).toEqual([childPath + "/references", childPath + "?version=2"]);
  expect(writes).toEqual([]);
});

test("pinned child inspector explicitly reads the applied revision without replacing the parent", async ({
  page,
}) => {
  const workflows = "/api/v1/strategy/workflows";
  const childId = "compare:child";
  const exact = workflows + "/" + encodeURIComponent(childId);
  const v1Hash = "a".repeat(64);
  const v2Hash = "b".repeat(64);
  const fixture: { parent?: Graph; child?: Graph } = {};
  const childReads: string[] = [];
  const writes: string[] = [];
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const req = route.request();
    const { pathname, search } = new URL(req.url());
    if (req.method() !== "GET") {
      writes.push(req.method() + " " + pathname);
      return route.fulfill({ status: 403, json: {} });
    }
    if (pathname === exact) {
      childReads.push(pathname + search);
      if (search === "?version=1" && fixture.child)
        return route.fulfill({
          json: { data: fixture.child, approval_hash: v1Hash },
        });
      return route.fulfill({
        status: 404,
        json: { detail: "private details" },
      });
    }
    return route.fulfill({
      json: {
        data:
          pathname === workflows && fixture.parent
            ? [{ data: fixture.parent, approval_hash: "f".repeat(64) }]
            : [],
        next_cursor: null,
      },
    });
  });
  await page.goto("/workflows");
  const exportButton = page.getByRole("button", { name: "JSON 내보내기" });
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  async function exportGraph(): Promise<Graph> {
    await exportButton.click();
    return JSON.parse(await json.inputValue()) as Graph;
  }
  const base = await exportGraph();
  const input = base.nodes[0]!;
  fixture.parent = {
    ...base,
    workflow_id: "fixture-parent",
    name: "저장 부모",
    nodes: [
      {
        node_id: input.node_id,
        node_type: "workflow_condition",
        node_schema_version: 1,
        config: {
          workflow_id: childId,
          workflow_version: 1,
          approval_hash: v1Hash,
        },
      },
      ...base.nodes.slice(1),
    ],
  };
  fixture.child = {
    ...base,
    workflow_id: childId,
    name: "고정된 하위 정의",
    nodes: [
      {
        node_id: "hold",
        node_type: "latch",
        node_schema_version: 1,
        config: { hits: 2 },
      },
      {
        node_id: "child-out",
        node_type: "condition_result",
        node_schema_version: 1,
        config: {},
      },
    ],
    edges: [
      {
        edge_id: "child-link",
        source_node_id: "hold",
        source_port: "result",
        target_node_id: "child-out",
        target_port: "condition",
      },
    ],
    presentation: {},
  };
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await page.getByRole("button", { name: "저장 부모 v1", exact: true }).click();
  await page.getByLabel("Workflow 이름", { exact: true }).fill("미저장 부모");
  const dirty = await exportGraph();
  const node = page.locator(
    '.react-flow__node[data-id="' + input.node_id + '"]',
  );
  await node.click();
  expect(childReads).toEqual([]);
  const preview = page.getByRole("button", {
    name: "하위 그래프 조회",
    exact: true,
  });
  await expect(preview).toBeEnabled();
  const version = page.getByLabel("고정 Workflow 버전", { exact: true });
  await version.fill("2");
  await page.getByLabel("고정 승인 해시", { exact: true }).fill(v2Hash);
  expect(childReads).toEqual([]);
  await preview.click();
  const result = page.getByRole("region", { name: "하위 그래프 조회 결과" });
  await expect(result).toContainText("고정된 하위 정의");
  await expect(result).toContainText(childId + " · v1");
  await expect(result).toContainText(v1Hash);
  await expect(result.getByRole("list", { name: "하위 노드" })).toContainText(
    "hold · latch",
  );
  await expect(result.getByRole("list", { name: "하위 연결" })).toContainText(
    "child-link · hold [result] → child-out [condition]",
  );
  expect(childReads).toEqual([exact + "?version=1"]);
  expect(await exportGraph()).toEqual(dirty);
  await expect(version).toHaveValue("2");
  await page.getByRole("button", { name: "설정 적용", exact: true }).click();
  await expect(result).toHaveCount(0);
  expect(childReads).toEqual([exact + "?version=1"]);
  await preview.click();
  const panel = page.getByRole("region", { name: "고정 하위 Workflow" });
  await expect(panel.getByRole("alert")).toBeVisible();
  await expect(panel).not.toContainText("private details");
  await expect(result).toHaveCount(0);
  expect(childReads).toEqual([exact + "?version=1", exact + "?version=2"]);
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  expect(await exportGraph()).toEqual(dirty);
  await expect(result).toHaveCount(0);
  expect(childReads).toEqual([exact + "?version=1", exact + "?version=2"]);
  expect(writes).toEqual([]);
});

test("whole-workflow retirement uses an aggregate read and keeps unsaved edits on conflict", async ({
  page,
}) => {
  const workflows = "/api/v1/strategy/workflows";
  const id = "retire-fixture";
  const path = workflows + "/" + id;
  const hash = "a".repeat(64);
  const stored: Graph[] = [];
  let aggregate = true;
  let latest = 101;
  let rejectRead = false;
  const calls: string[] = [];
  const reservationReads: string[] = [];
  const reservationPath = "/api/v1/strategy/run-reservations";
  const scope = "?blocking_workflow_id=" + id;
  let reservationResult: "available" | "foreign" | "empty" | "denied" =
    "available";
  const reservation = {
    run_id: "reservation-01",
    workflow_id: id,
    workflow_version: 1,
    status: "reserved",
    created_at: "2026-12-17T00:00:00Z",
    imported_at: null,
    released_at: null,
  };

  await page.addInitScript(() => {
    Object.defineProperty(document, "cookie", {
      get: () => "__Host-autoaxe-csrf=fixture-test",
    });
  });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const req = route.request();
    const { pathname, search } = new URL(req.url());
    const method = req.method();
    if (pathname === path + "/references" && method === "GET") {
      calls.push("GET " + pathname + search);
      if (rejectRead)
        return route.fulfill({
          status: 401,
          json: { detail: "private detail" },
        });
      return route.fulfill({
        json: {
          retirement_blocked: aggregate,
          truncated: true,
          incoming: [],
          outgoing: [],
          draft_incoming: [],
          versions: [
            {
              version: latest,
              approval_hash: hash,
              archived: false,
              latest: true,
              blocked: false,
              created_at: "2026-12-17T00:00:00Z",
            },
          ],
        },
      });
    }
    if (
      method === "GET" &&
      pathname === reservationPath &&
      new URLSearchParams(search).has("blocking_workflow_id")
    ) {
      reservationReads.push(pathname + search);
      if (reservationResult === "denied")
        return route.fulfill({
          status: 403,
          json: { detail: "private reservation error" },
        });
      if (reservationResult === "foreign")
        return route.fulfill({
          json: {
            data: [
              reservation,
              {
                ...reservation,
                run_id: "wrong-owner-record",
                workflow_id: "other-workflow",
              },
            ],
            next_cursor: null,
          },
        });
      if (reservationResult === "empty")
        return route.fulfill({ json: { data: [], next_cursor: null } });
      if (new URLSearchParams(search).has("after"))
        return route.fulfill({
          json: {
            data: [
              {
                ...reservation,
                run_id: "reservation-02",
                workflow_version: 44,
                status: "imported",
                imported_at: "2026-12-17T00:01:00Z",
              },
            ],
            next_cursor: null,
          },
        });
      return route.fulfill({
        json: { data: [reservation], next_cursor: reservation.run_id },
      });
    }
    if (method !== "GET") {
      calls.push(method + " " + pathname + search);
      expect(req.headers()["x-csrf-token"]).toBe("fixture-test");
      aggregate = true;
      return route.fulfill({ status: 409, json: { detail: "private detail" } });
    }
    return route.fulfill({
      json: {
        data:
          pathname === workflows
            ? stored.map((data) => ({ data, approval_hash: hash }))
            : [],
        next_cursor: null,
      },
    });
  });
  await page.goto("/workflows");
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const exportButton = page.getByRole("button", { name: "JSON 내보내기" });
  await exportButton.click();
  const base = JSON.parse(await json.inputValue()) as Graph;
  stored.push({
    ...base,
    workflow_id: id,
    workflow_version: 101,
    name: "보관 시험 정의",
  });
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await page.getByRole("button", { name: "보관 시험 정의 v101" }).click();
  const name = page.getByLabel("Workflow 이름");
  await name.fill("유지해야 할 미저장 편집");
  await exportButton.click();
  const dirty = await json.inputValue();
  const read = page.getByRole("button", {
    name: "참조 및 버전 조회",
    exact: true,
  });
  const retire = page.getByRole("button", { name: "보관", exact: true });

  const retirementReservations = page.getByRole("region", {
    name: "저장본 실행 예약 차단 근거",
    exact: true,
  });
  expect(calls).toEqual([]);
  expect(reservationReads).toEqual([]);
  await expect(retirementReservations).toHaveCount(0);
  await read.click();
  await expect(page.getByText(/v101 · LATEST · 참조 잠금 없음/)).toBeVisible();
  await expect(retire).toBeDisabled();
  const guard = page.getByRole("region", { name: "Workflow 보관" });
  await expect(guard).toContainText("보관 잠금");
  expect(calls).toEqual(["GET " + path + "/references"]);
  expect(reservationReads).toEqual([]);
  const openReservations = retirementReservations.getByRole("button", {
    name: "내 미해제 실행 예약 조회",
    exact: true,
  });
  const closeReservations = retirementReservations.getByRole("button", {
    name: "예약 차단 근거 닫기",
    exact: true,
  });
  await openReservations.click();
  await expect(retirementReservations.getByRole("listitem")).toHaveText(
    "reservation-01 · retire-fixture v1 · reserved",
  );
  await expect(
    retirementReservations.getByRole("button", { name: /복구|해제$/ }),
  ).toHaveCount(0);
  await retirementReservations
    .getByRole("button", { name: "다음 미해제 예약 페이지", exact: true })
    .click();
  await expect(retirementReservations.getByRole("listitem")).toHaveText(
    "reservation-02 · retire-fixture v44 · imported",
  );
  await closeReservations.click();
  await expect(retirementReservations.getByRole("listitem")).toHaveCount(0);

  for (const failure of ["foreign", "denied"] as const) {
    reservationResult = failure;
    await openReservations.click();
    await expect(retirementReservations.getByRole("alert")).toContainText(
      "내 미해제 실행 예약을 조회할 수 없습니다.",
    );
    await expect(retirementReservations).not.toContainText(
      /reservation-01|wrong-owner-record|private reservation error/,
    );
    await expect(retire).toBeDisabled();
    await closeReservations.click();
  }

  reservationResult = "empty";
  await openReservations.click();
  await expect(retirementReservations).toContainText(
    "이 페이지에 표시할 내 미해제 실행 예약이 없습니다.",
  );
  await expect(retire).toBeDisabled();
  await expect(name).toHaveValue("유지해야 할 미저장 편집");
  expect(reservationReads).toEqual([
    reservationPath + scope,
    reservationPath + scope + "&after=reservation-01",
    reservationPath + scope,
    reservationPath + scope,
    reservationPath + scope,
  ]);

  aggregate = false;
  await read.click();
  await expect(retire).toBeEnabled();
  await expect(retirementReservations).toHaveCount(0);
  page.once("dialog", (dialog) => dialog.dismiss());
  await retire.click();
  expect(calls).toEqual(Array(2).fill("GET " + path + "/references"));
  page.once("dialog", (dialog) => dialog.accept());
  await retire.click();
  await expect(retire).toBeDisabled();
  await expect(guard).toContainText("보관 잠금");
  await expect(
    page.getByRole("alert").filter({ hasText: "보관하지 못했습니다" }),
  ).toBeVisible();
  await expect(page.getByText("고정 버전 v101 · " + hash)).toBeVisible();
  await expect(name).toHaveValue("유지해야 할 미저장 편집");
  await exportButton.click();
  await expect(json).toHaveValue(dirty);
  await page.getByRole("button", { name: "실행 취소", exact: true }).click();
  await expect(name).toHaveValue("보관 시험 정의");
  await page.getByRole("button", { name: "다시 실행", exact: true }).click();
  await expect(name).toHaveValue("유지해야 할 미저장 편집");
  await expect
    .poll(() => calls)
    .toEqual([
      "GET " + path + "/references",
      "GET " + path + "/references",
      "DELETE " + path + "?expected_version=101",
      "GET " + path + "/references",
    ]);
  aggregate = false;
  latest = 102;
  await read.click();
  await expect(guard).toContainText("선택한 저장 버전과 최신 버전이 다릅니다");
  await expect(retire).toBeDisabled();
  rejectRead = true;
  await read.click();
  await expect(retire).toBeDisabled();
  await expect(
    page.getByRole("alert").filter({ hasText: "다시 조회" }),
  ).toBeVisible();
  await expect(page.getByText("private detail")).toHaveCount(0);
  expect(calls.filter((call) => call.startsWith("DELETE"))).toHaveLength(1);
});

test("retained version comparison uses only the exact selected GETs and leaves the editor untouched", async ({
  page,
}) => {
  const root = "/api/v1/strategy/workflows";
  const id = "saved-compare";
  const hashes = ["a", "b", "c", "d"].map((value) => value.repeat(64));
  const records: { data: Graph; approval_hash: string }[] = [];
  const requests: string[] = [];
  let denied = false;
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (route) => {
    const request = route.request();
    const { pathname, search } = new URL(request.url());
    requests.push(request.method() + " " + pathname + search);
    if (request.method() !== "GET")
      return route.fulfill({ status: 409, json: {} });
    if (pathname === root + "/" + id + "/references")
      return route.fulfill({
        json: {
          incoming: [],
          outgoing: [],
          truncated: false,
          versions: hashes.map((approval_hash, index) => ({
            version: index + 1,
            approval_hash,
            archived: index === 0,
            latest: index === 3,
            blocked: index === 1,
            created_at: "2026-11-25T16:00:00Z",
          })),
        },
      });
    if (pathname === root + "/" + id) {
      if (search === "?version=2") return route.fulfill({ json: records[1] });
      if (search === "?version=3" && !denied)
        return route.fulfill({ json: records[2] });
      return route.fulfill({
        status: 403,
        json: { detail: "private failure" },
      });
    }
    return route.fulfill({
      json: {
        data: pathname === root ? records.slice(-1) : [],
        next_cursor: null,
      },
    });
  });
  await page.goto("/workflows");
  const exportButton = page.getByRole("button", { name: "JSON 내보내기" });
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  await exportButton.click();
  const base = JSON.parse(await json.inputValue()) as Graph;
  hashes.forEach((approval_hash, index) => {
    records.push({
      approval_hash,
      data: {
        ...base,
        workflow_id: id,
        workflow_version: index + 1,
        name: "저장된 예시",
        priority: 10 + index,
      },
    });
  });
  await page.getByRole("button", { name: "검색", exact: true }).click();
  await page.getByRole("button", { name: "저장된 예시 v4" }).click();
  const name = page.getByLabel("Workflow 이름");
  await name.fill("아직 저장하지 않은 초안");
  await exportButton.click();
  const dirty = await json.inputValue();
  requests.length = 0;
  const references = page.getByRole("button", { name: "참조 및 버전 조회" });
  await references.click();
  const from = page.getByLabel("비교 기준 버전");
  const to = page.getByLabel("비교 대상 버전");
  const compare = page.getByRole("button", { name: "두 버전 비교" });
  await expect(from).toHaveValue("");
  await expect(to).toHaveValue("");
  await expect(from.locator('option[value="1"]')).toHaveCount(0);
  await from.selectOption("2");
  await to.selectOption("2");
  await expect(compare).toBeDisabled();
  await to.selectOption("3");
  expect(requests).toEqual(["GET " + root + "/" + id + "/references"]);
  const expected = [2, 3].map(
    (v) => "GET " + root + "/" + id + "?version=" + v,
  );
  requests.length = 0;
  await compare.click();
  const result = page.getByRole("region", { name: "버전 비교 결과" });
  await expect(result).toContainText("v2 → v3");
  await expect(result).toContainText("priority");
  await expect(result).toContainText(hashes[1]!);
  await expect(result).toContainText(hashes[2]!);
  expect(requests.sort()).toEqual(expected);
  await to.selectOption("4");
  await expect(result).toHaveCount(0);
  await to.selectOption("3");
  await expect(result).toHaveCount(0);
  denied = true;
  requests.length = 0;
  await compare.click();
  const panel = page.getByRole("region", { name: "저장 버전 비교" });
  await expect(panel.getByRole("alert")).toBeVisible();
  await expect(panel).not.toContainText("private failure");
  await expect(result).toHaveCount(0);
  await expect(name).toHaveValue("아직 저장하지 않은 초안");
  await expect(page.getByText("고정 버전 v4 · " + hashes[3])).toBeVisible();
  await exportButton.click();
  await expect(json).toHaveValue(dirty);
  expect(requests.sort()).toEqual(expected);
  await references.click();
  await expect(from).toHaveValue("");
  await expect(panel.getByRole("alert")).toHaveCount(0);
});

test("selected-node alignment edits only presentation and remains undoable", async ({
  page,
}) => {
  const first = "first";
  const second = "second";
  const out = "unselected";
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "align-root",
    workflow_version: 1,
    name: "정렬 고정 정의",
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
        node_type: "indicator",
        node_id: first,
        node_schema_version: 1,
        config: {
          series_id: "fixture-signal",
          unit: "index",
          freshness_seconds: 60,
          threshold: "10",
          operator: "GTE",
          trigger: "level",
        },
      },
      {
        node_type: "latch",
        node_id: second,
        node_schema_version: 1,
        config: { hits: 2, expires_seconds: 60 },
      },
      {
        node_type: "condition_result",
        node_id: out,
        node_schema_version: 1,
        config: {},
      },
    ],
    edges: [
      {
        edge_id: "first-second",
        source_node_id: first,
        source_port: "result",
        target_node_id: second,
        target_port: "condition",
      },
      {
        edge_id: "second-out",
        source_node_id: second,
        source_port: "result",
        target_node_id: out,
        target_port: "condition",
      },
    ],
    presentation: {
      [first]: { x: 31, y: 217 },
      [second]: { x: 347, y: 101 },
      [out]: { x: -103, y: -71 },
    },
  };
  const approval = "a".repeat(64);
  const mutations: string[] = [];
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", { value: undefined });
  });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const request = route.request();
    if (request.method() !== "GET") {
      mutations.push(request.method() + " " + new URL(request.url()).pathname);
      return route.fulfill({ status: 409, json: {} });
    }
    return route.fulfill({
      json: {
        data: new URL(request.url()).pathname.endsWith("/workflows")
          ? [{ data: graph, approval_hash: approval }]
          : [],
        next_cursor: null,
      },
    });
  });
  await page.goto("/workflows");
  await page
    .getByRole("button", { name: graph.name + " v1", exact: true })
    .click();
  const pinned = page.getByText("고정 버전 v1 · " + approval, { exact: true });
  await expect(pinned).toBeVisible();
  const firstNode = page.locator('.react-flow__node[data-id="first"]');
  const secondNode = page.locator('.react-flow__node[data-id="second"]');
  async function selectPair() {
    await firstNode.click();
    await secondNode.click({ modifiers: ["Control"] });
    await expect(page.getByText(/선택 2개/)).toBeVisible();
  }
  async function exported(): Promise<Graph> {
    await page
      .getByRole("button", { name: "JSON 내보내기", exact: true })
      .click();
    return JSON.parse(
      await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
    ) as Graph;
  }
  const left = page.getByRole("button", { name: "왼쪽 정렬", exact: true });
  const top = page.getByRole("button", { name: "위쪽 정렬", exact: true });
  const undo = page.getByRole("button", { name: "실행 취소", exact: true });
  const redo = page.getByRole("button", { name: "다시 실행", exact: true });
  const before = await exported();
  expect(before).toEqual(graph);
  await selectPair();
  await expect(left).toBeVisible();
  await expect(top).toBeEnabled();

  // Alignment uses the selected graph coordinates even with drag snapping on.
  await page.getByLabel("격자 스냅", { exact: true }).check();
  await left.click();
  const alignedLeft = {
    ...graph,
    presentation: { ...graph.presentation, [second]: { x: 31, y: 101 } },
  };
  expect(await exported()).toEqual(alignedLeft);
  await expect(page.getByText(/선택 2개/)).toBeVisible();
  await expect
    .poll(async () => {
      const [a, b] = await Promise.all([
        firstNode.boundingBox(),
        secondNode.boundingBox(),
      ]);
      return a && b ? Math.abs(a.x - b.x) : Number.POSITIVE_INFINITY;
    })
    .toBeLessThan(1);
  await left.click(); // Already aligned: must not push another history entry.
  await undo.click();
  expect(await exported()).toEqual(before);
  await expect(undo).toBeDisabled();
  await redo.click();
  expect(await exported()).toEqual(alignedLeft);

  // Undo an unrelated edit so a redo exists while the pair is aligned.
  await page.getByLabel("Workflow 이름").fill("임시 이름");
  await undo.click();
  expect(await exported()).toEqual(alignedLeft);
  await expect(redo).toBeEnabled();
  await selectPair();
  await left.click();
  await expect(redo).toBeEnabled();
  await undo.click();

  await selectPair();
  await top.click();
  expect(await exported()).toEqual({
    ...graph,
    presentation: { ...graph.presentation, [first]: { x: 31, y: 101 } },
  });
  await expect
    .poll(async () => {
      const [a, b] = await Promise.all([
        firstNode.boundingBox(),
        secondNode.boundingBox(),
      ]);
      return a && b ? Math.abs(a.y - b.y) : Number.POSITIVE_INFINITY;
    })
    .toBeLessThan(1);
  await expect(page.getByText(/선택 2개/)).toBeVisible();
  await expect(pinned).toBeVisible();
  await undo.click();
  expect(await exported()).toEqual(before);
  await expect(undo).toBeDisabled();
  await expect(left).toBeDisabled();
  await expect(top).toBeDisabled();
  await firstNode.click();
  await expect(page.getByText(/선택 1개/)).toBeVisible();
  await expect(left).toBeDisabled();
  await expect(top).toBeDisabled();
  expect(mutations).toEqual([]);
});

test("group editing validates weights, reorders members and rejects stale aggregate responses", async ({
  page,
}) => {
  const record: GroupRecord = {
    checksum: "a".repeat(64),
    data: {
      schema_version: 1,
      group_id: "fixture-group",
      version: 2,
      name: "Pinned group",
      description: "",
      tags: [],
      weighting_method: "fixed",
      members: [
        {
          instrument_id: "XNAS:NVDA:equity",
          exchange: "XNAS",
          currency: "USD",
          instrument_type: "equity",
          weight: "1",
        },
        {
          instrument_id: "ARCX:QLD:etf",
          exchange: "ARCX",
          currency: "USD",
          instrument_type: "etf",
          weight: "2",
        },
      ],
    },
  };
  await page.route("**/api/v1/auth/session", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (r) =>
    r.fulfill({ json: { data: [], next_cursor: null } }),
  );
  await page.route("**/api/v1/strategy/groups", (r) =>
    r.fulfill({ json: { data: [record], next_cursor: null } }),
  );
  // This is an entirely mocked HTTP preview, not an authenticated HTTPS
  // roundtrip. Inject only the fixture cookie accessor; production cookie
  // and CSRF enforcement are exercised by the separate actual HTTPS test.
  await page.addInitScript(() => {
    Object.defineProperty(document, "cookie", {
      configurable: true,
      get: () => "__Host-autoaxe-csrf=fixture-test",
    });
  });
  await page.goto("/groups");
  await page.getByRole("button", { name: /Pinned group · v2/ }).click();
  await page.getByRole("button", { name: "종목 위로 이동 2" }).click();
  expect(await page.getByLabel("종목 ID 1", { exact: true }).inputValue()).toBe(
    "ARCX:QLD:etf",
  );
  await page.getByLabel("구성종목 검색").fill("NVDA");
  await expect(page.getByLabel("종목 ID 1", { exact: true })).toHaveCount(0);
  await expect(page.getByLabel("종목 ID 2", { exact: true })).toHaveValue(
    "XNAS:NVDA:equity",
  );
  await page.getByLabel("구성종목 검색").fill("");
  await page.getByLabel("가중치 1").fill("1000000000000.0000000001");
  await expect(
    page.getByRole("button", { name: "버전 저장", exact: true }),
  ).toBeDisabled();
  await page.getByLabel("가중치 1").fill("2");
  await expect(
    page.getByRole("button", { name: "버전 저장", exact: true }),
  ).toBeEnabled();
  await page
    .getByRole("button", { name: "JSON 내보내기", exact: true })
    .click();
  const exported = JSON.parse(
    await page
      .getByLabel("JSON 가져오기 / 내보내기", { exact: true })
      .inputValue(),
  ) as StockGroup;
  expect(exported.members.map((m) => m.instrument_id)).toEqual([
    "ARCX:QLD:etf",
    "XNAS:NVDA:equity",
  ]);
  await page.getByRole("button", { name: "예제 입력 생성" }).click();
  const sample = page.getByLabel("합성 그룹 입력 JSON");
  const body = JSON.parse(await sample.inputValue());
  expect(
    body.samples.map((m: { instrument_id: string }) => m.instrument_id),
  ).toEqual(record.data.members.map((m) => m.instrument_id));
  const response = {
    group_id: record.data.group_id,
    version: 2,
    group_checksum: record.checksum,
    policy_checksum: "b".repeat(64),
    policy: {
      ...body.policy,
      adjustment: "unadjusted",
      max_age_seconds: 60,
      max_skew_seconds: 5,
      partial: false,
      min_count: 1,
      min_coverage: "100",
      min_weight_coverage: "100",
      epsilon: "0",
      threshold: "0",
      threshold_operator: "GTE",
    },
    quality: "fixture",
    reason: null,
    valid_count: 2,
    total_count: 2,
    coverage: "100",
    weight_coverage: "100",
    excluded: {},
    input_refs: {},
    returns: {},
    metrics: { GROUP_AVG_RETURN: "1" },
  };
  let release: () => void = () => {};
  const delayed = new Promise<void>((resolve) => {
    release = resolve;
  });
  let requested: () => void = () => {};
  const started = new Promise<void>((resolve) => {
    requested = resolve;
  });
  await page.route(
    "**/api/v1/strategy/groups/fixture-group/aggregate",
    async (route) => {
      expect(route.request().headers()["x-csrf-token"]).toBe("fixture-test");
      requested();
      await delayed;
      await route.fulfill({ json: response });
    },
    { times: 1 },
  );
  const calculate = page.getByRole("button", { name: "계산", exact: true });
  await calculate.click();
  await started;
  await page.getByLabel("최대 관측 나이 (초)").fill("120");
  const edited = JSON.parse(await sample.inputValue());
  expect(edited.policy.max_age_seconds).toBe(120);
  expect(edited.previous).toEqual(body.previous);
  expect(edited.samples).toEqual(body.samples);
  release();
  await expect(calculate).toBeEnabled();
  await expect(page.getByText(/품질: fixture/)).toHaveCount(0);
  await page.getByLabel("최소 종목 coverage (%)").fill("100.00000000000001");
  const invalidRequests: string[] = [];
  const captureInvalid = (request: import("@playwright/test").Request) => {
    if (request.url().endsWith("/aggregate") && request.method() === "POST")
      invalidRequests.push(request.url());
  };
  page.on("request", captureInvalid);
  await calculate.click();
  await expect(page.locator(".strategy-error")).toContainText("min_coverage");
  expect(invalidRequests).toEqual([]);
  page.off("request", captureInvalid);
  await sample.fill(JSON.stringify(body));
  await page.route(
    "**/api/v1/strategy/groups/fixture-group/aggregate",
    (r) => r.fulfill({ json: { ...response, version: 1 } }),
    { times: 1 },
  );
  await calculate.click();
  await expect(
    page.getByText("합성 그룹 응답의 버전 또는 평가 정책이 일치하지 않습니다."),
  ).toBeVisible();
  await expect(page.getByText(/품질: fixture/)).toHaveCount(0);
  await page.route(
    "**/api/v1/strategy/groups/fixture-group/aggregate",
    (r) => r.fulfill({ json: response }),
    { times: 1 },
  );
  await calculate.click();
  await expect(page.getByText(/품질: fixture/)).toBeVisible();
  await sample.fill(JSON.stringify({ ...body, version: 1 }));
  await expect(page.getByText(/품질: fixture/)).toHaveCount(0);
  await calculate.click();
  await expect(
    page.getByText("합성 입력은 현재 저장된 그룹 버전과 일치해야 합니다."),
  ).toBeVisible();
});

test("released Mixed run keeps its pinned history and cannot start a new run", async ({
  page,
}) => {
  await checkReleasedHistory(page, "mixed");
});

test("released Group run keeps its pinned history and cannot start a new run", async ({
  page,
}) => {
  await checkReleasedHistory(page, "group");
});

test("released Ingress run keeps its pinned history and cannot start a new run", async ({
  page,
}) => {
  await checkReleasedHistory(page, "ingress");
});

async function checkReleasedHistory(
  page: Page,
  lane: "mixed" | "group" | "ingress",
) {
  const mixed = lane === "mixed";
  const ingress = lane === "ingress";
  const nested = mixed || ingress;
  const label = ingress ? "시장" : mixed ? "혼합" : "그룹";
  const at = "2026-11-25T16:00:00Z";
  const parent = lane.toLowerCase() + "-parent";
  const run = "stopped-" + lane + "-run";
  const childId = lane + "-child";
  const approval = "a".repeat(64);
  const childApproval = "b".repeat(64);
  const call: Extract<
    Graph["nodes"][number],
    { node_type: "workflow_condition" }
  > = {
    node_id: "due-child",
    node_type: "workflow_condition",
    node_schema_version: 1,
    config: {
      workflow_id: childId,
      workflow_version: 1,
      approval_hash: childApproval,
    },
  };
  const signal: Graph["nodes"][number] = {
    node_id: "group-signal",
    node_type: "group_condition",
    node_schema_version: 1,
    config: {
      group_id: "recorded-group",
      group_version: 1,
      group_checksum: "b".repeat(64),
      policy_checksum: "f".repeat(64),
      metric: "GROUP_AVG_RETURN",
      freshness_seconds: 10,
      operator: "GTE",
      threshold: "0",
      trigger: "level",
    },
  };
  const graph: Graph = {
    schema_version: 2,
    mode: "DRY_RUN",
    fixture_only: true,
    name: label + " 조건",
    workflow_id: parent,
    workflow_version: 1,
    priority: 50,
    reset_policy: {
      business_days: 1,
      calendar_id: "XNYS",
      calendar_version: "fixture-1",
      timezone: "America/New_York",
    },
    nodes: [nested ? call : signal],
    edges: [],
  };
  const v1 = { data: graph, approval_hash: approval };
  const v2 = {
    data: {
      ...graph,
      workflow_version: 2,
      nodes: nested
        ? [
            {
              ...call,
              config: {
                ...call.config,
                workflow_version: 2,
                approval_hash: "f".repeat(64),
              },
            },
          ]
        : [signal],
    },
    approval_hash: "c".repeat(64),
  };
  const clock = { status: "manual", due_now: false };
  const state = {
    run_id: run,
    stopped: true,
    stop_reason: "operator",
    evaluation_seq: 0,
    reset_epoch: 0,
    emitted: [],
    pending: {},
  };
  const frame = {
    status: "stopped",
    ordinal: 6,
    request_id: "original-6",
    frame_hash: "d".repeat(64),
    evaluated_at: at,
    frame_kind: "ready",
    checkpoint_ordinal: 4,
    execution_allowed: false,
    poll_recent_seconds: 120,
    polls: [],
  };
  const outcome = {
    raw: "FALSE",
    effective: "FALSE",
    reason: "fixture",
    hits: 0,
    value: null,
    input_refs: [],
  };
  const history =
    "/dry-runs/" +
    run +
    (ingress ? "/ingress-history" : "/" + lane + "-sequence");
  const ingressNodes = { "due-child": outcome };
  const ingressView = {
    status: frame.status,
    reason: "operator",
    ordinal: frame.ordinal,
    frame_hash: frame.frame_hash,
    approval_hash: approval,
    evaluated_at: at,
    frame_kind: "market",
    execution_allowed: false,
    poll_recent_seconds: 120,
    polls: [],
    series: [],
    historical: {
      execution_allowed: false,
      reset_epoch: 0,
      source_quality_ok: true,
      nodes: ingressNodes,
    },
  };
  const refs = [6, 5, 4, 3, 2, 1].map((ordinal) => ({
    ordinal,
    request_id: "original-" + ordinal,
    frame_hash: ordinal === 6 ? frame.frame_hash : String(ordinal).repeat(64),
    as_of:
      ordinal === 6
        ? at
        : new Date(Date.parse(at) - (6 - ordinal) * 1000).toISOString(),
    reason: ordinal === 5 ? (nested ? "clock" : "unknown") : "ready",
  }));
  function ingressRef({ ordinal, frame_hash, as_of }: (typeof refs)[number]) {
    return {
      ordinal,
      frame_hash,
      as_of,
      frame_kind: ordinal === 5 ? "clock" : "market",
    };
  }
  const reads = () =>
    requests
      .filter((r) => r.path.startsWith(history))
      .map(({ method, path, search }) => ({ method, path: path + search }));
  const requests: { method: string; path: string; search: string }[] = [];
  let includeLifecycle = true;
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", { value: undefined });
  });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (route) => {
    const method = route.request().method();
    const url = new URL(route.request().url());
    const path = url.pathname.replace("/api/v1/strategy", "");
    requests.push({ method, path, search: url.search });
    if (method !== "GET") {
      return route.fulfill({ status: 409, json: {} });
    }
    const responses: Record<string, unknown> = {
      "/workflows": { data: [v2], next_cursor: null },
      "/dry-runs": {
        mode: "DRY_RUN",
        as_of: at,
        active_definitions: 0,
        active_runs: 0,
        clock_pool_healthy: false,
        inbox_pool_healthy: false,
        data: [
          {
            run_id: run,
            name: graph.name,
            workflow_id: graph.workflow_id,
            workflow_version: 1,
            status: "STOPPED",
            evaluation_seq: 0,
            reset_epoch: 0,
            pending_count: 0,
            intent_count: 0,
          },
        ],
        next_cursor: null,
      },
      ["/dry-runs/" + run + "/detail"]: {
        definition: v1,
        state,
        clock,
        latest: null,
        committed_enrolled: true,
        ...(includeLifecycle
          ? { reservation_status: "released", definition_archived: true }
          : {}),
      },
      ["/dry-runs/" + run + "/live-view"]: {
        mode: "DRY_RUN",
        as_of: at,
        ...state,
        workflow_id: graph.workflow_id,
        workflow_version: 1,
        approval_hash: approval,
        nodes: [],
        condition_summary: [],
        clock,
        committed_enrolled: true,
        ...(ingress
          ? { committed: ingressView }
          : mixed
            ? { committed_mixed: frame }
            : { committed_group: frame }),
      },
      [history]: {
        run_id: run,
        workflow_id: graph.workflow_id,
        workflow_version: 1,
        approval_hash: approval,
        data: ingress ? refs.map(ingressRef) : refs,
        next_cursor: null,
      },
    };
    for (const ref of refs) {
      const rejected = !nested && ref.reason === "unknown";
      const nodes = {
        [nested ? "due-child" : "group-signal"]: rejected
          ? {
              ...outcome,
              raw: "UNKNOWN",
              effective: "UNKNOWN",
              reason: "refresh_rejected",
            }
          : ingress && ref.ordinal < 6
            ? {
                ...outcome,
                reason:
                  ref.ordinal === 5 ? "clock_fixture" : "older_market_fixture",
              }
            : outcome,
      };
      responses[history + "/" + (ingress ? ref.ordinal : ref.request_id)] = {
        ...(ingress
          ? { ...ingressRef(ref), approval_hash: approval, reset_epoch: 0 }
          : {
              ...ref,
              mode: "committed_" + lane + "_condition_sequence",
              result_hash: "e".repeat(64),
            }),
        run_id: run,
        source_quality_ok: ref.reason === "ready",
        execution_allowed: false,
        ...(rejected
          ? {
              refresh_generation: "f".repeat(64),
              refresh_reason: "unsupported_group_transport",
            }
          : {}),
        nodes,
        paths: [
          {
            path: [],
            workflow_id: graph.workflow_id,
            workflow_version: 1,
            approval_hash: approval,
            reset_epoch: 0,
            nodes,
            edges: [],
            ...(mixed ? { condition_counts: { fulfilled: 1, total: 1 } } : {}),
          },
          {
            path: ["due-child"],
            workflow_id: childId,
            workflow_version: 1,
            approval_hash: childApproval,
            reset_epoch: 0,
            nodes:
              mixed && ref.ordinal === 4
                ? {
                    held: { ...outcome, effective: "TRUE", hits: 2 },
                    unresolved: {
                      ...outcome,
                      raw: "TRUE",
                      effective: "UNKNOWN",
                      hits: 9,
                    },
                    result: outcome,
                  }
                : { result: outcome },
            edges: [],
            ...(mixed
              ? {
                  condition_counts:
                    ref.ordinal === 4
                      ? { fulfilled: 1, total: 2 }
                      : ref.ordinal === 6
                        ? { fulfilled: 0, total: 1 }
                        : { fulfilled: 1, total: 1 },
                }
              : {}),
          },
        ].slice(0, nested && ref.reason === "ready" ? 2 : 1),
      };
    }
    return route.fulfill(
      path in responses ? { json: responses[path] } : { status: 404, json: {} },
    );
  });
  await page.goto("/workflows");
  const start = page.getByRole("button", {
    name: "합성 실행 시작",
    exact: true,
  });
  const latest = page.getByRole("button", {
    name: graph.name + " v2",
    exact: true,
  });
  await latest.click();
  await expect(start).toBeEnabled();

  const historical = page.getByRole("button", {
    name: graph.name + " v1 · " + run,
  });
  await historical.click();
  const monitor = page.getByRole("region", {
    name: "확정 " + label + " 조건 모니터링",
  });
  const live = monitor.getByText(
    "등록 상태 stopped · " + (ingress ? "별도" : label) + " 평가 #6",
  );
  await expect(live).toBeVisible();
  await expect(start).toBeDisabled();
  await expect(
    page.getByText("중단된 확정 실행 · 기록 조회 전용"),
  ).toBeVisible();
  await expect(page.getByText("예약 참조 해제", { exact: true })).toBeVisible();
  await expect(
    page.getByText("고정 정의 보관됨", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Stop", exact: true }),
  ).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "평가", exact: true }),
  ).toHaveCount(0);
  await expect(page.getByLabel("합성 평가 입력 JSON")).toHaveCount(0);
  expect(reads()).toEqual([]);
  const list = monitor.getByRole("button", {
    name: label + " 평가 목록 조회",
  });
  await expect(list).toBeVisible();
  const latestReads = mixed
    ? [{ method: "GET", path: history + "/original-6" }]
    : [];
  if (mixed) {
    await monitor
      .getByRole("button", { name: "원본 검증 및 상세 조건 조회" })
      .click();
    const child = monitor.getByText("due-child · " + childId + " v1", {
      exact: true,
    });
    await child.click();
    await expect(
      monitor.getByRole("group", { name: "직접 호출 감사 노드 집계" }),
    ).toHaveCount(0);
    await expect(
      monitor.getByRole("group", { name: "직접 호출 감사 조건식 집계" }),
    ).toHaveCount(0);
    expect(reads()).toEqual(latestReads);
  }
  await list.click();
  const select = monitor.getByLabel("과거 " + label + " 평가", {
    exact: true,
  });
  const replay = monitor.getByRole("button", {
    name: "원본 검증 및 상세 조건 조회",
  });
  const audit = monitor.getByRole("region", {
    name: "과거 평가 경로 감사",
  });
  await expect(select).toHaveValue("");
  const expected = [
    ...latestReads,
    { method: "GET", path: history + "?limit=10" },
  ];
  for (const ordinal of mixed ? [4, 5, 6, 3] : [4, 5, 6]) {
    await select.selectOption(String(ordinal));
    await expect(audit).toHaveCount(0);
    expect(reads()).toEqual(expected);
    await replay.click();
    const kind =
      ordinal === 5
        ? nested
          ? "clock"
          : "unknown"
        : ingress
          ? "market"
          : "ready";
    await expect(
      monitor.getByText("선택한 평가 #" + ordinal + " · " + kind, {
        exact: false,
      }),
    ).toBeVisible();
    await expect(
      audit.getByText("최상위 Workflow · " + parent + " v1"),
    ).toBeVisible();
    await expect(audit.getByText("리셋 주기 0 · " + approval)).toBeVisible();
    const child = audit.getByText("due-child · " + childId + " v1", {
      exact: true,
    });
    if (!nested || ordinal === 5) {
      await expect(child).toHaveCount(0);
    } else {
      await child.click();
      await expect(
        audit.getByText("리셋 주기 0 · " + childApproval),
      ).toBeVisible();
    }
    await expect(audit.getByText(/ v2/)).toHaveCount(0);
    const directCount = audit.getByRole("group", {
      name: "직접 호출 감사 노드 집계",
      exact: true,
    });
    if (mixed && ordinal !== 5) {
      await expect(directCount).toHaveText(
        ordinal === 4
          ? "유효 TRUE 1 / 감사 노드 3"
          : "유효 TRUE 0 / 감사 노드 1",
      );
    } else {
      await expect(directCount).toHaveCount(0);
    }
    const conditionCount = audit.getByRole("group", {
      name: "직접 호출 감사 조건식 집계",
      exact: true,
    });
    if (mixed && (ordinal === 4 || ordinal === 6)) {
      await expect(conditionCount).toHaveText(
        ordinal === 4 ? "유효 충족 1 / 조건식 2" : "유효 충족 0 / 조건식 1",
      );
    } else {
      await expect(conditionCount).toHaveCount(0);
    }
    const blocked = monitor.getByText(
      /갱신 차단 · unsupported_group_transport/,
    );
    if (kind === "unknown") await expect(blocked).toBeVisible();
    else await expect(blocked).toHaveCount(0);
    if (ingress) {
      const older = monitor.getByText(/older_market_fixture/);
      if (ordinal === 4) await expect(older).toBeVisible();
      else await expect(older).toHaveCount(0);
      await expect(
        monitor.getByText("마지막 확정 평가 기록 (과거)"),
      ).toBeVisible();
    }
    await expect(live).toBeVisible();
    await expect(start).toBeDisabled();
    expected.push({
      method: "GET",
      path:
        history +
        "/" +
        (ingress ? ordinal : "original-" + ordinal) +
        (mixed && kind === "ready" ? "?condition_counts=true" : ""),
    });
    expect(reads()).toEqual(expected);
  }

  await latest.click();
  await expect(start).toBeEnabled();
  await expect(audit).toHaveCount(0);
  await expect(select).toHaveCount(0);

  // An older detail response can prove Stop, not release or archive.
  includeLifecycle = false;
  await historical.click();
  await expect(
    page.getByText("중단된 확정 실행 · 기록 조회 전용"),
  ).toBeVisible();
  await expect(start).toBeDisabled();
  await expect(page.getByText("예약 참조 해제", { exact: true })).toHaveCount(
    0,
  );
  await expect(page.getByText("고정 정의 보관됨", { exact: true })).toHaveCount(
    0,
  );
  expect(requests.filter((r) => r.method !== "GET")).toEqual([]);
  expect(requests.filter((r) => r.path.startsWith("/workflows/"))).toEqual([]);
  expect(
    requests.filter(
      (r) =>
        /\/(group-sequence|mixed-sequence|ingress-history)/.test(r.path) &&
        !r.path.startsWith(history),
    ),
  ).toEqual([]);
}

test("canvas branch directions and path text use only the matching last fixture result", async ({
  page,
}) => {
  const out = (id: string): Graph["nodes"][number] => ({
    node_id: id,
    node_type: "condition_result",
    node_schema_version: 1,
    config: {},
  });
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "canvas-branch-root",
    workflow_version: 1,
    name: "합성 분기 표시",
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
        node_id: "sample",
        node_type: "indicator",
        node_schema_version: 1,
        config: {
          series_id: "fixture-branch-signal",
          unit: "index",
          threshold: "10",
          operator: "GTE",
          trigger: "level",
          freshness_seconds: 60,
        },
      },
      {
        node_id: "fork-choice",
        node_type: "branch",
        node_schema_version: 1,
        config: {},
      },
      out("up"),
      out("down"),
      out("unconfirmed"),
    ],
    edges: [
      {
        edge_id: "input-branch",
        source_node_id: "sample",
        source_port: "result",
        target_node_id: "fork-choice",
        target_port: "condition",
      },
      ...(["true", "false", "unknown"] as const).map((port, index) => ({
        edge_id: "choice-" + port,
        source_node_id: "fork-choice",
        source_port: port,
        target_node_id: ["up", "down", "unconfirmed"][index]!,
        target_port: "condition" as const,
      })),
    ],
    presentation: {
      sample: { x: 45, y: 180 },
      "fork-choice": { x: 300, y: 180 },
      up: { x: 570, y: 40 },
      down: { x: 570, y: 180 },
      unconfirmed: { x: 570, y: 320 },
    },
  };
  const definition = { data: graph, approval_hash: "e".repeat(64) };
  const other = {
    data: { ...graph, workflow_id: "separate-root", name: "다른 합성 분기" },
    approval_hash: "b".repeat(64),
  };
  const at = "2026-11-27T15:00:00.123456Z";
  const nextAt = "2026-11-28T00:00:01.654321+09:00";
  const runAt = "2026-11-27T15:00:10Z";
  const runId = "canvas-branch-run";
  const state: EvaluationResult["state"] = {
    run_id: runId,
    stopped: false,
    evaluation_seq: 1,
    evaluation_at: at,
    emitted: [],
    refresh_attempted: [],
    reset_epoch: 0,
  };
  const node = (effective: EvaluationResult["nodes"][string]["effective"]) => ({
    raw: effective,
    effective,
    reason: "fixture",
    hits: 0,
    input_refs: [],
  });
  const activeNodes: EvaluationResult["nodes"] = {
    sample: node("TRUE"),
    "fork-choice": node("TRUE"),
    up: node("TRUE"),
    down: node("SKIPPED"),
    unconfirmed: node("UNEVALUATED"),
  };
  const unknownNodes: EvaluationResult["nodes"] = {
    sample: node("UNKNOWN"),
    "fork-choice": node("UNKNOWN"),
    up: node("SKIPPED"),
    down: node("SKIPPED"),
    unconfirmed: node("TRUE"),
  };
  let liveState = { ...state, evaluation_at: runAt };
  let latest: EvaluationResult = {
    state,
    nodes: activeNodes,
    refresh_requests: [],
    new_intents: [],
    source_quality_ok: true,
  };
  let stopped = false;
  let detailReads = 0;
  let holdDetail: Promise<void> | undefined;
  const writes: string[] = [];
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", { value: undefined });
  });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (request.method() !== "GET") {
      writes.push(request.method() + " " + path);
      return route.fulfill({ status: 409, json: {} });
    }
    if (path.endsWith("/dry-runs/" + runId + "/detail")) {
      detailReads++;
      if (holdDetail) await holdDetail;
      return route.fulfill({
        json: {
          state: { ...liveState, stopped },
          definition,
          latest,
          clock: { status: "manual" },
          committed_enrolled: false,
        },
      });
    }
    if (path.endsWith("/workflows"))
      return route.fulfill({
        json: { data: [definition, other], next_cursor: null },
      });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/workflows");
  await page
    .getByRole("button", { name: graph.name + " v1", exact: true })
    .click();
  const edge = (id: string) =>
    page.locator('.react-flow__edge[data-id="' + id + '"]');
  const label = (id: string, expected: string) =>
    expect(edge(id).locator(".react-flow__edge-text")).toHaveText(expected);
  const legend = page.locator(".workflow-canvas .workflow-path-legend");
  const shownTime = legend.locator("time");
  const noStamp = async () => {
    await expect(legend).not.toContainText(/마지막 합성 평가 #/);
    await expect(shownTime).toHaveCount(0);
    await expect(legend).not.toContainText("평가 시각 확인 불가");
  };
  const verifyStamp = async (ordinal: number, expectedAt: string) => {
    await expect(legend).toContainText("마지막 합성 평가 #" + ordinal);
    await expect(legend).toContainText("서버 평가 시각");
    await expect(shownTime).toHaveAttribute("datetime", expectedAt);
    await expect(shownTime).toHaveText(expectedAt);
    await expect(legend).not.toContainText(runAt);
  };
  const waiting = async () => {
    await label("choice-true", "TRUE · 미평가 · UNEVALUATED");
    await label("choice-false", "FALSE · 미평가 · UNEVALUATED");
    await label("choice-unknown", "UNKNOWN · 미평가 · UNEVALUATED");
    await noStamp();
  };
  await waiting();
  const path = edge("choice-true").locator(".react-flow__edge-path");
  await expect(path).toHaveAttribute("marker-end", /^url\(/);
  await expect(
    edge("input-branch").locator(".react-flow__edge-path"),
  ).toHaveAttribute("marker-end", /^url\(/);
  await expect(path).not.toHaveAttribute("marker-start", /url\(/);
  const marker = await path.evaluate((target) => {
    const id = target.getAttribute("marker-end")?.match(/#([^'")]+)/)?.[1];
    const marker = id && document.getElementById(id);
    return marker
      ? [
          marker.localName,
          marker.getAttribute("orient"),
          marker.querySelector("polyline")?.getAttribute("class"),
        ]
      : [];
  });
  expect(marker).toEqual(["marker", "auto-start-reverse", "arrowclosed"]);
  await expect(
    edge("input-branch").locator(".react-flow__edge-text"),
  ).toHaveCount(0);
  expect(detailReads).toBe(0);

  const view = page.getByRole("button", { name: "실행 조회", exact: true });
  const openDetail = async () => {
    const expected = detailReads + 1;
    await page.getByLabel("실행 ID").fill(runId);
    await view.click();
    await expect.poll(() => detailReads).toBe(expected);
    await expect(view).toBeEnabled();
  };
  await openDetail();
  await label("choice-true", "TRUE · 평가 경로");
  await verifyStamp(1, at);
  await label("choice-false", "FALSE · 미선택 · SKIPPED");
  await label("choice-unknown", "UNKNOWN · 미평가 · UNEVALUATED");
  await expect(edge("choice-true")).toHaveClass(/workflow-path-evaluated/);
  await expect(edge("choice-false")).toHaveClass(/workflow-path-skipped/);
  await expect(edge("choice-true")).toHaveAttribute(
    "aria-label",
    "fork-choice → up · TRUE · 평가 경로",
  );
  await expect(edge("choice-false")).toHaveAttribute(
    "aria-label",
    "fork-choice → down · FALSE · 미선택 · SKIPPED",
  );

  const undo = page.getByRole("button", { name: "실행 취소", exact: true });
  const layoutNode = page.locator('.react-flow__node[data-id="sample"]');
  await layoutNode.focus();
  await page.keyboard.press("Enter");
  await expect(layoutNode).toHaveClass(/selected/);
  const position = await layoutNode.evaluate(
    (node) => (node as HTMLElement).style.transform,
  );
  await page.keyboard.press("ArrowRight");
  await expect
    .poll(() =>
      layoutNode.evaluate((node) => (node as HTMLElement).style.transform),
    )
    .not.toBe(position);
  await verifyStamp(1, at);
  await undo.click();
  await verifyStamp(1, at);

  await page.getByLabel("Workflow 이름").fill("일치하지 않는 편집본");
  await waiting();
  await undo.click();
  await label("choice-true", "TRUE · 평가 경로");
  await verifyStamp(1, at);
  expect(detailReads).toBe(1);

  // This refresh is pinned to the old definition even if another saved graph
  // with the same canvas node IDs is opened before the reply.
  let finishDetail!: () => void;
  holdDetail = new Promise<void>((resolve) => {
    finishDetail = resolve;
  });
  await page.getByRole("button", { name: "시계 및 실행 상태 조회" }).click();
  await expect.poll(() => detailReads).toBe(2);
  await page
    .getByRole("button", { name: other.data.name + " v1", exact: true })
    .click();
  const editorName = page.getByLabel("Workflow 이름", { exact: true });
  await expect(editorName).toHaveValue(other.data.name);
  await editorName.fill("조회 중에 편집한 다른 저장본");
  await waiting();
  finishDetail();
  holdDetail = undefined;
  await expect(
    page.getByRole("button", { name: "검색", exact: true }),
  ).toBeEnabled();
  await expect(
    page.getByText(/canvas-branch-run · MANUAL FIXTURE/),
  ).toHaveCount(0);
  await expect(page.getByLabel("실시간 실행 상태")).toHaveCount(0);
  await expect(editorName).toHaveValue("조회 중에 편집한 다른 저장본");
  await waiting();
  await expect(edge("choice-true")).toHaveClass(/workflow-path-unevaluated/);

  liveState = { ...liveState, evaluation_seq: 2 };
  const second = { ...state, evaluation_seq: 2, evaluation_at: nextAt };
  latest = { ...latest, nodes: unknownNodes, state: second };
  await openDetail();
  await label("choice-unknown", "UNKNOWN · 평가 경로");
  await label("choice-true", "TRUE · 미선택 · SKIPPED");
  await verifyStamp(2, nextAt);
  for (const badTime of [null, "2026-02-30T15:00:00Z"]) {
    latest = { ...latest, state: { ...second, evaluation_at: badTime } };
    await openDetail();
    await label("choice-unknown", "UNKNOWN · 평가 경로");
    await expect(legend).toContainText("마지막 합성 평가 #2");
    await expect(legend).toContainText("평가 시각 확인 불가");
    await expect(legend).not.toContainText(runAt);
    await expect(shownTime).toHaveCount(0);
  }
  latest = { ...latest, state: { ...second, run_id: "other-run" } };
  await openDetail();
  await waiting();
  latest = { ...latest, state: { ...second, evaluation_seq: 1 } };
  await openDetail();
  await waiting();
  latest = { ...latest, state: second };
  stopped = true;
  await openDetail();
  await expect(page.getByText(/canvas-branch-run · STOPPED/)).toBeVisible();
  await waiting();
  await page
    .getByRole("button", { name: graph.name + " v1", exact: true })
    .click();
  await waiting();

  await page
    .getByRole("button", { name: "JSON 내보내기", exact: true })
    .click();
  const exported = JSON.parse(
    await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
  ) as Graph;
  expect(exported).toEqual(graph);
  expect(detailReads).toBe(8);
  expect(writes).toEqual([]);
});

test("keyboard copy, paste and history stay in the focused local Workflow canvas", async ({
  page,
}) => {
  const childConfig = {
    workflow_id: "clipboard-child",
    workflow_version: 3,
    approval_hash: "a".repeat(64),
  };
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "keyboard-parent",
    workflow_version: 1,
    name: "키보드 복사 대상",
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
        node_id: "pinned",
        node_type: "workflow_condition",
        node_schema_version: 1,
        config: childConfig,
      },
      {
        node_id: "keep",
        node_type: "latch",
        node_schema_version: 1,
        config: { hits: 2, expires_seconds: 60 },
      },
      {
        node_id: "unselected",
        node_type: "condition_result",
        node_schema_version: 1,
        config: {},
      },
    ],
    edges: [
      {
        edge_id: "internal",
        source_node_id: "pinned",
        source_port: "result",
        target_node_id: "keep",
        target_port: "condition",
      },
      {
        edge_id: "external",
        source_node_id: "keep",
        source_port: "result",
        target_node_id: "unselected",
        target_port: "condition",
      },
    ],
    presentation: {
      pinned: { x: 72, y: 127 },
      keep: { x: 320, y: 210 },
      unselected: { x: 580, y: 127 },
    },
  };
  const catalog = "/api/v1/strategy/workflows";
  const requests: string[] = [];
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", { value: undefined });
    // Native browser defaults cannot read or replace the host clipboard in this fixture.
    document.addEventListener("copy", (event) => event.preventDefault());
    document.addEventListener("paste", (event) => event.preventDefault());
    Object.defineProperty(navigator, "clipboard", {
      get() {
        throw new Error("Workflow canvas must not access the system clipboard");
      },
    });
  });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const { pathname: path, search } = new URL(route.request().url());
    const method = route.request().method();
    // These monitor polls already run when the page mounts, before a canvas action.
    if (
      method === "GET" &&
      path === "/api/v1/strategy/dry-runs" &&
      ["?after=&limit=1", "?after=&limit=20"].includes(search)
    )
      return route.fulfill({
        json: {
          mode: "DRY_RUN",
          active_definitions: 0,
          active_runs: 0,
          data: [],
          next_cursor: null,
        },
      });
    requests.push(method + " " + path + search);
    return method === "GET" && path === catalog
      ? route.fulfill({
          json: {
            data: [{ data: graph, approval_hash: "b".repeat(64) }],
            next_cursor: null,
          },
        })
      : route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/workflows");
  const open = page.getByRole("button", {
    name: graph.name + " v1",
    exact: true,
  });
  await open.click();
  const node = (id: string) =>
    page.locator('.react-flow__node[data-id="' + id + '"]');
  const paste = page.getByRole("button", { name: "붙여넣기", exact: true });
  const undo = page.getByRole("button", { name: "실행 취소", exact: true });
  const redo = page.getByRole("button", { name: "다시 실행", exact: true });
  const all = page.locator(".react-flow__node");
  const canvas = page.getByRole("region", { name: "Workflow 캔버스" });
  const shortcut = (
    target: Locator,
    key: string,
    options: Pick<
      KeyboardEventInit,
      "ctrlKey" | "metaKey" | "altKey" | "shiftKey" | "repeat" | "isComposing"
    > = {},
  ) =>
    target.evaluate(
      (el, init) => el.dispatchEvent(new KeyboardEvent("keydown", init)),
      { key, ctrlKey: true, bubbles: true, cancelable: true, ...options },
    );
  await expect(all).toHaveCount(3);
  await expect(paste).toBeDisabled();
  await node("pinned").click();
  await node("keep").click({ modifiers: ["Control"] });
  await expect(page.getByText(/선택 2개/)).toBeVisible();
  await node("keep").focus();
  await shortcut(node("keep"), "c");
  await expect(paste).toBeEnabled();
  await expect(undo).toBeDisabled();

  const name = page.getByLabel("Workflow 이름");
  await name.focus();
  expect(await shortcut(name, "v")).toBe(true);
  await expect(name).toHaveValue(graph.name);
  await expect(all).toHaveCount(3);
  await page.getByRole("button", { name: "서버 초안 조회" }).focus();
  await page.keyboard.press("Tab");
  await expect(canvas).toBeFocused();
  await expect(canvas.getByText(/Ctrl\/Cmd\+C 복사/)).toBeVisible();
  await expect(canvas).toHaveAttribute(
    "aria-keyshortcuts",
    /Control\+C Meta\+C/,
  );
  await page.keyboard.press("Tab");
  await expect(canvas).not.toBeFocused();
  await canvas.focus();
  for (const ignored of [
    { repeat: true },
    { isComposing: true },
    { shiftKey: true },
    { altKey: true },
    { metaKey: true },
    { ctrlKey: false },
  ])
    expect(await shortcut(canvas, "v", ignored)).toBe(true);
  await expect(all).toHaveCount(3);
  await canvas.evaluate((target) => {
    const range = target.ownerDocument.createRange();
    range.selectNodeContents(target.querySelector(".workflow-path-legend")!);
    const selection = target.ownerDocument.getSelection();
    selection?.removeAllRanges();
    selection?.addRange(range);
  });
  expect(await shortcut(canvas, "c")).toBe(true);
  expect(await shortcut(canvas, "v")).toBe(true);
  expect(
    await canvas.evaluate((target) => {
      const selection = target.ownerDocument.getSelection();
      const nativeTextStillSelected = selection?.isCollapsed === false;
      selection?.removeAllRanges();
      return nativeTextStillSelected;
    }),
  ).toBe(true);
  await page.keyboard.press("Control+c");
  await page.keyboard.press("Control+v");
  await expect(all).toHaveCount(5);

  async function exported(): Promise<Graph> {
    await page
      .getByRole("button", { name: "JSON 내보내기", exact: true })
      .click();
    return JSON.parse(
      await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
    ) as Graph;
  }
  const after = await exported();
  const nested = after.nodes[3]!;
  const held = after.nodes[4]!;
  expect(after.nodes.slice(0, 3)).toEqual(graph.nodes);
  expect(after.nodes.slice(3)).toEqual([
    { ...graph.nodes[0], node_id: nested.node_id },
    { ...graph.nodes[1], node_id: held.node_id },
  ]);
  const link = after.edges[2]!;
  expect(
    new Set([
      ...after.nodes.map((n) => n.node_id),
      ...after.edges.map((e) => e.edge_id),
    ]).size,
  ).toBe(8);
  expect(after.edges).toEqual([
    ...graph.edges,
    {
      ...graph.edges[0],
      edge_id: link.edge_id,
      source_node_id: nested.node_id,
      target_node_id: held.node_id,
    },
  ]);
  expect(after.presentation).toEqual({
    ...graph.presentation,
    [nested.node_id]: { x: 102, y: 157 },
    [held.node_id]: { x: 350, y: 240 },
  });
  await name.focus();
  expect(await shortcut(name, "z")).toBe(true);
  await expect(all).toHaveCount(5);
  await canvas.focus();
  expect(
    await canvas.evaluate((target) => {
      const doc = target.ownerDocument;
      const range = doc.createRange();
      range.selectNodeContents(target.querySelector(".workflow-path-legend")!);
      const selection = doc.getSelection();
      selection?.removeAllRanges();
      selection?.addRange(range);
      const allowed = target.dispatchEvent(
        new KeyboardEvent("keydown", {
          key: "z",
          ctrlKey: true,
          bubbles: true,
          cancelable: true,
        }),
      );
      const selected = selection?.isCollapsed === false;
      selection?.removeAllRanges();
      return [allowed, selected];
    }),
  ).toEqual([true, true]);
  await expect(all).toHaveCount(5);

  // The shortcut removes the very node that is focused; the next chord needs no refocus.
  await node(nested.node_id).focus();
  await expect(node(nested.node_id)).toBeFocused();
  await page.keyboard.press("Control+z");
  await expect(all).toHaveCount(3);
  await expect(canvas).toBeFocused();
  await expect(page.getByText(/선택 0개/)).toBeVisible();
  await expect(undo).toBeDisabled();
  await expect(redo).toBeEnabled();
  expect(await shortcut(canvas, "z")).toBe(true);
  expect(await shortcut(canvas, "y", { ctrlKey: false, metaKey: true })).toBe(
    true,
  );
  await page.keyboard.press("Control+y");
  await expect(all).toHaveCount(5);
  await expect(redo).toBeDisabled();
  expect(await shortcut(canvas, "y")).toBe(true);
  expect(await exported()).toEqual(after);

  const clonedEdge = page.locator(
    '.react-flow__edge[data-id="' + link.edge_id + '"]',
  );
  await clonedEdge.focus();
  await expect(clonedEdge).toBeFocused();
  await page.keyboard.press("Meta+z");
  await expect(all).toHaveCount(3);
  await expect(canvas).toBeFocused();
  await page.keyboard.press("Meta+Shift+z");
  await expect(all).toHaveCount(5);
  expect(await exported()).toEqual(after);
  await expect(canvas).toHaveAttribute(
    "aria-keyshortcuts",
    /Control\+Z Meta\+Z Control\+Shift\+Z Meta\+Shift\+Z Control\+Y/,
  );

  // Surviving wrappers retain focus across a history jump.
  await node("keep").focus();
  await page.keyboard.press("Control+z");
  await expect(all).toHaveCount(3);
  await expect(node("keep")).toBeFocused();
  await page.keyboard.press("Control+Shift+z");
  await expect(node("keep")).toBeFocused();
  expect(await exported()).toEqual(after);

  await undo.click();
  await expect(all).toHaveCount(3);
  expect(await exported()).toEqual(graph);
  await canvas.focus();
  await page.keyboard.press("Meta+v");
  await expect(all).toHaveCount(5);
  await expect(redo).toBeDisabled();
  await undo.click();
  await expect(all).toHaveCount(3);
  await expect(redo).toBeEnabled();

  // Reopening the same stored definition starts a new local clipboard scope.
  await open.click();
  await expect(paste).toBeDisabled();
  await expect(undo).toBeDisabled();
  await expect(redo).toBeDisabled();
  await canvas.focus();
  expect(await shortcut(canvas, "z")).toBe(true);
  expect(await shortcut(canvas, "y")).toBe(true);
  expect(await shortcut(canvas, "v", { metaKey: true, ctrlKey: false })).toBe(
    true,
  );
  await expect(all).toHaveCount(3);
  expect(requests).toEqual(["GET " + catalog]);
});

async function portConnectionFixture(page: Page) {
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "keyboard-port-root",
    workflow_version: 1,
    name: "포트 편집 예제",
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
        node_id: "feed",
        node_type: "indicator",
        node_schema_version: 1,
        config: {
          series_id: "fixture-port-feed",
          unit: "index",
          threshold: "10",
          operator: "GTE",
          trigger: "level",
          freshness_seconds: 60,
        },
      },
      {
        node_id: "predicate",
        node_type: "branch",
        node_schema_version: 1,
        config: {},
      },
      {
        node_id: "choose",
        node_type: "switch",
        node_schema_version: 1,
        config: { case_count: 3 },
      },
      {
        node_id: "safety-stop",
        node_type: "stop",
        node_schema_version: 1,
        config: {},
      },
      {
        node_id: "out",
        node_type: "condition_result",
        node_schema_version: 1,
        config: {},
      },
    ],
    edges: [
      {
        edge_id: "feed-branch",
        source_node_id: "feed",
        source_port: "result",
        target_node_id: "predicate",
        target_port: "condition",
      },
      {
        edge_id: "first-case",
        source_node_id: "feed",
        source_port: "result",
        target_node_id: "choose",
        target_port: "case_1",
      },
    ],
    presentation: {
      feed: { x: 67, y: 100 },
      predicate: { x: 275, y: 240 },
      choose: { x: 520, y: 130 },
      "safety-stop": { x: 760, y: 240 },
      out: { x: 760, y: 50 },
    },
  };
  const catalog = "/api/v1/strategy/workflows";
  const requests: string[] = [];
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.addInitScript(() => {
    Object.defineProperty(window, "EventSource", { value: undefined });
  });
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const { pathname, search } = new URL(route.request().url());
    const method = route.request().method();
    if (
      method === "GET" &&
      pathname === "/api/v1/strategy/dry-runs" &&
      ["?after=&limit=1", "?after=&limit=20"].includes(search)
    )
      return route.fulfill({
        json: {
          mode: "DRY_RUN",
          data: [],
          active_definitions: 0,
          active_runs: 0,
          next_cursor: null,
        },
      });
    requests.push(method + " " + pathname + search);
    return method === "GET" && pathname === catalog
      ? route.fulfill({
          json: {
            data: [{ data: graph, approval_hash: "b".repeat(64) }],
            next_cursor: null,
          },
        })
      : route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/workflows");
  const open = page.getByRole("button", {
    name: graph.name + " v1",
    exact: true,
  });
  await open.click();
  const disclosure = page.getByText("포트 연결", { exact: true });
  await expect(disclosure).toBeVisible();
  await disclosure.focus();
  await page.keyboard.press("Enter");
  const panel = page.getByRole("region", { name: "편집기 포트 연결" });
  const from = panel.getByLabel("출발 노드");
  const output = panel.getByLabel("출력 포트");
  const to = panel.getByLabel("도착 노드");
  const input = panel.getByLabel("입력 포트");
  const add = panel.getByRole("button", { name: "연결 추가", exact: true });
  const undo = page.getByRole("button", { name: "실행 취소", exact: true });
  async function exported(): Promise<Graph> {
    await page
      .getByRole("button", { name: "JSON 내보내기", exact: true })
      .click();
    return JSON.parse(
      await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
    ) as Graph;
  }
  async function choosePorts(
    source: string,
    port: string,
    target: string,
    destination: string,
  ) {
    await from.selectOption(source);
    await output.selectOption(port);
    await to.selectOption(target);
    await input.selectOption(destination);
    await add.click();
  }
  return {
    graph,
    catalog,
    requests,
    open,
    panel,
    from,
    output,
    to,
    input,
    add,
    undo,
    exported,
    choosePorts,
  };
}

test("explicit keyboard port connection edits only the current local Workflow draft", async ({
  page,
}) => {
  const {
    graph,
    catalog,
    requests,
    open,
    panel,
    from,
    output,
    to,
    input,
    add,
    undo,
    exported,
    choosePorts,
  } = await portConnectionFixture(page);
  await expect(add).toBeDisabled();
  await expect(from.locator('option[value="out"]')).toHaveCount(0);
  await expect(output).toBeDisabled();
  await expect(input).toBeDisabled();
  await page.keyboard.press("Tab");
  await expect(from).toBeFocused();
  await from.selectOption("predicate");
  await page.keyboard.press("Tab");
  await expect(output).toBeFocused();
  await output.selectOption("true");
  await page.keyboard.press("Tab");
  await expect(to).toBeFocused();
  await to.selectOption("choose");
  await page.keyboard.press("Tab");
  await expect(input).toBeFocused();
  await expect(
    input.getByRole("option", { name: "activation", exact: true }),
  ).toHaveCount(0);
  await input.selectOption("case_2");
  await expect(undo).toBeDisabled();
  await page.keyboard.press("Tab");
  await expect(add).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(panel.getByRole("status")).toHaveText(
    "현재 초안에 연결을 추가했습니다.",
  );

  const connected = await exported();
  expect(connected.edges).toHaveLength(3);
  const added = connected.edges.at(-1)!;
  expect(graph.edges.some((edge) => edge.edge_id === added.edge_id)).toBe(
    false,
  );
  expect(connected).toEqual({
    ...graph,
    edges: [
      ...graph.edges,
      {
        edge_id: added.edge_id,
        source_node_id: "predicate",
        target_node_id: "choose",
        source_port: "true",
        target_port: "case_2",
      },
    ],
  });
  await expect(
    page.locator('.react-flow__edge[data-id="' + added.edge_id + '"]'),
  ).toHaveAttribute("aria-label", /predicate → choose · TRUE → case_2/);
  await add.click();
  await expect(panel.getByRole("alert")).toHaveText(
    "이미 존재하는 연결입니다.",
  );

  await choosePorts("feed", "result", "choose", "case_2");
  await expect(panel.getByRole("alert")).toHaveText(
    "이미 연결된 단일 입력 포트입니다.",
  );
  await choosePorts("choose", "default", "feed", "activation");
  await expect(panel.getByRole("alert")).toHaveText(
    "순환 연결은 허용되지 않습니다.",
  );
  await choosePorts("predicate", "false", "safety-stop", "condition");
  await expect(panel.getByRole("alert")).toHaveText(
    "중단 경로는 실행 분기·활성화 연결과 독립적이어야 합니다.",
  );
  expect(await exported()).toEqual(connected);
  await undo.click();
  await expect(undo).toBeDisabled();
  await expect(panel.getByRole("alert")).toHaveCount(0);
  expect(await exported()).toEqual(graph);
  await page.getByRole("button", { name: "다시 실행", exact: true }).click();
  expect(await exported()).toEqual(connected);
  await expect(panel.getByRole("alert")).toHaveCount(0);

  await from.selectOption("predicate");
  await output.selectOption("unknown");
  await to.selectOption("choose");
  await input.selectOption("case_3");
  const switchNode = page.locator('.react-flow__node[data-id="choose"]');
  await switchNode.focus();
  await page.keyboard.press("Enter");
  await page.getByLabel("분기 수").fill("2");
  await page.getByRole("button", { name: "설정 적용", exact: true }).click();
  await expect(add).toBeDisabled();
  await to.selectOption("choose");
  await expect(
    input.getByRole("option", { name: "case_3", exact: true }),
  ).toHaveCount(0);
  await expect(input).toHaveValue("");
  await undo.click();
  await to.selectOption("choose");
  await expect(
    input.getByRole("option", { name: "case_3", exact: true }),
  ).toHaveCount(1);
  await expect(add).toBeDisabled();

  await from.selectOption("predicate");
  await output.selectOption("unknown");
  await input.selectOption("case_3");
  await expect(add).toBeEnabled();
  await open.click();
  await expect(from).toHaveValue("");
  await expect(to).toHaveValue("");
  await expect(add).toBeDisabled();
  expect(await exported()).toEqual(graph);

  expect(requests).toEqual(["GET " + catalog]);
});

test("native port gestures keep their own load and still draw valid local connections", async ({
  page,
}) => {
  const { graph, catalog, requests, open, panel, undo, exported, choosePorts } =
    await portConnectionFixture(page);
  const origin = page.locator(
    '.react-flow__handle.source[data-nodeid="predicate"][data-handleid="unknown"]',
  );
  const destination = page.locator(
    '.react-flow__handle.target[data-nodeid="choose"][data-handleid="case_3"]',
  );
  const fit = page.locator(".react-flow__controls-fitview");
  await fit.click();
  await origin.click();
  await expect(origin).toHaveClass(/clickconnecting/);
  await choosePorts("predicate", "unknown", "choose", "case_3");
  await expect(panel.getByRole("alert")).toHaveText(
    "진행 중인 편집이 끝난 뒤 다시 시도하세요.",
  );
  expect(await exported()).toEqual(graph);
  await open.click();
  await fit.click();
  await expect(origin).toHaveClass(/clickconnecting/);
  await destination.click();
  await expect(
    page
      .getByRole("alert")
      .filter({ hasText: "진행 중인 편집이 끝난 뒤 다시 시도하세요." }),
  ).toBeVisible();
  expect(await exported()).toEqual(graph);

  // A fresh click-to-click gesture and a physical handle drag both remain valid.
  await origin.click();
  await destination.click();
  await expect(page.locator(".react-flow__edge")).toHaveCount(3);
  await undo.click();
  await expect(page.locator(".react-flow__edge")).toHaveCount(2);
  await fit.click();
  await origin.evaluate((element) =>
    element.scrollIntoView({ block: "center", inline: "nearest" }),
  );
  const center = (locator: Locator) =>
    locator.evaluate((element) => {
      const box = element.getBoundingClientRect();
      const x = box.x + box.width / 2;
      const y = box.y + box.height / 2;
      const hit = element.ownerDocument.elementFromPoint(x, y);
      return { x, y, owned: !!hit && element.contains(hit) };
    });
  const trace = await page.evaluateHandle(() => {
    const records: {
      type: string;
      x: number;
      y: number;
      buttons: number;
      trusted: boolean;
      nodeId?: string;
      port?: string;
    }[] = [];
    const record = (event: MouseEvent) => {
      if (event.type === "mousemove" && !event.buttons) return;
      const handle =
        event.target instanceof Element
          ? event.target.closest<HTMLElement>(".react-flow__handle")
          : null;
      records.push({
        type: event.type,
        x: event.clientX,
        y: event.clientY,
        buttons: event.buttons,
        trusted: event.isTrusted,
        nodeId: handle?.dataset.nodeid,
        port: handle?.dataset.handleid,
      });
    };
    const types = ["mousedown", "mousemove", "mouseup"] as const;
    for (const type of types) document.addEventListener(type, record, true);
    return {
      records,
      dispose: () => {
        for (const type of types)
          document.removeEventListener(type, record, true);
      },
    };
  });
  await origin.hover();
  const start = await center(origin);
  const end = await center(destination);
  expect([start, end], "physical connection handles").toMatchObject([
    { owned: true },
    { owned: true },
  ]);
  await page.mouse.down();
  try {
    const down = await trace.evaluate(({ records }) =>
      records.find(({ type }) => type === "mousedown"),
    );
    expect(down, "actual native mousedown handle").toMatchObject({
      nodeId: "predicate",
      port: "unknown",
      buttons: 1,
      trusted: true,
    });
    if (!down) throw Error("native connection did not start");
    await page.mouse.move(
      down.x + (end.x - down.x) / 8,
      down.y + (end.y - down.y) / 8,
    );
    const firstMove = await trace.evaluate(({ records }) => records);
    expect(
      firstMove.some(
        ({ type, buttons }) => type === "mousemove" && buttons === 1,
      ),
    ).toBe(true);
    await expect(
      origin,
      `connection start trace: ${JSON.stringify(firstMove)}`,
    ).toHaveClass(/connectingfrom/);
    const liveEnd = await center(destination);
    expect(
      liveEnd,
      "current destination before final pointer moves",
    ).toMatchObject({ owned: true });
    await page.mouse.move(liveEnd.x, liveEnd.y, { steps: 7 });
    const drag = await trace.evaluate(({ records }) => records);
    await expect(
      origin,
      `held connection trace: ${JSON.stringify(drag)}`,
    ).toHaveClass(/connectingfrom/);
  } finally {
    await page.mouse.up();
  }
  const up = await trace.evaluate(({ records, dispose }) => {
    dispose();
    return records.find(({ type }) => type === "mouseup");
  });
  expect(up, "actual native mouseup handle").toMatchObject({
    nodeId: "choose",
    port: "case_3",
    buttons: 0,
    trusted: true,
  });
  await expect(page.locator(".react-flow__edge")).toHaveCount(3);
  await undo.click();
  expect(await exported()).toEqual(graph);
  expect(requests).toEqual(["GET " + catalog]);
});

test("the inspector disconnects exactly one existing port edge without selecting a canvas line", async ({
  page,
}) => {
  const { graph, catalog, requests, open, undo, exported, choosePorts } =
    await portConnectionFixture(page);

  await choosePorts("feed", "result", "choose", "case_2");
  const connected = await exported();
  const peer = graph.edges.find((edge) => edge.edge_id === "first-case")!;
  const chosen = connected.edges.at(-1)!;
  expect(chosen).toMatchObject({
    source_node_id: peer.source_node_id,
    target_node_id: peer.target_node_id,
    target_port: "case_2",
  });
  expect(chosen.edge_id).not.toBe(peer.edge_id);

  const panel = page.getByRole("region", { name: "편집기 연결 분리" });
  await expect(panel).toBeVisible();
  const select = panel.getByLabel("삭제할 연결");
  const remove = panel.getByRole("button", {
    name: "선택한 연결 삭제",
    exact: true,
  });
  const redo = page.getByRole("button", { name: "다시 실행", exact: true });
  await expect(select).toHaveValue("");
  await expect(remove).toBeDisabled();
  await expect(
    select.locator('option[value="' + peer.edge_id + '"]'),
  ).toHaveText("feed/result → choose/case_1 · 연결 ID first-case");
  await expect(
    select.locator('option[value="' + chosen.edge_id + '"]'),
  ).toHaveText("feed/result → choose/case_2 · 연결 ID " + chosen.edge_id);

  await page.locator('.react-flow__node[data-id="predicate"]').focus();
  await page.keyboard.press("Enter");
  await expect(page.getByText(/선택 1개/)).toBeVisible();
  await select.focus();
  await page.keyboard.press("End");
  await expect(select).toHaveValue(chosen.edge_id);
  await page.keyboard.press("Tab");
  await expect(remove).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(panel.getByRole("status")).toHaveText(
    "현재 초안에서 선택한 연결을 삭제했습니다.",
  );
  await expect(page.getByText(/선택 1개/)).toBeVisible();
  await expect(remove).toBeDisabled();
  expect(await exported()).toEqual(graph);

  await undo.click();
  expect(await exported()).toEqual(connected);
  await expect(select).toHaveValue("");
  await expect(remove).toBeDisabled();
  await expect(panel.getByRole("status")).toHaveCount(0);
  await redo.click();
  expect(await exported()).toEqual(graph);
  await expect(remove).toBeDisabled();
  await expect(panel.getByRole("status")).toHaveCount(0);

  // A changed local draft or fresh load must not rearm the same existing edge ID.
  await select.selectOption(peer.edge_id);
  await expect(remove).toBeEnabled();
  await page.getByLabel("Workflow 이름").fill("다른 편집 상태");
  await expect(select).toHaveValue("");
  await undo.click();
  await expect(remove).toBeDisabled();
  await select.selectOption(peer.edge_id);
  await open.click();
  await expect(select).toHaveValue("");
  await expect(remove).toBeDisabled();
  await expect(undo).toBeDisabled();
  expect(await exported()).toEqual(graph);
  expect(requests).toEqual(["GET " + catalog]);
});

async function mockWorkflowFrames(page: Page) {
  await page.addInitScript(() => {
    const clients = new Map<string, EventTarget>();
    class FixtureWorkflowStream extends EventTarget {
      onerror: (() => void) | null = null;
      constructor(private url: string) {
        super();
        clients.set(url, this);
      }
      close() {
        if (clients.get(this.url) === this) clients.delete(this.url);
      }
    }
    Object.defineProperty(window, "EventSource", {
      value: FixtureWorkflowStream,
    });
    Object.defineProperty(window, "emitWorkflowFrame", {
      value(path: string, event: string, frame: unknown) {
        const stream = clients.get("/api/v1/strategy" + path);
        if (!stream) return false;
        stream.dispatchEvent(
          new MessageEvent(event, {
            data: JSON.stringify(frame),
          }),
        );
        return true;
      },
    });
  });
  return async (path: string, event: string, frame: unknown) =>
    page.evaluate(
      ({ path, event, frame }) => {
        const fixture = window as typeof window & {
          emitWorkflowFrame: (
            path: string,
            event: string,
            frame: unknown,
          ) => boolean;
        };
        return fixture.emitWorkflowFrame(path, event, frame);
      },
      { path, event, frame },
    );
}

test("Workflow monitor separates the accepted snapshot time from later server contact", async ({
  page,
}) => {
  const snapshotAt = "2026-12-01T01:02:03.123456Z";
  const heartbeatAt = "2026-12-01T01:02:05.234567Z";
  const deltaAt = "2026-12-01T01:02:07.345678Z";
  const restAt = "2026-12-01T01:02:09.456789Z";
  const evaluationAt = "2026-12-01T01:02:01Z";
  const ownerRun = "run-exact-evidence";
  const wrongRun = "unrelated-run";
  const approval = "a".repeat(64);
  const graph: Graph = {
    schema_version: 2,
    mode: "DRY_RUN",
    fixture_only: true,
    name: "합성 근거",
    workflow_id: "monitor-evidence",
    workflow_version: 1,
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
  const state = {
    run_id: ownerRun,
    stopped: false,
    evaluation_seq: 7,
    evaluation_at: evaluationAt,
    reset_epoch: 0,
    emitted: [],
    pending: {},
  };
  const clock = { status: "manual", due_now: false };
  const summary = {
    run_id: ownerRun,
    name: graph.name,
    workflow_id: graph.workflow_id,
    workflow_version: 1,
    status: "RUNNING",
    evaluation_seq: 7,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
  };
  const overview = {
    mode: "DRY_RUN",
    active_definitions: 1,
    active_runs: 1,
    clock_pool_healthy: false,
    inbox_pool_healthy: false,
    data: [summary],
    next_cursor: null,
  };
  const detail = {
    mode: "DRY_RUN",
    ...state,
    workflow_id: graph.workflow_id,
    workflow_version: 1,
    approval_hash: approval,
    pending_count: 0,
    intent_count: 0,
    clock,
    committed_enrolled: false,
    nodes: [],
    condition_summary: [],
  };
  const listStream = "/dry-runs-stream?after=&limit=20";
  const countStream = "/dry-runs-stream?after=&limit=1";
  const runPath = "/dry-runs/" + ownerRun;
  const runStream = runPath + "/stream";
  const requests: string[] = [];

  const emit = await mockWorkflowFrames(page);
  const envelope = (
    sequence: number,
    as_of: string,
    fields: { data?: unknown; base_sequence?: number } = {},
  ) => ({ schema_version: 1, mode: "DRY_RUN", sequence, as_of, ...fields });
  await page.route("**/api/v1/auth/session", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (r) => {
    const { pathname, search } = new URL(r.request().url());
    const path = pathname.replace("/api/v1/strategy", "");
    const method = r.request().method();
    requests.push(method + " " + path + search);
    if (method !== "GET") return r.fulfill({ status: 409, json: {} });
    if (path === "/workflows")
      return r.fulfill({ json: { data: [], next_cursor: null } });
    if (path === runPath + "/detail")
      return r.fulfill({
        json: {
          definition: { data: graph, approval_hash: approval },
          state,
          clock,
          latest: null,
        },
      });
    if (path === "/dry-runs" && search === "?after=&limit=20")
      return r.fulfill({
        json: { ...overview, as_of: restAt, active_runs: 3 },
      });
    return r.fulfill({
      status: path.endsWith("/live-view") ? 403 : 404,
      json: {},
    });
  });
  await page.goto("/workflows");
  const monitor = page.locator("#run-monitor");
  await expect(monitor.getByText("연결 중", { exact: false })).toBeVisible();
  await expect(monitor.locator("time")).toHaveCount(0);

  await expect
    .poll(() =>
      emit(
        listStream,
        "workflow.snapshot",
        envelope(0, snapshotAt, { data: overview }),
      ),
    )
    .toBe(true);
  await expect(
    monitor.getByText("활성 정의 1개 · 활성 실행 1개"),
  ).toBeVisible();
  await expect(monitor.locator("time")).toHaveAttribute("datetime", snapshotAt);
  await expect(
    monitor.getByText("서버 확인 " + snapshotAt, { exact: false }),
  ).toBeVisible();

  expect(
    await emit(
      countStream,
      "workflow.snapshot",
      envelope(0, snapshotAt, { data: overview }),
    ),
  ).toBe(true);
  const count = page.getByRole("link", { name: "활성 Workflow 1개 (DRY_RUN)" });
  await expect(count).toHaveAttribute("title", new RegExp(snapshotAt));

  expect(await emit(listStream, "heartbeat", envelope(0, heartbeatAt))).toBe(
    true,
  );
  expect(await emit(countStream, "heartbeat", envelope(0, heartbeatAt))).toBe(
    true,
  );
  await expect(
    monitor.getByText("서버 확인 " + heartbeatAt, { exact: false }),
  ).toBeVisible();
  await expect(monitor.locator("time")).toHaveAttribute("datetime", snapshotAt);
  await expect(count).toHaveAttribute(
    "title",
    new RegExp(snapshotAt + ".*" + heartbeatAt),
  );
  expect(
    await emit(
      listStream,
      "workflow.delta",
      envelope(1, deltaAt, {
        base_sequence: 0,
        data: { ...overview, active_runs: 2 },
      }),
    ),
  ).toBe(true);
  await expect(
    monitor.getByText("활성 정의 1개 · 활성 실행 2개"),
  ).toBeVisible();
  await expect(monitor.locator("time")).toHaveAttribute("datetime", deltaAt);
  await expect(
    monitor.getByText("서버 확인 " + deltaAt, { exact: false }),
  ).toBeVisible();

  await monitor
    .getByRole("button", { name: graph.name + " v1 · " + ownerRun })
    .click();
  const live = page.getByLabel("실시간 실행 상태");
  const stopReason = live.getByText(/^중단 사유 · /);
  await expect
    .poll(() =>
      emit(
        runStream,
        "workflow.snapshot",
        envelope(0, snapshotAt, {
          data: {
            ...detail,
            run_id: wrongRun,
            stopped: true,
            stop_reason: "operator",
          },
        }),
      ),
    )
    .toBe(true);
  await expect(
    live.getByText("서버 확인 " + snapshotAt, { exact: false }),
  ).toBeVisible();
  await expect(live.locator("time")).toHaveCount(0);
  await expect(
    live.getByText("서버 평가 순번 7", { exact: false }),
  ).toHaveCount(0);
  await expect(stopReason).toHaveCount(0);
  expect(
    await emit(
      runStream,
      "workflow.delta",
      envelope(1, heartbeatAt, {
        base_sequence: 0,
        data: {
          ...detail,
          approval_hash: "b".repeat(64),
          stopped: true,
          stop_reason: "interrupt",
        },
      }),
    ),
  ).toBe(true);
  await expect(
    live.getByText("서버 확인 " + heartbeatAt, { exact: false }),
  ).toBeVisible();
  await expect(live.locator("time")).toHaveCount(0);
  await expect(stopReason).toHaveCount(0);
  expect(
    await emit(
      runStream,
      "workflow.delta",
      envelope(2, deltaAt, {
        base_sequence: 1,
        data: { ...detail, stop_reason: "operator" },
      }),
    ),
  ).toBe(true);
  await expect(
    live.getByText("서버 평가 순번 7", { exact: false }),
  ).toBeVisible();
  await expect(
    live.getByText("평가 시각 " + evaluationAt, { exact: false }),
  ).toBeVisible();
  await expect(live.locator("time")).toHaveAttribute("datetime", deltaAt);
  expect(await emit(runStream, "heartbeat", envelope(2, restAt))).toBe(true);
  await expect(
    live.getByText("서버 확인 " + restAt, { exact: false }),
  ).toBeVisible();
  await expect(live.locator("time")).toHaveAttribute("datetime", deltaAt);
  await expect(stopReason).toHaveCount(0);
  const sendStop = async (sequence: number, fields: Record<string, unknown>) =>
    expect(
      await emit(
        runStream,
        "workflow.delta",
        envelope(sequence, restAt, {
          base_sequence: sequence - 1,
          data: { ...detail, stopped: true, ...fields },
        }),
      ),
    ).toBe(true);
  await sendStop(3, { stop_reason: "operator" });
  await expect(live.getByText(/리셋 주기 0 · 중단/)).toBeVisible();
  await expect(stopReason).toHaveText("중단 사유 · 명시적 중단 요청");
  await sendStop(4, { stop_reason: "interrupt" });
  await expect(stopReason).toHaveText("중단 사유 · 중단 조건 충족");
  await sendStop(5, { stop_reason: "private-untrusted-stop-code" });
  await expect(stopReason).toHaveText("중단 사유 · 확인 불가");
  await expect(
    live.getByText("private-untrusted-stop-code", { exact: false }),
  ).toHaveCount(0);
  await sendStop(6, { stop_reason: null });
  await expect(stopReason).toHaveText("중단 사유 · 확인 불가");
  await sendStop(7, { stopped: "true", stop_reason: "interrupt" });
  await expect(stopReason).toHaveCount(0);
  await sendStop(8, { approval_hash: "f".repeat(64), stop_reason: "operator" });
  await expect(live.getByText(/서버 평가 순번/)).toHaveCount(0);
  await expect(stopReason).toHaveCount(0);
  await sendStop(9, { stop_reason: "operator" });
  await expect(stopReason).toHaveText("중단 사유 · 명시적 중단 요청");

  expect(
    await emit(runStream, "resync", { reason: "authorization_changed" }),
  ).toBe(true);
  await expect(live.getByText("연결 끊김 · 서버 확인 —")).toBeVisible();
  await expect(stopReason).toHaveCount(0);
  await expect(live.locator("time")).toHaveCount(0);
  await expect(
    live.getByText("서버 평가 순번 7", { exact: false }),
  ).toHaveCount(0);
  expect(
    await emit(listStream, "resync", { reason: "authorization_changed" }),
  ).toBe(true);
  await expect(
    monitor.getByText("REST 조회 (SSE 미연결)", { exact: false }),
  ).toBeVisible();
  await expect(
    monitor.getByText("활성 정의 1개 · 활성 실행 3개"),
  ).toBeVisible();
  await expect(monitor.locator("time")).toHaveAttribute("datetime", restAt);
  await expect(
    monitor.getByText("서버 확인 " + restAt, { exact: false }),
  ).toBeVisible();
  expect(requests.sort()).toEqual(
    [
      "GET /dry-runs?after=&limit=20",
      "GET " + runPath + "/detail",
      "GET " + runPath + "/live-view",
      "GET /workflows",
    ].sort(),
  );
});

test("synthetic Workflow detail explains only genuinely retained pinned latch results", async ({
  page,
}) => {
  const runId = "s145-latch-run";
  const path = "/dry-runs/" + runId;
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "retained-latch-example",
    workflow_version: 1,
    name: "합성 래치 유지",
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
        node_id: "source",
        node_type: "indicator",
        node_schema_version: 1,
        config: {
          series_id: "fixture-latch-source",
          unit: "index",
          threshold: "10",
          operator: "GTE",
          trigger: "level",
          freshness_seconds: 60,
        },
      },
      {
        node_id: "hold",
        node_type: "latch",
        node_schema_version: 1,
        config: { hits: 1, expires_seconds: 60 },
      },
      {
        node_id: "out",
        node_type: "condition_result",
        node_schema_version: 1,
        config: {},
      },
    ],
    edges: [
      {
        edge_id: "reach",
        source_node_id: "source",
        source_port: "result",
        target_node_id: "hold",
        target_port: "condition",
      },
      {
        edge_id: "effective",
        source_node_id: "hold",
        source_port: "result",
        target_node_id: "out",
        target_port: "condition",
      },
    ],
  };
  const approvalHash = "c".repeat(64);
  const at = "2026-12-01T02:00:00.123456Z";
  const clock = { status: "manual", due_now: false };
  const state = {
    run_id: runId,
    stopped: false,
    evaluation_seq: 2,
    evaluation_at: at,
    reset_epoch: 0,
    emitted: [],
    pending: {},
  };
  const proof = (raw: "TRUE" | "FALSE" | "UNKNOWN") => ({
    raw,
    effective: "TRUE",
    reason: "latched",
    hits: 1,
    input_refs: [],
  });
  const payload = {
    ...state,
    workflow_id: graph.workflow_id,
    workflow_version: graph.workflow_version,
    approval_hash: approvalHash,
    mode: "DRY_RUN",
    clock,
    committed_enrolled: false,
    pending_count: 0,
    intent_count: 0,
    condition_summary: [{ node_id: "hold", inputs: ["source"], edges: [] }],
    nodes: [
      {
        node_id: "hold",
        kind: "latch",
        required_hits: 1,
        result: proof("FALSE"),
      },
      // Even a latch-looking wire row is not a latch in the accepted graph.
      {
        node_id: "source",
        kind: "latch",
        required_hits: 1,
        result: proof("FALSE"),
      },
    ],
  };
  const frame = (sequence: number, data: unknown) => ({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence,
    as_of: at,
    data,
    ...(sequence ? { base_sequence: sequence - 1 } : {}),
  });
  const emit = await mockWorkflowFrames(page);
  const requests: string[] = [];
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const clean = url.pathname.replace("/api/v1/strategy", "");
    requests.push(request.method() + " " + clean + url.search);
    if (request.method() !== "GET")
      return route.fulfill({ status: 409, json: {} });
    if (clean === "/workflows")
      return route.fulfill({ json: { data: [], next_cursor: null } });
    if (clean === path + "/detail")
      return route.fulfill({
        json: {
          definition: { data: graph, approval_hash: approvalHash },
          state,
          clock,
          latest: null,
        },
      });
    return route.fulfill({
      status: clean === path + "/live-view" ? 403 : 404,
      json: {},
    });
  });
  await page.goto("/workflows");
  await expect
    .poll(() =>
      emit(
        "/dry-runs-stream?after=&limit=20",
        "workflow.snapshot",
        frame(0, {
          mode: "DRY_RUN",
          active_definitions: 0,
          active_runs: 0,
          clock_pool_healthy: false,
          inbox_pool_healthy: false,
          data: [
            {
              ...state,
              name: graph.name,
              workflow_id: graph.workflow_id,
              workflow_version: 1,
              status: "MANUAL",
              pending_count: 0,
              intent_count: 0,
            },
          ],
          next_cursor: null,
        }),
      ),
    )
    .toBe(true);
  await page
    .locator("#run-monitor")
    .getByRole("button", { name: graph.name + " v1 · " + runId })
    .click();
  const live = page.getByLabel("실시간 실행 상태");
  const labels = live.getByText(/달성 후 유지/);
  const held = live.locator(".strategy-metrics > div").filter({
    has: page.getByText("hold · latch", { exact: true }),
  });
  const retained = held.getByText("달성 후 유지", { exact: true });
  const unknown = held.getByText("달성 후 유지 · 원본 확인 불가", {
    exact: true,
  });

  await expect(labels).toHaveCount(0);
  await expect
    .poll(() => emit(path + "/stream", "workflow.snapshot", frame(0, payload)))
    .toBe(true);
  await expect(held.getByText("FALSE / TRUE", { exact: true })).toBeVisible();
  await expect(retained).toBeVisible();
  await expect(labels).toHaveCount(1);
  // Counts and the existing expanded constituents are not new proof sources.
  await live.getByText("hold · TRUE", { exact: true }).click();
  await expect(
    live
      .getByRole("region", { name: "연결 조건식 요약" })
      .getByText(/달성 후 유지/),
  ).toHaveCount(0);

  const update = async (sequence: number, data: unknown) =>
    expect(
      await emit(path + "/stream", "workflow.delta", frame(sequence, data)),
    ).toBe(true);
  const rawUnknown = {
    ...payload,
    evaluation_seq: 3,
    nodes: [
      { ...payload.nodes[0], result: proof("UNKNOWN") },
      payload.nodes[1],
    ],
  };
  await update(1, rawUnknown);
  await expect(held.getByText("UNKNOWN / TRUE", { exact: true })).toBeVisible();
  await expect(unknown).toBeVisible();
  await expect(retained).toHaveCount(0);
  await expect(labels).toHaveCount(1);

  await update(2, { ...rawUnknown, approval_hash: "f".repeat(64) });
  await expect(held).toHaveCount(0);
  await expect(labels).toHaveCount(0);
  await update(3, { ...rawUnknown, stopped: true });
  await expect(live.getByText(/리셋 주기 0 · 중단/)).toBeVisible();
  await expect(labels).toHaveCount(0);
  await update(4, rawUnknown);
  await expect(unknown).toBeVisible();
  expect(
    await emit(path + "/stream", "resync", { reason: "authorization_changed" }),
  ).toBe(true);
  await expect(live.getByText("연결 끊김 · 서버 확인 —")).toBeVisible();
  await expect(labels).toHaveCount(0);

  expect(requests.sort()).toEqual(
    [
      "GET /workflows",
      "GET " + path + "/detail",
      "GET " + path + "/live-view",
    ].sort(),
  );
});

test("Workflow overview displays only each authorized run state's recorded evaluation time", async ({
  page,
}) => {
  const snapshotAt = "2026-12-01T01:02:15Z";
  const heartbeatAt = "2026-12-01T01:02:17Z";
  const firstAt = "2026-12-01T01:02:01.123456Z";
  const stoppedAt = "2026-11-30T20:02:03.654321-05:00";
  const updatedAt = "2026-12-01T01:02:04.987654Z";
  const cursor = "run-wrong-time";
  const retired = {
    run_id: "run-stopped",
    status: "STOPPED",
    evaluation_seq: 2,
    evaluation_at: stoppedAt,
  };
  const first = {
    run_id: "run-a",
    status: "MANUAL",
    evaluation_seq: 7,
    evaluation_at: firstAt,
  };
  const rows = [
    first,
    retired,
    {
      run_id: "run-committed",
      status: "COMMITTED",
      evaluation_seq: 0,
      evaluation_at: null,
    },
    {
      run_id: "run-null-time",
      status: "MANUAL",
      evaluation_seq: 3,
      evaluation_at: null,
    },
    {
      run_id: cursor,
      status: "WAITING",
      evaluation_seq: 4,
      evaluation_at: "2026-02-30T01:02:00Z",
    },
  ];
  const overview = (
    data: Array<Record<string, unknown>>,
    next: string | null,
  ) => ({
    mode: "DRY_RUN",
    active_definitions: 1,
    active_runs: 1,
    clock_pool_healthy: false,
    inbox_pool_healthy: false,
    data: data.map((row) => ({
      name: "같은 Workflow",
      workflow_id: "same-definition",
      workflow_version: 1,
      reset_epoch: 0,
      pending_count: 0,
      intent_count: 0,
      // These are not evaluation evidence.
      next_due: snapshotAt,
      ...row,
    })),
    next_cursor: next,
  });
  const envelope = (
    sequence: number,
    as_of: string,
    fields: Record<string, unknown> = {},
  ) => ({ schema_version: 1, mode: "DRY_RUN", sequence, as_of, ...fields });
  const list = "/dry-runs-stream?after=&limit=20";
  const nextList = "/dry-runs-stream?after=" + cursor + "&limit=20";
  const emit = await mockWorkflowFrames(page);
  const requests: string[] = [];
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.replace("/api/v1/strategy", "");
    requests.push(request.method() + " " + path + url.search);
    if (request.method() === "GET" && path === "/workflows")
      return route.fulfill({ json: { data: [], next_cursor: null } });
    return route.fulfill({ status: 403, json: {} });
  });
  await page.goto("/workflows");
  const monitor = page.locator("#run-monitor");
  const row = (id: string) =>
    monitor.locator(".strategy-toolbar").filter({
      has: page.getByRole("button", {
        name: "같은 Workflow v1 · " + id,
        exact: true,
      }),
    });

  await expect
    .poll(() =>
      emit(
        list,
        "workflow.snapshot",
        envelope(0, snapshotAt, { data: overview(rows, cursor) }),
      ),
    )
    .toBe(true);
  await expect(row("run-a").getByText(/MANUAL · 평가 #7/)).toBeVisible();
  await expect(row("run-a").getByText(/실행 상태 평가 시각/)).toBeVisible();
  await expect(row("run-a").locator("time")).toHaveAttribute(
    "datetime",
    firstAt,
  );
  await expect(row("run-a").locator("time")).toHaveText(firstAt);
  await expect(row("run-stopped").getByText(/STOPPED · 평가 #2/)).toBeVisible();
  await expect(row("run-stopped").locator("time")).toHaveAttribute(
    "datetime",
    stoppedAt,
  );
  await expect(row("run-stopped").locator("time")).toHaveText(stoppedAt);
  await expect(
    row("run-committed").getByText("실행 상태 평가 기록 없음", { exact: true }),
  ).toBeVisible();
  await expect(row("run-committed").locator("time")).toHaveCount(0);
  for (const id of ["run-null-time", cursor]) {
    await expect(
      row(id).getByText("실행 상태 평가 시각 확인 불가", { exact: true }),
    ).toBeVisible();
    await expect(row(id).locator("time")).toHaveCount(0);
  }

  expect(await emit(list, "heartbeat", envelope(0, heartbeatAt))).toBe(true);
  await expect(
    monitor.getByText("서버 확인 " + heartbeatAt, { exact: false }),
  ).toBeVisible();
  await expect(row("run-a").locator("time")).toHaveAttribute(
    "datetime",
    firstAt,
  );
  expect(
    await emit(
      list,
      "workflow.delta",
      envelope(1, heartbeatAt, {
        base_sequence: 0,
        data: overview(
          [
            { ...first, evaluation_seq: 8, evaluation_at: updatedAt },
            ...rows.slice(1),
          ],
          cursor,
        ),
      }),
    ),
  ).toBe(true);
  await expect(row("run-a").getByText(/MANUAL · 평가 #8/)).toBeVisible();
  await expect(row("run-a").locator("time")).toHaveAttribute(
    "datetime",
    updatedAt,
  );
  await expect(row("run-stopped").locator("time")).toHaveAttribute(
    "datetime",
    stoppedAt,
  );

  await monitor
    .getByRole("button", { name: "다음 실행 페이지", exact: true })
    .click();
  await expect(row("run-a")).toHaveCount(0);
  expect(await emit(list, "heartbeat", envelope(1, heartbeatAt))).toBe(false);
  await expect
    .poll(() =>
      emit(
        nextList,
        "workflow.snapshot",
        envelope(0, heartbeatAt, {
          data: overview(
            [{ ...first, run_id: "run-next-page", evaluation_at: stoppedAt }],
            null,
          ),
        }),
      ),
    )
    .toBe(true);
  await expect(row("run-next-page").locator("time")).toHaveAttribute(
    "datetime",
    stoppedAt,
  );
  await expect(row("run-a")).toHaveCount(0);

  expect(
    await emit(nextList, "resync", { reason: "authorization_changed" }),
  ).toBe(true);
  await expect(monitor.getByText(/연결 끊김 · 서버 확인 —/)).toBeVisible();
  await expect(row("run-next-page")).toHaveCount(0);
  await expect(monitor.locator("time")).toHaveCount(0);
  expect(requests.sort()).toEqual(
    ["GET /workflows", "GET /dry-runs?after=" + cursor + "&limit=20"].sort(),
  );
});

test("dashboard opens the owner-filtered active Workflow list without changing the selected run", async ({
  page,
}) => {
  const first = "/dry-runs-stream?after=&limit=20";
  const active = first + "&active_only=true";
  const activeRest = "/dry-runs?after=&limit=20&active_only=true";
  const dashboardStream = "/dry-runs-stream?after=&limit=1";
  const activePage = "/dry-runs-stream?after=run-c&limit=20&active_only=true";
  const at = "2026-12-01T01:02:03Z";
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "active-parent",
    workflow_version: 1,
    name: "활성 증거",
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
  const exactRun = "/dry-runs/run-a/detail";
  const row = (id: string, status: string, workflow = graph.workflow_id) => ({
    run_id: id,
    status,
    workflow_id: workflow,
    workflow_version: 1,
    name: graph.name,
    evaluation_seq: 0,
    evaluation_at: null,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
    next_due: null,
  });
  const activeRows = [
    row("run-a", "RUNNING"),
    row("run-b", "MONITORING"),
    row("run-c", "WAITING", "another-workflow"),
  ];
  const inactive = row("run-stopped", "STOPPED");
  const snapshot = (
    data: ReturnType<typeof row>[],
    next_cursor: string | null = null,
  ) => ({
    mode: "DRY_RUN",
    active_definitions: 2,
    active_runs: 3,
    clock_pool_healthy: false,
    inbox_pool_healthy: false,
    data,
    next_cursor,
    as_of: at,
  });
  const emit = await mockWorkflowFrames(page);
  const show = (path: string, data: ReturnType<typeof snapshot>) =>
    expect
      .poll(() =>
        emit(path, "workflow.snapshot", {
          schema_version: 1,
          mode: "DRY_RUN",
          sequence: 0,
          as_of: at,
          data,
        }),
      )
      .toBe(true);
  const requests: string[] = [];
  await page.route("**/api/v1/auth/session", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (r) => {
    const url = new URL(r.request().url());
    const path = url.pathname.replace("/api/v1/strategy", "") + url.search;
    const method = r.request().method();
    requests.push(method + " " + path);
    if (method !== "GET") return r.fulfill({ status: 409, json: {} });
    if (path === "/workflows")
      return r.fulfill({ json: { data: [], next_cursor: null } });
    if (path === exactRun)
      return r.fulfill({
        json: {
          definition: { data: graph, approval_hash: "a".repeat(64) },
          state: {
            run_id: "run-a",
            evaluation_seq: 0,
            reset_epoch: 0,
            stopped: false,
            emitted: [],
            pending: {},
          },
          clock: { status: "manual", due_now: false },
          latest: null,
        },
      });
    if (path === activeRest)
      return r.fulfill({ json: snapshot([activeRows[1]!]) });
    return r.fulfill({ status: 403, json: {} });
  });
  await page.goto("/");
  await show(dashboardStream, snapshot([inactive]));
  await page
    .getByRole("link", { name: "활성 Workflow 2개 (DRY_RUN)", exact: true })
    .click();
  await expect(page).toHaveURL(/\/workflows\?active_only=true#run-monitor$/);
  const monitor = page.locator("#run-monitor");
  await expect(monitor).toBeFocused();
  const activeOnly = monitor.getByRole("button", {
    name: "활성 실행만",
    exact: true,
  });
  const all = monitor.getByRole("button", { name: "전체 실행", exact: true });
  const run = (id: string) =>
    monitor.getByRole("button", {
      name: graph.name + " v1 · " + id,
      exact: true,
    });
  await expect(activeOnly).toHaveAttribute("aria-pressed", "true");
  await expect(all).toHaveAttribute("aria-pressed", "false");
  await show(active, snapshot(activeRows, "run-c"));
  await expect(
    monitor.getByText("활성 정의 2개 · 활성 실행 3개"),
  ).toBeVisible();
  await expect(run("run-a")).toBeVisible();
  await expect(run("run-b")).toBeVisible();
  await expect(run("run-c")).toBeVisible();
  await expect(run("run-stopped")).toHaveCount(0);
  expect(requests).toEqual(["GET /workflows"]);

  await run("run-a").click();
  const editorName = page.getByLabel("Workflow 이름", { exact: true });
  await expect(editorName).toHaveValue(graph.name);
  await editorName.fill("남아 있어야 할 로컬 초안");
  await expect(page.getByLabel("실시간 실행 상태")).toBeVisible();

  await monitor
    .getByRole("button", { name: "다음 실행 페이지", exact: true })
    .click();
  await expect(run("run-a")).toHaveCount(0);
  await show(activePage, snapshot([]));
  await expect(monitor.getByText("현재 페이지에 활성 실행 없음")).toBeVisible();
  await expect(
    monitor.getByText("활성 정의 2개 · 활성 실행 3개"),
  ).toBeVisible();
  await expect(
    monitor.getByRole("button", { name: "첫 페이지", exact: true }),
  ).toBeVisible();

  await all.click();
  await expect(page).toHaveURL(/\/workflows#run-monitor$/);
  await expect(all).toHaveAttribute("aria-pressed", "true");
  await expect(
    monitor.getByRole("button", { name: "첫 페이지", exact: true }),
  ).toHaveCount(0);
  await show(first, snapshot([inactive, ...activeRows]));
  await expect(run("run-stopped")).toBeVisible();
  await expect(editorName).toHaveValue("남아 있어야 할 로컬 초안");
  await expect(page.getByLabel("실시간 실행 상태")).toBeVisible();
  await activeOnly.click();
  await expect(page).toHaveURL(/\/workflows\?active_only=true#run-monitor$/);
  await expect(run("run-stopped")).toHaveCount(0);
  expect(
    await emit(activePage, "heartbeat", {
      schema_version: 1,
      mode: "DRY_RUN",
      sequence: 0,
      as_of: at,
    }),
  ).toBe(false);

  // Simulate an older server wrongly returning an unfiltered first page.
  await show(active, snapshot([inactive]));
  await expect(run("run-stopped")).toHaveCount(0);
  await expect(monitor.getByText(/REST 조회 \(SSE 미연결\)/)).toBeVisible();
  await expect(run("run-b")).toBeVisible();
  await expect(
    monitor.getByText("활성 정의 2개 · 활성 실행 3개"),
  ).toBeVisible();
  await expect(editorName).toHaveValue("남아 있어야 할 로컬 초안");
  expect(requests).toEqual([
    "GET /workflows",
    "GET " + exactRun,
    "GET " + activeRest,
  ]);
});

test("only a current exact list detail marks a Workflow run row as open", async ({
  page,
}) => {
  const at = "2026-12-01T01:02:03Z";
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "same-exact-definition",
    workflow_version: 1,
    name: "정확한 동일 정의",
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
  const approval = "a".repeat(64);
  const summary = (id: string) => ({
    run_id: id,
    workflow_id: graph.workflow_id,
    workflow_version: 1,
    name: graph.name,
    status: "RUNNING",
    evaluation_seq: 0,
    evaluation_at: null,
    reset_epoch: 0,
    pending_count: 0,
    intent_count: 0,
    next_due: null,
  });
  const rows = [summary("run-a"), summary("run-b")];
  const detail = (id: string, version = 1) => ({
    definition: {
      data: { ...graph, workflow_version: version },
      approval_hash: approval,
    },
    state: {
      run_id: id,
      stopped: false,
      evaluation_seq: 0,
      reset_epoch: 0,
      emitted: [],
      pending: {},
    },
    clock: { status: "manual", due_now: false },
    latest: null,
  });
  const active = "/dry-runs-stream?after=&limit=20&active_only=true";
  const allStream = "/dry-runs-stream?after=&limit=20";
  const nextStream = "/dry-runs-stream?after=run-b&limit=20";
  const emit = await mockWorkflowFrames(page);
  const frame = (
    sequence: number,
    data: typeof rows,
    next_cursor: string | null = null,
  ) => ({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence,
    as_of: at,
    ...(sequence ? { base_sequence: sequence - 1 } : {}),
    data: {
      mode: "DRY_RUN",
      active_definitions: 1,
      active_runs: 2,
      clock_pool_healthy: false,
      inbox_pool_healthy: false,
      data,
      next_cursor,
    },
  });
  const show = (
    path: string,
    data: typeof rows = rows,
    next: string | null = null,
  ) =>
    expect
      .poll(() => emit(path, "workflow.snapshot", frame(0, data, next)))
      .toBe(true);
  const requests: string[] = [];
  let mode: "wrong-pin" | "pending" | "valid" = "wrong-pin";
  let release: (() => void) | undefined;
  await page.route("**/api/v1/auth/session", (r) =>
    r.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (r) => {
    const { pathname, search } = new URL(r.request().url());
    const path = pathname.replace("/api/v1/strategy", "");
    const method = r.request().method();
    requests.push(method + " " + path + search);
    if (method !== "GET") return r.fulfill({ status: 409, json: {} });
    if (path === "/workflows")
      return r.fulfill({ json: { data: [], next_cursor: null } });
    if (path === "/dry-runs/run-a/detail")
      return r.fulfill({ json: detail("run-a") });
    if (path === "/dry-runs/run-b/detail") {
      const issued = mode;
      if (issued === "pending")
        await new Promise<void>((resolve) => {
          release = resolve;
        });
      return r.fulfill({
        json: detail("run-b", issued === "wrong-pin" ? 2 : 1),
      });
    }
    return r.fulfill({ status: 403, json: {} });
  });
  await page.goto("/workflows?active_only=true#run-monitor");
  const monitor = page.locator("#run-monitor");
  const byRun = (id: string) =>
    monitor.getByRole("button", {
      name: graph.name + " v1 · " + id,
      exact: true,
    });
  const mark = monitor.getByText("상세 열림", { exact: true });
  const current = monitor.locator('button[aria-current="true"]');
  const rawId = page.getByLabel("실행 ID", { exact: true });
  const editor = page.getByLabel("Workflow 이름", { exact: true });
  await show(active);
  await expect(byRun("run-a")).toBeVisible();
  await rawId.fill("run-a");
  await expect(mark).toHaveCount(0);
  await expect(current).toHaveCount(0);
  expect(requests).toEqual(["GET /workflows"]);

  await byRun("run-a").click();
  await expect(editor).toHaveValue(graph.name);
  await expect(byRun("run-a")).toHaveAttribute("aria-current", "true");
  await expect(mark).toHaveCount(1);
  await rawId.fill("run-b");
  await expect(byRun("run-a")).toHaveAttribute("aria-current", "true");
  await expect(byRun("run-b")).not.toHaveAttribute("aria-current", "true");

  await monitor.getByRole("button", { name: "전체 실행", exact: true }).click();
  await show(allStream, rows, "run-b");
  await expect(byRun("run-a")).toHaveAttribute("aria-current", "true");
  await monitor
    .getByRole("button", { name: "다음 실행 페이지", exact: true })
    .click();
  await show(nextStream, [rows[1]!]);
  await expect(byRun("run-b")).toBeVisible();
  await expect(mark).toHaveCount(0);
  await monitor.getByRole("button", { name: "첫 페이지", exact: true }).click();
  await show(allStream);
  await expect(byRun("run-a")).toHaveAttribute("aria-current", "true");
  expect(
    await emit(
      allStream,
      "workflow.delta",
      frame(1, [...rows, rows[0]!, { ...rows[0]!, workflow_version: 2 }]),
    ),
  ).toBe(true);
  await expect(
    monitor.getByRole("button", {
      name: graph.name + " v2 · run-a",
      exact: true,
    }),
  ).toBeVisible();
  await expect(byRun("run-a")).toHaveCount(2);
  await expect(current).toHaveCount(0);
  expect(await emit(allStream, "workflow.delta", frame(2, []))).toBe(true);
  await expect(byRun("run-a")).toHaveCount(0);
  expect(await emit(allStream, "workflow.delta", frame(3, rows))).toBe(true);
  await expect(byRun("run-a")).toHaveCount(1);
  await expect(byRun("run-a")).toHaveAttribute("aria-current", "true");

  await editor.fill("이미 변경한 정의 이름");
  await expect(byRun("run-a")).toHaveAttribute("aria-current", "true");
  await byRun("run-b").click();
  await expect(page.getByRole("alert")).toHaveText("실행 고정 버전 확인 불가");
  await expect(mark).toHaveCount(0);
  await expect(current).toHaveCount(0);
  await expect(editor).toHaveValue("이미 변경한 정의 이름");

  mode = "pending";
  await byRun("run-b").evaluate((button) => {
    if (!(button instanceof HTMLButtonElement))
      throw new Error("expected a native run button");
    button.click();
    button.click();
  });
  await expect.poll(() => !!release).toBe(true);
  expect(
    requests.filter((request) => request === "GET /dry-runs/run-b/detail"),
  ).toHaveLength(2);
  await expect(mark).toHaveCount(0);
  await editor.fill("대기 중 바꾼 이름");
  await editor.fill("이미 변경한 정의 이름");
  release?.();
  await expect(byRun("run-b")).toBeEnabled();
  await expect(mark).toHaveCount(0);
  await expect(editor).toHaveValue("이미 변경한 정의 이름");

  mode = "valid";
  await byRun("run-b").click();
  await expect(byRun("run-b")).toHaveAttribute("aria-current", "true");
  await expect(mark).toHaveCount(1);
  await rawId.fill("run-a");
  await expect(byRun("run-b")).toHaveAttribute("aria-current", "true");
  await page.getByRole("button", { name: "실행 조회", exact: true }).click();
  await expect(byRun("run-a")).toBeEnabled();
  await expect(mark).toHaveCount(0);
  expect(requests).toEqual([
    "GET /workflows",
    "GET /dry-runs/run-a/detail",
    "GET /dry-runs/run-b/detail",
    "GET /dry-runs/run-b/detail",
    "GET /dry-runs/run-b/detail",
    "GET /dry-runs/run-a/detail",
  ]);
});

test("manual Workflow run lookup cannot replace later edits or an obsolete typed selection", async ({
  page,
}) => {
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "manual-lookup-parent",
    workflow_version: 1,
    name: "기존 편집 운용안",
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
  const lookupId = "run:manual-a";
  const lookup = "/dry-runs/" + encodeURIComponent(lookupId) + "/detail";
  const parent = { data: graph, approval_hash: "a".repeat(64) };
  const archived = {
    ...graph,
    workflow_id: "manual-lookup-archived",
    workflow_version: 2,
    name: "정확히 조회한 과거 정의",
  };
  const pin = "b".repeat(64);
  const detail = {
    definition: { data: archived, approval_hash: pin },
    state: {
      run_id: lookupId,
      stopped: true,
      evaluation_seq: 0,
      reset_epoch: 0,
      emitted: [],
      pending: {},
    },
    clock: { status: "manual", due_now: false },
    latest: null,
    reservation_status: "released",
    definition_archived: true,
  };
  const requests: string[] = [];
  let next: "hold" | "hold-denial" | "denial" | "wrong-id" | "ready" = "hold";
  let release: (() => void) | undefined;
  await mockWorkflowFrames(page);
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (route) => {
    const { pathname, search } = new URL(route.request().url());
    const path = pathname.replace("/api/v1/strategy", "");
    const method = route.request().method();
    requests.push(method + " " + path + search);
    if (method !== "GET") return route.fulfill({ status: 409, json: {} });
    if (path === "/workflows")
      return route.fulfill({ json: { data: [parent], next_cursor: null } });
    if (path !== lookup) return route.fulfill({ status: 403, json: {} });
    const response = next;
    if (response === "hold" || response === "hold-denial")
      await new Promise<void>((resolve) => {
        release = resolve;
      });
    if (response === "hold-denial" || response === "denial")
      return route.fulfill({ status: 403, json: { detail: "private detail" } });
    return route.fulfill({
      json:
        response === "wrong-id"
          ? { ...detail, state: { ...detail.state, run_id: "different-run" } }
          : detail,
    });
  });
  await page.goto("/workflows");
  const catalog = page.getByRole("button", {
    name: graph.name + " v1",
    exact: true,
  });
  const editor = page.getByLabel("Workflow 이름", { exact: true });
  const rawId = page.getByLabel("실행 ID", { exact: true });
  const read = page.getByRole("button", { name: "실행 조회", exact: true });
  const search = page.getByRole("button", { name: "검색", exact: true });
  const alert = page.getByRole("alert");
  const exportGraph = async () => {
    await page
      .getByRole("button", { name: "JSON 내보내기", exact: true })
      .click();
    return JSON.parse(
      await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
    ) as Graph;
  };
  async function finish() {
    await expect.poll(() => !!release).toBe(true);
    const resume = release!;
    release = undefined;
    resume();
    await expect(search).toBeEnabled();
  }

  await catalog.click();
  await rawId.fill(lookupId);
  expect(requests).toEqual(["GET /workflows"]);
  await read.click();
  await expect(search).toBeDisabled();
  await editor.fill("조회 중에 적용한 미저장 이름");
  const dirty = await exportGraph();
  await finish();
  await expect(editor).toHaveValue("조회 중에 적용한 미저장 이름");
  expect(await exportGraph()).toEqual(dirty);
  await expect(page.getByText("고정 정의 보관됨", { exact: true })).toHaveCount(
    0,
  );

  next = "hold-denial";
  await read.click();
  await expect(search).toBeDisabled();
  await catalog.click();
  await editor.fill("저장본을 다시 열고 만든 편집");
  await finish();
  await expect(editor).toHaveValue("저장본을 다시 열고 만든 편집");
  await expect(rawId).toHaveValue("");
  await expect(alert).toHaveCount(0);

  next = "hold";
  await rawId.fill(lookupId);
  await read.evaluate((button) => {
    if (!(button instanceof HTMLButtonElement))
      throw new Error("expected a native lookup button");
    button.click();
    button.click();
  });
  await expect.poll(() => !!release).toBe(true);
  expect(
    requests.filter((request) => request === "GET " + lookup),
  ).toHaveLength(3);
  await rawId.fill("newer-id");
  await rawId.fill(lookupId);
  await finish();
  await expect(editor).toHaveValue("저장본을 다시 열고 만든 편집");
  await expect(rawId).toHaveValue(lookupId);
  await expect(alert).toHaveCount(0);

  next = "denial";
  await read.click();
  await expect(alert).toHaveText("로그인 또는 전략 권한이 필요합니다.");
  await expect(alert).not.toContainText("private detail");
  next = "wrong-id";
  await read.click();
  await expect(alert).toHaveText("실행 ID 확인 불가");
  await expect(editor).toHaveValue("저장본을 다시 열고 만든 편집");

  next = "ready";
  await read.click();
  await expect(editor).toHaveValue(archived.name);
  await expect(rawId).toHaveValue(lookupId);
  await expect(
    page.getByText("고정 버전 v2 · " + pin, { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("실행 기록 조회 전용", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "합성 실행 시작", exact: true }),
  ).toBeDisabled();
  await expect(
    page.locator("#run-monitor button[aria-current=true]"),
  ).toHaveCount(0);
  await expect(alert).toHaveCount(0);
  expect(requests).toEqual([
    "GET /workflows",
    ...Array(6).fill("GET " + lookup),
  ]);
});

test("ordinary synthetic indicator shows only exact latest level comparison evidence", async ({
  page,
}) => {
  const runId = "s153-level-run";
  const archiveId = "s153-archived-run";
  const at = "2026-12-01T02:00:00.123456Z";
  const hash = "c".repeat(64);
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "s153-sampled-level",
    workflow_version: 1,
    name: "합성 지표 비교 예시",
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
        node_id: "signal",
        node_type: "indicator",
        node_schema_version: 1,
        config: {
          series_id: "fixture-signal",
          unit: "index",
          threshold: "10",
          operator: "GTE",
          trigger: "level",
          freshness_seconds: 60,
        },
      },
      {
        node_id: "out",
        node_type: "condition_result",
        node_schema_version: 1,
        config: {},
      },
    ],
    edges: [
      {
        edge_id: "signal-result",
        source_node_id: "signal",
        source_port: "result",
        target_node_id: "out",
        target_port: "condition",
      },
    ],
  };
  const clock = { status: "manual", due_now: false };
  const state = {
    run_id: runId,
    stopped: false,
    evaluation_seq: 2,
    evaluation_at: at,
    reset_epoch: 0,
    emitted: [],
    pending: {},
  };
  const wire = {
    node_id: "signal",
    kind: "indicator",
    operator: null,
    required_hits: null,
    expires_at: null,
    result: {
      raw: "FALSE",
      effective: "FALSE",
      reason: "evaluated",
      value: "0",
      hits: 0,
      input_refs: ["present-observation-id"],
    },
  };
  const data = {
    ...state,
    workflow_id: graph.workflow_id,
    workflow_version: graph.workflow_version,
    approval_hash: hash,
    mode: "DRY_RUN",
    clock,
    committed_enrolled: false,
    pending_count: 0,
    intent_count: 0,
    condition_summary: [{ node_id: "signal", inputs: [], edges: [] }],
    nodes: [wire],
  };
  const emit = await mockWorkflowFrames(page);
  const requests: string[] = [];
  let ordinaryStopped = false;
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", (route) => {
    const request = route.request();
    const { pathname, search } = new URL(request.url());
    const path = pathname.replace("/api/v1/strategy", "");
    requests.push(request.method() + " " + path + search);
    if (request.method() !== "GET")
      return route.fulfill({ status: 409, json: {} });
    if (path === "/workflows")
      return route.fulfill({ json: { data: [], next_cursor: null } });
    const archived = path === "/dry-runs/" + archiveId + "/detail";
    if (archived || path === "/dry-runs/" + runId + "/detail")
      return route.fulfill({
        json: {
          definition: { data: graph, approval_hash: hash },
          state:
            archived || ordinaryStopped
              ? {
                  ...state,
                  run_id: archived ? archiveId : runId,
                  stopped: true,
                }
              : state,
          clock,
          latest: null,
          reservation_status: archived ? "released" : "imported",
          definition_archived: archived,
        },
      });
    return route.fulfill({ status: 403, json: {} });
  });
  await page.goto("/workflows");
  async function open(id: string) {
    await page.getByLabel("실행 ID", { exact: true }).fill(id);
    await page.getByRole("button", { name: "실행 조회", exact: true }).click();
  }
  const frame = (sequence: number, payload: unknown) => ({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence,
    as_of: at,
    ...(sequence ? { base_sequence: sequence - 1 } : {}),
    data: payload,
  });
  async function stream(id: string, sequence: number, payload: unknown) {
    const path = "/dry-runs/" + id + "/stream";
    const event = sequence ? "workflow.delta" : "workflow.snapshot";
    const send = () => emit(path, event, frame(sequence, payload));
    if (sequence) expect(await send()).toBe(true);
    else await expect.poll(send).toBe(true);
  }
  await open(runId);
  const monitor = page.getByLabel("실시간 실행 상태");
  const metric = monitor.locator(".strategy-metrics > div").filter({
    has: page.getByText("signal · indicator", { exact: true }),
  });
  const evidence = monitor.getByRole("group", {
    name: "합성 지표 평가 근거",
    exact: true,
  });
  await expect(evidence).toHaveCount(0);
  await stream(runId, 0, data);
  await expect(
    metric.getByText("FALSE / FALSE", { exact: true }),
  ).toBeVisible();
  await expect(
    metric.getByRole("group", { name: "합성 지표 평가 근거", exact: true }),
  ).toBeVisible();
  await expect(
    evidence.getByText("마지막 합성 평가 관측값 · 0 index"),
  ).toBeVisible();
  await expect(evidence.getByText("고정 비교 기준 · ≥ 10 index")).toBeVisible();
  await expect(monitor).not.toContainText("present-observation-id");

  const hidden = [
    {
      ...data,
      nodes: [
        {
          ...wire,
          result: {
            ...wire.result,
            raw: "UNKNOWN",
            effective: "UNKNOWN",
            reason: "invalid_input",
          },
        },
      ],
    },
    {
      ...data,
      nodes: [
        { ...wire, result: { ...wire.result, reason: "same_observation" } },
      ],
    },
    { ...data, clock: { ...clock, status: "failed" } },
    { ...data, approval_hash: "d".repeat(64) },
    { ...data, stopped: true },
  ];
  for (let i = 0; i < hidden.length; i++) {
    // A newly accepted positive in between prevents stale absence false positives.
    await stream(runId, 2 * i + 1, hidden[i]);
    await expect(evidence).toHaveCount(0);
    await stream(runId, 2 * i + 2, data);
    await expect(evidence).toHaveCount(1);
  }

  // The exact same ordinary run becomes known stopped through a read while
  // its prior accepted active SSE payload is still mounted.
  ordinaryStopped = true;
  await page
    .getByRole("button", { name: "시계 및 실행 상태 조회", exact: true })
    .click();
  await expect(
    page.getByText("실행 " + runId + " · STOPPED", { exact: false }),
  ).toBeVisible();
  await expect(
    metric.getByText("FALSE / FALSE", { exact: true }),
  ).toBeVisible();
  await expect(evidence).toHaveCount(0);

  await open(archiveId);
  await expect(
    page.getByText("고정 정의 보관됨", { exact: true }),
  ).toBeVisible();
  await expect(evidence).toHaveCount(0);
  // Contradictory active-looking mock still cannot qualify a known archive.
  await stream(archiveId, 0, { ...data, run_id: archiveId });
  await expect(
    metric.getByText("FALSE / FALSE", { exact: true }),
  ).toBeVisible();
  await expect(evidence).toHaveCount(0);
  expect(requests).toEqual([
    "GET /workflows",
    "GET /dry-runs/" + runId + "/detail",
    "GET /dry-runs/" + runId + "/detail",
    "GET /dry-runs/" + archiveId + "/detail",
  ]);
});

test("current run clock refresh keeps exact saved scope and leaves local edits intact", async ({
  page,
}) => {
  const runId = "clock-refresh-fixture";
  const exact = "/dry-runs/" + runId + "/detail";
  const at = "2026-11-27T15:00:00Z";
  const graph: Graph = {
    schema_version: 2,
    workflow_id: "s156-saved-a",
    workflow_version: 1,
    name: "현재 실행 고정 정의",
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
        node_id: "signal",
        node_type: "indicator",
        node_schema_version: 1,
        config: {
          series_id: "fixture-clock",
          threshold: "10",
          unit: "index",
          trigger: "level",
          operator: "GTE",
          freshness_seconds: 60,
        },
      },
      {
        node_id: "out",
        node_type: "condition_result",
        node_schema_version: 1,
        config: {},
      },
    ],
    edges: [
      {
        edge_id: "signal-out",
        source_node_id: "signal",
        source_port: "result",
        target_node_id: "out",
        target_port: "condition",
      },
    ],
  };
  const definition = { data: graph, approval_hash: "a".repeat(64) };
  const other = {
    data: { ...graph, workflow_id: "s156-saved-b", name: "다른 저장 Workflow" },
    approval_hash: "b".repeat(64),
  };
  const frame = (sequence: number): EvaluationResult => ({
    state: {
      run_id: runId,
      stopped: false,
      evaluation_seq: sequence,
      evaluation_at: at,
      emitted: [],
      refresh_attempted: [],
      reset_epoch: 0,
    },
    nodes: {},
    refresh_requests: [],
    new_intents: [],
    source_quality_ok: true,
  });
  let phase: "open" | "update" | "wrong-pin" | "deny" | "late-deny" = "open";
  let release: (() => void) | undefined;
  const requests: string[] = [];
  await mockWorkflowFrames(page);
  await page.route("**/api/v1/auth/session", (route) =>
    route.fulfill({ status: 401, json: {} }),
  );
  await page.route("**/api/v1/strategy/**", async (route) => {
    const request = route.request();
    const { pathname, search } = new URL(request.url());
    const path = pathname.replace("/api/v1/strategy", "");
    requests.push(request.method() + " " + path + search);
    if (request.method() !== "GET")
      return route.fulfill({ status: 409, json: {} });
    if (path === "/workflows")
      return route.fulfill({
        json: { data: [definition, other], next_cursor: null },
      });
    if (path !== exact) return route.fulfill({ status: 404, json: {} });
    const issued = phase;
    if (issued === "update" || issued === "late-deny") {
      await new Promise<void>((resolve) => {
        release = resolve;
      });
    }
    if (issued === "deny" || issued === "late-deny")
      return route.fulfill({
        status: 403,
        json: { detail: "private details" },
      });
    const latest = frame(issued === "open" ? 1 : 2);
    return route.fulfill({
      json: {
        definition:
          issued === "wrong-pin"
            ? {
                ...definition,
                data: { ...graph, workflow_version: 2 },
              }
            : definition,
        state: latest.state,
        latest,
        clock: { status: issued === "open" ? "manual" : "active" },
        committed_enrolled: false,
        reservation_status: "imported",
        definition_archived: false,
      },
    });
  });
  await page.goto("/workflows");
  const rawId = page.getByLabel("실행 ID", { exact: true });
  const refresh = page.getByRole("button", {
    name: "시계 및 실행 상태 조회",
    exact: true,
  });
  const editor = page.getByLabel("Workflow 이름", { exact: true });
  const evaluation = page.getByLabel("합성 평가 입력 JSON", { exact: true });
  const alert = page.getByRole("alert");
  const search = page.getByRole("button", { name: "검색", exact: true });
  const exportGraph = async () => {
    await page
      .getByRole("button", { name: "JSON 내보내기", exact: true })
      .click();
    return JSON.parse(
      await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
    ) as Graph;
  };
  async function finish() {
    await expect.poll(() => !!release).toBe(true);
    const resume = release!;
    release = undefined;
    resume();
    await expect(search).toBeEnabled();
  }

  await rawId.fill(runId);
  await page.getByRole("button", { name: "실행 조회", exact: true }).click();
  await expect(refresh).toBeEnabled();
  await expect(page.getByText("실행 이력 (1)", { exact: true })).toBeVisible();
  phase = "update";
  await refresh.evaluate((button) => {
    if (!(button instanceof HTMLButtonElement))
      throw new Error("expected a native status button");
    button.click();
    button.click();
  });
  await expect.poll(() => !!release).toBe(true);
  expect(requests.filter((request) => request === "GET " + exact)).toHaveLength(
    2,
  );
  await editor.fill("시계 상태 조회 도중 적용한 변경");
  await evaluation.fill('{"draft":"로컬 입력"}');
  await rawId.fill("다른-ID-입력");
  const dirty = await exportGraph();
  await finish();
  await expect(page.getByText("실행 이력 (2)", { exact: true })).toBeVisible();
  await expect(page.getByText(/시계: active ·/)).toBeVisible();
  await expect(
    page.getByText(/clock-refresh-fixture · WALL CLOCK FIXTURE · 평가 #2/),
  ).toBeVisible();
  expect(await exportGraph()).toEqual(dirty);
  await expect(rawId).toHaveValue("다른-ID-입력");
  await expect(evaluation).toHaveValue('{"draft":"로컬 입력"}');
  await expect(
    page.getByRole("button", { name: "실행 취소", exact: true }),
  ).toBeEnabled();
  await expect(
    page.locator("#run-monitor button[aria-current=true]"),
  ).toHaveCount(0);

  phase = "wrong-pin";
  await refresh.click();
  await expect(alert).toHaveText("실행 고정 버전 확인 불가");
  expect(await exportGraph()).toEqual(dirty);
  await expect(page.getByText("실행 이력 (2)", { exact: true })).toBeVisible();

  phase = "deny";
  await refresh.click();
  await expect(alert).toHaveText("로그인 또는 전략 권한이 필요합니다.");
  await expect(alert).not.toContainText("private details");

  phase = "late-deny";
  await refresh.click();
  await expect(search).toBeDisabled();
  await page
    .getByRole("button", { name: other.data.name + " v1", exact: true })
    .click();
  await editor.fill("새로 연 저장본의 미저장 편집");
  await finish();
  await expect(editor).toHaveValue("새로 연 저장본의 미저장 편집");
  await expect(page.getByLabel("실시간 실행 상태")).toHaveCount(0);
  await expect(page.getByText(/실행 이력 \(/)).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "Stop", exact: true }),
  ).toBeDisabled();
  await expect(alert).toHaveCount(0);
  expect(requests).toEqual([
    "GET /workflows",
    ...Array(5).fill("GET " + exact),
  ]);
});

for (const stage of [
  "post-success",
  "post-denied",
  "clock",
  "current",
] as const) {
  test(`manual evaluation request association: ${stage}`, async ({ page }) => {
    const runId = "manual-evaluation-a";
    const base = "/dry-runs/" + runId;
    const at = "2026-11-27T15:00:00Z";
    const data: Graph = {
      schema_version: 2,
      workflow_id: "s165-saved-a",
      workflow_version: 1,
      name: "합성 평가 요청 저장본",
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
          node_id: "signal",
          node_type: "indicator",
          node_schema_version: 1,
          config: {
            series_id: "fixture-s165",
            threshold: "10",
            unit: "index",
            trigger: "level",
            operator: "GTE",
            freshness_seconds: 60,
          },
        },
        {
          node_id: "out",
          node_type: "condition_result",
          node_schema_version: 1,
          config: {},
        },
      ],
      edges: [
        {
          edge_id: "signal-out",
          source_node_id: "signal",
          source_port: "result",
          target_node_id: "out",
          target_port: "condition",
        },
      ],
    };
    const a = { data, approval_hash: "a".repeat(64) };
    const b = {
      data: {
        ...data,
        workflow_id: "s165-saved-b",
        name: "다른 합성 평가 저장본",
      },
      approval_hash: "b".repeat(64),
    };
    const original: EvaluationResult = {
      state: {
        run_id: runId,
        evaluation_seq: 1,
        evaluation_at: at,
        stopped: false,
        emitted: [],
        refresh_attempted: [],
        reset_epoch: 0,
      },
      nodes: {},
      refresh_requests: [],
      new_intents: [],
      source_quality_ok: true,
    };
    const answer: EvaluationResult = {
      ...original,
      state: {
        ...original.state,
        evaluation_seq: 2,
        evaluation_at: "2026-11-27T15:00:01Z",
      },
      nodes: {
        signal: {
          raw: "TRUE",
          effective: "TRUE",
          reason: "evaluated",
          hits: 0,
          input_refs: [],
        },
      },
    };
    let deliver = () => {};
    let held = false;
    const gate = new Promise<void>((resolve) => {
      deliver = resolve;
    });
    async function hold() {
      held = true;
      await gate;
    }
    const requests: string[] = [];
    const posts: { body: unknown; csrf: string | undefined }[] = [];
    await mockWorkflowFrames(page);
    // These are intercepted loopback requests, not a real authenticated session.
    await page.addInitScript(() => {
      Object.defineProperty(document, "cookie", {
        configurable: true,
        get: () => "__Host-autoaxe-csrf=fixture-test",
      });
    });
    await page.route("**/api/v1/auth/session", (route) =>
      route.fulfill({ status: 401, json: {} }),
    );
    await page.route("**/api/v1/strategy/**", async (route) => {
      const request = route.request();
      const { pathname, search } = new URL(request.url());
      const key =
        request.method() +
        " " +
        pathname.replace("/api/v1/strategy", "") +
        search;
      requests.push(key);
      if (key === "GET /workflows")
        return route.fulfill({ json: { data: [a, b], next_cursor: null } });
      if (key === "GET " + base + "/detail")
        return route.fulfill({
          json: {
            definition: a,
            state: original.state,
            latest: original,
            clock: { status: "manual" },
            committed_enrolled: false,
            reservation_status: "imported",
            definition_archived: false,
          },
        });
      if (key === "POST " + base + "/evaluate") {
        posts.push({
          body: request.postDataJSON(),
          csrf: request.headers()["x-csrf-token"],
        });
        if (stage !== "clock") await hold();
        if (stage === "post-denied")
          return route.fulfill({
            status: 403,
            json: { detail: "old request error" },
          });
        return route.fulfill({ json: answer });
      }
      if (key === "GET " + base + "/clock") {
        if (stage === "clock") await hold();
        return route.fulfill({ json: { status: "manual" } });
      }
      return route.fulfill({ status: 404, json: {} });
    });

    await page.goto("/workflows");
    const execution = page.locator("section").filter({
      has: page.getByRole("heading", { name: "DRY_RUN 실행 및 이력" }),
    });
    const lookup = execution.getByLabel("실행 ID", { exact: true });
    const evaluation = execution.getByLabel("합성 평가 입력 JSON", {
      exact: true,
    });
    const evaluate = execution.getByRole("button", {
      name: "평가",
      exact: true,
    });
    const stop = execution.getByRole("button", { name: "Stop", exact: true });
    const monitor = execution.getByLabel("실시간 실행 상태");
    const search = page.getByRole("button", { name: "검색", exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const runLine = (seq: number) =>
      execution.getByText(
        `실행 ${runId} · MANUAL FIXTURE · 평가 #${seq} · 의도 0개 · 주기 0`,
        {
          exact: true,
        },
      );
    await lookup.fill(runId);
    await execution
      .getByRole("button", { name: "실행 조회", exact: true })
      .click();
    await expect(runLine(1)).toBeVisible();
    await expect(
      execution.getByText("실행 이력 (1)", { exact: true }),
    ).toBeVisible();
    await execution
      .getByRole("button", { name: "합성 이벤트 예제", exact: true })
      .click();
    const submitted: unknown = JSON.parse(await evaluation.inputValue());
    const localInput = '{"draft":"평가 응답 후에도 유지"}';
    const localName =
      stage === "current"
        ? "현재 실행의 로컬 편집"
        : "새로 연 저장본의 로컬 편집";
    try {
      await evaluate.click();
      await expect.poll(() => held).toBe(true);
      await expect(search).toBeDisabled();
      expect(posts).toEqual([{ body: submitted, csrf: "fixture-test" }]);
      if (stage !== "current") {
        await page
          .getByRole("button", { name: b.data.name + " v1", exact: true })
          .click();
        await expect(name).toHaveValue(b.data.name);
        await expect(monitor).toHaveCount(0);
      }
      await name.fill(localName);
      await evaluation.fill(localInput);
      await lookup.fill("unrelated-lookup");
    } finally {
      deliver();
    }
    await expect(search).toBeEnabled();
    await expect(name).toHaveValue(localName);
    await expect(evaluation).toHaveValue(localInput);
    await expect(lookup).toHaveValue("unrelated-lookup");
    await expect(page.locator(".strategy-error")).toHaveCount(0);
    if (stage === "current") {
      await expect(runLine(2)).toBeVisible();
      await expect(
        execution.getByText("실행 이력 (2)", { exact: true }),
      ).toBeVisible();
      await expect(
        execution.getByText("TRUE / TRUE", { exact: true }),
      ).toBeVisible();
      await expect(stop).toBeEnabled();
    } else {
      await expect(monitor).toHaveCount(0);
      await expect(execution.getByText(/실행 이력 \(/)).toHaveCount(0);
      await expect(
        execution.getByText("TRUE / TRUE", { exact: true }),
      ).toHaveCount(0);
      await expect(evaluate).toBeDisabled();
      await expect(stop).toBeDisabled();
      await expect(
        execution.getByRole("button", {
          name: "시계 및 실행 상태 조회",
          exact: true,
        }),
      ).toHaveCount(0);
    }
    expect(requests).toEqual([
      "GET /workflows",
      "GET " + base + "/detail",
      "POST " + base + "/evaluate",
      ...(stage === "clock" || stage === "current"
        ? ["GET " + base + "/clock"]
        : []),
    ]);
  });
}
