// Observe the ordinary signed selected-Sequence inspector; no edits or app writes.
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, spki, sid, csrf, record, expected } = JSON.parse(
  readFileSync(0, "utf8"),
);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin) || !sid || !csrf)
  throw Error("Signed isolated fixture required");

const api = origin + "/api/v1/strategy/workflows";
const version = record.data.workflow_version;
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
  const workflows = [];
  const writes = [];
  const offOrigin = [];
  page.on("request", (request) => {
    const method = request.method(),
      url = request.url();
    if (!url.startsWith(origin + "/")) offOrigin.push(url);
    if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
      writes.push([method, url]);
    if (
      method === "GET" &&
      (url === api || url.startsWith(api + "?") || url.startsWith(api + "/"))
    )
      workflows.push(url);
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const savedButton = button(record.data.name + " v" + version);
  const pinned = page.getByText(
    "고정 버전 v" + version + " · " + record.approval_hash,
    { exact: true },
  );
  const canvas = page.getByRole("region", {
    name: "Workflow 캔버스",
    exact: true,
  });
  const card = (id) =>
    canvas.locator('.react-flow__node[data-id="' + id + '"]');
  const settingsHeading = page.getByRole("heading", {
    name: "노드 설정",
    exact: true,
  });
  const order = page.getByRole("list", { name: "순차 입력 순서", exact: true });
  const rows = order.getByRole("listitem");
  const exportText = async () => {
    await button("JSON 내보내기").click();
    return page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue();
  };

  async function verifyVisit(opening, visit) {
    const [catalogue] = await Promise.all([
      page.waitForResponse(
        (r) => r.request().method() === "GET" && r.url() === api,
      ),
      opening(),
    ]);
    expect(catalogue.status()).toBe(200);
    expect(catalogue.headers()["cache-control"]).toBe("no-store");
    expect(await catalogue.json()).toEqual({
      data: [record],
      next_cursor: null,
    });
    await expect(pinned).toHaveCount(0);
    await savedButton.click();
    await expect(pinned).toBeVisible();
    const pristine = await exportText();
    expect(JSON.parse(pristine)).toEqual(record.data);
    await expect(order).toHaveCount(0);
    await expect(settingsHeading).toBeVisible();
    await expect(card("a")).toBeVisible();
    await card("a").press("Enter");
    await expect(card("a")).toHaveClass(/\bselected\b/);
    await expect(order).toHaveCount(0);
    await expect(card("sequence")).toBeVisible();
    await card("sequence").press("Enter");
    await expect(card("sequence")).toHaveClass(/\bselected\b/);
    await expect(card("a")).not.toHaveClass(/\bselected\b/);
    await expect(
      page.getByText("추가 설정이 없는 노드입니다.", { exact: true }),
    ).toBeVisible();
    await expect(button("실행 취소")).toBeDisabled();
    expect(writes).toEqual([]);
    expect(offOrigin).toEqual([]);
    console.error(
      "s276: v" +
        version +
        " exact signed catalogue and ordinary Sequence inspector selected, visit " +
        visit,
    );

    await expect(order).toBeVisible();
    await expect(order).toHaveCSS("list-style-type", "decimal");
    await expect(rows).toHaveText(expected.map((id) => id + " · result"));
    await expect(
      page.getByText("설정된 연결 순서입니다. 평가 결과가 아닙니다.", {
        exact: true,
      }),
    ).toBeVisible();
    await expect(order.getByRole("button")).toHaveCount(0);
    await expect(order.getByRole("textbox")).toHaveCount(0);
    expect(await exportText()).toBe(pristine);
    await expect(button("실행 취소")).toBeDisabled();
    await expect(page.getByLabel("실행 ID", { exact: true })).toHaveValue("");
    return rows
      .locator("code")
      .evaluateAll((codes) =>
        codes
          .filter((_, index) => index % 2 === 0)
          .map((code) => code.textContent),
      );
  }

  expect(
    await verifyVisit(
      () => page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" }),
      1,
    ),
  ).toEqual(expected);
  const observed = await verifyVisit(
    () => page.reload({ waitUntil: "domcontentloaded" }),
    2,
  );
  expect(observed).toEqual(expected);
  expect(workflows).toEqual([api, api]);
  expect(writes).toEqual([]);
  expect(offOrigin).toEqual([]);
  console.log(JSON.stringify({ version, visits: 2, order: observed }));
} finally {
  await browser.close();
}
