// Explicit local HTTPS/PG acceptance helper; credentials arrive only via stdin.
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium } from "@playwright/test";

const { origin, sid, csrf, spki } = JSON.parse(readFileSync(0, "utf8"));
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
  // Keep this disposable browser on the local fixture origin.
  await page.route("**/*", (route) =>
    route
      .request()
      .url()
      .startsWith(origin + "/")
      ? route.continue()
      : route.abort(),
  );
  await page.goto(origin + "/groups");
  await page.getByLabel("그룹 이름").fill("Browser group");
  await page.getByRole("button", { name: "버전 저장", exact: true }).click();
  await page.getByRole("button", { name: /Browser group.*v1/ }).waitFor();
  await page.getByRole("button", { name: "예제 입력 생성" }).click();
  await page.getByRole("button", { name: "계산", exact: true }).click();
  await page.getByText("GROUP_AVG_RETURN", { exact: true }).waitFor();
  await page.getByText("GROUP_RETURN_SPEED", { exact: true }).waitFor();
  await page.getByLabel("상승·하락·보합 구성").waitFor();
  await page.goto(origin + "/workflows");
  await page.getByLabel("Workflow 이름").fill("Browser workflow");
  await page.getByRole("button", { name: "버전 저장", exact: true }).click();
  await page
    .getByRole("button", { name: "Browser workflow v1", exact: true })
    .waitFor();
  await page.getByRole("button", { name: "합성 실행 시작" }).click();
  const execution = page.locator("section").filter({
    has: page.getByRole("heading", { name: "DRY_RUN 실행 및 이력" }),
  });
  await execution.getByText(/평가 #0/).waitFor();
  await page.getByRole("button", { name: "합성 이벤트 예제" }).click();
  await page.getByRole("button", { name: "평가", exact: true }).click();
  await execution.getByText(/평가 #1/).waitFor();
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await execution.getByText(/STOPPED/).waitFor();
  await page.getByRole("button", { name: "이력 조회" }).click();
  await page.getByText("실행 이력 (1)").waitFor();
  await page.getByRole("button", { name: "합성 실행 시작" }).click();
  await execution.getByText(/평가 #0/).waitFor();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByRole("button", { name: "시계 Worker 활성화" }).click();
  await page.getByText(/시계: active/).waitFor();
  await page.getByText(/처리 대기\(Worker 동작 미확인\)/).waitFor();
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await page.getByText(/시계: stopped/).waitFor();
  await page.getByRole("button", { name: "합성 실행 시작" }).click();
  await execution.getByText(/평가 #0/).waitFor();
  await page.getByRole("button", { name: "합성 이벤트 예제" }).click();
  await page.getByRole("button", { name: "합성 평가 대기열 등록" }).click();
  await execution.getByText(/대기열 #1.*committed/).waitFor();
  await page.getByRole("button", { name: "시계 및 실행 상태 조회" }).click();
  await execution.getByText(/실행 .*평가 #1/).waitFor();
  await page.getByRole("button", { name: "Stop", exact: true }).click();
  await execution.getByText(/STOPPED/).waitFor();
  await page.getByRole("link", { name: /활성 Workflow 0개/ }).waitFor();
  console.log("Real browser HTTPS/BFF/PG group and workflow roundtrip passed");
} finally {
  await browser.close();
}
