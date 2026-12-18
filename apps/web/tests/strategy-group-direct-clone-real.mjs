// Direct Group toolbar Clone, against the actual signed loopback HTTPS/PG fixture.
/* global window */
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, older, source, short, desiredName } =
  JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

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
const checksum = (value) =>
  createHash("sha256")
    .update(JSON.stringify(canonical(value)))
    .digest("hex");

const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  const context = await browser.newContext();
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
  const strategy = origin + "/api/v1/strategy";
  const base = strategy + "/groups";
  const sourceUrl = base + "/" + encodeURIComponent(source.data.group_id);
  const shortUrl = base + "/" + encodeURIComponent(short.data.group_id);
  const writes = [];
  const groupRequests = [];
  page.on("request", (r) => {
    if (
      r.url().startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(r.method())
    )
      writes.push([r.method(), r.url()]);
    if (
      r.url() === base ||
      r.url().startsWith(base + "?") ||
      r.url().startsWith(base + "/")
    )
      groupRequests.push([r.method(), r.url()]);
  });
  const response = (method, url) =>
    page.waitForResponse(
      (r) => r.url() === url && r.request().method() === method,
    );
  const body = async (r) => {
    expect(r.status()).toBe(200);
    expect(r.headers()["cache-control"]).toBe("no-store");
    return r.json();
  };
  async function read(url) {
    const [status, cache, value] = await page.evaluate(async (address) => {
      const r = await window.fetch(address, {
        credentials: "same-origin",
        cache: "no-store",
      });
      return [r.status, r.headers.get("cache-control"), await r.json()];
    }, url);
    expect(status).toBe(200);
    expect(cache).toBe("no-store");
    return value;
  }

  const heading = page.getByRole("heading", { name: /^구성 편집/ });
  const editor = heading.locator("..");
  const catalogue = page
    .getByRole("heading", { name: "저장된 그룹", exact: true })
    .locator("..");
  const option = (record) =>
    catalogue.getByRole("button", {
      name: new RegExp("^" + record.data.name + " · v" + record.data.version),
    });
  const title = editor.getByRole("textbox", { name: "그룹 이름", exact: true });
  const save = editor.getByRole("button", { name: "버전 저장", exact: true });
  const cloneButton = editor.getByRole("button", { name: "복제", exact: true });
  async function draft() {
    await editor
      .getByRole("button", { name: "JSON 내보내기", exact: true })
      .click();
    return JSON.parse(
      await editor
        .getByLabel("JSON 가져오기 / 내보내기", { exact: true })
        .inputValue(),
    );
  }
  async function open(record) {
    await option(record).click();
    await expect(heading).toHaveText(
      "구성 편집 (v" + record.data.version + " 기반)",
    );
    await expect(title).toHaveValue(record.data.name);
    expect(await draft()).toEqual(record.data);
  }
  async function cloneLocally(record) {
    await cloneButton.click();
    await expect(heading).toHaveText("구성 편집 (새 그룹)");
    const value = await draft();
    expect(value.group_id).toMatch(/^group-/);
    expect(value.group_id).not.toBe(record.data.group_id);
    expect(value).toEqual({
      ...record.data,
      group_id: value.group_id,
      version: 1,
      name: value.name,
    });
    await expect(title).toHaveValue(value.name);
    return value;
  }
  function listed(result, records) {
    expect(result.next_cursor).toBeNull();
    expect(result.data).toHaveLength(records.length);
    expect(result.data).toEqual(expect.arrayContaining(records));
  }

  const initial = response("GET", base);
  await page.goto(origin + "/groups");
  listed(await body(await initial), [source, short]);

  await open(short);
  const shortClone = await cloneLocally(short);
  expect(shortClone.name).toBe(short.data.name + " 복제");
  await expect(save).toBeEnabled();
  expect(writes).toEqual([]);

  expect(await read(sourceUrl + "?version=2")).toEqual(source);
  expect(checksum(source.data)).toBe(source.checksum);
  expect([...source.data.name]).toHaveLength(128);
  expect(source.data.name.length).toBe(129);
  expect([...source.data.name][124]).toBe("🧪");
  await open(source);
  await expect(save).toBeEnabled();
  const clone = await cloneLocally(source);
  expect(clone.group_id).not.toBe(shortClone.group_id);
  expect(clone.group_id).not.toBe(short.data.group_id);
  listed(await read(base + "?limit=20"), [source, short]);
  expect(writes).toEqual([]);
  expect(groupRequests).toEqual([
    ["GET", base],
    ["GET", sourceUrl + "?version=2"],
    ["GET", base + "?limit=20"],
  ]);

  const alert = editor.getByRole("alert");
  const observed = {
    shortCloneReady: true,
    sourcePoints: [...source.data.name].length,
    clonePoints: [...clone.name].length,
    cloneUnits: clone.name.length,
    saveEnabled: await save.isEnabled(),
    alert: (await alert.count()) ? await alert.textContent() : null,
    writes: writes.length,
  };
  console.error("direct Group Clone boundary: " + JSON.stringify(observed));
  expect(observed).toEqual({
    shortCloneReady: true,
    sourcePoints: 128,
    clonePoints: 128,
    cloneUnits: 129,
    saveEnabled: true,
    alert: null,
    writes: 0,
  });
  expect(clone.name).toBe(desiredName);
  expect([...clone.name][124]).toBe("🧪");
  expect(clone.name.endsWith(" 복제")).toBe(true);
  await expect(option({ data: clone })).toHaveCount(0);

  const cloneUrl = base + "/" + encodeURIComponent(clone.group_id);
  const pending = response("PUT", cloneUrl);
  const listing = response("GET", base + "?search=&after=");
  await save.click();
  const reply = await pending;
  const request = reply.request().postDataJSON();
  expect(request).toEqual({ expected_version: 0, definition: clone });
  const saved = await body(reply);
  expect(saved).toEqual({ data: clone, checksum: checksum(clone) });
  expect(saved.checksum).not.toBe(source.checksum);
  listed(await body(await listing), [source, short, saved]);

  const reload = response("GET", base);
  await page.reload();
  listed(await body(await reload), [source, short, saved]);
  await open(saved);
  const reloaded = await read(cloneUrl + "?version=1");
  expect(reloaded).toEqual(saved);
  const historical = [
    await read(sourceUrl + "?version=1"),
    await read(sourceUrl + "?version=2"),
    await read(shortUrl + "?version=1"),
  ];
  expect(historical).toEqual([older, source, short]);
  expect(writes).toEqual([["PUT", cloneUrl]]);
  expect(groupRequests).toEqual([
    ["GET", base],
    ["GET", sourceUrl + "?version=2"],
    ["GET", base + "?limit=20"],
    ["PUT", cloneUrl],
    ["GET", base + "?search=&after="],
    ["GET", base],
    ["GET", cloneUrl + "?version=1"],
    ["GET", sourceUrl + "?version=1"],
    ["GET", sourceUrl + "?version=2"],
    ["GET", shortUrl + "?version=1"],
  ]);
  console.log(
    JSON.stringify({ shortClone, clone, request, saved, reloaded, historical }),
  );
} finally {
  await browser.close();
}
