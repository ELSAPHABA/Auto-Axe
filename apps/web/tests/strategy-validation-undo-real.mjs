// Native validation after an editor revision, with a genuine held ASGI response.
/* global window */
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, ready, release, parent, children } =
  JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

const api = origin + "/api/v1/strategy/workflows";
const endpoint = api + "/validate";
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

  const posts = [];
  const otherWrites = [];
  const arrivals = [];
  const isValidation = (request) =>
    request.url() === endpoint && request.method() === "POST";
  page.on("request", (request) => {
    if (isValidation(request)) posts.push(request.postData());
    else if (
      request.url().startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(request.method())
    )
      otherWrites.push([request.method(), request.url()]);
  });
  page.on("response", (response) => {
    if (isValidation(response.request()))
      arrivals.push(response.headers()["x-request-id"]);
  });
  const pending = () => page.waitForResponse((r) => isValidation(r.request()));
  const wire = async (response) => {
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    expect(await response.finished()).toBeNull();
    const id = response.headers()["x-request-id"];
    const body = await response.text();
    expect(id).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.parse(body)).toEqual({ code: "valid" });
    return { id, body, request: response.request().postData() };
  };
  const rendered = () =>
    page.evaluate(
      () =>
        new Promise((done) =>
          window.requestAnimationFrame(() =>
            window.requestAnimationFrame(done),
          ),
        ),
    );
  const button = (name) => page.getByRole("button", { name, exact: true });
  const validate = button("검증");
  const undo = button("실행 취소");
  const input = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const activity = page.getByRole("status").filter({
    hasText: /그래프 (구조 검증|검증을 완료)/,
  });
  const pin = page.getByText("고정 버전 v1 · " + parent.approval_hash, {
    exact: true,
  });
  const nodes = page.locator(".react-flow__node");
  async function exported() {
    await button("JSON 내보내기").click();
    return input.inputValue();
  }
  async function read(record) {
    const url =
      api +
      "/" +
      encodeURIComponent(record.data.workflow_id) +
      "?version=" +
      record.data.workflow_version;
    const [status, cache, value] = await page.evaluate(async (address) => {
      const r = await window.fetch(address, {
        credentials: "same-origin",
        cache: "no-store",
      });
      return [r.status, r.headers.get("cache-control"), await r.json()];
    }, url);
    expect(status).toBe(200);
    expect(cache).toBe("no-store");
    expect(value).toEqual(record);
    return value;
  }

  await page.goto(origin + "/workflows");
  await button(parent.data.name + " v1").click();
  await expect(pin).toBeVisible();
  await expect(undo).toBeDisabled();
  await expect(nodes).toHaveCount(parent.data.nodes.length);
  await expect(activity).toHaveCount(0);
  const initialExport = await exported();
  const initial = JSON.parse(initialExport);
  expect(initial).toEqual(parent.data);
  expect(posts).toEqual([]);

  const oldDelivery = pending();
  await validate.click();
  await expect(activity).toHaveText("그래프 구조 검증 중");
  await expect(validate).toBeDisabled();
  await expect.poll(() => existsSync(ready)).toBe(true);
  expect(arrivals).toEqual([]);
  expect(posts).toHaveLength(1);
  expect(JSON.parse(posts[0])).toEqual({ definition: initial });

  await page
    .getByLabel("노드 종류", { exact: true })
    .selectOption("condition_result");
  await button("노드 추가").click();
  await expect(nodes).toHaveCount(initial.nodes.length + 1);
  await expect(activity).toHaveCount(0);
  await expect(validate).toBeEnabled();
  const edited = JSON.parse(await exported());
  expect(edited.nodes.slice(0, -1)).toEqual(initial.nodes);
  expect(edited.nodes.at(-1).node_type).toBe("condition_result");
  expect(edited.edges).toEqual(initial.edges);

  await undo.click();
  await expect(nodes).toHaveCount(initial.nodes.length);
  await expect(pin).toBeVisible();
  const restoredExport = await exported();
  expect(restoredExport).toBe(initialExport);
  await expect(activity).toHaveCount(0);
  expect(arrivals).toEqual([]);
  expect(posts).toHaveLength(1);

  writeFileSync(release, "", { flag: "wx" });
  const stale = await wire(await oldDelivery);
  await rendered();
  // Observe the restored editor before another click or export can mask a late result.
  await expect(activity).toHaveCount(0);
  await expect(validate).toBeEnabled();
  expect(posts).toHaveLength(1);
  expect(arrivals).toEqual([stale.id]);
  const readback = [
    await read(parent),
    await read(children[0]),
    await read(children[1]),
  ];
  await expect(pin).toBeVisible();
  await expect(activity).toHaveCount(0);
  expect(posts).toHaveLength(1);

  const freshDelivery = pending();
  await validate.click();
  const fresh = await wire(await freshDelivery);
  await expect(activity).toHaveText(
    "그래프 구조 검증 통과 · 참조 확인, 저장 또는 실행 승인과는 별개입니다.",
  );
  expect(await exported()).toBe(initialExport);
  expect(posts).toEqual([stale.request, stale.request]);
  expect(fresh.request).toBe(stale.request);
  expect(arrivals).toEqual([stale.id, fresh.id]);
  expect(otherWrites).toEqual([]);
  console.log(
    JSON.stringify({
      initialExport,
      restoredExport,
      readback,
      wire: [stale, fresh],
    }),
  );
} finally {
  await browser.close();
}
