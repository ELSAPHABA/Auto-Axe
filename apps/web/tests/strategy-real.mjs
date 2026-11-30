// Explicit local HTTPS/PG acceptance helper; credentials arrive only via stdin.
import { readFileSync } from "node:fs";
import console from "node:console";
import { chromium, expect } from "@playwright/test";

const { origin, sid, csrf, spki, committedRun, groupRun, mixedRun } =
  JSON.parse(readFileSync(0, "utf8"));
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
  if (mixedRun) {
    await page.goto(origin + "/workflows");
    await page.getByRole("button", { name: new RegExp(mixedRun) }).click();
    const monitor = page.getByRole("region", {
      name: "확정 혼합 조건 모니터링",
    });
    await monitor
      .getByText(/등록 상태 waiting_clock_poll · 혼합 평가 #1/)
      .waitFor();
    await page
      .getByLabel("실시간 실행 상태")
      .getByText(/SSE 연결/)
      .waitFor();
    await expect(
      page.getByRole("button", { name: "합성 이벤트 예제" }),
    ).toHaveCount(0);
    await monitor
      .getByRole("button", { name: "원본 검증 및 상세 조건 조회" })
      .click();
    await monitor.getByText(/과거 평가 원본 재생/).waitFor();
    await expect(monitor.getByText("UNKNOWN / UNKNOWN").first()).toBeVisible();
    await page.getByRole("button", { name: "Stop", exact: true }).click();
    await monitor.getByText(/등록 상태 stopped/).waitFor();
    console.log("Real browser mixed monitor passed");
  } else if (groupRun) {
    await page.goto(origin + "/workflows");
    await page.getByRole("button", { name: new RegExp(groupRun) }).click();
    const monitor = page.getByRole("region", {
      name: "확정 그룹 조건 모니터링",
    });
    await monitor.getByText(/등록 상태 manual · 그룹 평가 #1/).waitFor();
    await page
      .getByLabel("실시간 실행 상태")
      .getByText(/SSE 연결/)
      .waitFor();
    await expect(
      page.getByRole("button", { name: "합성 이벤트 예제" }),
    ).toHaveCount(0);
    await monitor
      .getByRole("button", { name: "원본 검증 및 상세 조건 조회" })
      .click();
    await monitor.getByText(/과거 평가 원본 재생/).waitFor();
    await expect(monitor.getByText("UNKNOWN / UNKNOWN").first()).toBeVisible();
    await page.getByRole("button", { name: "Stop", exact: true }).click();
    await monitor.getByText(/등록 상태 stopped/).waitFor();
    console.log("Real browser group monitor passed");
  } else if (committedRun) {
    await page.goto(origin + "/workflows");
    await page.getByRole("button", { name: new RegExp(committedRun) }).click();
    const monitor = page.getByRole("region", {
      name: "확정 시장 조건 모니터링",
    });
    await monitor.getByText(/별도 평가 #[12]/).waitFor();
    await monitor.getByText("마지막 확정 평가 기록 (과거)").waitFor();
    await monitor.getByText(/ingress Worker · 최근 poll 확인/).waitFor();
    await monitor.getByText(/clock Worker · 최근 poll 확인/).waitFor();
    await monitor.getByText(/평가 대기 0/).waitFor();
    await expect(
      page.getByRole("button", { name: "합성 이벤트 예제" }),
    ).toHaveCount(0);
    await page
      .getByLabel("실시간 실행 상태")
      .getByText(/SSE 연결/)
      .waitFor();
    await page.getByRole("button", { name: "Stop", exact: true }).click();
    await monitor.getByText(/등록 상태 stopped/).waitFor();
    await monitor.getByText(/clock Worker · 최근 poll 미확인/).waitFor();
    console.log("Real browser committed monitor passed");
  } else {
    await page.goto(origin + "/groups");
    await page.getByLabel("그룹 이름").fill("Browser group");
    await page.getByRole("button", { name: "버전 저장", exact: true }).click();
    await page.getByRole("button", { name: /Browser group.*v1/ }).waitFor();
    await page.getByRole("button", { name: "예제 입력 생성" }).click();
    await page.getByRole("button", { name: "계산", exact: true }).click();
    await page.getByText("GROUP_AVG_RETURN", { exact: true }).waitFor();
    await page.getByText("GROUP_RETURN_SPEED", { exact: true }).waitFor();
    await page.getByLabel("상승·하락·보합 구성").waitFor();
    await page.getByLabel("기준 거래일").fill("2026-11-24");
    await page.getByLabel("비교 거래일").fill("2026-11-25");
    await page
      .getByRole("button", { name: "확정 일봉 조회", exact: true })
      .click();
    await page.getByText(/일봉 품질: UNKNOWN/).waitFor();
    await page.getByText(/unsupported_instrument_mapping/).waitFor();
    const intraday = page.locator("section").filter({
      has: page.getByRole("heading", { name: "시장 원장 장중 그룹 비교" }),
    });
    await intraday
      .getByLabel("장중 기준 시각 (ISO 8601)")
      .fill(new Date(Date.now() - 300000).toISOString());
    await intraday.getByRole("button", { name: "확정 장중 가격 조회" }).click();
    await intraday.getByText(/장중 품질: UNKNOWN/).waitFor();
    await intraday.getByText(/unsupported_instrument_mapping/).waitFor();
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
    const live = page.getByLabel("실시간 실행 상태");
    await live.getByText(/SSE 연결/).waitFor();
    await live.getByText(/서버 평가 순번 0/).waitFor();
    const conditions = live.getByRole("region", { name: "연결 조건식 요약" });
    await expect(conditions.getByText(/충족 0\/1/)).toContainText("미평가 1");
    await page.getByText("시장 스냅샷 및 갱신 요청", { exact: true }).click();
    await page
      .getByRole("button", { name: "읽기 전용 스냅샷", exact: true })
      .click();
    await page.getByText(/스냅샷: queued/).waitFor();
    // Explicit GET polling only; no automatic second request.
    await expect
      .poll(
        async () => {
          await page
            .getByRole("button", { name: "스냅샷 상태 조회", exact: true })
            .click();
          await page.getByText(/스냅샷: (queued|leased|captured)/).waitFor();
          return page.getByText(/스냅샷: captured/).count();
        },
        { timeout: 15000 },
      )
      .toBe(1);
    await page.getByText(/입력 불완전 .*실행 불허/).waitFor();
    await expect(
      page.getByRole("button", { name: "과거 조건 검증", exact: true }),
    ).toBeDisabled();
    await page.getByText("시장 스냅샷 및 갱신 요청", { exact: true }).click();
    await page.getByRole("button", { name: "합성 이벤트 예제" }).click();
    await page.getByRole("button", { name: "평가", exact: true }).click();
    await execution.getByText(/평가 #1/).waitFor();
    await live.getByText(/서버 평가 순번 1/).waitFor();
    await expect(conditions.getByText(/충족 [01]\/1/)).toContainText(
      "미평가 0",
    );
    try {
      await expect(
        page.getByRole("button", { name: "Stop", exact: true }),
      ).toBeEnabled({ timeout: 10000 });
    } catch {
      throw Error(
        "Stop unavailable after evaluation: " +
          (await execution.innerText()).slice(0, 1500),
      );
    }
    await page.getByRole("button", { name: "Stop", exact: true }).click();
    await execution.getByText(/STOPPED/).waitFor();
    await live.getByText(/서버 평가 순번 1.*중단/).waitFor();
    await expect(conditions.getByText(/충족 0\/1/)).toContainText("중단 1");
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
    await live.getByText(/서버 평가 순번 1/).waitFor();
    await page.getByRole("button", { name: "시계 및 실행 상태 조회" }).click();
    await execution.getByText(/실행 .*평가 #1/).waitFor();
    await page.getByRole("button", { name: "Stop", exact: true }).click();
    await execution.getByText(/STOPPED/).waitFor();
    await page.getByRole("link", { name: /활성 Workflow 0개/ }).waitFor();
    await page
      .getByRole("button", { name: "실행 예약 조회", exact: true })
      .click();
    const releases = page.getByRole("button", {
      name: "참조 해제",
      exact: true,
    });
    await releases.first().waitFor();
    for (let remaining = 3; remaining > 0; remaining--) {
      if ((await releases.count()) !== remaining)
        throw Error("unexpected reservation count");
      page.once("dialog", (dialog) => dialog.accept());
      await releases.first().click();
      await expect(releases).toHaveCount(remaining - 1);
    }
    await page.getByLabel("Workflow 이름").fill("Browser workflow revised");
    await page.getByRole("button", { name: "버전 저장", exact: true }).click();
    await page
      .getByRole("button", { name: "Browser workflow revised v2", exact: true })
      .waitFor();
    await page
      .getByRole("button", { name: "참조 및 버전 조회", exact: true })
      .click();
    await page.getByRole("button", { name: "v1 보관", exact: true }).waitFor();
    page.once("dialog", (dialog) => dialog.accept());
    await page.getByRole("button", { name: "v1 보관", exact: true }).click();
    await page.getByText(/v1 · ARCHIVED/).waitFor();
    const legacy = readFileSync(
      "../../tests/fixtures/workflow-v1.json",
      "utf8",
    );
    await page.getByLabel("Workflow JSON 가져오기 / 내보내기").fill(legacy);
    await page.getByText("v1 → v2 신규 초안 변환", { exact: true }).click();
    await page
      .getByLabel("지표 매핑 JSON")
      .fill(
        '[{"indicator_id":"VIX","series_id":"fixture-vix","unit":"index"}]',
      );
    await page
      .getByRole("button", { name: "v1 변환 검토", exact: true })
      .click();
    await page.getByText(/신규 초안 해시 .*미저장/).waitFor();
    await page
      .getByRole("button", { name: "변환 초안 열기", exact: true })
      .click();
    if (await page.getByRole("button", { name: "합성 실행 시작" }).isEnabled())
      throw Error("unsaved migration was runnable");
    if (
      (await page.getByLabel("Workflow 이름").inputValue()) !== "Fixture only"
    )
      throw Error("migration draft not loaded");
    await page
      .getByRole("button", { name: "서버 초안 등록", exact: true })
      .click();
    await page.getByText(/등록 초안 .*r1 · 실행 불허/).waitFor();
    await page.getByRole("button", { name: "초안 열기", exact: true }).click();
    await expect(
      page.getByRole("button", { name: "합성 실행 시작", exact: true }),
    ).toBeDisabled();
    await page
      .getByRole("button", { name: "서버 초안 갱신", exact: true })
      .waitFor();
    page.once("dialog", (dialog) => dialog.accept());
    await page.getByRole("button", { name: "초안 닫기", exact: true }).click();
    await page.getByText("등록된 초안 없음", { exact: true }).waitFor();
    await expect(
      page.getByRole("button", { name: "합성 실행 시작", exact: true }),
    ).toBeDisabled();
    // Persist the condition-only draft. The mapped series is deliberately
    // unavailable: committed sequence must report unknown, not fabricate data.
    await page.getByRole("button", { name: "버전 저장", exact: true }).click();
    await page
      .getByRole("button", { name: "Fixture only v1", exact: true })
      .waitFor();
    await page.getByRole("button", { name: "합성 실행 시작" }).click();
    await execution.getByText(/평가 #0/).waitFor();
    await page.getByText("시장 스냅샷 및 갱신 요청", { exact: true }).click();
    await page
      .getByRole("button", { name: "읽기 전용 스냅샷", exact: true })
      .click();
    await page.getByText(/스냅샷: queued/).waitFor();
    await expect
      .poll(
        async () => {
          await page
            .getByRole("button", { name: "스냅샷 상태 조회", exact: true })
            .click();
          await page.getByText(/스냅샷: (queued|leased|captured)/).waitFor();
          return page.getByText(/스냅샷: captured/).count();
        },
        { timeout: 15000 },
      )
      .toBe(1);
    await page
      .getByRole("button", { name: "상태형 조건 평가 추가", exact: true })
      .click();
    await page.getByText(/상태형 조건 평가 #1/).waitFor();
    await page
      .getByText("입력 불완전 · 자동 갱신 미선택", { exact: true })
      .waitFor();
    await page
      .getByRole("button", { name: "상태형 평가 및 갱신 조회", exact: true })
      .click();
    await page.getByText(/상태형 조건 평가 #1/).waitFor();
    await page.getByText("시장 스냅샷 및 갱신 요청", { exact: true }).click();
    await page.getByRole("button", { name: "Stop", exact: true }).click();
    await execution.getByText(/STOPPED/).waitFor();
    console.log(
      "Real browser HTTPS/BFF/PG group and workflow roundtrip passed",
    );
  }
} finally {
  await browser.close();
}
