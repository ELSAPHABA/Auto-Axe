// One native owner watches a fixture-only run; another legitimate owner session stops it.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const {
  origin,
  spki,
  a,
  b,
  detail,
  snapshot,
  masked,
  expiry,
  terminalControls,
} = JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
expect(snapshot.run_id).toBe("s282-native-stop-delta");
expect(detail.definition.data.mode).toBe("DRY_RUN");
expect(detail.definition.data.fixture_only).toBe(true);
expect(a[0]).not.toBe(b[0]);
expect(a[1]).not.toBe(b[1]);

const run = origin + "/api/v1/strategy/dry-runs/" + snapshot.run_id;
const streamUrl = run + "/stream";
const detailUrl = run + "/detail";
const historyUrl = run + "/evaluations";
const stopUrl = run + "/stop";
const targeted = [];
const writes = [];
const outside = [];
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
    page.on("request", (r) => {
      const url = r.url();
      if (!url.startsWith(origin + "/")) outside.push([label, url]);
      if (url.startsWith(origin + "/api/") && r.method() !== "GET")
        writes.push([label, r.method(), url]);
      if (url.startsWith(run + "/")) targeted.push([label, r.method(), url]);
    });
    return { context, page };
  }

  function noStore(r) {
    expect(r.status()).toBe(200);
    expect(r.headers()["cache-control"]).toBe("no-store");
    return r;
  }

  const other = (await signedPage("B", b)).page;
  expect((await other.goto(origin + "/workflows")).status()).toBe(200);
  const { context, page } = await signedPage("A", a);
  const cdp = await context.newCDPSession(page);
  const streams = [];
  const ended = [];
  const frames = [];
  cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
    if (request.url === streamUrl) streams.push(requestId);
  });
  for (const name of ["Network.loadingFinished", "Network.loadingFailed"]) {
    cdp.on(name, ({ requestId }) => {
      if (streams.includes(requestId)) ended.push(name);
    });
  }
  cdp.on(
    "Network.eventSourceMessageReceived",
    ({ requestId, eventName, data }) => {
      if (streams.includes(requestId))
        frames.push({ requestId, eventName, data, body: JSON.parse(data) });
    },
  );
  await cdp.send("Network.enable");

  await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
  const row = page.locator("#run-monitor").getByRole("button", {
    name: detail.definition.data.name + " v1 · " + snapshot.run_id,
    exact: true,
  });
  const live = page.getByLabel("실시간 실행 상태", { exact: true });
  const pin = live.getByText(new RegExp(snapshot.approval_hash));
  const ordinal = live.getByText(/^서버 평가 순번 1 · v1/);
  const contact = live.getByText(/SSE 연결 · 서버 확인/);
  const reason = live.getByText("중단 사유 · 명시적 중단 요청", {
    exact: true,
  });
  function nodeCard(node) {
    return live
      .getByText(node.node_id + " · " + node.kind, { exact: true })
      .locator("..");
  }
  const latch = nodeCard(snapshot.nodes.find((n) => n.node_id === "hold"));
  const expiryText = latch.getByText("만료 " + expiry, { exact: true });
  await expect(row.locator("..")).toContainText("평가 #1");
  await expect(live).toHaveCount(0);
  expect(targeted).toEqual([]);
  const [loaded, opened] = await Promise.all([
    page.waitForResponse(detailUrl),
    page.waitForResponse(streamUrl),
    row.click(),
  ]);
  expect(await noStore(loaded).json()).toEqual(detail);
  const streamHeader = noStore(opened).headers();
  expect(streamHeader["content-type"]).toMatch(/^text\/event-stream\b/);
  expect(streamHeader["x-request-id"]).toBeTruthy();

  async function commonUi(asOf) {
    await expect(row).toHaveAttribute("aria-current", "true");
    await expect(ordinal).toBeVisible();
    await expect(pin).toContainText("평가 시각 " + snapshot.evaluation_at);
    await expect(live.locator("time")).toHaveAttribute("datetime", asOf);
    await expect(contact).toBeVisible();
  }

  await expect.poll(() => frames[0]?.eventName).toBe("workflow.snapshot");
  const first = frames[0];
  expect(first.body).toEqual({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence: 0,
    as_of: expect.any(String),
    data: snapshot,
  });
  expect(Number.isFinite(Date.parse(first.body.as_of))).toBe(true);
  await commonUi(first.body.as_of);
  await expect(ordinal).toContainText("· manual · 대기 0 · Intent 0");
  await expect(reason).toHaveCount(0);
  await expect(pin).toContainText("다음 리셋 " + snapshot.next_reset_at);
  for (const node of snapshot.nodes)
    await expect(nodeCard(node).locator("strong")).toHaveText("TRUE / TRUE");
  await expect(latch).toContainText("latched · hit 1/1");
  await expect(expiryText).toBeVisible();
  const evaluateButton = page.getByRole("button", {
    name: "평가",
    exact: true,
  });
  const enqueueButton = page.getByRole("button", {
    name: "합성 평가 대기열 등록",
    exact: true,
  });
  const form = page.getByRole("textbox", {
    name: "합성 평가 입력 JSON",
    exact: true,
  });
  let unsent;
  if (terminalControls) {
    // This is a local input example, not a submitted evaluation or queue request.
    await expect(form).toHaveValue("");
    await page
      .getByRole("button", { name: "합성 이벤트 예제", exact: true })
      .click();
    unsent = await form.inputValue();
    const local = JSON.parse(unsent);
    expect(Date.parse(local.evaluation_at)).toBe(
      Date.parse(snapshot.evaluation_at) + 1000,
    );
    expect(local.refresh).toBeNull();
    expect(local.observations).toHaveLength(1);
    await expect(evaluateButton).toBeEnabled();
    await expect(enqueueButton).toBeEnabled();
  }
  expect(frames.every((frame) => frame.body.sequence === 0)).toBe(true);
  expect(ended).toEqual([]);
  expect(writes).toEqual([]);

  // The ordinary same-origin bodyless Stop happens only after A's real active view is visible.
  const [request, stop] = await Promise.all([
    other.waitForRequest((r) => r.url() === stopUrl && r.method() === "POST"),
    other.evaluate(
      async ({ url, csrf }) => {
        const r = await window.fetch(url, {
          method: "POST",
          credentials: "same-origin",
          headers: { "X-CSRF-Token": csrf },
        });
        return {
          status: r.status,
          cache: r.headers.get("cache-control"),
          id: r.headers.get("x-request-id"),
          raw: await r.text(),
        };
      },
      { url: stopUrl, csrf: b[1] },
    ),
  ]);
  expect(request.postData()).toBeNull();
  expect(stop).toMatchObject({
    status: 200,
    cache: "no-store",
    id: expect.any(String),
  });
  expect(JSON.parse(stop.raw)).toEqual({
    ...detail.state,
    stopped: true,
    stop_reason: "operator",
  });

  const change = () => frames.find((f) => f.eventName === "workflow.delta");
  await expect.poll(() => Boolean(change())).toBe(true);
  const delta = change();
  expect(delta.requestId).toBe(first.requestId);
  expect(delta.body).toEqual({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence: 1,
    base_sequence: 0,
    as_of: expect.any(String),
    data: masked,
  });
  expect(Date.parse(delta.body.as_of)).toBeGreaterThan(
    Date.parse(first.body.as_of),
  );

  async function stoppedUi() {
    await commonUi(delta.body.as_of);
    await expect(ordinal).toContainText("· 중단 · 대기 0 · Intent 0");
    await expect(reason).toBeVisible();
    await expect(pin).toContainText("다음 리셋 —");
    for (const node of snapshot.nodes)
      await expect(nodeCard(node).locator("strong")).toHaveText("—");
    await expect(expiryText).toHaveCount(0);
    await expect(latch).not.toContainText("latched · hit 1/1");
  }

  await stoppedUi();
  let heartbeat;
  await expect
    .poll(async () => {
      const displayed = await contact.textContent();
      heartbeat = frames.find(
        (f) =>
          f.requestId === first.requestId &&
          f.eventName === "heartbeat" &&
          f.body.sequence === 1 &&
          Date.parse(f.body.as_of) > Date.parse(delta.body.as_of) &&
          displayed?.includes(f.body.as_of),
      );
      return Boolean(heartbeat);
    })
    .toBe(true);
  expect(heartbeat.body).toEqual({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence: 1,
    as_of: expect.any(String),
  });
  await stoppedUi();

  const readHistory = page.waitForResponse(historyUrl);
  await page.getByRole("button", { name: "이력 조회", exact: true }).click();
  const history = await noStore(await readHistory).json();
  expect(history).toEqual({ data: [detail.latest], next_cursor: null });
  const disclosure = page.getByText("실행 이력 (1)", { exact: true });
  await disclosure.click();
  expect(
    JSON.parse(await disclosure.locator("..").locator("pre").innerText()),
  ).toEqual(history.data);
  await stoppedUi();
  let terminalFlags = null;
  if (terminalControls) {
    await expect(form).toHaveValue(unsent);
    await expect(form).toBeEditable();
    await expect(
      page.getByRole("button", { name: "이력 조회", exact: true }),
    ).toBeEnabled();
    // Sample both controls without clicking, dispatching or sending either action.
    terminalFlags = {
      evaluateDisabled: await evaluateButton.isDisabled(),
      enqueueDisabled: await enqueueButton.isDisabled(),
    };
  }

  const dataFrames = frames
    .filter((f) => f.eventName !== "heartbeat")
    .map((f) => [f.eventName, f.data]);
  expect(dataFrames).toEqual([
    ["workflow.snapshot", first.data],
    ["workflow.delta", delta.data],
  ]);
  expect(streams).toEqual([first.requestId]);
  expect(ended).toEqual([]);
  expect(writes).toEqual([["B", "POST", stopUrl]]);
  expect(targeted).toEqual([
    ["A", "GET", detailUrl],
    ["A", "GET", streamUrl],
    ["B", "POST", stopUrl],
    ["A", "GET", historyUrl],
  ]);
  expect(outside).toEqual([]);
  console.log(
    JSON.stringify({
      stop,
      history,
      streamId: streamHeader["x-request-id"],
      dataFrames,
      heartbeat: [heartbeat.eventName, heartbeat.data],
      terminalControls: terminalFlags,
    }),
  );
} finally {
  await browser.close();
}
