import { expect, test } from "@playwright/test";
import {
  approvedReportFixture,
  reportFixture,
} from "./friday-research-fixture";

const reportPath = "/api/v1/dashboard/authorized/friday-research-report";

test("existing menu opens a synthetic read-only report; denied refresh or logout never leaves its scores visible", async ({
  page,
}) => {
  let reportStatus = 200,
    loggedIn = true,
    empty = false;
  const reportReads: string[] = [];
  const writes: string[] = [];
  await page.route("**/api/v1/**", (route) => {
    const req = route.request(),
      url = new URL(req.url());
    if (req.method() !== "GET") writes.push(req.method() + " " + url.pathname);
    if (url.pathname === "/api/v1/auth/session")
      return route.fulfill({
        status: loggedIn ? 200 : 401,
        json: loggedIn ? { meta: { authenticated: true } } : {},
      });
    if (url.pathname === reportPath) {
      reportReads.push(req.method() + url.search);
      return route.fulfill({
        status: reportStatus,
        json:
          reportStatus === 200
            ? reportFixture(!empty)
            : { private_ref: "NEVER_PAINT_THIS" },
      });
    }
    if (url.pathname.endsWith("/authorized/snapshot"))
      return route.fulfill({
        json: {
          data: [],
          meta: {
            mode: "market_read",
            schema_version: 1,
            versions: {},
            as_of: "2025-05-05T13:30:00Z",
          },
        },
      });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/settings");
  await expect(page.getByRole("link", { name: "금요일 전략" })).toBeVisible();
  expect(reportReads).toEqual([]);
  await page.getByRole("link", { name: "금요일 전략" }).click();
  await expect(page).toHaveURL(/\/strategies\/friday-close$/);
  const main = page.getByRole("main");
  await expect(
    main.getByRole("heading", { name: "금요일 종가 연구 보고서" }),
  ).toBeVisible();
  await expect(main.getByText(/실제 투자 성과가 아니며/)).toBeVisible();
  await expect(main.getByText("2025-05-05 13:30:00 UTC")).toBeVisible();
  const pooled = main.getByRole("table", { name: "전체 모델 점수" });
  await expect(pooled.getByText("정확한 값: 1/9")).toHaveCount(2);
  await expect(pooled.getByText("정확한 값: 1/1")).toHaveCount(2);
  await main.getByText("구간 1: 채점 1 / 1주").click();
  await expect(
    main.getByRole("table", { name: "구간 1 모델 점수" }),
  ).toBeVisible();
  await expect(
    main.getByRole("button", { name: /주문|매수|매도|실행/ }),
  ).toHaveCount(0);
  await expect(main.getByText("private-request-fixture")).toHaveCount(0);
  reportStatus = 403;
  await main.getByRole("button", { name: "보고서 다시 조회" }).click();
  await expect(main.getByRole("alert")).toContainText("소유자 계정으로만");
  await expect(main.getByRole("table")).toHaveCount(0);
  await expect(main.getByText(/NEVER_PAINT_THIS|DEMO/)).toHaveCount(0);
  reportStatus = 200;
  empty = true;
  await main.getByRole("button", { name: "다시 조회" }).click();
  await expect(pooled.getByText("산출 불가")).toHaveCount(4);
  await main.getByText("전체 표본 상태와 보류 사유").click();
  await expect(
    main.getByRole("list", { name: "전체 평가 시각까지 확인된 사유" }),
  ).toContainText("평가 시각까지 결과 미확정: 1주");
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () =>
        document.documentElement.scrollWidth <=
        document.documentElement.clientWidth,
    ),
  ).toBe(true);
  const beforeLogout = reportReads.length;
  loggedIn = false;
  await page.reload();
  await expect(main.getByRole("status")).toContainText(
    "소유자 계정으로 로그인",
  );
  await expect(main.getByRole("table")).toHaveCount(0);
  expect(reportReads.length).toBe(beforeLogout);
  expect(reportReads.length).toBeGreaterThanOrEqual(3);
  expect(new Set(reportReads)).toEqual(new Set(["GET"]));
  expect(writes).toEqual([]);
});

test("registered and example sources stay distinct on the same Friday page, with no client selectors", async ({
  page,
}) => {
  const approvedPath = reportPath + "/approved";
  let status = 404;
  const requests: {
    method: string;
    query: string;
    body: string | null;
    source: string;
  }[] = [];
  await page.route("**/api/v1/**", (route) => {
    const req = route.request(),
      url = new URL(req.url());
    if (url.pathname === "/api/v1/auth/session")
      return route.fulfill({ json: { meta: { authenticated: true } } });
    if (url.pathname === reportPath || url.pathname === approvedPath) {
      requests.push({
        method: req.method(),
        query: url.search,
        body: req.postData(),
        source: url.pathname,
      });
      if (url.pathname === reportPath)
        return route.fulfill({ json: reportFixture() });
      return route.fulfill({
        status,
        json:
          status === 200
            ? approvedReportFixture()
            : { detail: "NEVER_SHOW_REGISTRY_PATH_OR_PIN" },
      });
    }
    if (url.pathname.endsWith("/authorized/snapshot"))
      return route.fulfill({
        json: {
          data: [],
          meta: {
            mode: "market_read",
            schema_version: 1,
            versions: {},
            as_of: "2024-07-26T19:59:59.999999Z",
          },
        },
      });
    return route.fulfill({ status: 404, json: {} });
  });
  await page.goto("/settings");
  await page.getByRole("link", { name: "금요일 전략" }).click();
  const main = page.getByRole("main");
  const demo = main.getByRole("button", { name: "고정 합성 예시" }),
    approved = main.getByRole("button", { name: "승인된 합성 보고서" });
  await expect(main.getByText("DEMO", { exact: true })).toBeVisible();
  await expect(demo).toHaveAttribute("aria-pressed", "true");
  expect(requests.some((r) => r.source === approvedPath)).toBe(false);
  await approved.focus();
  await page.keyboard.press("Enter");
  await expect(main.getByRole("alert")).toContainText(
    "서버에 승인된 합성 보고서가 설정되어 있지 않습니다.",
  );
  await expect(main.getByRole("table")).toHaveCount(0);
  await expect(approved).toHaveAttribute("aria-pressed", "true");
  status = 200;
  await main.getByRole("button", { name: "다시 조회" }).click();
  await expect(main.getByText("weekly_2026-01", { exact: true })).toBeVisible();
  await expect(main.getByText("fixture-series", { exact: true })).toBeVisible();
  await expect(main.getByText("2024-07-26 19:59:59.999999 UTC")).toBeVisible();
  const pooled = main.getByRole("table", { name: "전체 모델 점수" });
  await expect(pooled.getByText("정확한 값: 11/48")).toBeVisible();
  await expect(pooled.getByText("정확한 값: 5/18")).toBeVisible();
  await expect(
    main.getByRole("heading", { name: "검증 구간별 결과 (2개)" }),
  ).toBeVisible();
  status = 503;
  await main.getByRole("button", { name: "보고서 다시 조회" }).click();
  await expect(main.getByRole("alert")).toContainText(
    "승인된 합성 보고서를 확인할 수 없습니다.",
  );
  await expect(main.getByRole("table")).toHaveCount(0);
  await expect(
    main.getByText(
      /weekly_2026-01|fixture-series|NEVER_SHOW_REGISTRY_PATH_OR_PIN|DEMO/,
    ),
  ).toHaveCount(0);
  await expect(main.getByRole("textbox")).toHaveCount(0);
  await demo.click();
  await expect(main.getByText("DEMO", { exact: true })).toBeVisible();
  await expect(pooled.getByText("정확한 값: 1/9")).toHaveCount(2);
  await expect(page).toHaveURL(/\/strategies\/friday-close$/);
  expect(
    requests.every(
      (r) => r.method === "GET" && r.query === "" && r.body === null,
    ),
  ).toBe(true);
});
