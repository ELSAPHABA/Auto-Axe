// Native local import accepts shape but canonical save still requires live exact pins.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, parent, current } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

const api = origin + "/api/v1/strategy/workflows";
const child = api + "/" + encodeURIComponent(current.data.workflow_id);
const validateUrl = api + "/validate";
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1100 },
  });
  await context.addCookies([
    {
      name: "__Host-autoaxe-sid",
      value: sid,
      url: origin,
      secure: true,
      httpOnly: true,
    },
    { name: "__Host-autoaxe-csrf", value: csrf, url: origin, secure: true },
  ]);
  const page = await context.newPage();
  await page.route("**/*", (route) =>
    route
      .request()
      .url()
      .startsWith(origin + "/")
      ? route.continue()
      : route.abort(),
  );
  const workflowRequests = [],
    writes = [];
  page.on("request", (r) => {
    const method = r.method(),
      url = r.url();
    if (url === api || url.startsWith(api + "/") || url.startsWith(api + "?"))
      workflowRequests.push([method, url]);
    if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
      writes.push([method, url]);
  });
  const responseTo = (method, url) =>
    page.waitForResponse(
      (r) => r.request().method() === method && r.url() === url,
    );
  const wire = async (response, status) => {
    expect(response.status()).toBe(status);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const id = response.headers()["x-request-id"];
    expect(id).toMatch(/^[0-9a-f]{32}$/);
    const observed = { id, request: response.request().postData() };
    // The editor does not consume an error body. The fixture captures it at ASGI.
    if (status !== 200) return observed;
    expect(await response.finished()).toBeNull();
    return { ...observed, body: await response.text() };
  };
  async function getExact(url, status) {
    const [actual, cache, body] = await page.evaluate(async (address) => {
      const response = await window.fetch(address, {
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
      });
      return [
        response.status,
        response.headers.get("cache-control"),
        await response.json(),
      ];
    }, url);
    expect([actual, cache]).toEqual([status, "no-store"]);
    return { status: actual, body };
  }

  const [catalog] = await Promise.all([
    responseTo("GET", api),
    page.goto(origin + "/workflows"),
  ]);
  console.error("s245: catalogue response");
  expect(catalog.status()).toBe(200);
  expect(await catalog.json()).toEqual({ data: [current], next_cursor: null });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const currentItem = button(current.data.name + " v2");
  const parentItem = button(parent.name + " v1");
  const name = page.getByLabel("Workflow 이름", { exact: true });
  const text = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const badge = page.getByRole("group", {
    name: "적용된 Workflow 참조",
    exact: true,
  });
  const start = button("합성 실행 시작");
  const save = button("버전 저장");
  const alert = page.locator(".strategy-error");
  const exportText = async () => {
    await button("JSON 내보내기").click();
    return text.inputValue();
  };
  async function stillUnsaved() {
    await expect(name).toHaveValue(parent.name);
    await expect(badge).toHaveText("고정 v1 · " + current.data.workflow_id);
    await expect(parentItem).toHaveCount(0);
    await expect(currentItem).toBeVisible();
    await expect(start).toBeDisabled();
  }

  await expect(currentItem).toBeVisible();
  await text.fill(JSON.stringify(parent));
  await button("새 Workflow로 가져오기").click();
  await stillUnsaved();
  const preSave = await exportText();
  const draft = JSON.parse(preSave);
  expect(draft.workflow_id).toMatch(/^workflow-[0-9a-f-]{36}$/);
  expect(draft).toEqual({ ...parent, workflow_id: draft.workflow_id });
  expect(workflowRequests).toEqual([["GET", api]]);
  expect(writes).toEqual([]);
  await expect(alert).toHaveCount(0);
  console.error("s245: local import and export verified");

  const [validated] = await Promise.all([
    responseTo("POST", validateUrl),
    button("검증").click(),
  ]);
  console.error("s245: shape response observed");
  const valid = await wire(validated, 200);
  expect(JSON.parse(valid.request)).toEqual({ definition: draft });
  expect(JSON.parse(valid.body)).toEqual({ code: "valid" });
  await expect(
    page.getByText(
      "그래프 구조 검증 통과 · 참조 확인, 저장 또는 실행 승인과는 별개입니다.",
      { exact: true },
    ),
  ).toBeVisible();
  expect(writes).toEqual([["POST", validateUrl]]);

  const path = api + "/" + encodeURIComponent(draft.workflow_id);
  const [failed] = await Promise.all([responseTo("PUT", path), save.click()]);
  console.error("s245: save response observed");
  const rejected = await wire(failed, 404);
  expect(JSON.parse(rejected.request)).toEqual({
    expected_version: 0,
    definition: draft,
  });
  await expect(alert).toHaveText("요청 검증에 실패했습니다.");
  await expect(save).toBeEnabled();
  console.error("s245: normal refusal alert and settled action");
  await stillUnsaved();
  const after = await exportText();
  expect(after).toBe(preSave);
  expect(workflowRequests).toEqual([
    ["GET", api],
    ["POST", validateUrl],
    ["PUT", path],
  ]);

  const missing = [];
  for (const url of [path + "?version=1", child + "?version=1"]) {
    const absent = await getExact(url, 404);
    missing.push(absent.status);
    expect(absent.body).toMatchObject({
      error: {
        code: "HTTP_404",
        message: "strategy resource not found",
        retryable: false,
      },
    });
  }
  console.error("s245: exact missing parent and archived child readbacks");
  const live = await getExact(child + "?version=2", 200);
  expect(live.body).toEqual(current);
  await stillUnsaved();
  await expect(alert).toHaveText("요청 검증에 실패했습니다.");
  await expect(text).toHaveValue(preSave);
  expect(writes).toEqual([
    ["POST", validateUrl],
    ["PUT", path],
  ]);
  expect(workflowRequests).toEqual([
    ["GET", api],
    ["POST", validateUrl],
    ["PUT", path],
    ["GET", path + "?version=1"],
    ["GET", child + "?version=1"],
    ["GET", child + "?version=2"],
  ]);
  console.log(
    JSON.stringify({
      draft: preSave,
      after,
      readback: [...missing, live.body],
      wire: [valid, rejected],
    }),
  );
} finally {
  await browser.close();
}
