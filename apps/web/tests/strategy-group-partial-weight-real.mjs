// Native Group preview at and just below the same saved partial-weight cutoff.
/* global window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { URL } from "node:url";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, record, bodies, policyChecksum } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

const api = origin + "/api/v1/strategy/groups";
const exact = api + "/" + record.data.group_id;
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
  const posts = [],
    offOrigin = [],
    ids = [];
  page.on("request", (r) => {
    if (new URL(r.url()).origin !== origin) offOrigin.push(r.url());
    if (
      r.url().startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(r.method())
    )
      posts.push([r.method(), r.url(), r.postDataJSON()]);
  });
  const [catalog] = await Promise.all([
    page.waitForResponse(
      (r) => r.url() === api && r.request().method() === "GET",
    ),
    page.goto(origin + "/groups"),
  ]);
  expect(catalog.status()).toBe(200);
  expect(await catalog.json()).toEqual({ data: [record], next_cursor: null });

  const group = page.getByRole("button", {
    name: record.data.name + " · v1 4개 종목",
    exact: true,
  });
  await group.click();
  const preview = page
    .getByRole("heading", { name: "합성 그룹 계산", exact: true })
    .locator("..");
  const pin = preview.getByText(
    "계산 대상: " +
      record.data.name +
      " v1 · 편집 중인 미저장 구성은 계산에 반영하지 않습니다.",
    { exact: true },
  );
  const input = preview.getByLabel("합성 그룹 입력 JSON", { exact: true });
  const calculate = preview.getByRole("button", { name: "계산", exact: true });
  const quality = preview.getByText(/^품질:/);
  const breadth = preview.getByLabel("상승·하락·보합 구성", { exact: true });
  const card = (id) => preview.getByText(id, { exact: true }).locator("..");
  const metric = (id) => card(id).locator("strong");
  const assertEditor = async (text) => {
    await expect(group).toBeVisible();
    await expect(pin).toBeVisible();
    await expect(input).toHaveValue(text);
    await expect(preview.getByLabel("부분 집계 허용")).toBeChecked();
    await expect(preview.getByLabel("최소 유효 종목 수")).toHaveValue("3");
    await expect(preview.getByLabel("최소 종목 coverage (%)")).toHaveValue(
      "75",
    );
    await expect(preview.getByLabel("최소 가중치 coverage (%)")).toHaveValue(
      "80",
    );
    await expect(page.getByRole("alert")).toHaveCount(0);
  };

  const [a, b, c] = bodies[0].samples;
  const d = bodies[1].samples[1];
  const observed = [];
  for (const [index, body] of bodies.entries()) {
    const rejected = index === 1;
    const text = JSON.stringify(body);
    await input.fill(text);
    await assertEditor(text);
    await expect(quality).toHaveCount(0);
    await expect(breadth).toHaveCount(0);
    await expect(preview.locator(".strategy-metrics")).toHaveCount(0);
    expect(posts).toHaveLength(index);

    const [response] = await Promise.all([
      page.waitForResponse(
        (r) =>
          r.request().method() === "POST" && r.url() === exact + "/aggregate",
      ),
      calculate.click(),
    ]);
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const id = response.headers()["x-request-id"];
    expect(id).toMatch(/^[0-9a-f]{32}$/);
    ids.push(id);
    expect(response.request().postDataJSON()).toEqual(body);
    observed.push(await response.json());

    await expect(quality).toHaveText(
      rejected
        ? "품질: UNKNOWN · 3/4 · coverage 75% · 가중치 coverage 79.99% · insufficient_coverage"
        : "품질: fixture · 3/4 · coverage 75% · 가중치 coverage 80% · 유효",
    );
    await expect(preview.locator("code")).toHaveText(policyChecksum);
    await expect(metric("GROUP_COVERAGE")).toHaveText("75");
    for (const [key, value] of [
      ["GROUP_AVG_RETURN", "2"],
      ["GROUP_WEIGHTED_RETURN", "1.749875"],
      ["GROUP_UP_PCT", "100"],
      ["GROUP_DOWN_PCT", "0"],
      ["GROUP_FLAT_PCT", "0"],
    ])
      await expect(metric(key)).toHaveText(rejected ? "UNKNOWN" : value);
    if (rejected) await expect(breadth).toHaveCount(0);
    else {
      await expect(breadth).toBeVisible();
      await expect(breadth.getByTitle("UP 100%")).toHaveCSS(
        "flex-basis",
        "100%",
      );
    }
    const omitted = (rejected ? b : d).instrument_id;
    await expect(preview.locator("pre")).toHaveText(
      JSON.stringify({ [omitted]: "missing" }, null, 2),
    );
    await expect(preview.getByText(omitted, { exact: true })).toHaveCount(0);
    for (const [sample, value] of [
      [a, "1%"],
      [rejected ? d : b, "2%"],
      [c, "3%"],
    ]) {
      await expect(metric(sample.instrument_id)).toHaveText(value);
      await expect(card(sample.instrument_id).locator("span")).toHaveText(
        sample.source_event_at,
      );
    }
    await expect(calculate).toBeEnabled();
    await assertEditor(text);
  }

  const readback = await page.evaluate(async (url) => {
    const response = await window.fetch(url, {
      credentials: "same-origin",
      cache: "no-store",
    });
    return [
      response.status,
      response.headers.get("cache-control"),
      await response.json(),
    ];
  }, exact + "?version=1");
  expect(readback).toEqual([200, "no-store", record]);
  expect(new Set(ids).size).toBe(2);
  expect(posts).toEqual(
    bodies.map((body) => ["POST", exact + "/aggregate", body]),
  );
  expect(offOrigin).toEqual([]);
  console.log(JSON.stringify(observed));
} finally {
  await browser.close();
}
