// A legitimate archive invalidates the next explicit same-v1 preview.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, reader, archiver, old, newer, local } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || reader[0] === archiver[0])
  throw Error("Distinct signed loopback fixture sessions required");

const api = origin + "/api/v1/strategy/workflows";
const exact = api + "/" + encodeURIComponent(old.data.workflow_id);
const oldUrl = exact + "?version=1";
const archiveUrl = exact + "/versions/1";
const newUrl = exact + "?version=2";
const reads = { A: [], B: [] },
  writes = [],
  offOrigin = [];
const browser = await chromium.launch({
  args: [
    "--ignore-certificate-errors-spki-list=" + spki,
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  ],
});
try {
  async function signedPage(identity, [sid, csrf]) {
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
    page.on("request", (r) => {
      const method = r.method(),
        url = r.url();
      if (!url.startsWith(origin + "/")) offOrigin.push(url);
      if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
        writes.push([identity, method, url, r.postData()]);
      if (
        method === "GET" &&
        (url === api || url.startsWith(api + "/") || url.startsWith(api + "?"))
      )
        reads[identity].push(url);
    });
    return page;
  }

  function identify(status, cache, id, code) {
    expect([status, cache]).toEqual([code, "no-store"]);
    expect(id).toMatch(/^[0-9a-f]{32}$/);
    return id;
  }
  function nativeId(r, code) {
    const headers = r.headers();
    return identify(
      r.status(),
      headers["cache-control"],
      headers["x-request-id"],
      code,
    );
  }

  const a = await signedPage("A", reader);
  const [catalog] = await Promise.all([
    a.waitForResponse((r) => r.request().method() === "GET" && r.url() === api),
    a.goto(origin + "/workflows", { waitUntil: "domcontentloaded" }),
  ]);
  expect(catalog.status()).toBe(200);
  expect(await catalog.json()).toEqual({ data: [newer], next_cursor: null });
  const button = (name) => a.getByRole("button", { name, exact: true });
  const text = a.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const title = a.getByLabel("Workflow 이름", { exact: true });
  const nested = a.locator('.react-flow__node[data-id="nested"]');
  const badge = nested.getByRole("group", {
    name: "적용된 Workflow 참조",
    exact: true,
  });
  const preview = a.getByRole("region", {
    name: "고정 하위 Workflow",
    exact: true,
  });
  const result = preview.getByRole("region", {
    name: "하위 그래프 조회 결과",
    exact: true,
  });
  const read = preview.getByRole("button", {
    name: "하위 그래프 조회",
    exact: true,
  });
  const alert = preview.getByRole("alert");
  const versionLabel = old.data.workflow_id + " · v1";
  const fallback = "고정 v1 · " + old.data.workflow_id;
  const pin = preview.getByText("적용된 참조 · " + versionLabel, {
    exact: true,
  });
  const exportText = async () => {
    await button("JSON 내보내기").click();
    return text.inputValue();
  };
  const reread = async () => {
    const [response] = await Promise.all([
      a.waitForResponse(
        (r) => r.request().method() === "GET" && r.url() === oldUrl,
      ),
      read.click(),
    ]);
    return response;
  };

  await text.fill(JSON.stringify(local));
  await button("새 Workflow로 가져오기").click();
  await nested.click();
  await expect(pin).toBeVisible();
  await expect(badge).toHaveText(fallback);
  await expect(title).toHaveValue(local.name);
  await expect(button(local.name + " v1")).toHaveCount(0);
  await expect(button("합성 실행 시작")).toBeDisabled();
  expect(reads.A).toEqual([api]);
  expect(writes).toEqual([]);
  console.error("s258: local unsaved v1 pin ready");

  const success = await reread();
  const first = { id: nativeId(success, 200), body: await success.text() };
  expect(JSON.parse(first.body)).toEqual(old);
  await expect(
    result.getByRole("heading", { name: old.data.name, exact: true }),
  ).toBeVisible();
  await expect(result.getByText(versionLabel, { exact: true })).toBeVisible();
  await expect(
    result.getByText(old.approval_hash, { exact: true }),
  ).toBeVisible();
  await expect(result).toContainText("노드 2개 · 연결 1개");
  await expect(
    result.getByRole("list", { name: "하위 노드" }).getByRole("listitem"),
  ).toHaveText(old.data.nodes.map((n) => n.node_id + " · " + n.node_type));
  await expect(
    result.getByRole("list", { name: "하위 연결" }).getByRole("listitem"),
  ).toHaveText(
    old.data.edges.map(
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
  await expect(badge.getByText(old.data.name, { exact: true })).toBeVisible();
  await expect(alert).toHaveCount(0);
  await expect(read).toBeEnabled();
  const before = await exportText();
  const draft = JSON.parse(before);
  expect(draft.workflow_id).toMatch(/^workflow-[0-9a-f-]{36}$/);
  expect(draft).toEqual({ ...local, workflow_id: draft.workflow_id });
  expect(reads.A).toEqual([api, oldUrl]);
  console.error("s258: positive exact v1 preview and export settled");

  const b = await signedPage("B", archiver);
  const catalogueB = await b.goto(api, { waitUntil: "domcontentloaded" });
  expect(catalogueB.status()).toBe(200);
  expect(await catalogueB.json()).toEqual({ data: [newer], next_cursor: null });
  async function bFetch(url, method, expected) {
    const r = await b.evaluate(
      async ({ address, method, csrf }) => {
        const response = await window.fetch(address, {
          method,
          credentials: "same-origin",
          cache: "no-store",
          redirect: "error",
          ...(method === "DELETE" ? { headers: { "X-CSRF-Token": csrf } } : {}),
        });
        return {
          status: response.status,
          cache: response.headers.get("cache-control"),
          id: response.headers.get("x-request-id"),
          body: await response.text(),
        };
      },
      { address: url, method, csrf: archiver[1] },
    );
    return { id: identify(r.status, r.cache, r.id, expected), body: r.body };
  }
  const archived = await bFetch(archiveUrl, "DELETE", 204);
  expect(archived.body).toBe("");
  const healthy = await bFetch(newUrl, "GET", 200);
  expect(JSON.parse(healthy.body)).toEqual(newer);
  expect(writes).toEqual([["B", "DELETE", archiveUrl, null]]);
  console.error("s258: independent B archived only v1 and read healthy v2");

  await a.bringToFront();
  await expect(badge.getByText(old.data.name, { exact: true })).toBeVisible();
  await expect(result).toBeVisible();
  expect(reads.A).toEqual([api, oldUrl]);
  const failure = await reread();
  // The native metadata is enough for the failing read; the
  // ASGI observer joins its genuine body by request ID without parsing via CDP.
  const last = { id: nativeId(failure, 404) };
  await expect(alert).toHaveText(
    "고정 하위 버전을 조회할 수 없습니다. 참조 버전과 보관 상태 및 조회 권한을 확인하세요.",
  );
  await expect(result).toHaveCount(0);
  await expect(preview.getByRole("status")).toHaveCount(0);
  await expect(read).toBeEnabled();
  await expect(badge).toHaveText(fallback);
  await expect(pin).toBeVisible();
  await expect(title).toHaveValue(local.name);
  await expect(button(local.name + " v1")).toHaveCount(0);
  await expect(button(newer.data.name + " v2")).toBeVisible();
  const after = await exportText();
  expect(after).toBe(before);
  expect(reads).toEqual({ A: [api, oldUrl, oldUrl], B: [api, newUrl] });
  expect(writes).toEqual([["B", "DELETE", archiveUrl, null]]);
  expect(offOrigin).toEqual([]);
  console.error(
    "s258: explicit v1 denial cleared name and topology without changing draft",
  );
  console.log(
    JSON.stringify({ before, after, wire: [first, archived, healthy, last] }),
  );
} finally {
  await browser.close();
}
