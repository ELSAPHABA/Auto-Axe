// A real late child response must not repaint the same node after local Apply.
/* global window */
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, old, newer, parent, ready, release } =
  JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

const api = origin + "/api/v1/strategy/workflows";
const exact = (record) =>
  api +
  "/" +
  encodeURIComponent(record.data.workflow_id) +
  "?version=" +
  record.data.workflow_version;
const oldUrl = exact(old);
const newUrl = exact(newer);
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1200 },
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

  const reads = [],
    writes = [],
    arrivals = [],
    finished = [];
  const isPreview = (request) =>
    request.method() === "GET" && [oldUrl, newUrl].includes(request.url());
  page.on("request", (request) => {
    const url = request.url();
    if (!url.startsWith(origin + "/api/")) return;
    if (!["GET", "HEAD"].includes(request.method()))
      writes.push([request.method(), url]);
    else if (
      url === api ||
      url.startsWith(api + "/") ||
      url.startsWith(api + "?")
    )
      reads.push(url);
  });
  page.on("response", (response) => {
    if (isPreview(response.request())) arrivals.push(response);
  });
  page.on("requestfinished", (request) => {
    if (isPreview(request)) finished.push(request.url());
  });
  const identify = (response, url) => {
    expect(response.url()).toBe(url);
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const id = response.headers()["x-request-id"];
    expect(id).toMatch(/^[0-9a-f]{32}$/);
    return id;
  };

  const [catalog] = await Promise.all([
    page.waitForResponse(
      (r) => r.url() === api && r.request().method() === "GET",
    ),
    page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" }),
  ]);
  expect(catalog.status()).toBe(200);
  const listed = await catalog.json();
  expect(listed.data).toHaveLength(2);
  expect(listed.data).toEqual(expect.arrayContaining([newer, parent]));
  console.error("s248: signed catalogue arrived");

  const button = (name) => page.getByRole("button", { name, exact: true });
  await button(parent.data.name + " v1").click();
  const title = page.getByLabel("Workflow 이름", { exact: true });
  const dirty = { ...parent.data, name: "S248 unsaved parent title" };
  await title.fill(dirty.name);
  const pin = (record) => ({
    workflow_id: record.data.workflow_id,
    workflow_version: record.data.workflow_version,
    approval_hash: record.approval_hash,
  });
  const draft = {
    ...dirty,
    nodes: dirty.nodes.map((n) =>
      n.node_id === "nested" ? { ...n, config: pin(newer) } : n,
    ),
  };
  const field = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  async function exported() {
    await button("JSON 내보내기").click();
    return field.inputValue();
  }
  const nested = page.locator('.react-flow__node[data-id="nested"]');
  await nested.click();
  const badge = nested.getByRole("group", {
    name: "적용된 Workflow 참조",
    exact: true,
  });
  const preview = page.getByRole("region", {
    name: "고정 하위 Workflow",
    exact: true,
  });
  const open = preview.getByRole("button", {
    name: "하위 그래프 조회",
    exact: true,
  });
  const result = preview.getByRole("region", {
    name: "하위 그래프 조회 결과",
    exact: true,
  });
  const pending = preview.getByText("고정 하위 버전 조회 중", { exact: true });
  const config = page.getByLabel("노드 설정 JSON", { exact: true });
  const versionLine = (record) =>
    record.data.workflow_id + " · v" + record.data.workflow_version;

  await expect(badge).toHaveText("고정 v1 · " + old.data.workflow_id);
  expect(JSON.parse(await exported())).toEqual(dirty);
  expect(reads).toEqual([api]);
  await open.click();
  await expect(pending).toBeVisible();
  await expect(open).toBeDisabled();
  await expect.poll(() => existsSync(ready)).toBe(true);
  expect(arrivals).toEqual([]);
  expect(finished).toEqual([]);
  expect(reads).toEqual([api, oldUrl]);
  console.error("s248: genuine old reply produced and held");

  if (!(await config.isVisible()))
    await page.getByText("고급 설정 JSON", { exact: true }).click();
  await config.fill(JSON.stringify(pin(newer)));
  await expect(
    preview.getByText("적용된 참조 · " + versionLine(old), { exact: true }),
  ).toBeVisible();
  await expect(pending).toBeVisible();
  await button("설정 적용").click();
  await expect(
    preview.getByText("적용된 참조 · " + versionLine(newer), { exact: true }),
  ).toBeVisible();
  await expect(badge).toHaveText("고정 v2 · " + newer.data.workflow_id);
  await expect(pending).toHaveCount(0);
  await expect(result).toHaveCount(0);
  await expect(open).toBeEnabled();
  expect(JSON.parse(await exported())).toEqual(draft);
  expect(reads).toEqual([api, oldUrl]);
  console.error(
    "s248: same-node local repin applied with old reply undelivered",
  );

  async function correctCurrentPreview() {
    await expect(
      result.getByRole("heading", { name: newer.data.name, exact: true }),
    ).toBeVisible();
    await expect(
      result.getByText(versionLine(newer), { exact: true }),
    ).toBeVisible();
    await expect(
      result.getByText(newer.approval_hash, { exact: true }),
    ).toBeVisible();
    await expect(result).toContainText("노드 3개 · 연결 2개");
    await expect(
      result
        .getByRole("list", { name: "하위 노드", exact: true })
        .getByRole("listitem"),
    ).toHaveText(newer.data.nodes.map((n) => n.node_id + " · " + n.node_type));
    await expect(
      result
        .getByRole("list", { name: "하위 연결", exact: true })
        .getByRole("listitem"),
    ).toHaveText(
      newer.data.edges.map(
        (e) =>
          e.edge_id +
          " · " +
          e.source_node_id +
          " [" +
          e.source_port +
          "] → " +
          e.target_node_id +
          " [" +
          e.target_port +
          "]",
      ),
    );
    await expect(badge).toContainText("고정 v2 · " + newer.data.workflow_id);
    await expect(
      badge.getByText(newer.data.name, { exact: true }),
    ).toBeVisible();
    await expect(badge.getByText(old.data.name, { exact: true })).toHaveCount(
      0,
    );
    await expect(result).not.toContainText(old.data.name);
    await expect(result).not.toContainText(old.approval_hash);
    await expect(result).not.toContainText("v1-signal");
    await expect(title).toHaveValue(dirty.name);
    await expect(pending).toHaveCount(0);
    await expect(preview.getByRole("alert")).toHaveCount(0);
  }

  await open.click();
  await expect.poll(() => finished).toEqual([newUrl]);
  expect(arrivals.map((r) => r.url())).toEqual([newUrl]);
  const newResponse = arrivals[0];
  const fresh = {
    id: identify(newResponse, newUrl),
    body: await newResponse.text(),
  };
  expect(JSON.parse(fresh.body)).toEqual(newer);
  await correctCurrentPreview();
  const beforeRelease = await exported();
  expect(JSON.parse(beforeRelease)).toEqual(draft);
  expect(reads).toEqual([api, oldUrl, newUrl]);
  console.error("s248: v2 name, hash and topology rendered before v1 delivery");

  writeFileSync(release, "", { flag: "wx" });
  await expect.poll(() => finished).toEqual([newUrl, oldUrl]);
  expect(arrivals.map((r) => r.url())).toEqual([newUrl, oldUrl]);
  // The unchanged original body is retained by the ASGI fixture and joined by ID.
  const stale = { id: identify(arrivals[1], oldUrl) };
  await page.evaluate(
    () =>
      new Promise((done) =>
        window.requestAnimationFrame(() => window.requestAnimationFrame(done)),
      ),
  );
  await correctCurrentPreview();
  expect(reads).toEqual([api, oldUrl, newUrl]);
  console.error("s248: original v1 completed and v2 still visible");

  const [status, cache, readback] = await page.evaluate(async (url) => {
    const response = await window.fetch(url, {
      credentials: "same-origin",
      cache: "no-store",
      redirect: "error",
    });
    return [
      response.status,
      response.headers.get("cache-control"),
      await response.json(),
    ];
  }, exact(parent));
  expect([status, cache, readback]).toEqual([200, "no-store", parent]);
  await correctCurrentPreview();
  const afterRelease = await exported();
  expect(afterRelease).toBe(beforeRelease);
  expect(reads).toEqual([api, oldUrl, newUrl, exact(parent)]);
  expect(writes).toEqual([]);
  console.log(
    JSON.stringify({
      readback,
      beforeRelease,
      afterRelease,
      wire: [stale, fresh],
    }),
  );
} finally {
  await browser.close();
}
