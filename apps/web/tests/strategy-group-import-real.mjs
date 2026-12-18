// Genuine signed Group roundtrip against the loopback HTTPS/PG fixture.
/* global window */
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, older, source } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

function sortedKeys(value) {
  if (Array.isArray(value)) return value.map(sortedKeys);
  if (value !== null && typeof value === "object")
    return Object.fromEntries(
      Object.keys(value)
        .sort()
        .map((key) => [key, sortedKeys(value[key])]),
    );
  return value;
}
const checksum = (data) =>
  createHash("sha256")
    .update(JSON.stringify(sortedKeys(data)))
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
  const base = origin + "/api/v1/strategy/groups";
  const sourceUrl = base + "/" + encodeURIComponent(source.data.group_id);
  const writes = [];
  const strategy = [];
  page.on("request", (r) => {
    if (
      r.url().startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(r.method())
    )
      writes.push([r.method(), r.url()]);
    if (r.url().startsWith(origin + "/api/v1/strategy/"))
      strategy.push([r.method(), r.url()]);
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
  const read = async (url) => {
    const [status, cache, data] = await page.evaluate(async (address) => {
      const r = await window.fetch(address, {
        credentials: "same-origin",
        cache: "no-store",
      });
      return [r.status, r.headers.get("cache-control"), await r.json()];
    }, url);
    expect(status).toBe(200);
    expect(cache).toBe("no-store");
    return data;
  };
  const catalog = page
    .getByRole("heading", { name: "저장된 그룹", exact: true })
    .locator("..");
  const heading = page.getByRole("heading", { name: /^구성 편집/ });
  const editor = heading.locator("..");
  const button = (name) => editor.getByRole("button", { name, exact: true });
  const opened = (record) =>
    catalog.getByRole("button", {
      name: new RegExp("^" + record.data.name + " · v" + record.data.version),
    });
  const json = editor.getByLabel("JSON 가져오기 / 내보내기", { exact: true });
  const sample = page.getByLabel("합성 그룹 입력 JSON", { exact: true });
  const calculate = page.getByRole("button", { name: "계산", exact: true });
  const shape = async (def) => {
    await expect(
      editor.getByRole("textbox", { name: "그룹 이름", exact: true }),
    ).toHaveValue(def.name);
    await expect(
      editor.getByRole("textbox", { name: "설명", exact: true }),
    ).toHaveValue(def.description);
    await expect(
      editor.getByRole("textbox", { name: "태그 (쉼표 구분)", exact: true }),
    ).toHaveValue(def.tags.join(","));
    await expect(
      editor.getByRole("combobox", { name: "가중치 방식", exact: true }),
    ).toHaveValue("fixed");
    await expect(
      editor.getByRole("textbox", { name: /^종목 ID \d+$/ }),
    ).toHaveCount(def.members.length);
    for (const [index, member] of def.members.entries()) {
      const i = index + 1;
      await expect(
        editor.getByLabel("종목 ID " + i, { exact: true }),
      ).toHaveValue(member.instrument_id);
      await expect(
        editor.getByLabel("가중치 " + i, { exact: true }),
      ).toHaveValue(member.weight);
      await expect(
        editor.getByLabel("거래소 " + i, { exact: true }),
      ).toHaveValue(member.exchange);
      await expect(
        editor.getByLabel("상품 유형 " + i, { exact: true }),
      ).toHaveValue(member.instrument_type);
    }
  };
  const exportDraft = async () => {
    await button("JSON 내보내기").click();
    return json.inputValue();
  };
  const [initial] = await Promise.all([
    response("GET", base),
    page.goto(origin + "/groups"),
  ]);
  expect(await body(initial)).toEqual({ data: [source], next_cursor: null });
  expect(await read(sourceUrl + "?version=2")).toEqual(source);
  expect(checksum(source.data)).toBe(source.checksum);
  await opened(source).click();
  await expect(heading).toHaveText("구성 편집 (v2 기반)");
  await shape(source.data);

  // Fill only the existing local synthetic example, without submitting it.
  await page
    .getByRole("button", { name: "예제 입력 생성", exact: true })
    .click();
  expect(JSON.parse(await sample.inputValue()).version).toBe(2);
  await expect(calculate).toBeEnabled();
  const exported = await exportDraft();
  expect(JSON.parse(exported)).toEqual(source.data);
  await json.fill("");
  await json.fill(exported);
  await button("새 그룹으로 가져오기").click();
  await expect(heading).toHaveText("구성 편집 (새 그룹)");
  await shape(source.data);
  await expect(sample).toHaveValue("");
  await expect(calculate).toBeDisabled();
  await expect(page.getByText(/^계산 대상:/)).toHaveCount(0);

  const imported = JSON.parse(await exportDraft());
  expect(imported.group_id).toMatch(/^group-/);
  expect(imported.group_id).not.toBe(source.data.group_id);
  expect(imported).toEqual({
    ...source.data,
    group_id: imported.group_id,
    version: 1,
  });
  expect(await read(base + "?limit=20")).toEqual({
    data: [source],
    next_cursor: null,
  });
  expect(writes).toEqual([]);
  expect(
    strategy.filter(
      ([, url]) =>
        url === base ||
        url.startsWith(base + "?") ||
        url.startsWith(base + "/"),
    ),
  ).toEqual([
    ["GET", base],
    ["GET", sourceUrl + "?version=2"],
    ["GET", base + "?limit=20"],
  ]);
  await expect(opened({ data: imported })).toHaveCount(0);
  console.error("group-import: local clone only before the explicit save");

  const cloneUrl = base + "/" + encodeURIComponent(imported.group_id);
  const [reply, refreshed] = await Promise.all([
    response("PUT", cloneUrl),
    response("GET", base + "?search=&after="),
    button("버전 저장").click(),
  ]);
  const request = reply.request().postDataJSON();
  expect(request).toEqual({ expected_version: 0, definition: imported });
  const saved = await body(reply);
  expect(saved).toEqual({ data: imported, checksum: checksum(imported) });
  expect(saved.checksum).not.toBe(source.checksum);
  const expectBoth = (result) => {
    expect(result.next_cursor).toBeNull();
    expect(result.data).toHaveLength(2);
    expect(result.data).toEqual(expect.arrayContaining([source, saved]));
  };
  expectBoth(await body(refreshed));
  await expect(heading).toHaveText("구성 편집 (v1 기반)");
  await expect(button("버전 저장")).toBeEnabled();

  const [catalogReload] = await Promise.all([
    response("GET", base),
    page.reload(),
  ]);
  expectBoth(await body(catalogReload));
  await opened(saved).click();
  await expect(heading).toHaveText("구성 편집 (v1 기반)");
  await shape(imported);
  expect(JSON.parse(await exportDraft())).toEqual(imported);
  const reloaded = await read(cloneUrl + "?version=1");
  expect(reloaded).toEqual(saved);
  const historical = [
    await read(sourceUrl + "?version=1"),
    await read(sourceUrl + "?version=2"),
  ];
  expect(historical).toEqual([older, source]);
  expect(writes).toEqual([["PUT", cloneUrl]]);
  const allowedReads = new Set([
    base,
    base + "?limit=20",
    base + "?search=&after=",
    sourceUrl + "?version=1",
    sourceUrl + "?version=2",
    cloneUrl + "?version=1",
    // WorkflowCount in the unmodified Shell reads only its run overview.
    origin + "/api/v1/strategy/dry-runs?after=&limit=1",
    origin + "/api/v1/strategy/dry-runs-stream?after=&limit=1",
  ]);
  expect(
    strategy.filter(([method, url]) =>
      method === "GET"
        ? !allowedReads.has(url)
        : method !== "PUT" || url !== cloneUrl,
    ),
  ).toEqual([]);
  console.log(
    JSON.stringify({
      exported: JSON.parse(exported),
      imported,
      request,
      saved,
      reloaded,
      historical,
    }),
  );
} finally {
  await browser.close();
}
