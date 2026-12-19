// Ordinary signed browse: no writes, no implicit page requests.
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, detail, first, tail } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || !sid || !csrf)
  throw Error("Signed isolated fixture required");

const id = detail.state.run_id;
expect(id).toBe("s280-ordinary-history");
expect(detail.state.evaluation_seq).toBe(21);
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
  const targeted = [],
    writes = [],
    outside = [];
  page.on("request", (request) => {
    const address = request.url();
    if (!address.startsWith(origin + "/")) outside.push(address);
    if (address.startsWith(origin + "/api/") && request.method() !== "GET")
      writes.push([request.method(), address]);
    if (address.startsWith(run + "/"))
      targeted.push([request.method(), address]);
  });

  const button = (name) => page.getByRole("button", { name, exact: true });
  const firstButton = button("이력 조회");
  const next = button("다음 이력");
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
  const visibleLatest = async () => {
    await expect(selected).toHaveAttribute("aria-current", "true");
    await expect(live.getByText(/서버 평가 순번 21 · v1/)).toBeVisible();
    await expect(
      live.getByText(new RegExp(detail.definition.approval_hash)),
    ).toContainText("평가 시각 " + detail.state.evaluation_at);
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

  const pages = [];
  async function read(control, address, record) {
    const [response] = await Promise.all([wait(address), control.click()]);
    const wire = {
      id: response.headers()["x-request-id"],
      body: await response.text(),
    };
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    expect(wire.id).toMatch(/^[0-9a-f]{32}$/);
    expect(JSON.parse(wire.body)).toEqual(record);
    pages.push(wire);
    await exactPage(record.data);
    await visibleLatest();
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
  await visibleLatest();
  await exactPage([detail.latest]);
  await expect(next).toHaveCount(0);
  expect(targeted).toEqual([
    ["GET", detailUrl],
    ["GET", stream],
  ]);

  await read(firstButton, history, first);
  expect(first.data.map((entry) => entry.state.evaluation_seq)).toEqual(
    Array.from({ length: 20 }, (_, i) => i + 1),
  );
  expect(first.next_cursor).toBe(20);
  expect(targeted).toEqual([
    ["GET", detailUrl],
    ["GET", stream],
    ["GET", history],
  ]);
  expect(writes).toEqual([]);
  console.error(
    "s280: actual signed bare history rendered #1–20 with cursor20; current native monitor still #21",
  );

  await expect(next).toBeVisible();
  await read(next, nextUrl, tail);
  expect(tail.next_cursor).toBeNull();
  expect(tail.data).toEqual([detail.latest]);
  await expect(next).toHaveCount(0);
  await read(firstButton, history, first);
  await expect(next).toBeVisible();
  expect(pages[0].body).toBe(pages[2].body);
  expect(targeted).toEqual([
    ["GET", detailUrl],
    ["GET", stream],
    ["GET", history],
    ["GET", nextUrl],
    ["GET", history],
  ]);
  expect(writes).toEqual([]);
  expect(outside).toEqual([]);
  console.log(JSON.stringify({ pages }));
} finally {
  await browser.close();
}
