// Use only ordinary owner GETs, with a separate unsaved local edit in the latest editor.
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, records, dirty } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
const [previous, latest] = records;
const id = latest.data.workflow_id;
expect(id).toBe("s286-retained-sequence-order");
expect(latest.data.mode).toBe("DRY_RUN");
expect(latest.data.fixture_only).toBe(true);
const api = origin + "/api/v1/strategy/workflows";
const base = api + "/" + encodeURIComponent(id);
const refsUrl = base + "/references";
const versionUrl = (n) => base + "?version=" + n;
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
  const reads = [];
  const writes = [];
  const offOrigin = [];
  page.on("request", (request) => {
    const url = request.url();
    const method = request.method();
    if (!url.startsWith(origin + "/")) offOrigin.push(url);
    if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
      writes.push([method, url]);
    if (method === "GET" && (url === api || url.startsWith(api + "/")))
      reads.push(url);
  });
  const get = (url) =>
    page.waitForResponse(
      (r) => r.url() === url && r.request().method() === "GET",
    );
  const button = (name) => page.getByRole("button", { name, exact: true });
  const [catalogue] = await Promise.all([
    get(api),
    page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" }),
  ]);
  expect(catalogue.status()).toBe(200);
  expect(await catalogue.json()).toEqual({ data: [latest], next_cursor: null });
  await button(latest.data.name + " v2").click();
  const title = page.getByLabel("Workflow 이름", { exact: true });
  const text = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const undo = button("실행 취소");
  const redo = button("다시 실행");
  const exportText = async () => {
    await button("JSON 내보내기").click();
    return text.inputValue();
  };
  const clean = await exportText();
  expect(JSON.parse(clean)).toEqual(latest.data);
  await title.fill(dirty);
  const unsaved = await exportText();
  expect(JSON.parse(unsaved)).toEqual({ ...latest.data, name: dirty });
  await expect(undo).toBeEnabled();
  await expect(redo).toBeDisabled();
  expect(reads).toEqual([api]);
  console.error(
    "s286: latest canonical v2 displayed, dirty edit remains local",
  );

  const [refResponse] = await Promise.all([
    get(refsUrl),
    button("참조 및 버전 조회").click(),
  ]);
  expect(refResponse.status()).toBe(200);
  expect(refResponse.headers()["cache-control"]).toBe("no-store");
  const reference = await refResponse.json();
  expect(
    reference.versions
      .map((v) => [v.version, v.approval_hash, v.archived, v.latest])
      .sort(),
  ).toEqual([
    [1, previous.approval_hash, false, false],
    [2, latest.approval_hash, false, true],
  ]);
  const compare = page.getByRole("region", {
    name: "저장 버전 비교",
    exact: true,
  });
  const from = compare.getByRole("combobox", {
    name: "비교 기준 버전",
    exact: true,
  });
  const to = compare.getByRole("combobox", {
    name: "비교 대상 버전",
    exact: true,
  });
  const submit = compare.getByRole("button", {
    name: "두 버전 비교",
    exact: true,
  });
  const result = compare.getByRole("region", {
    name: "버전 비교 결과",
    exact: true,
  });
  await from.selectOption("1");
  await to.selectOption("2");
  await expect(submit).toBeEnabled();
  await expect(result).toHaveCount(0);
  expect(reads).toEqual([api, refsUrl]);

  const responses = await Promise.all([
    get(versionUrl(1)),
    get(versionUrl(2)),
    submit.click(),
  ]);
  const wire = {};
  for (const n of [1, 2]) {
    const response = responses[n - 1];
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const body = await response.text();
    wire[n] = { body, id: response.headers()["x-request-id"] };
    expect(wire[n].id).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.parse(body)).toEqual(records[n - 1]);
  }
  expect(wire[1].id).not.toBe(wire[2].id);
  await expect(
    result.getByRole("heading", { name: id + " · v1 → v2", exact: true }),
  ).toBeVisible();
  for (const n of [1, 2]) {
    await expect(
      result.getByText("v" + n + " · " + records[n - 1].approval_hash, {
        exact: true,
      }),
    ).toBeVisible();
  }
  await expect(
    result.getByText("연결 순서 변경", { exact: true }),
  ).toBeVisible();
  await expect(
    result.getByRole("heading", { name: "메타데이터 변경 없음", exact: true }),
  ).toBeVisible();
  await expect(
    result.getByRole("heading", { name: "배치 변경 없음", exact: true }),
  ).toBeVisible();
  await expect(compare.getByRole("alert")).toHaveCount(0);
  await expect(compare.getByRole("status")).toHaveCount(0);
  console.error(
    "s286: original v1/v2 HTTP pins and generic order-only result verified",
  );

  const retained = await exportText();
  expect(retained).toBe(unsaved);
  await expect(title).toHaveValue(dirty);
  await expect(undo).toBeEnabled();
  await undo.click();
  const undone = await exportText();
  expect(undone).toBe(clean);
  await expect(redo).toBeEnabled();
  await redo.click();
  const redone = await exportText();
  expect(redone).toBe(unsaved);
  await expect(from).toHaveValue("1");
  await expect(to).toHaveValue("2");
  expect(reads.slice(0, 2)).toEqual([api, refsUrl]);
  expect(reads.slice(2).sort()).toEqual([versionUrl(1), versionUrl(2)]);
  expect(writes).toEqual([]);
  expect(offOrigin).toEqual([]);

  const panel = result.getByRole("region", {
    name: "순차 입력 순서 변경",
    exact: true,
  });
  function configuredList(label) {
    return panel
      .getByRole("list", {
        name: label + " 순차 입력 순서 · sequence",
        exact: true,
      })
      .getByRole("listitem")
      .allTextContents();
  }
  const configured = {
    panels: await panel.count(),
    before: await configuredList("기준"),
    after: await configuredList("대상"),
    explicitlyConfigured: await panel
      .getByText("설정된 연결 순서입니다. 평가 결과가 아닙니다.", {
        exact: true,
      })
      .isVisible(),
  };
  console.log(
    JSON.stringify({
      wire,
      configured,
      clean,
      dirty: unsaved,
      retained,
      undo: undone,
      redo: redone,
    }),
  );
} finally {
  await browser.close();
}
