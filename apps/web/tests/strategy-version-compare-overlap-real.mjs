// Keep the newly selected real pair when the original held pair completes.
/* global window */
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, records, ready, release } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

const latest = records[4];
const id = latest.data.workflow_id;
const api = origin + "/api/v1/strategy/workflows";
const base = api + "/" + encodeURIComponent(id);
const references = base + "/references";
const url = (v) => base + "?version=" + v;
const versions = new Map([1, 2, 3, 4].map((v) => [url(v), v]));
const browser = await chromium.launch({
  args: [
    "--ignore-certificate-errors-spki-list=" + spki,
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  ],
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
  const reads = [],
    writes = [],
    offOrigin = [],
    finished = [];
  const arrivals = new Map();
  const versionOf = (r) => r.method() === "GET" && versions.get(r.url());
  page.on("request", (r) => {
    const address = r.url(),
      method = r.method();
    if (!address.startsWith(origin + "/")) offOrigin.push(address);
    if (
      address.startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(method)
    )
      writes.push([method, address]);
    if (
      method === "GET" &&
      (address === api ||
        address.startsWith(api + "/") ||
        address.startsWith(api + "?"))
    )
      reads.push(address);
  });
  page.on("response", (r) => {
    const version = versionOf(r.request());
    if (version) arrivals.set(version, r);
  });
  page.on("requestfinished", (r) => {
    const version = versionOf(r);
    if (version) finished.push(version);
  });
  const [catalog] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === "GET" && r.url() === api,
    ),
    page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" }),
  ]);
  expect(catalog.status()).toBe(200);
  expect(await catalog.json()).toEqual({ data: [latest], next_cursor: null });
  const button = (name) => page.getByRole("button", { name, exact: true });
  console.error("s262: opening saved v5 after catalogue");
  await button(latest.data.name + " v5").click();
  const title = page.getByLabel("Workflow 이름", { exact: true });
  const text = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const undo = button("실행 취소");
  const redo = button("다시 실행");
  const exportText = async () => {
    await button("JSON 내보내기").click();
    return text.inputValue();
  };
  console.error("s262: saved v5 selection and initial export");
  const clean = await exportText();
  expect(JSON.parse(clean)).toEqual(latest.data);
  await title.fill("S262 untouched local v5 edit");
  const dirty = await exportText();
  expect(JSON.parse(dirty)).toEqual({
    ...latest.data,
    name: "S262 untouched local v5 edit",
  });
  await expect(undo).toBeEnabled();
  await expect(redo).toBeDisabled();
  expect(reads).toEqual([api]);

  console.error("s262: dirty v5 ready; opening versions");
  const [listed] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === "GET" && r.url() === references,
    ),
    button("참조 및 버전 조회").click(),
  ]);
  expect(listed.status()).toBe(200);
  expect(listed.headers()["cache-control"]).toBe("no-store");
  const view = await listed.json();
  expect(
    view.versions
      .map((v) => [v.version, v.approval_hash, v.archived, v.latest])
      .sort(),
  ).toEqual(records.map((r, i) => [i + 1, r.approval_hash, false, i === 4]));
  const compare = page.getByRole("region", {
    name: "저장 버전 비교",
    exact: true,
  });
  const result = compare.getByRole("region", {
    name: "버전 비교 결과",
    exact: true,
  });
  const names = ["비교 기준 버전", "비교 대상 버전"];
  const [from, to] = names.map((name) =>
    compare.getByRole("combobox", { name, exact: true }),
  );
  const submit = compare.getByRole("button", {
    name: "두 버전 비교",
    exact: true,
  });
  const pending = compare.getByRole("status");
  const noResult = async () => {
    await expect(result).toHaveCount(0);
    await expect(compare.getByRole("alert")).toHaveCount(0);
  };
  const wire = {};
  async function record(version, body = true) {
    const response = arrivals.get(version);
    expect(response.url()).toBe(url(version));
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const id = response.headers()["x-request-id"];
    expect(id).toMatch(/^[0-9a-f]{32}$/);
    wire[version] = { id };
    if (body) {
      wire[version].body = await response.text();
      expect(JSON.parse(wire[version].body)).toEqual(records[version - 1]);
    }
  }
  const assertReads = () => {
    expect(reads.slice(0, 2)).toEqual([api, references]);
    expect(reads.slice(2, 4).sort()).toEqual([url(1), url(2)]);
    expect(reads.slice(4).sort()).toEqual([url(3), url(4)]);
  };

  console.error("s262: native references body and five pins verified");
  await expect(from).toHaveCount(1);
  await expect(to).toHaveCount(1);
  const originalLabelCounts = await Promise.all(
    names.map((name) => compare.getByLabel(name, { exact: true }).count()),
  );
  console.error(
    "s262: original exact label counts: " + originalLabelCounts.join(","),
  );
  await expect(from).toHaveValue("");
  await expect(to).toHaveValue("");
  await from.selectOption("1");
  await to.selectOption("2");
  await expect(submit).toBeEnabled();
  await noResult();
  expect(reads).toEqual([api, references]);
  await submit.click();
  await expect(pending).toHaveText("저장 버전 조회 중");
  await expect(submit).toBeDisabled();
  await expect.poll(() => finished).toEqual([1]);
  await expect.poll(() => existsSync(ready)).toBe(true);
  expect([...arrivals.keys()]).toEqual([1]);
  await record(1);
  await expect(pending).toBeVisible();
  await noResult();
  expect(reads.slice(2).sort()).toEqual([url(1), url(2)]);
  console.error("s262: v1 finished and original v2 produced but still held");

  await from.selectOption("3");
  await to.selectOption("4");
  await expect(pending).toHaveCount(0);
  await expect(submit).toBeEnabled();
  await noResult();
  expect(reads.slice(2).sort()).toEqual([url(1), url(2)]);
  await submit.click();
  await expect.poll(() => [...finished].sort()).toEqual([1, 3, 4]);
  await Promise.all([record(3), record(4)]);
  expect(arrivals.has(2)).toBe(false);

  const exactCurrentResult = async () => {
    await expect(
      result.getByRole("heading", { name: id + " · v3 → v4", exact: true }),
    ).toBeVisible();
    for (const v of [3, 4]) {
      await expect(
        result.getByText("v" + v + " · " + records[v - 1].approval_hash, {
          exact: true,
        }),
      ).toBeVisible();
    }
    await expect(result.getByRole("heading", { level: 5 })).toHaveText([
      "실행 정의 변경",
      "메타데이터 변경",
      "배치 변경",
    ]);
    await expect(result.getByRole("listitem")).toHaveText([
      "설정 변경 · priority",
      "Workflow 이름 변경",
      "노드 signal 변경 · x",
    ]);
    await expect(result).not.toContainText(records[0].approval_hash);
    await expect(result).not.toContainText(records[1].approval_hash);
    await expect(pending).toHaveCount(0);
    await expect(compare.getByRole("alert")).toHaveCount(0);
    await expect(submit).toBeEnabled();
    await expect(from).toHaveValue("3");
    await expect(to).toHaveValue("4");
  };
  await exactCurrentResult();
  expect(await exportText()).toBe(dirty);
  assertReads();
  console.error("s262: v3/v4 rendered exact new result before v2 delivery");

  writeFileSync(release, "", { flag: "wx" });
  await expect.poll(() => finished.length).toBe(4);
  expect(finished.at(-1)).toBe(2);
  await record(2, false);
  await page.evaluate(
    () =>
      new Promise((done) => {
        window.requestAnimationFrame(() => window.requestAnimationFrame(done));
      }),
  );
  await exactCurrentResult();
  const retained = await exportText();
  expect(retained).toBe(dirty);
  await expect(title).toHaveValue("S262 untouched local v5 edit");
  assertReads();

  await expect(undo).toBeEnabled();
  await expect(redo).toBeDisabled();
  await undo.click();
  const undone = await exportText();
  expect(undone).toBe(clean);
  await expect(redo).toBeEnabled();
  await redo.click();
  const redone = await exportText();
  expect(redone).toBe(dirty);
  assertReads();
  expect(writes).toEqual([]);
  expect(offOrigin).toEqual([]);
  expect(new Set(Object.values(wire).map((value) => value.id)).size).toBe(4);
  console.error(
    "s262: old v2 delivered; newest panel and local history preserved",
  );
  console.log(
    JSON.stringify({
      wire,
      dirty,
      retained,
      undo: undone,
      redo: redone,
      originalLabelCounts,
    }),
  );
} finally {
  await browser.close();
}
