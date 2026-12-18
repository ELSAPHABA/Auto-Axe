// Native advisory refresh and one guarded soft retirement in a disposable fixture.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, editor, registrar, saved, sentinel, prior, replacement } =
  JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
expect(saved.data.workflow_id).toBe("s231-fixture-retire-target");
expect(saved.data.workflow_version).toBe(1);
expect(saved.data.mode).toBe("DRY_RUN");
expect(saved.data.fixture_only).toBe(true);
expect(editor[0]).not.toBe(registrar[0]);

const api = origin + "/api/v1/strategy";
const catalogue = api + "/workflows";
const target = catalogue + "/" + encodeURIComponent(saved.data.workflow_id);
const refs = target + "/references";
const retirement = target + "?expected_version=1";
const draft = api + "/workflow-drafts/" + encodeURIComponent(prior.draft_id);
const writes = [];
const timeline = [];
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  async function signedTab(label, [sid, csrf]) {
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
      if (!r.url().startsWith(origin + "/api/")) return;
      if (!["GET", "HEAD"].includes(r.method()))
        writes.push([label, r.method(), r.url()]);
      if ([refs, retirement, draft].includes(r.url()))
        timeline.push([label, r.method(), r.url()]);
    });
    return page;
  }

  function response(page, method, url) {
    return page.waitForResponse(
      (r) => r.url() === url && r.request().method() === method,
    );
  }
  function checked(r, status) {
    expect(r.status()).toBe(status);
    expect(r.headers()["cache-control"]).toBe("no-store");
    return r;
  }

  async function signedDraftRequest(other, body) {
    const [status, cache, value] = await other.evaluate(
      async ({ url, body, csrf }) => {
        const reply = await window.fetch(url, {
          credentials: "same-origin",
          cache: "no-store",
          ...(body
            ? {
                method: "PUT",
                headers: {
                  "Content-Type": "application/json",
                  "X-CSRF-Token": csrf,
                },
                body: JSON.stringify(body),
              }
            : {}),
        });
        return [
          reply.status,
          reply.headers.get("cache-control"),
          await reply.json(),
        ];
      },
      { url: draft, body, csrf: registrar[1] },
    );
    expect(status).toBe(200);
    expect(cache).toBe("no-store");
    return value;
  }

  const page = await signedTab("editor", editor);
  await page.goto(origin + "/workflows");
  const targetButton = page.getByRole("button", {
    name: saved.data.name + " v1",
    exact: true,
  });
  const sentinelButton = page.getByRole("button", {
    name: sentinel.data.name + " v1",
    exact: true,
  });
  await expect(sentinelButton).toBeVisible();
  await targetButton.click();
  const name = page.getByLabel("Workflow 이름", { exact: true });
  const undo = page.getByRole("button", { name: "실행 취소", exact: true });
  const dirty = "S231 unsaved fixture title";
  await expect(name).toHaveValue(saved.data.name);
  await name.fill(dirty);
  const panel = page.getByRole("region", { name: "Workflow 참조 및 버전" });
  const retirePanel = panel.getByRole("region", {
    name: "Workflow 보관",
    exact: true,
  });
  const retire = retirePanel.getByRole("button", { name: "보관", exact: true });
  const draftRef = panel.getByText(
    prior.definition.name +
      " · " +
      prior.draft_id +
      " r1 · source → v1 · 참조 잠금",
    { exact: true },
  );
  async function currentAdvisory() {
    const read = response(page, "GET", refs);
    await panel
      .getByRole("button", { name: "참조 및 버전 조회", exact: true })
      .click();
    return checked(await read, 200).json();
  }

  await expect(retire).toBeDisabled();
  const locked = await currentAdvisory();
  expect(locked.retirement_blocked).toBe(true);
  await expect(retirePanel).toContainText("열린 등록 초안에서 참조 중입니다.");
  await expect(retire).toBeDisabled();
  await expect(draftRef).toBeVisible();
  expect(timeline).toEqual([["editor", "GET", refs]]);
  expect(writes).toEqual([]);

  const other = await signedTab("registrar", registrar);
  expect(await checked(await other.goto(draft), 200).json()).toEqual(prior);
  const registered = await signedDraftRequest(other, {
    expected_revision: 1,
    base_version: 0,
    definition: replacement,
  });
  expect(registered).toMatchObject({
    draft_id: prior.draft_id,
    revision: 2,
    base_version: 0,
    status: "draft",
    execution_allowed: false,
    definition: replacement,
  });
  expect(await signedDraftRequest(other)).toEqual(registered);
  const beforeReload = [
    ["editor", "GET", refs],
    ["registrar", "GET", draft],
    ["registrar", "PUT", draft],
    ["registrar", "GET", draft],
  ];
  expect(timeline).toEqual(beforeReload);
  expect(writes).toEqual([["registrar", "PUT", draft]]);
  await expect(retire).toBeDisabled();
  await expect(draftRef).toBeVisible();

  const clear = await currentAdvisory();
  expect(clear.retirement_blocked).toBe(false);
  expect(clear.draft_incoming).toEqual([]);
  expect(clear.versions).toEqual([
    { ...locked.versions[0], blocked: false, archived: false },
  ]);
  expect(clear.versions[0]).toMatchObject({
    latest: true,
    version: 1,
    approval_hash: saved.approval_hash,
  });
  await expect(retirePanel).toContainText("보관 잠금 없음");
  await expect(draftRef).toHaveCount(0);
  await expect(retire).toBeEnabled();
  await expect(name).toHaveValue(dirty);
  await expect(undo).toBeEnabled();
  expect(timeline).toEqual([...beforeReload, ["editor", "GET", refs]]);
  expect(writes).toEqual([["registrar", "PUT", draft]]);

  const confirmation =
    "Workflow를 보관 처리하시겠습니까? 보관에 성공하면 현재 미저장 편집이 닫힙니다.";
  const dialogs = [];
  page.on("dialog", async (dialog) => {
    dialogs.push([dialog.type(), dialog.message()]);
    if (dialog.type() === "confirm" && dialog.message() === confirmation)
      await dialog.accept();
    else await dialog.dismiss();
  });
  const retired = response(page, "DELETE", retirement);
  const listed = response(page, "GET", catalogue + "?search=&after=");
  await retire.click();
  // 204 is checked by status and resulting normal UI/catalogue, not by CDP JSON extraction.
  checked(await retired, 204);
  const newCatalogue = await checked(await listed, 200).json();
  expect(newCatalogue).toEqual({ data: [sentinel], next_cursor: null });
  await expect(panel).toHaveCount(0);
  await expect(name).toHaveValue("새 Workflow");
  await expect(undo).toBeDisabled();
  await expect(targetButton).toHaveCount(0);
  await expect(sentinelButton).toBeVisible();
  expect(dialogs).toEqual([
    [
      "confirm",
      "Workflow를 보관 처리하시겠습니까? 보관에 성공하면 현재 미저장 편집이 닫힙니다.",
    ],
  ]);
  expect(timeline).toEqual([
    ...beforeReload,
    ["editor", "GET", refs],
    ["editor", "DELETE", retirement],
  ]);
  expect(writes).toEqual([
    ["registrar", "PUT", draft],
    ["editor", "DELETE", retirement],
  ]);
  console.log(JSON.stringify({ locked, clear, registered }));
} finally {
  await browser.close();
}
