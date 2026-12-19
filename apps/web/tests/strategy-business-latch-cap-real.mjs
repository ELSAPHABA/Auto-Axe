// Native signed Latch inspector authoring and independent fresh catalogue reopen.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, original, expected } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || !sid || !csrf)
  throw Error("Signed isolated fixture required");

const api = origin + "/api/v1/strategy/workflows";
const endpoint = api + "/" + encodeURIComponent(original.data.workflow_id);
const exact = (version) => endpoint + "?version=" + version;
const refresh = api + "?search=&after=";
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
  const hold = page.locator('.react-flow__node[data-id="hold"]');
  const seconds = page.getByRole("spinbutton", {
    name: "유효 기한 (초, 비우면 리셋까지)",
    exact: true,
  });
  const days = page.getByRole("spinbutton", {
    name: "유효 기한 (영업일)",
    exact: true,
  });
  const hits = page.getByRole("spinbutton", {
    name: "필요 달성 횟수",
    exact: true,
  });
  const absolute = page.getByRole("textbox", {
    name: "절대 만료 시각 (UTC/오프셋)",
    exact: true,
  });
  const exportField = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const apply = button("설정 적용");
  const save = button("버전 저장");

  const wait = (method, url) =>
    page.waitForResponse(
      (r) => r.url() === url && r.request().method() === method,
    );
  async function openLatch() {
    await expect(hold).toBeVisible();
    // Use the documented native keyboard selection, which does not need the pointer center.
    await hold.press("Enter");
    await expect(hold).toHaveClass(/\bselected\b/);
  }

  async function exported() {
    await button("JSON 내보내기").click();
    return exportField.inputValue();
  }

  function checkWire(wire, record) {
    expect([wire.status, wire.cache]).toEqual([200, "no-store"]);
    expect(wire.id).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.parse(wire.body)).toEqual(record);
    return wire;
  }

  async function checkCatalogue(response, record) {
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    expect(await response.json()).toEqual({
      data: [record],
      next_cursor: null,
    });
  }

  async function readExact(version, record) {
    const wire = await page.evaluate(async (url) => {
      const reply = await window.fetch(url, {
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
      });
      return {
        status: reply.status,
        cache: reply.headers.get("cache-control"),
        id: reply.headers.get("x-request-id"),
        body: await reply.text(),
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
  expect(JSON.parse(await exported())).toEqual(original.data);
  await openLatch();
  await expect(seconds).toHaveValue("60");
  await expect(days).toHaveValue("");
  await expect(hits).toHaveValue("1");
  await expect(absolute).toHaveValue("");
  console.error("s272: signed v1 seconds-based latch inspector");

  await seconds.fill("");
  await days.fill("2");
  await expect(absolute).toHaveValue("");
  await expect(apply).toBeEnabled();
  await apply.click();
  const local = await exported();
  expect(JSON.parse(local)).toEqual({ ...expected.data, workflow_version: 1 });
  await expect(pinned(original)).toBeVisible();
  const checkpoint = await readExact(1, original);
  expect(reads).toEqual([api, exact(1)]);
  expect(writes).toEqual([]);
  console.error(
    "s272: local business-days Apply and exact persisted v1 before Save",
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
  await expect(page.locator(".strategy-error")).toHaveCount(0);
  await expect(pinned(expected)).toBeVisible();
  expect(writes).toEqual([["PUT", endpoint, response.request().postData()]]);
  console.error("s272: one ordinary canonical v2 Save");

  const [fresh] = await Promise.all([
    wait("GET", api),
    page.reload({ waitUntil: "domcontentloaded" }),
  ]);
  await checkCatalogue(fresh, expected);
  await expect(pinned(expected)).toHaveCount(0);
  await savedButton(expected).click();
  await expect(pinned(expected)).toBeVisible();
  await openLatch();
  await expect(seconds).toHaveValue("");
  await expect(days).toHaveValue("2");
  await expect(hits).toHaveValue("1");
  await expect(absolute).toHaveValue("");
  await expect(page.getByLabel("실행 ID", { exact: true })).toHaveValue("");
  const reopened = await exported();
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
