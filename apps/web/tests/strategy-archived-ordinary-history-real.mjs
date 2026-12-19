// Read a released and archived retained v1 run, never the current canonical v2.
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, v2, detail, live, first, tail } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || !sid || !csrf)
  throw Error("Signed isolated fixture required");

const v1 = detail.definition;
const id = detail.state.run_id;
expect(id).toBe("s280-ordinary-history");
expect(v1.data.workflow_id).toBe(v2.data.workflow_id);
expect([v1.data.workflow_version, v2.data.workflow_version]).toEqual([1, 2]);
expect(v1.approval_hash).not.toBe(v2.approval_hash);
expect(detail.state.stopped).toBe(true);
expect(detail.state.evaluation_seq).toBe(21);
expect(detail.latest.state.stopped).toBe(false);
expect(detail.latest.nodes.signal.effective).toBe("TRUE");
expect(first.data.map((row) => row.state.evaluation_seq)).toEqual(
  Array.from({ length: 20 }, (_, i) => i + 1),
);
expect(first.next_cursor).toBe(20);
expect(tail).toEqual({ data: [detail.latest], next_cursor: null });

const api = origin + "/api/v1/strategy";
const run = api + "/dry-runs/" + encodeURIComponent(id);
const detailUrl = run + "/detail";
const streamUrl = run + "/stream";
const history = run + "/evaluations";
const next = history + "?after=20";
const catalogue = api + "/workflows";
const registryPin =
  api + "/workflows/" + encodeURIComponent(v1.data.workflow_id);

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
    apiReads = [],
    writes = [],
    outside = [],
    registryReads = [];
  page.on("request", (r) => {
    const url = r.url();
    if (!url.startsWith(origin + "/")) outside.push(url);
    if (r.method() !== "GET" && r.method() !== "HEAD")
      writes.push([r.method(), url]);
    if (r.method() === "GET" && url.startsWith(origin + "/api/"))
      apiReads.push(url);
    if (url.startsWith(run + "/")) targeted.push([r.method(), url]);
    if (url.startsWith(registryPin)) registryReads.push(url);
  });

  const cdp = await context.newCDPSession(page);
  const streams = [],
    ended = [],
    frames = [];
  cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
    if (request.url === streamUrl) streams.push(requestId);
  });
  for (const event of ["Network.loadingFinished", "Network.loadingFailed"]) {
    cdp.on(event, ({ requestId }) => {
      if (streams.includes(requestId)) ended.push(event);
    });
  }
  cdp.on(
    "Network.eventSourceMessageReceived",
    ({ requestId, eventName, data }) => {
      if (streams.includes(requestId))
        frames.push({ requestId, eventName, data });
    },
  );
  await cdp.send("Network.enable");

  const monitor = page.locator("#run-monitor");
  const row = monitor.getByRole("button", {
    name: v1.data.name + " v1 · " + id,
    exact: true,
  });
  const all = monitor.getByRole("button", { name: "전체 실행", exact: true });
  const active = monitor.getByRole("button", {
    name: "활성 실행만",
    exact: true,
  });
  const execution = page.locator("section").filter({
    has: page.getByRole("heading", {
      name: "DRY_RUN 실행 및 이력",
      exact: true,
    }),
  });
  const button = (name) => execution.getByRole("button", { name, exact: true });
  const firstButton = button("이력 조회");
  const nextButton = button("다음 이력");
  const livePanel = execution.getByLabel("실시간 실행 상태", { exact: true });
  const wait = (url) =>
    page.waitForResponse(
      (r) => r.request().method() === "GET" && r.url() === url,
    );
  const ids = [];
  const reads = [];

  function signed(response) {
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const requestId = response.headers()["x-request-id"];
    expect(requestId).toMatch(/^[0-9a-f]{32}$/);
    return requestId;
  }

  async function exactRead(response, expected) {
    const requestId = signed(response);
    const body = await response.text();
    expect(JSON.parse(body)).toEqual(expected);
    reads.push({
      url: response.url().slice(origin.length),
      id: requestId,
      body,
    });
    ids.push(requestId);
  }

  async function exactPage(expected) {
    const summary = execution.getByText("실행 이력 (" + expected.length + ")", {
      exact: true,
    });
    await expect(summary).toBeVisible();
    const pane = summary.locator("..");
    if ((await pane.getAttribute("open")) === null) await summary.click();
    await expect(pane.locator("pre")).toBeVisible();
    expect(JSON.parse(await pane.locator("pre").innerText())).toEqual(expected);
  }

  async function currentTerminal() {
    await expect(row).toHaveAttribute("aria-current", "true");
    await expect(page.getByLabel("Workflow 이름", { exact: true })).toHaveValue(
      v1.data.name,
    );
    await expect(
      execution.getByText("고정 버전 v1 · " + v1.approval_hash, {
        exact: true,
      }),
    ).toBeVisible();
    await expect(
      execution.getByText("실행 기록 조회 전용", { exact: true }),
    ).toBeVisible();
    await expect(
      execution.getByText("예약 참조 해제", { exact: true }),
    ).toBeVisible();
    await expect(
      execution.getByText("고정 정의 보관됨", { exact: true }),
    ).toBeVisible();
    await expect(
      execution.getByText("실행 " + id + " · STOPPED · 평가 #21", {
        exact: false,
      }),
    ).toBeVisible();
    await expect(
      livePanel.getByText(/^서버 평가 순번 21 · v1.*중단/),
    ).toBeVisible();
    await expect(
      livePanel.getByText("중단 사유 · 명시적 중단 요청", { exact: true }),
    ).toBeVisible();
    await expect(
      livePanel.getByText(new RegExp(v1.approval_hash)),
    ).toContainText("평가 시각 " + live.evaluation_at + " · 다음 리셋 —");
    await expect(livePanel.locator(".strategy-metrics strong")).toHaveText([
      "—",
      "—",
    ]);
    await expect(livePanel.getByLabel("합성 지표 평가 근거")).toHaveCount(0);
    await expect(livePanel.getByText(/SSE 연결 · 서버 확인/)).toBeVisible();
    await expect(page.locator(".strategy-error")).toHaveCount(0);
  }

  const [catalogueRead] = await Promise.all([
    wait(catalogue),
    page.goto(origin + "/workflows?active_only=true#run-monitor", {
      waitUntil: "domcontentloaded",
    }),
  ]);
  signed(catalogueRead);
  expect(await catalogueRead.json()).toEqual({ data: [v2], next_cursor: null });
  await expect(
    page.getByRole("button", { name: v2.data.name + " v2", exact: true }),
  ).toBeVisible();
  await expect(active).toHaveAttribute("aria-pressed", "true");
  await expect(monitor.getByText("현재 페이지에 활성 실행 없음")).toBeVisible();
  await expect(row).toHaveCount(0);
  await all.click();
  await expect(all).toHaveAttribute("aria-pressed", "true");
  await expect(row.locator("..")).toContainText("STOPPED · 평가 #21");
  await expect(livePanel).toHaveCount(0);
  expect(targeted).toEqual([]);
  console.error(
    "s292: exact latest v2 catalogue, All Runs shows old STOPPED v1",
  );

  const [loaded, opened] = await Promise.all([
    wait(detailUrl),
    wait(streamUrl),
    row.click(),
  ]);
  await exactRead(loaded, detail);
  const streamId = signed(opened);
  ids.push(streamId);
  expect(opened.headers()["content-type"]).toMatch(/^text\/event-stream\b/);
  await expect.poll(() => frames[0]?.eventName).toBe("workflow.snapshot");
  const snapshot = frames[0];
  const envelope = JSON.parse(snapshot.data);
  expect(envelope).toEqual({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence: 0,
    as_of: expect.any(String),
    data: live,
  });
  expect(Number.isFinite(Date.parse(envelope.as_of))).toBe(true);
  await expect(livePanel.locator("time")).toHaveAttribute(
    "datetime",
    envelope.as_of,
  );
  await currentTerminal();
  for (const name of [
    "합성 실행 시작",
    "Stop",
    "시계 Worker 활성화",
    "평가",
    "합성 평가 대기열 등록",
  ])
    await expect(button(name)).toBeDisabled();
  await exactPage([detail.latest]);
  await expect(nextButton).toHaveCount(0);
  expect(targeted).toEqual([
    ["GET", detailUrl],
    ["GET", streamUrl],
  ]);
  const shellReads = apiReads.slice();
  console.error(
    "s292: retained v1 detail and terminal mask, historic #21 intact",
  );

  async function readPage(control, address, expected) {
    const [response] = await Promise.all([wait(address), control.click()]);
    await exactRead(response, expected);
    await exactPage(expected.data);
    await currentTerminal();
  }
  await readPage(firstButton, history, first);
  await expect(nextButton).toBeEnabled();
  await readPage(nextButton, next, tail);
  await expect(nextButton).toHaveCount(0);
  await readPage(firstButton, history, first);
  await expect(nextButton).toBeEnabled();
  expect(apiReads).toEqual([...shellReads, history, next, history]);
  expect(targeted).toEqual(
    [detailUrl, streamUrl, history, next, history].map((url) => ["GET", url]),
  );
  expect(writes).toEqual([]);
  expect(outside).toEqual([]);
  expect(registryReads).toEqual([]);
  expect(streams).toEqual([snapshot.requestId]);
  expect(ended).toEqual([]);
  expect(frames.filter((frame) => frame.eventName !== "heartbeat")).toEqual([
    snapshot,
  ]);
  expect(new Set(ids).size).toBe(5);
  console.error("s292: actual 1–20/21/1–20, no new live data or writes");
  console.log(JSON.stringify({ reads, streamId, snapshot: snapshot.data }));
} finally {
  await browser.close();
}
