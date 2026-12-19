// A real signed browser keeps its dirty editor when an intervening draft pin blocks retirement.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const {
  origin,
  spki,
  editor,
  registrar,
  saved,
  draftId,
  draft,
  pinDuringConfirm,
} = JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
expect(editor[0]).not.toBe(registrar[0]);

const api = origin + "/api/v1/strategy";
const target = api + "/workflows/" + encodeURIComponent(saved.data.workflow_id);
const refs = target + "/references";
const retireUrl = target + "?expected_version=1";
const drafts = api + "/workflow-drafts";
const draftUrl = drafts + "/" + encodeURIComponent(draftId);
const writes = [];
const timeline = [];

const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  async function signedPage(label, [sid, csrf]) {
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
    await page.route("**/*", (route) =>
      route
        .request()
        .url()
        .startsWith(origin + "/")
        ? route.continue()
        : route.abort(),
    );
    page.on("request", (r) => {
      if (
        r.url().startsWith(origin + "/api/") &&
        !["GET", "HEAD"].includes(r.method())
      )
        writes.push([label, r.method(), r.url()]);
      if ([refs, retireUrl, draftUrl].includes(r.url()))
        timeline.push([label, r.method(), r.url()]);
    });
    return page;
  }

  function response(page, method, address) {
    return page.waitForResponse(
      (r) => r.url() === address && r.request().method() === method,
    );
  }

  function checkResponse(r, status) {
    expect(r.status()).toBe(status);
    expect(r.headers()["cache-control"]).toBe("no-store");
  }

  async function readResponse(r, status) {
    checkResponse(r, status);
    return r.json();
  }

  async function sameOriginRequest(page, url, body, csrf) {
    const reply = await page.evaluate(
      async ({ url, body, csrf }) => {
        const r = await window.fetch(url, {
          credentials: "same-origin",
          cache: "no-store",
          ...(body === undefined
            ? {}
            : {
                method: "PUT",
                headers: {
                  "Content-Type": "application/json",
                  "X-CSRF-Token": csrf,
                },
                body: JSON.stringify(body),
              }),
        });
        return [r.status, r.headers.get("cache-control"), await r.json()];
      },
      { url, body, csrf },
    );
    const [status, cache, data] = reply;
    expect(status).toBe(200);
    expect(cache).toBe("no-store");
    return data;
  }

  const page = await signedPage("editor", editor);
  console.error("stage: editor document");
  await page.goto(origin + "/workflows");
  await page
    .getByLabel("Workflow 검색")
    .locator("..")
    .getByRole("button", { name: "검색", exact: true })
    .click();
  await page
    .getByRole("button", { name: saved.data.name + " v1", exact: true })
    .click();
  const name = page.getByLabel("Workflow 이름", { exact: true });
  const referencePanel = page.getByRole("region", {
    name: "Workflow 참조 및 버전",
  });
  const panel = referencePanel.getByRole("region", { name: "Workflow 보관" });
  const retire = panel.getByRole("button", { name: "보관", exact: true });
  const undo = page.getByRole("button", { name: "실행 취소", exact: true });
  const redo = page.getByRole("button", { name: "다시 실행", exact: true });
  const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
  async function exportGraph() {
    await page
      .getByRole("button", { name: "JSON 내보내기", exact: true })
      .click();
    return JSON.parse(await json.inputValue());
  }
  const dirty = { ...saved.data, name: "S227 preserve this unsaved edit" };
  await expect(name).toHaveValue(saved.data.name);
  await expect(retire).toBeDisabled();
  await name.fill(dirty.name);
  expect(await exportGraph()).toEqual(dirty);
  await expect(undo).toBeEnabled();

  const clearReply = response(page, "GET", refs);
  await referencePanel
    .getByRole("button", { name: "참조 및 버전 조회", exact: true })
    .click();
  console.error("stage: clear response");
  const clear = await readResponse(await clearReply, 200);
  expect(clear.retirement_blocked).toBe(false);
  expect(clear.draft_incoming).toEqual([]);
  await expect(panel).toContainText("보관 잠금 없음");
  await expect(retire).toBeEnabled();
  expect(timeline).toEqual([["editor", "GET", refs]]);
  expect(writes).toEqual([]);

  // This second normal owner session is independent of the editor and commits after its clear read.
  console.error("stage: registrar tab");
  const other = await signedPage("registrar", registrar);
  expect(await readResponse(await other.goto(drafts), 200)).toEqual({
    data: [],
    next_cursor: null,
  });
  const steps = [];
  let registered;
  async function registerDraft() {
    registered = await sameOriginRequest(
      other,
      draftUrl,
      { expected_revision: 0, base_version: 0, definition: draft },
      registrar[1],
    );
    expect(registered).toMatchObject({
      draft_id: draftId,
      revision: 1,
      status: "draft",
      base_version: 0,
      definition: draft,
      execution_allowed: false,
    });
    steps.push("registered");
    expect(await sameOriginRequest(other, draftUrl)).toEqual(registered);
    steps.push("readback");
    expect(timeline).toEqual([
      ["editor", "GET", refs],
      ["registrar", "PUT", draftUrl],
      ["registrar", "GET", draftUrl],
    ]);
    expect(writes).toEqual([["registrar", "PUT", draftUrl]]);
  }

  if (!pinDuringConfirm) {
    await registerDraft();
    await expect(retire).toBeEnabled();
  }
  let dialogCount = 0;
  page.on("dialog", (dialog) => {
    if (++dialogCount > 1) return dialog.dismiss();
  });
  const confirmation = page.waitForEvent("dialog").then(async (dialog) => {
    let accepted = false;
    try {
      expect(dialog.type()).toBe("confirm");
      expect(dialog.message()).toBe(
        "Workflow를 보관 처리하시겠습니까? 보관에 성공하면 현재 미저장 편집이 닫힙니다.",
      );
      steps.push("confirm");
      if (pinDuringConfirm) {
        expect(timeline).toEqual([["editor", "GET", refs]]);
        expect(writes).toEqual([]);
        // A is blocked in its real confirmation dialog; only use independent B here.
        await registerDraft();
      }
      steps.push("accept");
      await dialog.accept();
      accepted = true;
    } finally {
      if (!accepted) await dialog.dismiss();
    }
  });
  const [denial, locked] = await Promise.all([
    response(page, "DELETE", retireUrl),
    response(page, "GET", refs),
    confirmation,
    retire.click(),
  ]);
  // The product does not read the 409 body. The harness checks the same response's
  // exact pass-through bytes independently, linked by Chromium's request ID.
  checkResponse(denial, 409);
  const denialRequestId = denial.headers()["x-request-id"];
  expect(denialRequestId).toMatch(/^[0-9a-f]{32}$/);
  console.error("stage: retire 409 headers");
  const blocked = await readResponse(locked, 200);
  console.error("stage: locked 200 body");
  await expect(referencePanel.getByRole("alert")).toHaveText(
    "보관하지 못했습니다. 다시 조회한 버전과 참조 상태를 확인하세요.",
  );
  await expect(panel).toContainText("열린 등록 초안에서 참조 중입니다.");
  await expect(retire).toBeDisabled();
  await expect(
    referencePanel.getByText(
      draft.name + " · " + draftId + " r1 · saved-child → v1 · 참조 잠금",
      { exact: true },
    ),
  ).toBeVisible();
  await expect(name).toHaveValue(dirty.name);
  expect(await exportGraph()).toEqual(dirty);
  await undo.click();
  expect(await exportGraph()).toEqual(saved.data);
  await redo.click();
  expect(await exportGraph()).toEqual(dirty);
  await expect(retire).toBeDisabled();

  const retained = await sameOriginRequest(page, target + "?version=1");
  expect(timeline).toEqual([
    ["editor", "GET", refs],
    ["registrar", "PUT", draftUrl],
    ["registrar", "GET", draftUrl],
    ["editor", "DELETE", retireUrl],
    ["editor", "GET", refs],
  ]);
  expect(writes).toEqual([
    ["registrar", "PUT", draftUrl],
    ["editor", "DELETE", retireUrl],
  ]);
  expect(dialogCount).toBe(1);
  console.error("stage: proof complete");
  console.log(
    JSON.stringify({
      clear,
      blocked,
      denialRequestId,
      registered,
      retained,
      steps,
    }),
  );
} finally {
  console.error("stage: browser teardown");
  await browser.close();
}
