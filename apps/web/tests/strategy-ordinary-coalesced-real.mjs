// Signed native latest-state semantics with two ordinary intermediate commits.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, reader, writer, detail, snapshot, events } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
expect(snapshot.run_id).toBe("s278-latest-coalescing");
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
  args: [
    "--ignore-certificate-errors-spki-list=" + spki,
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  ],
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
        writes.push([label, r.method(), url, r.postData()]);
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
  const prior = await noStore(
    await other.goto(liveUrl, { waitUntil: "domcontentloaded" }),
  ).json();
  expect(withoutReadTime(prior)).toEqual(snapshot);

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
  const streamId = opened.headers()["x-request-id"];
  expect(streamId).toMatch(/^[0-9a-f]{32}$/);

  async function visible(view, stamp, selected, excluded) {
    await expect(row).toHaveAttribute("aria-current", "true");
    await expect(
      live.getByText(
        new RegExp("서버 평가 순번 " + view.evaluation_seq + " · v1"),
      ),
    ).toBeVisible();
    await expect(switchCard).toContainText(selected);
    for (const port of excluded)
      await expect(switchCard).not.toContainText(port);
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
  await visible(snapshot, first.body.as_of, "case_2", ["case_1"]);
  expect(frames).toEqual([first]);
  expect(writes).toEqual([]);
  expect(ended).toEqual([]);
  console.error("s278: A visible CASE2 from genuine seq0, before B writes");

  async function signedRequest(url, event) {
    const wire = await other.evaluate(
      async ({ url, event, csrf }) => {
        const response = await window.fetch(url, {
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
        return {
          status: response.status,
          cache: response.headers.get("cache-control"),
          id: response.headers.get("x-request-id"),
          body: await response.text(),
        };
      },
      { url, event, csrf: writer[1] },
    );
    expect([wire.status, wire.cache]).toEqual([200, "no-store"]);
    expect(wire.id).toMatch(/^[0-9a-f]{32}$/);
    return wire;
  }

  const responses = [];
  const evaluations = [];
  for (const [index, port] of ["case_1", "default"].entries()) {
    const response = await signedRequest(evaluateUrl, events[index]);
    const evaluation = JSON.parse(response.body);
    expect(evaluation.state).toMatchObject({
      run_id: snapshot.run_id,
      evaluation_seq: index + 2,
      evaluation_at: events[index].evaluation_at,
    });
    expect(evaluation.nodes.switch.selected_port).toBe(port);
    responses.push(response);
    evaluations.push(evaluation);
    // No producer poll has been released; B completed this real reply first.
    expect(frames).toEqual([first]);
  }
  expect([
    evaluations[1].nodes.a.effective,
    evaluations[1].nodes.b.effective,
  ]).toEqual(["FALSE", "FALSE"]);
  console.error(
    "s278: B consumed CASE1 #2 then DEFAULT #3; A still has only seq0",
  );
  const latest = await signedRequest(liveUrl);
  const view = withoutReadTime(JSON.parse(latest.body));
  expect(view.evaluation_seq).toBe(3);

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
      evaluation_seq: 3,
      evaluation_at: events[1].evaluation_at,
    },
  });
  expect(Date.parse(delta.body.as_of)).toBeGreaterThan(
    Date.parse(first.body.as_of),
  );
  expect(delta.body.data).toEqual(view);
  for (const n of view.nodes)
    expect(n.result).toEqual(evaluations[1].nodes[n.node_id]);
  await visible(view, delta.body.as_of, "default", ["case_1", "case_2"]);
  await expect(live.getByText(/서버 평가 순번 [12] · v1/)).toHaveCount(0);

  // A real heartbeat changes contact only, not the accepted view or its timestamp.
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
  await visible(view, delta.body.as_of, "default", ["case_1", "case_2"]);
  console.error(
    "s278: A actual seq1/base0 shows DEFAULT #3; later heartbeat leaves view unchanged",
  );

  const historyReply = page.waitForResponse(historyUrl);
  await page.getByRole("button", { name: "이력 조회", exact: true }).click();
  const history = await noStore(await historyReply).json();
  expect(history).toEqual({
    data: [detail.latest, ...evaluations],
    next_cursor: null,
  });
  const disclosure = page.getByText("실행 이력 (3)", { exact: true });
  await disclosure.click();
  expect(
    JSON.parse(await disclosure.locator("..").locator("pre").innerText()),
  ).toEqual(history.data);
  await visible(view, delta.body.as_of, "default", ["case_1", "case_2"]);
  expect(
    frames.filter((f) => f.eventName !== "heartbeat").map((f) => f.eventName),
  ).toEqual(["workflow.snapshot", "workflow.delta"]);
  expect(
    frames
      .filter((frame) => frame.body.data)
      .map((frame) => frame.body.data.evaluation_seq),
  ).toEqual([1, 3]);
  expect(streams).toEqual([first.requestId]);
  expect(ended).toEqual([]);
  expect(
    writes.map(([label, method, url, wire]) => [
      label,
      method,
      url,
      JSON.parse(wire),
    ]),
  ).toEqual(events.map((event) => ["B", "POST", evaluateUrl, event]));
  expect(targeted).toEqual([
    ["B", "GET", liveUrl],
    ["A", "GET", detailUrl],
    ["A", "GET", stream],
    ["B", "POST", evaluateUrl],
    ["B", "POST", evaluateUrl],
    ["B", "GET", liveUrl],
    ["A", "GET", historyUrl],
  ]);
  expect(outside).toEqual([]);
  console.log(
    JSON.stringify({ streamId, responses, latest, view, history, frames }),
  );
} finally {
  await browser.close();
}
