/* global fetch */
// Real HTTPS/EventSource and rendered catalog. No intercepted response fixtures.
import console from "node:console";
import process from "node:process";
import { createInterface } from "node:readline";
import { chromium, expect } from "@playwright/test";

const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const { origin, sid, other, spki, series, logicalCount, revokedId } =
  JSON.parse((await input.next()).value);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("disposable loopback origin required");
const timeout = 25000;
const base = "/api/v1/dashboard/authorized/";
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});

async function stage(name) {
  console.log(name);
  const next = await input.next();
  if (next.done || next.value !== "continue") throw Error("fixture stopped");
}

async function contextFor(token) {
  const ctx = await browser.newContext({ serviceWorkers: "block" });
  await ctx.route("**/*", (route) =>
    route
      .request()
      .url()
      .startsWith(origin + "/")
      ? route.continue()
      : route.abort(),
  );
  await ctx.routeWebSocket("**/*", (ws) => ws.close());
  if (token)
    await ctx.addCookies([
      {
        name: "__Host-autoaxe-sid",
        value: token,
        url: origin,
        secure: true,
        httpOnly: true,
        sameSite: "Lax",
      },
    ]);
  return ctx;
}

async function get(page, path) {
  return page.evaluate(async (p) => {
    const r = await fetch(p, { cache: "no-store" });
    return { status: r.status, body: await r.json() };
  }, path);
}

try {
  const context = await contextFor(sid);
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  const events = [];
  cdp.on("Network.eventSourceMessageReceived", (message) => {
    if (
      message.eventName !== "market.invalidate" &&
      message.eventName !== "resync"
    )
      return;
    events.push({ name: message.eventName, ...JSON.parse(message.data) });
  });
  await page.goto(origin + "/");
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  await expect(connected).toBeVisible({ timeout });
  await page.getByRole("link", { name: "전체 지표", exact: true }).click();
  const cards = page.locator("[data-indicator-id]");
  const more = page.getByRole("button", { name: "더 보기", exact: true });
  await expect(cards.first()).toBeVisible({ timeout });
  for (let i = 0; i < 10 && (await cards.count()) < logicalCount; i++) {
    // Route changes can briefly expose the previous dashboard's cards while
    // the catalog query is loading; wait for pagination instead of treating
    // a transient absent button as end-of-list.
    await expect(more).toBeVisible({ timeout });
    const before = await cards.count();
    await more.click();
    await expect.poll(() => cards.count(), { timeout }).toBeGreaterThan(before);
  }
  await expect(cards).toHaveCount(logicalCount, { timeout });

  const valueNode = (row) =>
    page.locator('[data-indicator-id="' + row.id + '"] .indicator-value');
  async function snapshot(version, valueKey) {
    const result = await get(page, base + "snapshot");
    expect(result.status).toBe(200);
    for (const row of series) {
      const point = result.body.data.find((p) => p.series_id === row.id);
      expect(point, row.id).toBeDefined();
      expect(point.source_id, row.id).toBe(row.source);
      expect(point.unit, row.id).toBe(row.unit);
      expect(result.body.meta.versions[row.id], row.id).toBe(version);
      expect(point.version, row.id).toBe(version);
      expect(point.value, row.id).toBe(valueKey ? row[valueKey] : null);
      expect(point.quality, row.id).toBe(valueKey ? row.quality : "no_data");
    }
    return result.body.meta.as_of;
  }
  async function displayed(key) {
    for (const row of series) {
      await expect(valueNode(row), row.id).toHaveText(
        key ? row[key] + row.unit : "—데이터 없음",
        { timeout },
      );
      if (key)
        await expect(
          page.locator('[data-indicator-id="' + row.id + '"] .data-status'),
          row.id,
        ).toHaveText("저장 관측 · " + row.quality, { timeout });
    }
  }
  async function deltas(version) {
    await expect
      .poll(
        () =>
          series.filter((row) =>
            events.some(
              (e) =>
                e.name === "market.invalidate" &&
                e.aggregate_id === row.id &&
                e.aggregate_version === version &&
                e.schema_version === 1 &&
                e.mode === "market_read" &&
                e.event_type === "market.observation.recorded",
            ),
          ).length,
        { timeout, message: "all scalar invalidate events v" + version },
      )
      .toBe(series.length);
  }

  await snapshot(0);
  await displayed();
  // A non-owner receives no approved private points; anonymous gets 401.
  for (const token of [undefined, other]) {
    const denied = await contextFor(token);
    const deniedPage = await denied.newPage();
    await deniedPage.goto(origin + "/");
    const result = await get(deniedPage, base + "snapshot");
    expect(result.status).toBe(token ? 200 : 401);
    if (token) expect(result.body.data).toEqual([]);
    for (const id of [series[0].id, revokedId]) {
      expect((await get(deniedPage, base + "market/" + id)).status).toBe(
        token ? 403 : 401,
      );
    }
    await denied.close();
  }
  await stage("EMPTY_AND_DENIED");

  await deltas(1);
  const cutoff = await snapshot(1, "first");
  await displayed("first");
  await stage("FIRST_VISIBLE");

  await deltas(2);
  await snapshot(2, "second");
  await displayed("second");
  // Repeat authority checks after data exists, not merely on empty tables.
  const nonowner = await contextFor(other);
  try {
    const deniedPage = await nonowner.newPage();
    await deniedPage.goto(origin + "/");
    const deniedSnapshot = await get(deniedPage, base + "snapshot");
    expect(deniedSnapshot.status).toBe(200);
    expect(deniedSnapshot.body.data).toEqual([]);
    expect(deniedSnapshot.body.meta.versions).toEqual({});
    const representatives = [
      ...new Map(series.map((row) => [row.source, row])).values(),
    ];
    for (const row of representatives) {
      expect(
        (await get(deniedPage, base + "market/" + encodeURIComponent(row.id)))
          .status,
        row.source,
      ).toBe(403);
    }
  } finally {
    await nonowner.close();
  }
  // Sequential read acceptance, not a concurrency/load benchmark. Keep
  // every assertion and do not retry a failed HTTP response. The prior
  // real DB snapshot cutoff is independent of the client clock.
  for (const row of series) {
    const path = base + "market/" + encodeURIComponent(row.id);
    for (const [suffix, key, revision] of [
      ["?as_of=" + encodeURIComponent(cutoff), "first", 1],
      ["", "second", 2],
    ]) {
      const result = await get(page, path + suffix);
      expect(result.status, row.id + " " + key).toBe(200);
      expect(result.body.meta.series_id, row.id).toBe(row.id);
      expect(result.body.meta.source_id, row.id).toBe(row.source);
      expect(result.body.meta.unit, row.id).toBe(row.unit);
      expect(result.body.data, row.id).toHaveLength(1);
      expect(result.body.data[0].value, row.id).toBe(row[key]);
      expect(result.body.data[0].revision, row.id).toBe(revision);
    }
  }
  await stage("REVISED_AND_PIT");

  await expect
    .poll(
      () =>
        events.some(
          (e) => e.name === "resync" && e.reason === "authorization_changed",
        ),
      { timeout },
    )
    .toBe(true);
  await expect(connected).toBeVisible({ timeout });
  const revoked = series.find((row) => row.id === revokedId);
  await expect(valueNode(revoked)).toHaveText("—데이터 없음", { timeout });
  const remaining = await get(page, base + "snapshot");
  expect(remaining.status).toBe(200);
  expect(remaining.body.meta.versions[revokedId]).toBeUndefined();
  for (const row of series.filter((r) => r.id !== revokedId)) {
    expect(remaining.body.data.find((p) => p.series_id === row.id).value).toBe(
      row.second,
    );
    await expect(valueNode(row), row.id).toHaveText(row.second + row.unit, {
      timeout,
    });
  }
  expect((await get(page, base + "market/" + revokedId)).status).toBe(403);
  await stage("SOURCE_REVOKED");

  await expect
    .poll(
      () =>
        events.some(
          (e) => e.name === "resync" && e.reason === "authority_unavailable",
        ),
      { timeout },
    )
    .toBe(true);
  await expect(connected).toHaveCount(0, { timeout });
  await displayed();
  expect((await get(page, base + "snapshot")).status).toBe(401);
  console.log("SESSION_REVOKED");
} finally {
  await browser.close();
  await input.return?.();
}
