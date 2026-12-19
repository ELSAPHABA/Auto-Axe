// A completed obsolete response must not replace this same editor's first page.
/* global window */
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { URL } from "node:url";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, detail, first, tail, ready, release } =
  JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || !sid || !csrf)
  throw Error("Signed isolated fixture required");

const id = detail.state.run_id;
expect(id).toBe("s280-ordinary-history");
expect(detail.state.evaluation_seq).toBe(21);
expect(first.data.map((entry) => entry.state.evaluation_seq)).toEqual(
  Array.from({ length: 20 }, (_, i) => i + 1),
);
expect(first.next_cursor).toBe(20);
expect(tail).toEqual({ data: [detail.latest], next_cursor: null });

const run = origin + "/api/v1/strategy/dry-runs/" + encodeURIComponent(id);
const detailUrl = run + "/detail";
const stream = run + "/stream";
const history = run + "/evaluations";
const nextUrl = history + "?after=20";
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
    targeted = [],
    writes = [],
    outside = [],
    failed = [];
  const requested = [],
    finished = [],
    arrivals = new Map(),
    wire = new Map();
  let streamFinished = false;
  const isHistory = (request) =>
    request.method() === "GET" &&
    (request.url() === history || request.url() === nextUrl);
  page.on("request", (request) => {
    const address = request.url();
    if (!address.startsWith(origin + "/")) outside.push(address);
    if (address.startsWith(origin + "/api/")) {
      if (request.method() === "GET") reads.push(address);
      else writes.push([request.method(), address]);
    }
    if (address.startsWith(run + "/"))
      targeted.push([request.method(), address]);
    if (isHistory(request)) requested.push(request);
  });
  page.on("response", (response) => {
    if (isHistory(response.request()))
      arrivals.set(response.request(), response);
  });
  page.on("requestfinished", (request) => {
    if (isHistory(request)) finished.push(request);
    if (request.url() === stream) streamFinished = true;
  });
  page.on("requestfailed", (request) => {
    if (request.url().startsWith(run + "/"))
      failed.push([request.url(), request.failure()?.errorText]);
  });

  const button = (name) => page.getByRole("button", { name, exact: true });
  const firstButton = button("이력 조회");
  const nextButton = button("다음 이력");
  const live = page.getByLabel("실시간 실행 상태", { exact: true });
  const selected = page.locator("#run-monitor").getByRole("button", {
    name: detail.definition.data.name + " v1 · " + id,
    exact: true,
  });
  const wait = (address) =>
    page.waitForResponse(
      (response) =>
        response.request().method() === "GET" && response.url() === address,
    );
  const latest = async () => {
    await expect(selected).toHaveAttribute("aria-current", "true");
    await expect(live.getByText(/서버 평가 순번 21 · v1/)).toBeVisible();
    await expect(
      live.getByText(new RegExp(detail.definition.approval_hash)),
    ).toContainText("평가 시각 " + detail.state.evaluation_at);
    await expect(page.locator(".strategy-error")).toHaveCount(0);
  };

  async function exactPage(expected) {
    const summary = page.getByText("실행 이력 (" + expected.length + ")", {
      exact: true,
    });
    await expect(summary).toBeVisible();
    const pane = summary.locator("..");
    if ((await pane.getAttribute("open")) === null) await summary.click();
    await expect(pane.locator("pre")).toBeVisible();
    expect(JSON.parse(await pane.locator("pre").innerText())).toEqual(expected);
  }

  function numbers(requests) {
    return requests.map((request) => requested.indexOf(request) + 1);
  }

  function signedHeaders(response) {
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const responseId = response.headers()["x-request-id"];
    expect(responseId).toMatch(/^[0-9a-f]{32}$/);
    return responseId;
  }

  async function record(response, expected) {
    const responseId = signedHeaders(response);
    const request = response.request();
    const [ordinal] = numbers([request]);
    expect(ordinal).toBeGreaterThan(0);
    await expect.poll(() => finished.includes(request)).toBe(true);
    const body = await response.text();
    expect(JSON.parse(body)).toEqual(expected);
    wire.set(ordinal, {
      ordinal,
      id: responseId,
      body,
      query: new URL(response.url()).search.slice(1),
    });
    return ordinal;
  }

  async function clickRead(control, address, expected) {
    const [response] = await Promise.all([wait(address), control.click()]);
    return record(response, expected);
  }

  await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
  await expect(selected.locator("..")).toContainText("평가 #21");
  await expect(live).toHaveCount(0);
  expect(targeted).toEqual([]);
  const [loaded, opened] = await Promise.all([
    wait(detailUrl),
    wait(stream),
    selected.click(),
  ]);
  expect([loaded.status(), opened.status()]).toEqual([200, 200]);
  expect(await loaded.json()).toEqual(detail);
  expect(opened.headers()["content-type"]).toMatch(/^text\/event-stream\b/);
  await latest();
  await exactPage([detail.latest]);
  await expect(nextButton).toHaveCount(0);
  const shellReads = reads.slice();
  expect(targeted).toEqual([
    ["GET", detailUrl],
    ["GET", stream],
  ]);

  expect(await clickRead(firstButton, history, first)).toBe(1);
  await exactPage(first.data);
  await expect(nextButton).toBeEnabled();
  await nextButton.click();
  await expect.poll(() => existsSync(ready)).toBe(true);
  await expect(nextButton).toBeDisabled();
  await expect(firstButton).toBeEnabled();
  expect(requested.map((r) => r.url())).toEqual([history, nextUrl]);
  const old = requested[1];
  await expect.poll(() => arrivals.has(old)).toBe(true);
  const oldResponse = arrivals.get(old);
  const oldId = signedHeaders(oldResponse);
  expect(numbers(finished)).toEqual([1]);
  console.error(
    "s289: original next headers received; real body held and next disabled",
  );

  expect(await clickRead(firstButton, history, first)).toBe(3);
  await expect(firstButton).toBeEnabled();
  await expect(nextButton).toBeEnabled();
  await exactPage(first.data);
  await latest();
  expect(arrivals.get(old)).toBe(oldResponse);
  expect(numbers(finished)).toEqual([1, 3]);
  console.error("s289: newer explicit first settled before old next delivery");

  writeFileSync(release, "", { flag: "wx" });
  expect(await record(oldResponse, tail)).toBe(2);
  expect(wire.get(2).id).toBe(oldId);
  expect(numbers(finished)).toEqual([1, 3, 2]);
  await page.evaluate(
    () =>
      new Promise((done) => {
        window.requestAnimationFrame(() => window.requestAnimationFrame(done));
      }),
  );
  await exactPage(first.data);
  await expect(nextButton).toBeEnabled();
  await latest();
  console.error("s289: genuine late next completed and current #1–20 stayed");

  expect(await clickRead(nextButton, nextUrl, tail)).toBe(4);
  await exactPage(tail.data);
  await expect(nextButton).toHaveCount(0);
  await latest();
  expect(reads).toEqual([...shellReads, history, nextUrl, history, nextUrl]);
  expect(targeted).toEqual(
    [detailUrl, stream, history, nextUrl, history, nextUrl].map((address) => [
      "GET",
      address,
    ]),
  );
  expect(numbers(finished)).toEqual([1, 3, 2, 4]);
  expect(streamFinished).toBe(false);
  expect(failed).toEqual([]);
  expect(writes).toEqual([]);
  expect(outside).toEqual([]);
  const pages = [1, 2, 3, 4].map((ordinal) => wire.get(ordinal));
  expect(new Set(pages.map((value) => value.id)).size).toBe(4);
  console.error("s289: later explicit next uses retained cursor and shows #21");
  console.log(JSON.stringify({ pages, finished: numbers(finished) }));
} finally {
  await browser.close();
}
