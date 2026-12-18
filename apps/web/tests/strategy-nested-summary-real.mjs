// Read the actual pinned run in signed Chromium; do not start or evaluate from this page.
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, detail, snapshot } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

const api = origin + "/api/v1/strategy";
const run = api + "/dry-runs/" + encodeURIComponent(snapshot.run_id);
const detailUrl = run + "/detail";
const stream = run + "/stream";
const background = new Set([
  api + "/workflows",
  ...["/dry-runs", "/dry-runs-stream"].flatMap((path) =>
    [1, 20].map((limit) => api + path + "?after=&limit=" + limit),
  ),
]);
const timeline = [];
const writes = [];
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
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
      writes.push([r.method(), r.url()]);
    if (r.url().startsWith(api + "/") && !background.has(r.url()))
      timeline.push([r.method(), r.url()]);
  });
  const cdp = await context.newCDPSession(page);
  const streamIds = new Set();
  let first;
  cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
    if (request.url === stream) streamIds.add(requestId);
  });
  cdp.on(
    "Network.eventSourceMessageReceived",
    ({ requestId, eventName, data }) => {
      if (
        !first &&
        streamIds.has(requestId) &&
        eventName === "workflow.snapshot"
      )
        first = JSON.parse(data);
    },
  );
  await cdp.send("Network.enable");

  await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
  const opener = page.locator("#run-monitor").getByRole("button", {
    name: detail.definition.data.name + " v1 · " + snapshot.run_id,
    exact: true,
  });
  await expect(opener).toBeVisible();
  await expect(opener.locator("..")).toContainText("평가 #2");
  await expect(
    page.getByLabel("실시간 실행 상태", { exact: true }),
  ).toHaveCount(0);
  expect(timeline).toEqual([]);

  const detailReply = page.waitForResponse(
    (r) => r.url() === detailUrl && r.request().method() === "GET",
  );
  const streamReply = page.waitForResponse(
    (r) => r.url() === stream && r.request().method() === "GET",
  );
  await opener.click();
  const loaded = await detailReply;
  expect(loaded.status()).toBe(200);
  expect(loaded.headers()["cache-control"]).toBe("no-store");
  expect(await loaded.json()).toEqual(detail);
  const accepted = await streamReply;
  expect(accepted.status()).toBe(200);
  expect(accepted.headers()["content-type"]).toMatch(/^text\/event-stream\b/);
  expect(accepted.headers()["cache-control"]).toBe("no-store");
  await expect.poll(() => first?.data?.run_id).toBe(snapshot.run_id);
  expect(first).toMatchObject({ mode: "DRY_RUN", sequence: 0 });
  expect(first.data).toEqual(snapshot);
  await cdp.detach();

  const live = page.getByLabel("실시간 실행 상태", { exact: true });
  await expect(live.getByText(/서버 평가 순번 2 · v1/)).toBeVisible();
  const summary = live.getByRole("region", {
    name: "연결 조건식 요약",
    exact: true,
  });
  const counter = summary.locator(":scope > p");
  const counts =
    "충족 1/2 · 미충족 0 · UNKNOWN 1 · 미평가 0 · 미선택 0 · 중단 0";
  const roots = summary.locator(":scope > details > summary");
  const expression = summary.locator(":scope > details").nth(0);
  const independent = summary.locator(":scope > details").nth(1);
  const held = snapshot.nodes.find((n) => n.node_id === "held");
  await expect(counter).toHaveText(counts);
  await expect(roots).toHaveText(["outer OR · TRUE", "c · UNKNOWN"]);
  await expect(expression).toHaveJSProperty("open", false);
  await expect(independent).toHaveJSProperty("open", false);

  await roots.nth(0).click();
  await expect(expression).toHaveJSProperty("open", true);
  await expect(independent).toHaveJSProperty("open", false);
  const inputRows = expression.locator(":scope > div > div");
  const nodes = inputRows.locator(":scope > strong");
  await expect(nodes).toHaveText([
    "outer OR",
    "a indicator",
    "b indicator",
    "inner AND",
    "held latch",
  ]);
  await expect(inputRows.filter({ hasText: "a indicator" })).toHaveCount(1);
  await expect(inputRows.nth(1)).toHaveText(
    "a indicator · FALSE / FALSE · evaluated · hit 0 · 값 0",
  );
  await expect(inputRows.nth(2)).toHaveText(
    "b indicator · FALSE / FALSE · evaluated · hit 0 · 값 1",
  );
  await expect(inputRows.nth(3)).toHaveText(
    "inner AND · FALSE / FALSE · logic · hit 0",
  );
  await expect(inputRows.nth(4)).toHaveText(
    "held latch · FALSE / TRUE · latched · hit 1/1 · 만료 " + held.expires_at,
  );
  await expect(expression.locator(":scope > div > small")).toHaveText([
    "a:result → inner:condition",
    "b:result → inner:condition",
    "inner:result → held:condition",
    "held:result → outer:condition",
    "a:result → outer:condition",
  ]);

  await roots.nth(1).click();
  await expect(independent).toHaveJSProperty("open", true);
  await expect(independent.locator(":scope > div > div")).toHaveText(
    "c indicator · UNKNOWN / UNKNOWN · invalid_input · hit 0",
  );
  await expect(independent.locator(":scope > div > small")).toHaveCount(0);
  await expect(counter).toHaveText(counts);
  expect(timeline).toEqual([
    ["GET", detailUrl],
    ["GET", stream],
  ]);
  expect(writes).toEqual([]);
  console.log(
    JSON.stringify({ result: "ordinary pinned condition summary read-only" }),
  );
} finally {
  await browser.close();
}
