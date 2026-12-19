// Two legitimate fixture sessions: B publishes v2 before the stale editor A tries to save.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, editor, writer, original, winner, draft } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || editor[0] === writer[0])
  throw Error("Distinct signed fixture sessions required");

const catalogue = origin + "/api/v1/strategy/workflows";
const item = catalogue + "/" + encodeURIComponent(original.data.workflow_id);
const exact = (version) => item + "?version=" + version;
const writes = [],
  readsA = [];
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
    page.on("request", (request) => {
      const url = request.url(),
        method = request.method();
      if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
        writes.push([label, method, url, request.postData()]);
      else if (
        label === "A" &&
        (url === catalogue ||
          url.startsWith(catalogue + "/") ||
          url.startsWith(catalogue + "?"))
      )
        readsA.push(url);
    });
    return page;
  }

  async function fetchRecord(page, url, expected, payload, csrf) {
    const reply = await page.evaluate(
      async ({ address, payload, csrf }) => {
        const response = await window.fetch(address, {
          credentials: "same-origin",
          cache: "no-store",
          redirect: "error",
          ...(payload === undefined
            ? {}
            : {
                method: "PUT",
                headers: {
                  "Content-Type": "application/json",
                  "X-CSRF-Token": csrf,
                },
                body: JSON.stringify(payload),
              }),
        });
        return {
          status: response.status,
          cache: response.headers.get("cache-control"),
          id: response.headers.get("x-request-id"),
          body: await response.text(),
        };
      },
      { address: url, payload, csrf },
    );
    expect([reply.status, reply.cache]).toEqual([expected, "no-store"]);
    return reply;
  }

  const a = await signedPage("A", editor);
  const [catalog] = await Promise.all([
    a.waitForResponse(
      (r) => r.url() === catalogue && r.request().method() === "GET",
    ),
    a.goto(origin + "/workflows", { waitUntil: "domcontentloaded" }),
  ]);
  expect(catalog.status()).toBe(200);
  expect(await catalog.json()).toEqual({ data: [original], next_cursor: null });
  const button = (name) => a.getByRole("button", { name, exact: true });
  await button(original.data.name + " v1").click();
  const name = a.getByLabel("Workflow 이름", { exact: true });
  const pin = a.getByText("고정 버전 v1 · " + original.approval_hash, {
    exact: true,
  });
  const field = a.getByLabel("Workflow JSON 가져오기 / 내보내기");
  const save = button("버전 저장");
  const undo = button("실행 취소");
  const redo = button("다시 실행");
  const alert = a.locator(".strategy-error");
  async function exportText() {
    await button("JSON 내보내기").click();
    return field.inputValue();
  }

  await expect(pin).toBeVisible();
  await expect(undo).toBeDisabled();
  const pristine = await exportText();
  expect(JSON.parse(pristine)).toEqual(original.data);
  await name.fill(draft.name);
  const titleOnly = await exportText();
  expect(JSON.parse(titleOnly)).toEqual({ ...original.data, name: draft.name });
  const [signal] = draft.nodes.filter((n) => n.node_type === "indicator");
  await a
    .locator('.react-flow__node[data-id="' + signal.node_id + '"]')
    .click();
  await a.getByLabel("임계값", { exact: true }).fill(signal.config.threshold);
  await button("설정 적용").click();
  const dirty = await exportText();
  expect(JSON.parse(dirty)).toEqual(draft);
  await expect(undo).toBeEnabled();
  await expect(redo).toBeDisabled();
  expect(readsA).toEqual([catalogue]);
  expect(writes).toEqual([]);
  console.error("s250: A exact v1 opened and title/config edited locally");

  const b = await signedPage("B", writer);
  const initialB = await b.goto(exact(1), { waitUntil: "domcontentloaded" });
  expect(initialB.status()).toBe(200);
  expect(initialB.headers()["cache-control"]).toBe("no-store");
  expect(await initialB.json()).toEqual(original);
  const winnerWire = { expected_version: 1, definition: winner.data };
  const published = await fetchRecord(b, item, 200, winnerWire, writer[1]);
  expect(published.id).toMatch(/^[0-9a-f]{32}$/);
  expect(JSON.parse(published.body)).toEqual(winner);
  const winnerRead = JSON.parse((await fetchRecord(b, exact(2), 200)).body);
  expect(winnerRead).toEqual(winner);
  expect(writes).toHaveLength(1);
  expect(writes[0].slice(0, 3)).toEqual(["B", "PUT", item]);
  expect(JSON.parse(writes[0][3])).toEqual(winnerWire);
  console.error(
    "s250: distinct B committed and separately read exact v2 before A Save",
  );

  await a.bringToFront();
  await expect(pin).toBeVisible();
  await expect(alert).toHaveCount(0);
  expect(await exportText()).toBe(dirty);
  const [refused] = await Promise.all([
    a.waitForResponse(
      (r) => r.url() === item && r.request().method() === "PUT",
    ),
    save.click(),
  ]);
  expect(refused.status()).toBe(409);
  expect(refused.headers()["cache-control"]).toBe("no-store");
  const denialId = refused.headers()["x-request-id"];
  expect(denialId).toMatch(/^[0-9a-f]{32}$/);
  const rejectedRequest = refused.request().postData();
  expect(JSON.parse(rejectedRequest)).toEqual({
    expected_version: 1,
    definition: { ...draft, workflow_version: 2 },
  });
  await expect(alert).toHaveText("버전 충돌 또는 참조 중인 리소스입니다.");
  await expect(save).toBeEnabled();
  await expect(pin).toBeVisible();
  await expect(name).toHaveValue(draft.name);
  const retained = await exportText();
  expect(retained).toBe(dirty);
  expect(readsA).toEqual([catalogue]);
  console.error(
    "s250: one genuine stale 409 and normal alert, A still on exact v1",
  );

  await expect(undo).toBeEnabled();
  await expect(redo).toBeDisabled();
  await undo.click();
  expect(await exportText()).toBe(titleOnly);
  await undo.click();
  expect(await exportText()).toBe(pristine);
  await expect(undo).toBeDisabled();
  await redo.click();
  expect(await exportText()).toBe(titleOnly);
  await redo.click();
  const restored = await exportText();
  expect(restored).toBe(dirty);
  await expect(redo).toBeDisabled();
  await expect(pin).toBeVisible();

  const retainedV1 = JSON.parse((await fetchRecord(a, exact(1), 200)).body);
  const retainedV2 = JSON.parse((await fetchRecord(a, exact(2), 200)).body);
  const absentV3 = await fetchRecord(a, exact(3), 404);
  expect([retainedV1, retainedV2]).toEqual([original, winner]);
  expect(JSON.parse(absentV3.body)).toMatchObject({
    error: {
      code: "HTTP_404",
      message: "strategy resource not found",
      retryable: false,
    },
  });
  await expect(pin).toBeVisible();
  await expect(name).toHaveValue(draft.name);
  expect(await exportText()).toBe(dirty);
  expect(readsA).toEqual([catalogue, exact(1), exact(2), exact(3)]);
  expect(writes).toEqual([
    ["B", "PUT", item, writes[0][3]],
    ["A", "PUT", item, rejectedRequest],
  ]);
  console.log(
    JSON.stringify({
      winnerRead,
      finalReads: [retainedV1, retainedV2, absentV3.status],
      dirty,
      retained,
      redo: restored,
      wire: [
        { id: published.id, request: writes[0][3], body: published.body },
        { id: denialId, request: rejectedRequest },
      ],
    }),
  );
} finally {
  await browser.close();
}
