// Observe the real selected-run stream; a distinct valid fixture session supplies the second input.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, reader, writer, detail, snapshot, event } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
expect(snapshot.run_id).toBe("s234-native-same-stream");
expect(detail.definition.data.mode).toBe("DRY_RUN");
expect(detail.definition.data.fixture_only).toBe(true);
expect(reader[0]).not.toBe(writer[0]);

const run =
  origin + "/api/v1/strategy/dry-runs/" + encodeURIComponent(snapshot.run_id);
const stream = run + "/stream";
const detailUrl = run + "/detail";
const liveUrl = run + "/live-view";
const historyUrl = run + "/evaluations";
const evaluateUrl = run + "/evaluate";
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

  function withoutReadTime({ as_of, ...data }) {
    expect(Number.isFinite(Date.parse(as_of))).toBe(true);
    return data;
  }

  const other = (await signedPage("B", writer)).page;
  const priorRest = await noStore(
    await other.goto(liveUrl, { waitUntil: "domcontentloaded" }),
  ).json();
  expect(withoutReadTime(priorRest)).toEqual(snapshot);

  const { context, page } = await signedPage("A", reader);
  const cdp = await context.newCDPSession(page);
  const streams = [];
  const ended = [];
  const frames = [];
  cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
    if (request.url === stream) streams.push(requestId);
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
        frames.push({ requestId, eventName, body: JSON.parse(data) });
    },
  );
  await cdp.send("Network.enable");

  await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
  const row = page.locator("#run-monitor").getByRole("button", {
    name: detail.definition.data.name + " v1 · " + snapshot.run_id,
    exact: true,
  });
  const live = page.getByLabel("실시간 실행 상태", { exact: true });
  const switchCard = live
    .getByText("switch · switch", { exact: true })
    .locator("..");
  const connection = live.getByText(/SSE 연결 · 서버 확인/);
  await expect(row.locator("..")).toContainText("평가 #1");
  await expect(live).toHaveCount(0);
  expect(targeted).toEqual([["B", "GET", liveUrl]]);
  const [loaded, opened] = await Promise.all([
    page.waitForResponse(detailUrl),
    page.waitForResponse(stream),
    row.click(),
  ]);
  expect(await noStore(loaded).json()).toEqual(detail);
  expect(noStore(opened).headers()["content-type"]).toMatch(
    /^text\/event-stream\b/,
  );

  async function assertVisible(view, stamp, selected, prior) {
    await expect(row).toHaveAttribute("aria-current", "true");
    await expect(
      live.getByText(
        new RegExp("서버 평가 순번 " + view.evaluation_seq + " · v1"),
      ),
    ).toBeVisible();
    await expect(switchCard).toContainText(selected);
    await expect(switchCard).not.toContainText(prior);
    await expect(live.getByText(new RegExp(view.approval_hash))).toContainText(
      "평가 시각 " + view.evaluation_at,
    );
    await expect(live.locator("time")).toHaveAttribute("datetime", stamp);
    await expect(connection).toBeVisible();
  }

  await expect.poll(() => frames[0]?.eventName).toBe("workflow.snapshot");
  const first = frames[0];
  expect(first.body).toMatchObject({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence: 0,
    data: snapshot,
  });
  expect(first.body).not.toHaveProperty("base_sequence");
  expect(first.body.data).toEqual(snapshot);
  await assertVisible(first.body.data, first.body.as_of, "case_2", "case_1");
  expect(frames.every((f) => f.body.sequence === 0)).toBe(true);
  expect(writes).toEqual([]);
  expect(ended).toEqual([]);

  async function signedFixtureRequest(url, event) {
    const [status, cache, data] = await other.evaluate(
      async ({ url, event, csrf }) => {
        const r = await window.fetch(url, {
          credentials: "same-origin",
          cache: "no-store",
          ...(event
            ? {
                method: "POST",
                headers: {
                  "Content-Type": "application/json",
                  "X-CSRF-Token": csrf,
                },
                body: JSON.stringify(event),
              }
            : {}),
        });
        return [r.status, r.headers.get("cache-control"), await r.json()];
      },
      { url, event, csrf: writer[1] },
    );
    expect(status).toBe(200);
    expect(cache).toBe("no-store");
    return data;
  }

  // Dispatch only after A actually accepted and displayed the initial view.
  const evaluation = await signedFixtureRequest(evaluateUrl, event);
  expect(evaluation.state).toMatchObject({
    run_id: snapshot.run_id,
    evaluation_seq: 2,
    evaluation_at: event.evaluation_at,
  });
  const change = () => frames.find((f) => f.eventName === "workflow.delta");
  await expect.poll(() => Boolean(change())).toBe(true);
  const delta = change();
  expect(delta.requestId).toBe(first.requestId);
  expect(delta.body).toMatchObject({
    schema_version: 1,
    mode: "DRY_RUN",
    sequence: 1,
    base_sequence: 0,
    data: {
      run_id: snapshot.run_id,
      workflow_version: 1,
      approval_hash: snapshot.approval_hash,
      evaluation_seq: 2,
      evaluation_at: event.evaluation_at,
    },
  });
  expect(Date.parse(delta.body.as_of)).toBeGreaterThan(
    Date.parse(first.body.as_of),
  );
  for (const n of delta.body.data.nodes)
    expect(n.result).toEqual(evaluation.nodes[n.node_id]);
  await assertVisible(delta.body.data, delta.body.as_of, "case_1", "case_2");
  await expect(live.getByText(/서버 평가 순번 1 · v1/)).toHaveCount(0);

  const view = withoutReadTime(await signedFixtureRequest(liveUrl));
  expect(delta.body.data).toEqual(view);
  // An ordinary heartbeat updates contact, not the accepted view timestamp.
  await expect
    .poll(async () => {
      const shown = await connection.textContent();
      return frames.some(
        (f) =>
          f.requestId === first.requestId &&
          f.eventName === "heartbeat" &&
          f.body.sequence === 1 &&
          !Object.hasOwn(f.body, "data") &&
          !Object.hasOwn(f.body, "base_sequence") &&
          Date.parse(f.body.as_of) > Date.parse(delta.body.as_of) &&
          shown?.includes(f.body.as_of),
      );
    })
    .toBe(true);
  await assertVisible(view, delta.body.as_of, "case_1", "case_2");

  const historyReply = page.waitForResponse(historyUrl);
  await page.getByRole("button", { name: "이력 조회", exact: true }).click();
  const history = await noStore(await historyReply).json();
  expect(history).toEqual({
    data: [detail.latest, evaluation],
    next_cursor: null,
  });
  const disclosure = page.getByText("실행 이력 (2)", { exact: true });
  await disclosure.click();
  expect(
    JSON.parse(await disclosure.locator("..").locator("pre").innerText()),
  ).toEqual(history.data);
  await assertVisible(view, delta.body.as_of, "case_1", "case_2");
  expect(
    frames.filter((f) => f.eventName !== "heartbeat").map((f) => f.eventName),
  ).toEqual(["workflow.snapshot", "workflow.delta"]);
  expect(streams).toEqual([first.requestId]);
  expect(ended).toEqual([]);
  expect(writes).toEqual([["B", "POST", evaluateUrl]]);
  expect(targeted).toEqual([
    ["B", "GET", liveUrl],
    ["A", "GET", detailUrl],
    ["A", "GET", stream],
    ["B", "POST", evaluateUrl],
    ["B", "GET", liveUrl],
    ["A", "GET", historyUrl],
  ]);
  expect(outside).toEqual([]);
  console.log(JSON.stringify({ evaluation, view, history }));
} finally {
  await browser.close();
}
