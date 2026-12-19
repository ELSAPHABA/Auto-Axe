// Ordinary signed toolbar paste, one canonical save, then a fresh catalogue reopen.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import process from "node:process";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, latestChild, original } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || !sid || !csrf)
  throw Error("Signed isolated fixture required");

const api = origin + "/api/v1/strategy/workflows";
const endpoint = api + "/" + encodeURIComponent(original.data.workflow_id);
const refresh = api + "?search=&after=";
const exact = (version) => endpoint + "?version=" + version;
const [call, terminal] = original.data.nodes;
const [originalEdge] = original.data.edges;
const childPin = "고정 v1 · " + latestChild.data.workflow_id;
const browser = await chromium.launch({
  args: [
    "--ignore-certificate-errors-spki-list=" + spki,
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  ],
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
  const reads = [],
    writes = [],
    offOrigin = [];
  page.on("request", (request) => {
    const url = request.url(),
      method = request.method();
    if (!url.startsWith(origin + "/")) offOrigin.push(url);
    if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
      writes.push([method, url, request.postData()]);
    if (
      method === "GET" &&
      (url === api || url.startsWith(api + "?") || url.startsWith(api + "/"))
    )
      reads.push(url);
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const savedButton = (record) =>
    button(record.data.name + " v" + record.data.workflow_version);
  const pinned = (record) =>
    page.getByText(
      "고정 버전 v" +
        record.data.workflow_version +
        " · " +
        record.approval_hash,
      { exact: true },
    );
  const card = (id) => page.locator('.react-flow__node[data-id="' + id + '"]');
  const badge = (id) => card(id).getByText(childPin, { exact: true });
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const alert = page.locator(".strategy-error");
  const twoSelected = page.getByText(/선택 2개$/);

  function wait(method, address) {
    return page.waitForResponse(
      (r) => r.request().method() === method && r.url() === address,
    );
  }
  function checkWire(wire, record) {
    expect([wire.status, wire.cache]).toEqual([200, "no-store"]);
    expect(wire.id).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.parse(wire.body)).toEqual(record);
    return wire;
  }
  async function exportText() {
    await button("JSON 내보내기").click();
    return json.inputValue();
  }
  async function catalogue(response, record) {
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    expect(await response.json()).toEqual({
      data: [latestChild, record],
      next_cursor: null,
    });
  }
  async function readExact(version, record) {
    const wire = await page.evaluate(async (address) => {
      const response = await window.fetch(address, {
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
      });
      return {
        status: response.status,
        cache: response.headers.get("cache-control"),
        id: response.headers.get("x-request-id"),
        body: await response.text(),
      };
    }, exact(version));
    return checkWire(wire, record);
  }

  const [initial] = await Promise.all([
    wait("GET", api),
    page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" }),
  ]);
  await catalogue(initial, original);
  await savedButton(original).click();
  await expect(pinned(original)).toBeVisible();
  await expect(badge(call.node_id)).toBeVisible();
  await expect(button("실행 취소")).toBeDisabled();
  await expect(button("붙여넣기")).toBeDisabled();
  const pristine = await exportText();
  expect(JSON.parse(pristine)).toEqual(original.data);
  console.error(
    "s274: original parent v1 with retained child v1 opened from fresh catalogue",
  );

  await expect(card(terminal.node_id)).toBeVisible();
  await card(terminal.node_id).press("Enter");
  await expect(card(terminal.node_id)).toHaveClass(/\bselected\b/);
  await expect(card(call.node_id)).toBeVisible();
  // ReactFlow uses the same native selection route for keyboard and pointer.
  const multiKey = process.platform === "darwin" ? "Meta" : "Control";
  await page.keyboard.down(multiKey);
  try {
    await card(call.node_id).press("Enter");
    await expect(twoSelected).toBeVisible();
    await expect(card(call.node_id)).toHaveClass(/\bselected\b/);
    await expect(card(terminal.node_id)).toHaveClass(/\bselected\b/);
  } finally {
    await page.keyboard.up(multiKey);
  }
  console.error(
    "s274: two original nodes selected using ordinary canvas keyboard controls",
  );
  await button("선택 복사").click();
  expect(await exportText()).toBe(pristine);
  await expect(button("붙여넣기")).toBeEnabled();
  await button("붙여넣기").click();
  await expect(page.locator(".react-flow__node")).toHaveCount(4);
  await expect(twoSelected).toBeVisible();
  await expect(alert).toHaveCount(0);
  const pasted = await exportText();
  const draft = JSON.parse(pasted);
  const [copyCall, copyOut] = draft.nodes.slice(2).map((n) => n.node_id);
  const [copyEdge] = draft.edges.slice(1).map((e) => e.edge_id);
  const allIDs = [
    call.node_id,
    terminal.node_id,
    originalEdge.edge_id,
    copyCall,
    copyOut,
    copyEdge,
  ];
  expect(new Set(allIDs).size).toBe(6);
  const shifted = (id) => {
    const { x, y } = original.data.presentation[id];
    return { x: x + 30, y: y + 30 };
  };
  expect(draft).toEqual({
    ...original.data,
    nodes: [
      call,
      terminal,
      { ...call, node_id: copyCall },
      { ...terminal, node_id: copyOut },
    ],
    edges: [
      originalEdge,
      {
        ...originalEdge,
        edge_id: copyEdge,
        source_node_id: copyCall,
        target_node_id: copyOut,
      },
    ],
    presentation: {
      ...original.data.presentation,
      [copyCall]: shifted(call.node_id),
      [copyOut]: shifted(terminal.node_id),
    },
  });
  for (const id of [copyCall, copyOut])
    await expect(card(id)).toHaveClass(/\bselected\b/);
  for (const id of [call.node_id, terminal.node_id])
    await expect(card(id)).not.toHaveClass(/\bselected\b/);
  await expect(badge(call.node_id)).toBeVisible();
  await expect(badge(copyCall)).toBeVisible();
  await expect(button("실행 취소")).toBeEnabled();
  const checkpoint = await readExact(1, original);
  expect(reads).toEqual([api, exact(1)]);
  expect(writes).toEqual([]);
  console.error(
    "s274: native Copy Selection/Paste remapped typed wire and kept exact old pins before Save",
  );

  const next = { ...draft, workflow_version: 2 };
  const [response, refreshed] = await Promise.all([
    wait("PUT", endpoint),
    wait("GET", refresh),
    button("버전 저장").click(),
  ]);
  const savedRequest = JSON.parse(response.request().postData());
  expect(savedRequest).toEqual({ expected_version: 1, definition: next });
  const saveBody = await response.text();
  const savedRecord = JSON.parse(saveBody);
  expect(savedRecord.data).toEqual(next);
  expect(savedRecord.approval_hash).toMatch(/^[0-9a-f]{64}$/);
  expect(savedRecord.approval_hash).not.toBe(original.approval_hash);
  const save = checkWire(
    {
      status: response.status(),
      cache: response.headers()["cache-control"],
      id: response.headers()["x-request-id"],
      body: saveBody,
    },
    savedRecord,
  );
  await catalogue(refreshed, savedRecord);
  await expect(alert).toHaveCount(0);
  await expect(pinned(savedRecord)).toBeVisible();
  const savedExport = await exportText();
  expect(JSON.parse(savedExport)).toEqual(next);
  expect(writes).toEqual([["PUT", endpoint, response.request().postData()]]);
  console.error(
    "s274: one ordinary expected-version save and refreshed catalogue returned v2",
  );

  const [fresh] = await Promise.all([
    wait("GET", api),
    page.reload({ waitUntil: "domcontentloaded" }),
  ]);
  await catalogue(fresh, savedRecord);
  await expect(pinned(savedRecord)).toHaveCount(0);
  await savedButton(savedRecord).click();
  await expect(pinned(savedRecord)).toBeVisible();
  await expect(page.getByLabel("실행 ID", { exact: true })).toHaveValue("");
  for (const id of [call.node_id, terminal.node_id, copyCall, copyOut])
    await expect(card(id)).toBeVisible();
  await expect(badge(call.node_id)).toBeVisible();
  await expect(badge(copyCall)).toBeVisible();
  const reopened = await exportText();
  // Fresh JSONB catalogue reads may enumerate object keys differently.
  expect(JSON.parse(reopened)).toEqual(next);
  const exactV2 = await readExact(2, savedRecord);
  expect(reads).toEqual([api, exact(1), refresh, api, exact(2)]);
  expect(writes).toEqual([["PUT", endpoint, response.request().postData()]]);
  expect(offOrigin).toEqual([]);
  console.log(
    JSON.stringify({
      pasted,
      savedExport,
      reopened,
      savedRequest,
      wire: { checkpoint, save, exactV2 },
    }),
  );
} finally {
  await browser.close();
}
