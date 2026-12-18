// Signed Chromium -> loopback HTTPS -> disposable PG only. Secrets via stdin.
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, lanes } = JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  const context = await browser.newContext();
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
  const url = origin + "/api/v1/strategy/workflow-migration";
  const mutations = [];
  page.on("request", (request) => {
    if (
      request.url().startsWith(origin + "/api/") &&
      !["GET", "HEAD"].includes(request.method())
    )
      mutations.push([request.method(), request.url()]);
  });
  const response = () =>
    page.waitForResponse(
      (r) => r.url() === url && r.request().method() === "POST",
    );
  const original = async (pending) => {
    const r = await pending;
    expect(r.status()).toBe(200);
    expect(r.headers()["cache-control"]).toBe("no-store");
    expect(await r.finished()).toBeNull();
    return { request: r.request().postDataJSON(), report: await r.json() };
  };
  const button = (name) => page.getByRole("button", { name, exact: true });
  const title = page.getByLabel("Workflow 이름", { exact: true });
  const source = page.getByRole("textbox", {
    name: "Workflow JSON 가져오기 / 내보내기",
    exact: true,
  });
  const mapping = page.getByPlaceholder(
    '[{"indicator_id":"VIX","series_id":"fixture-vix","unit":"index"}]',
    { exact: true },
  );
  const preview = button("v1 변환 검토");
  const apply = button("변환 초안 열기");
  const pin = (lane) =>
    page.getByText("고정 버전 v1 · " + lane.record.approval_hash, {
      exact: true,
    });
  const choose = async (lane) => {
    await button(lane.record.data.name + " v1").click();
    await expect(title).toHaveValue(lane.record.data.name);
    await expect(pin(lane)).toBeVisible();
  };
  const enter = async (lane) => {
    await source.fill(lane.source);
    await mapping.fill(JSON.stringify(lane.mappings));
  };
  const reportText = (report) =>
    page.getByText(
      `원본 ${report.source_workflow_id} v${report.source_version} · ${report.source_approval_hash}`,
      { exact: true },
    );

  await page.goto(origin + "/workflows");
  const [a, b] = lanes;
  await choose(a);
  await page.getByText("v1 → v2 신규 초안 변환", { exact: true }).click();
  await enter(a);

  const cdp = await context.newCDPSession(page);
  let paused;
  const held = new Promise((resolve) =>
    cdp.once("Fetch.requestPaused", (message) => {
      paused = message;
      resolve(message);
    }),
  );
  await cdp.send("Fetch.enable", {
    patterns: [{ urlPattern: url, requestStage: "Response" }],
  });
  const delivered = response();
  const dirty = "S219 dirty B not replaced by A";
  try {
    const [, originalPause] = await Promise.all([preview.click(), held]);
    expect(originalPause.request.url).toBe(url);
    expect(originalPause.request.method).toBe("POST");
    expect(originalPause.responseStatusCode).toBe(200);
    await expect(preview).toBeDisabled();
    await choose(b);
    // Selecting an editor intentionally retains both raw text fields.
    await expect(source).toHaveValue(a.source);
    await expect(mapping).toHaveValue(JSON.stringify(a.mappings));
    await title.fill(dirty);
    await enter(b);
    await expect(apply).toHaveCount(0);
    console.error("migration-preview: genuine A 200 held past dirty B inputs");
  } finally {
    if (paused)
      await cdp.send("Fetch.continueRequest", { requestId: paused.requestId });
    await cdp.send("Fetch.disable");
    await cdp.detach();
  }

  const old = await original(delivered);
  await expect(preview).toBeEnabled();
  await expect(title).toHaveValue(dirty);
  await expect(pin(b)).toBeVisible();
  await expect(source).toHaveValue(b.source);
  await expect(mapping).toHaveValue(JSON.stringify(b.mappings));
  // Observe B before any further edits, exports or preview can mask leakage.
  const lateProjection = {
    old_report: await reportText(old.report).count(),
    available_apply: await apply.count(),
  };
  console.error("migration-preview: collected untouched B projection");

  const [current] = await Promise.all([original(response()), preview.click()]);
  await expect(reportText(current.report)).toBeVisible();
  await expect(reportText(old.report)).toHaveCount(0);
  await expect(
    page.getByText(
      `신규 초안 해시 ${current.report.draft_approval_hash} · 미저장 · 주문 한도 0`,
      { exact: true },
    ),
  ).toBeVisible();
  await expect(apply).toBeEnabled();
  await expect(title).toHaveValue(dirty);
  await expect(pin(b)).toBeVisible();
  expect(mutations).toEqual([
    ["POST", url],
    ["POST", url],
  ]);
  // Do not apply, save or execute any migration result.
  console.log(
    JSON.stringify({
      previews: [old, current],
      late_projection: lateProjection,
    }),
  );
} finally {
  await browser.close();
}
