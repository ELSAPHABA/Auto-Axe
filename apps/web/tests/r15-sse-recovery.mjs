// Native Chromium/EventSource, real HTTPS API and DB; only selected REST delivery delayed.
/* global fetch */
import console from "node:console";
import { performance } from "node:perf_hooks";
import process from "node:process";
import { createInterface } from "node:readline";
import { URL } from "node:url";
import { chromium, expect } from "@playwright/test";

const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const { origin, sid, spki } = JSON.parse((await input.next()).value);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("loopback only");
const timeout = 20000;
const manual = "EARNINGS_CONSENSUS";
const endpoint = "/api/v1/dashboard/authorized/manual/" + manual;
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.routeWebSocket("**/*", (ws) => ws.close());
  await ctx.addCookies([
    {
      name: "__Host-autoaxe-sid",
      value: sid,
      url: origin,
      secure: true,
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  let target = 2;
  let held;
  let requests = 0;
  const delivered = [];
  const errors = [];
  await ctx.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname !== endpoint) return route.continue();
    const requestNo = ++requests;
    // route.fetch uses the actual backend response, including all status and data.
    const response = await route.fetch({ maxRedirects: 0, timeout: 10000 });
    let revision = null;
    if (response.ok()) {
      const body = await response.json();
      revision = body.data[0]?.revision ?? null;
    }
    if (target !== null && revision === target && !held) {
      let release;
      const gate = new Promise((resolve) => {
        release = resolve;
      });
      held = { revision, requestNo, release };
      await gate;
    }
    try {
      await route.fulfill({ response });
      delivered.push({ requestNo, revision, status: response.status() });
    } catch (error) {
      errors.push({
        requestNo,
        revision,
        message: String(error).slice(0, 150),
      });
    }
  });
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  await cdp.send("Network.enable");
  const events = [];
  cdp.on("Network.eventSourceMessageReceived", (msg) => {
    if (
      [
        "ready",
        "market.invalidate",
        "market.refresh",
        "resync",
        "heartbeat",
      ].includes(msg.eventName)
    ) {
      const payload = JSON.parse(msg.data);
      events.push({ name: msg.eventName, payload, requestId: msg.requestId });
    }
  });
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  const record = page.locator("[data-manual-record]");
  const eps = record
    .locator("dl > div")
    .filter({ has: page.locator("dt").getByText("예상 EPS", { exact: true }) })
    .locator("dd");
  const delta = (id, version) =>
    events.some(
      ({ name, payload }) =>
        name === "market.invalidate" &&
        payload.aggregate_id === id &&
        payload.aggregate_version === version &&
        payload.schema_version === 1 &&
        payload.mode === "market_read" &&
        payload.event_type === "market.observation.recorded" &&
        Object.keys(payload).length === 5,
    );
  const expectRecord = async (revision) => {
    await expect(record).toHaveCount(1, { timeout });
    await expect(
      record.getByText(`개정 ${revision} · 독립 검수 완료`, { exact: true }),
    ).toBeVisible({ timeout });
    await expect(eps).toHaveText(`${revision}.25`, { timeout });
  };
  const snapshot = async (version) => {
    const result = await page.evaluate(async () => {
      const response = await fetch("/api/v1/dashboard/authorized/snapshot", {
        cache: "no-store",
      });
      return { status: response.status, body: await response.json() };
    });
    expect(result.status).toBe(200);
    expect(result.body.meta.versions.VIX).toBe(version);
    expect(result.body.meta.versions[manual]).toBe(version);
  };
  let failedConnection;
  const navigationStarted = performance.now();
  await page.goto(origin + "/");
  await expect(connected).toBeVisible({ timeout });
  await page.locator('a.nav-link[href="/indicators"]').click();
  await page.getByRole("button", { name: /수동 입력/ }).click();
  await page
    .locator(`[data-indicator-id="${manual}"]`)
    .getByRole("link", { name: "전용 패널 조회" })
    .click();
  for await (const line of input) {
    const { stage, invalidations, resync } = JSON.parse(line);
    for (const [id, version] of invalidations)
      await expect
        .poll(() => delta(id, version), { timeout, message: id })
        .toBe(true);
    if (resync)
      await expect
        .poll(
          () =>
            events.some(
              ({ name, payload }) =>
                name === "resync" &&
                payload.reason === resync &&
                Object.keys(payload).length === 1,
            ),
          { timeout },
        )
        .toBe(true);
    if (stage === "BASELINE") {
      await expectRecord(1);
      await snapshot(1);
    } else if (stage === "HOLD" || stage === "HOLD_FAULT") {
      const version = stage === "HOLD" ? 2 : 4;
      await expect.poll(() => held?.revision, { timeout }).toBe(version);
      await expectRecord(version - 1);
      expect(delivered.some((r) => r.requestNo === held.requestNo)).toBe(false);
    } else if (stage === "RELEASE") {
      expect(held.revision).toBe(2);
      // Allow the 100ms coalescer to observe v3 while the real v2 response is held.
      await page.waitForTimeout(250);
      expect(requests).toBe(held.requestNo);
      const old = held;
      target = 4;
      held = undefined;
      old.release();
      // A trailing invalidation must win before the 15s fallback poll.
      await expect(eps).toHaveText("3.25", { timeout: 5000 });
      await expectRecord(3);
      expect(
        delivered.some(
          (r) =>
            r.requestNo === old.requestNo &&
            r.revision === 2 &&
            r.status === 200,
        ),
      ).toBe(true);
      expect(
        delivered.some(
          (r) =>
            r.requestNo > old.requestNo && r.revision === 3 && r.status === 200,
        ),
      ).toBe(true);
      // From before the shell mounts: neither its fallback nor the panel's
      // 15-second interval can explain this update.
      expect(performance.now() - navigationStarted).toBeLessThan(15000);
      await snapshot(3);
    } else if (stage === "FAULT") {
      expect(held.revision).toBe(4);
      failedConnection = events.find(
        ({ name, payload }) =>
          name === "resync" && payload.reason === "authority_unavailable",
      ).requestId;
      await expect(record).toHaveCount(0, { timeout });
      await expect(connected).toHaveCount(0, { timeout });
      const old = held;
      target = null;
      held = undefined;
      old.release();
      await expect
        .poll(
          () =>
            delivered.some((r) => r.requestNo === old.requestNo) ||
            errors.some((r) => r.requestNo === old.requestNo),
          { timeout },
        )
        .toBe(true);
      await page.waitForTimeout(250);
      await expect(record).toHaveCount(0);
      await expect(connected).toHaveCount(0);
      await expect(
        page.getByText("수동 검수 자료 조회 불가", { exact: true }),
      ).toBeVisible({ timeout });
      const status = await page.evaluate(
        async () =>
          (
            await fetch("/api/v1/dashboard/authorized/snapshot", {
              cache: "no-store",
            })
          ).status,
      );
      expect(status).toBe(503);
    } else if (stage === "RECOVER") {
      await expect
        .poll(
          () =>
            events.some(
              ({ name, payload, requestId }) =>
                name === "ready" &&
                requestId !== failedConnection &&
                payload.schema_version === 1 &&
                payload.mode === "market_read",
            ),
          { timeout: 35000 },
        )
        .toBe(true);
      await expect(connected).toBeVisible({ timeout: 35000 });
      await expectRecord(5);
      await snapshot(5);
    } else if (stage === "REVOKE") {
      await expect(record).toHaveCount(0, { timeout });
      await expect(connected).toHaveCount(0, { timeout });
      await expect(
        page.getByText("수동 검수 자료 조회 불가", { exact: true }),
      ).toBeVisible({ timeout });
      const status = await page.evaluate(
        async () =>
          (
            await fetch("/api/v1/dashboard/authorized/snapshot", {
              cache: "no-store",
            })
          ).status,
      );
      expect(status).toBe(401);
    } else throw Error("unknown stage");
    events.length = 0;
    console.log(stage);
  }
  held?.release();
  await ctx.close();
} finally {
  await browser.close();
  await input.return?.();
}
