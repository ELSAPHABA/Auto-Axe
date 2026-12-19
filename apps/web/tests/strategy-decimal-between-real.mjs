// One normal signed inspector apply/save and a fresh exact decimal v2 reopen.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, original, expected } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || !sid || !csrf)
  throw Error("Signed isolated fixture required");

const LOWER = "1.00000000000000000002";
const UPPER = "1.00000000000000000004";
const api = origin + "/api/v1/strategy/workflows";
const endpoint = api + "/" + encodeURIComponent(original.data.workflow_id);
const refresh = api + "?search=&after=";
const exact = (version) => endpoint + "?version=" + version;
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
  page.on("request", (r) => {
    const address = r.url();
    const method = r.method();
    if (!address.startsWith(origin + "/")) offOrigin.push(address);
    if (
      address.startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(method)
    )
      writes.push([method, address, r.postData()]);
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
  const signal = page.locator('.react-flow__node[data-id="signal"]');
  const compare = page.getByRole("combobox", {
    name: "비교 연산",
    exact: true,
  });
  const level = page.getByRole("combobox", { name: "평가 방식", exact: true });
  const lower = page.getByRole("textbox", { name: "임계값", exact: true });
  const upper = page.getByRole("textbox", { name: "상한값", exact: true });
  const apply = button("설정 적용");
  const save = button("버전 저장");
  const exportField = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const alert = page.locator(".strategy-error");

  function wait(method, address) {
    return page.waitForResponse(
      (r) => r.request().method() === method && r.url() === address,
    );
  }

  async function exportText() {
    await button("JSON 내보내기").click();
    return exportField.inputValue();
  }

  const checkWire = (wire, record) => {
    expect([wire.status, wire.cache]).toEqual([200, "no-store"]);
    expect(wire.id).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.parse(wire.body)).toEqual(record);
    return wire;
  };

  async function checkCatalogue(response, record) {
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    expect(await response.json()).toEqual({
      data: [record],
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
  expect(JSON.parse(await exportText())).toEqual(original.data);
  await signal.click();
  await expect(compare).toHaveValue("GTE");
  await expect(level).toHaveValue("level");
  await expect(lower).toHaveValue("1");
  await expect(upper).toHaveCount(0);
  console.error("s269: fresh signed v1 and scalar inspector loaded");

  await compare.selectOption("BETWEEN");
  await expect(upper).toBeVisible();
  await expect(apply).toBeDisabled();
  await lower.fill(LOWER);
  await upper.fill(UPPER);
  await expect(lower).toHaveValue(LOWER);
  await expect(upper).toHaveValue(UPPER);
  await expect(apply).toBeEnabled();
  await apply.click();
  const local = await exportText();
  expect(JSON.parse(local)).toEqual({ ...expected.data, workflow_version: 1 });
  await expect(pinned(original)).toBeVisible();
  const checkpoint = await readExact(1, original);
  expect(reads).toEqual([api, exact(1)]);
  expect(writes).toEqual([]);
  console.error(
    "s269: typed bounds applied only locally, exact stored v1 read",
  );

  const [response, refreshed] = await Promise.all([
    wait("PUT", endpoint),
    wait("GET", refresh),
    save.click(),
  ]);
  const saveRequest = JSON.parse(response.request().postData());
  expect(saveRequest).toEqual({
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
  expect(writes).toEqual([["PUT", endpoint, response.request().postData()]]);
  console.error("s269: one canonical v2 save and normal catalogue refresh");

  const [fresh] = await Promise.all([
    wait("GET", api),
    page.reload({ waitUntil: "domcontentloaded" }),
  ]);
  await checkCatalogue(fresh, expected);
  await expect(pinned(expected)).toHaveCount(0);
  await savedButton(expected).click();
  await expect(pinned(expected)).toBeVisible();
  await signal.click();
  await expect(compare).toHaveValue("BETWEEN");
  await expect(level).toHaveValue("level");
  await expect(lower).toHaveValue(LOWER);
  await expect(upper).toHaveValue(UPPER);
  await expect(page.getByLabel("실행 ID", { exact: true })).toHaveValue("");
  const reopened = await exportText();
  expect(JSON.parse(reopened)).toEqual(expected.data);
  const exactV2 = await readExact(2, expected);
  expect(reads).toEqual([api, exact(1), refresh, api, exact(2)]);
  expect(writes).toEqual([["PUT", endpoint, response.request().postData()]]);
  expect(offOrigin).toEqual([]);
  console.log(
    JSON.stringify({
      local,
      reopened,
      saveRequest,
      wire: { checkpoint, save: saved, exactV2 },
    }),
  );
} finally {
  await browser.close();
}
