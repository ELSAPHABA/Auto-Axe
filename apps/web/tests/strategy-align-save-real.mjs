// Ordinary signed native alignment, one canonical save, and a fresh catalogue reopen.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, child, original, expected } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || !sid || !csrf)
  throw Error("Signed isolated fixture required");

const api = origin + "/api/v1/strategy/workflows";
const endpoint = api + "/" + encodeURIComponent(original.data.workflow_id);
const refresh = api + "?search=&after=";
const exact = (version) => endpoint + "?version=" + version;
const aligned = { ...expected.data, workflow_version: 1 };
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
    const address = request.url();
    const method = request.method();
    if (!address.startsWith(origin + "/")) offOrigin.push(address);
    if (
      address.startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(method)
    )
      writes.push([method, address, request.postData()]);
    if (
      method === "GET" &&
      (address === api ||
        address.startsWith(api + "?") ||
        address.startsWith(api + "/"))
    )
      reads.push(address);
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
  const left = button("왼쪽 정렬");
  const undo = button("실행 취소");
  const redo = button("다시 실행");
  const save = button("버전 저장");
  const position = (id) =>
    page.locator('.react-flow__node[data-id="' + id + '"]');
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const alert = page.locator(".strategy-error");
  const twoSelected = page.getByText(/선택 2개$/);
  const checkWire = (wire, record) => {
    expect([wire.status, wire.cache]).toEqual([200, "no-store"]);
    expect(wire.id).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.parse(wire.body)).toEqual(record);
    return wire;
  };

  function wait(method, address) {
    return page.waitForResponse(
      (r) => r.request().method() === method && r.url() === address,
    );
  }

  async function exportText() {
    await button("JSON 내보내기").click();
    return json.inputValue();
  }

  async function difference() {
    const [a, b] = await Promise.all([
      position("nested").boundingBox(),
      position("out").boundingBox(),
    ]);
    return a && b ? Math.abs(a.x - b.x) : null;
  }

  async function checkCatalogue(response, record) {
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    expect(await response.json()).toEqual({
      data: [child, record],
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

  const [catalogue] = await Promise.all([
    wait("GET", api),
    page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" }),
  ]);
  await checkCatalogue(catalogue, original);
  await savedButton(original).click();
  await expect(pinned(original)).toBeVisible();
  await expect(left).toBeDisabled();
  await expect(undo).toBeDisabled();
  const pristine = await exportText();
  expect(JSON.parse(pristine)).toEqual(original.data);
  console.error("s266: fresh v1 catalogue and pristine signed editor loaded");

  await page.getByRole("checkbox", { name: "격자 스냅", exact: true }).check();
  await position("out").click();
  await expect(left).toBeDisabled();
  await position("nested").click({ modifiers: ["Control"] });
  await expect(twoSelected).toBeVisible();
  await expect(position("nested")).toHaveClass(/\bselected\b/);
  await expect(position("out")).toHaveClass(/\bselected\b/);
  await expect(position("unselected")).not.toHaveClass(/\bselected\b/);
  await expect(left).toBeEnabled();
  await expect.poll(async () => (await difference()) ?? 0).toBeGreaterThan(1);
  await left.click();
  await expect(twoSelected).toBeVisible();
  await expect(pinned(original)).toBeVisible();
  await expect
    .poll(async () => (await difference()) ?? Infinity)
    .toBeLessThan(1);
  const moved = await exportText();
  expect(JSON.parse(moved)).toEqual(aligned);
  await expect(undo).toBeEnabled();
  await undo.click();
  expect(await exportText()).toBe(pristine);
  await expect(undo).toBeDisabled();
  await expect(redo).toBeEnabled();
  await redo.click();
  expect(await exportText()).toBe(moved);
  await expect(redo).toBeDisabled();
  const checkpoint = await readExact(1, original);
  expect(reads).toEqual([api, exact(1)]);
  expect(writes).toEqual([]);
  console.error(
    "s266: local Left Align/Undo/Redo complete, persisted v1 still exact",
  );

  const [response, refreshed] = await Promise.all([
    wait("PUT", endpoint),
    wait("GET", refresh),
    save.click(),
  ]);
  const savedRequest = JSON.parse(response.request().postData());
  expect(savedRequest).toEqual({
    expected_version: 1,
    definition: expected.data,
  });
  const saved = checkWire(
    {
      status: response.status(),
      cache: response.headers()["cache-control"],
      id: response.headers()["x-request-id"],
      body: await response.text(),
    },
    expected,
  );
  await checkCatalogue(refreshed, expected);
  await expect(alert).toHaveCount(0);
  await expect(pinned(expected)).toBeVisible();
  await expect(undo).toBeDisabled();
  const savedExport = await exportText();
  expect(JSON.parse(savedExport)).toEqual(expected.data);
  expect(writes).toEqual([["PUT", endpoint, response.request().postData()]]);
  console.error(
    "s266: one ordinary save and normal refreshed catalogue returned v2",
  );

  const [fresh] = await Promise.all([
    wait("GET", api),
    page.reload({ waitUntil: "domcontentloaded" }),
  ]);
  await checkCatalogue(fresh, expected);
  await expect(pinned(expected)).toHaveCount(0);
  await savedButton(expected).click();
  await expect(pinned(expected)).toBeVisible();
  await expect(page.getByLabel("실행 ID", { exact: true })).toHaveValue("");
  await expect
    .poll(async () => (await difference()) ?? Infinity)
    .toBeLessThan(1);
  const reopened = await exportText();
  expect(reopened).toBe(savedExport);
  const exactV2 = await readExact(2, expected);
  expect(reads).toEqual([api, exact(1), refresh, api, exact(2)]);
  expect(writes).toEqual([["PUT", endpoint, response.request().postData()]]);
  expect(offOrigin).toEqual([]);
  console.log(
    JSON.stringify({
      aligned: moved,
      savedExport,
      reopened,
      savedRequest,
      wire: { checkpoint, save: saved, exactV2 },
    }),
  );
} finally {
  await browser.close();
}
