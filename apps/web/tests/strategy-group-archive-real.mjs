// Historical owner pin versus ordinary Group archiving in a genuine signed fixture.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, older, latest, control, parents } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

const api = origin + "/api/v1/strategy";
const groups = api + "/groups";
const target = groups + "/" + encodeURIComponent(latest.data.group_id);
const unreferenced = groups + "/" + encodeURIComponent(control.data.group_id);
const parent =
  api + "/workflows/" + encodeURIComponent(parents[0].data.workflow_id);
const deny = target + "?expected_version=2";
const allow = unreferenced + "?expected_version=1";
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

  const writes = [];
  const catalogueReads = [];
  page.on("request", (r) => {
    if (
      r.url().startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(r.method())
    )
      writes.push([r.method(), r.url()]);
    if (
      r.method() === "GET" &&
      (r.url() === groups || r.url().startsWith(groups + "?"))
    )
      catalogueReads.push(r.url());
  });
  const response = (method, url) =>
    page.waitForResponse(
      (r) => r.url() === url && r.request().method() === method,
    );
  function status(r, code) {
    expect(r.status()).toBe(code);
    expect(r.headers()["cache-control"]).toBe("no-store");
  }
  async function read(url, expected = 200) {
    const [code, cache, value] = await page.evaluate(async (address) => {
      const r = await window.fetch(address, {
        credentials: "same-origin",
        cache: "no-store",
      });
      return [
        r.status,
        r.headers.get("cache-control"),
        r.ok ? await r.json() : null,
      ];
    }, url);
    expect(code).toBe(expected);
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
  const archive = editor.getByRole("button", { name: "보관", exact: true });
  const alert = page.getByRole("alert");
  async function exported() {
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
    expect(await exported()).toEqual(record.data);
    await expect(archive).toBeEnabled();
  }

  let dialogCount = 0;
  let allowedDialogs = 0;
  page.on("dialog", (dialog) => {
    if (++dialogCount > allowedDialogs) return dialog.dismiss();
  });
  async function confirmArchive(url, alreadySent) {
    allowedDialogs++;
    const confirmation = page.waitForEvent("dialog").then(async (dialog) => {
      let accepted = false;
      try {
        expect(dialog.type()).toBe("confirm");
        expect(dialog.message()).toBe(
          "이 그룹을 보관 처리하시겠습니까? 참조 중이면 거부됩니다.",
        );
        expect(writes).toEqual(alreadySent);
        await dialog.accept();
        accepted = true;
      } finally {
        if (!accepted) await dialog.dismiss();
      }
    });
    const [reply] = await Promise.all([
      response("DELETE", url),
      confirmation,
      archive.click(),
    ]);
    expect(dialogCount).toBe(allowedDialogs);
    return reply;
  }

  const catalogueStart = response("GET", groups);
  await page.goto(origin + "/groups");
  const initial = await catalogueStart;
  status(initial, 200);
  const [listed, activeStart] = [await initial.json(), [latest, control]];
  expect(listed.next_cursor).toBeNull();
  expect(listed.data).toHaveLength(activeStart.length);
  expect(listed.data).toEqual(expect.arrayContaining(activeStart));
  await open(latest);
  await expect(alert).toHaveCount(0);
  const dirty = { ...latest.data, name: "S239 unsaved group name" };
  await title.fill(dirty.name);
  expect(await exported()).toEqual(dirty);
  const beforeRefusalReads = catalogueReads.length;
  const refusal = await confirmArchive(deny, []);
  status(refusal, 409);
  const denialId = refusal.headers()["x-request-id"];
  expect(denialId).toMatch(/^[0-9a-f]{32}$/);
  await expect(alert).toHaveText("버전 충돌 또는 참조 중인 리소스입니다.");
  await expect(archive).toBeEnabled();
  await expect(heading).toHaveText("구성 편집 (v2 기반)");
  await expect(option(latest)).toBeVisible();
  await expect(title).toHaveValue(dirty.name);
  expect(await exported()).toEqual(dirty);
  expect(writes).toEqual([["DELETE", deny]]);
  const refusalCatalogueReads = catalogueReads.slice(beforeRefusalReads);

  const retained = [
    await read(target + "?version=1"),
    await read(target + "?version=2"),
    await read(parent + "?version=1"),
    await read(parent + "?version=2"),
  ];
  expect(retained).toEqual([older, latest, ...parents]);
  await expect(title).toHaveValue(dirty.name);

  // A different Group is truly unreferenced; only an explicit confirmed action archives it.
  await open(control);
  const reload = response("GET", groups + "?search=&after=");
  const success = await confirmArchive(allow, [["DELETE", deny]]);
  status(success, 204);
  const listing = await reload;
  status(listing, 200);
  const active = await listing.json();
  expect(active).toEqual({ data: [latest], next_cursor: null });
  await expect(heading).toHaveText("구성 편집 (새 그룹)");
  await expect(archive).toBeDisabled();
  await expect(option(control)).toHaveCount(0);
  await expect(option(latest)).toBeVisible();
  await expect(alert).toHaveCount(0);
  await read(unreferenced + "?version=1", 404);
  expect(dialogCount).toBe(2);
  expect(writes).toEqual([
    ["DELETE", deny],
    ["DELETE", allow],
  ]);
  console.log(
    JSON.stringify({
      dirty,
      retained,
      denialId,
      active,
      refusalCatalogueReads,
    }),
  );
} finally {
  await browser.close();
}
