// Direct Workflow toolbar Clone against the signed loopback HTTPS/PG fixture.
/* global window */
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, records, desiredName } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
const [child, latestChild, , source, short] = records;
expect(source.data.mode).toBe("DRY_RUN");
expect(source.data.fixture_only).toBe(true);
expect(source.data.workflow_id).toBe("s235-typed-parent");
expect(source.data.workflow_version).toBe(2);
expect(
  source.data.nodes.find((n) => n.node_type === "workflow_condition").config,
).toMatchObject({
  workflow_id: child.data.workflow_id,
  workflow_version: 1,
  approval_hash: child.approval_hash,
});
expect(latestChild.data.workflow_version).toBe(2);

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value !== null && typeof value === "object")
    return Object.fromEntries(
      Object.keys(value)
        .sort()
        .map((key) => [key, canonical(value[key])]),
    );
  return value;
}

function approval(value) {
  const graph = { ...value };
  delete graph.presentation;
  return createHash("sha256")
    .update(JSON.stringify(canonical(graph)))
    .digest("hex");
}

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
  const catalogue = origin + "/api/v1/strategy/workflows";
  const validation = catalogue + "/validate";
  const refreshList = catalogue + "?search=&after=";
  const url = (g) => catalogue + "/" + encodeURIComponent(g.workflow_id);
  const versionUrl = (g) => url(g) + "?version=" + g.workflow_version;
  const nonGet = [];
  const outside = [];
  page.on("request", (request) => {
    if (!request.url().startsWith(origin + "/")) outside.push(request.url());
    if (
      request.url().startsWith(origin + "/api/") &&
      request.method() !== "GET"
    )
      nonGet.push([request.method(), request.url()]);
  });
  function response(method, target) {
    return page.waitForResponse(
      (r) => r.url() === target && r.request().method() === method,
    );
  }
  async function readBody(r) {
    expect(r.status()).toBe(200);
    expect(r.headers()["cache-control"]).toBe("no-store");
    return r.json();
  }
  async function read(target) {
    const [status, cache, value] = await page.evaluate(async (address) => {
      const reply = await window.fetch(address, {
        credentials: "same-origin",
        cache: "no-store",
      });
      return [
        reply.status,
        reply.headers.get("cache-control"),
        await reply.json(),
      ];
    }, target);
    expect(status).toBe(200);
    expect(cache).toBe("no-store");
    return value;
  }

  const title = page.getByLabel("Workflow 이름", { exact: true });
  const input = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const button = (name) => page.getByRole("button", { name, exact: true });
  const option = (g) => button(g.name + " v" + g.workflow_version);
  const save = button("버전 저장");
  const start = button("합성 실행 시작");
  const pin = (r) =>
    page.getByText(
      "고정 버전 v" + r.data.workflow_version + " · " + r.approval_hash,
      {
        exact: true,
      },
    );
  const good = page.getByText(
    "그래프 구조 검증 통과 · 참조 확인, 저장 또는 실행 승인과는 별개입니다.",
    { exact: true },
  );
  const bad = page.getByText(
    "그래프 구조 검증 실패 · 노드 설정과 연결을 확인하세요.",
    { exact: true },
  );

  async function draft() {
    await button("JSON 내보내기").click();
    return JSON.parse(await input.inputValue());
  }
  async function open(r) {
    await option(r.data).click();
    await expect(title).toHaveValue(r.data.name);
    await expect(pin(r)).toBeVisible();
    expect(await draft()).toEqual(r.data);
  }
  async function cloneLocally(r) {
    await button("Workflow 복제").click();
    await expect(pin(r)).toHaveCount(0);
    await expect(start).toBeDisabled();
    const value = await draft();
    expect(value.workflow_id).toMatch(/^workflow-[a-f0-9-]{36}$/);
    expect(value.workflow_id).not.toBe(r.data.workflow_id);
    expect(value).toEqual({
      ...r.data,
      workflow_id: value.workflow_id,
      workflow_version: 1,
      name: value.name,
    });
    await expect(title).toHaveValue(value.name);
    return value;
  }
  async function validate(definition) {
    const pending = response("POST", validation);
    await button("검증").click();
    const reply = await pending;
    expect(reply.request().postDataJSON()).toEqual({ definition });
    const outcome = await readBody(reply);
    expect(["valid", "invalid_graph"]).toContain(outcome.code);
    expect(outcome).toEqual({ code: outcome.code });
    await expect(outcome.code === "valid" ? good : bad).toBeVisible();
    return outcome.code;
  }
  function listed(page, wanted) {
    expect(page.next_cursor).toBeNull();
    expect(page.data).toHaveLength(wanted.length);
    expect(page.data).toEqual(expect.arrayContaining(wanted));
  }

  const initial = response("GET", catalogue);
  await page.goto(origin + "/workflows");
  const sources = [source, short, latestChild];
  listed(await readBody(await initial), sources);
  await open(short);
  const shortClone = await cloneLocally(short);
  expect(shortClone.name).toBe(short.data.name + " 복제");
  expect(await validate(shortClone)).toBe("valid");
  await expect(option(shortClone)).toHaveCount(0);

  expect(await read(versionUrl(source.data))).toEqual(source);
  expect(approval(source.data)).toBe(source.approval_hash);
  expect([...source.data.name]).toHaveLength(128);
  expect(source.data.name.length).toBe(129);
  expect([...source.data.name][124]).toBe("🧪");
  await open(source);
  expect(await validate(source.data)).toBe("valid");
  const clone = await cloneLocally(source);
  expect(clone.workflow_id).not.toBe(shortClone.workflow_id);
  const outcome = await validate(clone);
  const validations = Array.from({ length: 3 }, () => ["POST", validation]);
  expect(nonGet).toEqual(validations);
  await expect(option(clone)).toHaveCount(0);

  const boundary = {
    code: outcome,
    points: [...clone.name].length,
    utf16Units: clone.name.length,
    saveEnabled: await save.isEnabled(),
    putCount: nonGet.filter(([method]) => method === "PUT").length,
  };
  console.error(
    "S235 direct Workflow Clone boundary: " + JSON.stringify(boundary),
  );
  expect(boundary).toEqual({
    code: "valid",
    points: 128,
    utf16Units: 129,
    saveEnabled: true,
    putCount: 0,
  });
  expect(clone.name).toBe(desiredName);
  expect([...clone.name][124]).toBe("🧪");
  expect(clone.name.endsWith(" 복제")).toBe(true);

  const cloneUrl = url(clone);
  const pending = response("PUT", cloneUrl);
  const listing = response("GET", refreshList);
  await save.click();
  const reply = await pending;
  const request = reply.request().postDataJSON();
  expect(request).toEqual({ expected_version: 0, definition: clone });
  const saved = await readBody(reply);
  expect(saved).toEqual({ data: clone, approval_hash: approval(clone) });
  expect(saved.approval_hash).not.toBe(source.approval_hash);
  listed(await readBody(await listing), [...sources, saved]);

  const fresh = response("GET", catalogue);
  await page.reload();
  listed(await readBody(await fresh), [...sources, saved]);
  await open(saved);
  const reloaded = await read(versionUrl(clone));
  expect(reloaded).toEqual(saved);
  const historical = [];
  for (const old of records) historical.push(await read(versionUrl(old.data)));
  expect(historical).toEqual(records);
  expect(nonGet).toEqual([...validations, ["PUT", cloneUrl]]);
  expect(outside).toEqual([]);
  console.log(
    JSON.stringify({ shortClone, clone, request, saved, reloaded, historical }),
  );
} finally {
  await browser.close();
}
