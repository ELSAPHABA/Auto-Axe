// A real, withheld Group preview stays scoped to its original synthetic inputs.
/* global window */
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const {
  origin,
  spki,
  sid,
  csrf,
  ready,
  release,
  endpoint,
  record,
  body,
  policyChecksum,
} = JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");

const api = origin + "/api/v1/strategy/groups";
const aggregate = origin + endpoint;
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

  const writes = [],
    arrivals = [];
  const isAggregate = (r) => r.method() === "POST" && r.url() === aggregate;
  page.on("request", (r) => {
    if (
      r.url().startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(r.method())
    )
      writes.push([r.method(), r.url(), r.postData()]);
  });
  page.on("response", (r) => {
    if (isAggregate(r.request())) arrivals.push(r);
  });
  const wire = async (response) => {
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    expect(await response.finished()).toBeNull();
    const id = response.headers()["x-request-id"];
    expect(id).toMatch(/^[0-9a-f]{32}$/);
    return {
      id,
      body: await response.text(),
      request: response.request().postData(),
    };
  };

  const [catalog] = await Promise.all([
    page.waitForResponse(
      (r) => r.url() === api && r.request().method() === "GET",
    ),
    page.goto(origin + "/groups"),
  ]);
  expect(catalog.status()).toBe(200);
  expect(await catalog.json()).toEqual({ data: [record], next_cursor: null });
  const group = page.getByRole("button", {
    name: record.data.name + " · v1 5개 종목",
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
  const metrics = preview.locator(".strategy-metrics");
  const quality = preview.getByText(/^품질:/);
  const breadth = preview.getByLabel("상승·하락·보합 구성", { exact: true });
  const omit = body.samples[0].instrument_id;
  const reduced = { ...body, samples: body.samples.slice(1) };
  const fullText = JSON.stringify(body);
  const editedText = JSON.stringify(reduced);
  const posted = (payload) => ["POST", aggregate, payload];
  const noResult = async () => {
    await expect(metrics).toHaveCount(0);
    await expect(quality).toHaveCount(0);
    await expect(breadth).toHaveCount(0);
    await expect(preview.locator("code, pre")).toHaveCount(0);
    await expect(page.getByRole("alert")).toHaveCount(0);
  };
  const unchangedEditor = async () => {
    await expect(input).toHaveValue(editedText);
    await expect(pin).toBeVisible();
    await expect(group).toBeVisible();
  };
  await expect(pin).toBeVisible();
  await input.fill(fullText);
  expect(writes).toEqual([]);
  await calculate.click();
  await expect(calculate).toBeDisabled();
  await expect.poll(() => existsSync(ready)).toBe(true);
  expect(arrivals).toEqual([]);
  expect(writes).toHaveLength(1);
  expect(JSON.parse(writes[0][2])).toEqual(body);

  await input.fill(editedText);
  await unchangedEditor();
  await noResult();
  await expect(calculate).toBeDisabled();
  expect(arrivals).toEqual([]);
  expect(writes).toHaveLength(1);

  writeFileSync(release, "", { flag: "wx" });
  await expect.poll(() => arrivals.length).toBe(1);
  const stale = await wire(arrivals[0]);
  expect(JSON.parse(stale.body)).toMatchObject({
    quality: "fixture",
    reason: null,
    valid_count: 5,
    total_count: 5,
    coverage: "100",
    weight_coverage: "100",
    group_checksum: record.checksum,
    policy_checksum: policyChecksum,
    metrics: {
      GROUP_AVG_RETURN: "1",
      GROUP_WEIGHTED_RETURN: "1.2",
      GROUP_UP_PCT: "60",
      GROUP_DOWN_PCT: "20",
      GROUP_FLAT_PCT: "20",
    },
  });
  // The normal button only reenables once the awaited action settles.
  await expect(calculate).toBeEnabled();
  await noResult();
  await unchangedEditor();
  expect(writes).toEqual([posted(stale.request)]);

  const readback = await page.evaluate(
    async (url) => {
      const response = await window.fetch(url, {
        credentials: "same-origin",
        cache: "no-store",
      });
      return [
        response.status,
        response.headers.get("cache-control"),
        await response.json(),
      ];
    },
    api + "/" + record.data.group_id + "?version=1",
  );
  expect(readback).toEqual([200, "no-store", record]);
  await noResult();
  await unchangedEditor();
  expect(arrivals).toHaveLength(1);
  expect(writes).toEqual([posted(stale.request)]);

  await calculate.click();
  await expect.poll(() => arrivals.length).toBe(2);
  const fresh = await wire(arrivals[1]);
  expect(JSON.parse(fresh.request)).toEqual(reduced);
  expect(JSON.parse(fresh.body)).toMatchObject({
    quality: "UNKNOWN",
    reason: "strict_coverage",
    valid_count: 4,
    total_count: 5,
    coverage: "80",
    weight_coverage: "60",
    excluded: { [omit]: "missing" },
    group_checksum: record.checksum,
    policy_checksum: policyChecksum,
  });
  await expect(quality).toHaveText(
    "품질: UNKNOWN · 4/5 · coverage 80% · 가중치 coverage 60% · strict_coverage",
  );
  await expect(preview.locator("code")).toHaveText(policyChecksum);
  const metric = (key) =>
    preview.getByText(key, { exact: true }).locator("..").locator("strong");
  await expect(metric("GROUP_COVERAGE")).toHaveText("80");
  for (const key of [
    "GROUP_AVG_RETURN",
    "GROUP_WEIGHTED_RETURN",
    "GROUP_UP_PCT",
    "GROUP_DOWN_PCT",
    "GROUP_FLAT_PCT",
  ])
    await expect(metric(key)).toHaveText("UNKNOWN");
  await expect(preview.locator("pre")).toHaveText(
    JSON.stringify({ [omit]: "missing" }, null, 2),
  );
  await expect(preview.getByText(omit, { exact: true })).toHaveCount(0);
  await expect(breadth).toHaveCount(0);
  await unchangedEditor();
  expect(writes).toEqual([posted(stale.request), posted(fresh.request)]);
  expect(arrivals).toHaveLength(2);
  console.log(JSON.stringify({ readback: readback[2], wire: [stale, fresh] }));
} finally {
  await browser.close();
}
