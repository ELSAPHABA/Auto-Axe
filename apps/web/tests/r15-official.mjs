// Real local HTTPS/Chromium official-ledger acceptance; synthetic upstream.
import console from "node:console";
import process from "node:process";
import { createInterface } from "node:readline";
import { chromium, expect } from "@playwright/test";

const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const { origin, sid, spki } = JSON.parse((await input.next()).value);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("loopback only");
const timeout = 20000;
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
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
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  await cdp.send("Network.enable");
  const events = [];
  cdp.on("Network.eventSourceMessageReceived", (msg) => {
    if (["market.refresh", "resync"].includes(msg.eventName))
      events.push({ name: msg.eventName, ...JSON.parse(msg.data) });
  });
  await page.goto(origin + "/");
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  await expect(connected).toBeVisible({ timeout });
  const panel = page.getByRole("region", {
    name: "경제지표 발표·수정 이력",
    exact: true,
  });
  for await (const line of input) {
    const { stage, rows, resync, refresh } = JSON.parse(line);
    const [{ ids, expected, source }] = rows;
    if (ids?.length) {
      await page.locator('a.nav-link[href="/indicators"]').click();
      await page.getByRole("button", { name: "전체", exact: true }).click();
      const cards = page.locator("[data-indicator-id]");
      await expect(cards.first()).toBeVisible({ timeout });
      for (let i = 0; i < 10 && (await cards.count()) < 104; i++) {
        const more = page.getByRole("button", { name: "더 보기", exact: true });
        await expect(more).toBeVisible({ timeout });
        const before = await cards.count();
        await more.click();
        await expect
          .poll(() => cards.count(), { timeout })
          .toBeGreaterThan(before);
      }
      await expect(cards).toHaveCount(104);
      for (const id of ids)
        await expect(
          page
            .locator('[data-indicator-id="' + id + '"]')
            .getByRole("link", { name: "전용 패널 조회" }),
        ).toHaveAttribute("href", "/data/official-events");
      await page
        .locator('[data-indicator-id="' + ids[0] + '"]')
        .getByRole("link", { name: "전용 패널 조회" })
        .click();
      await expect(
        page.getByRole("heading", { name: "전용 데이터 조회" }),
      ).toBeVisible({ timeout });
    }
    if (refresh)
      await expect
        .poll(
          () =>
            events.some(
              (e) =>
                e.name === "market.refresh" &&
                e.schema_version === 1 &&
                e.mode === "market_read",
            ),
          { timeout },
        )
        .toBe(true);
    if (resync) {
      await expect
        .poll(
          () => events.some((e) => e.name === "resync" && e.reason === resync),
          { timeout },
        )
        .toBe(true);
      await expect(connected).toBeVisible({ timeout });
    }
    if (source !== undefined)
      await panel.getByLabel("공식 공급원").selectOption(source);
    if (!expected.length) {
      await expect(
        panel.getByText(
          "이 계정에 제공 가능한 승인된 공식 관측값이 없습니다.",
          { exact: true },
        ),
      ).toBeVisible({ timeout });
      await expect(panel.locator("table")).toHaveCount(0);
    } else {
      if (expected.some((row) => row.source_id === "bls"))
        await expect(
          panel.getByText(/BLS\.gov cannot vouch for the data or analyses/),
        ).toBeVisible({ timeout });
      await expect(panel.locator("tbody tr")).toHaveCount(expected.length, {
        timeout,
      });
      const groups = new Map();
      for (const row of expected) {
        const title = row.calendar?.title ?? row.event_key;
        const tr = panel
          .locator("tbody tr")
          .filter({ has: page.getByRole("cell").filter({ hasText: title }) });
        await expect(tr).toHaveCount(1);
        const cells = tr.locator("td");
        await expect(cells.nth(1)).toHaveText(
          `${row.actual ?? "—"} ${row.unit}`,
          { timeout },
        );
        await expect(cells.nth(2)).toHaveText(row.forecast ?? "—");
        await expect(cells.nth(3)).toHaveText(String(row.revision));
        await expect(cells.nth(4)).toHaveText(
          row.scheduled_at ??
            (row.calendar?.date_only
              ? row.calendar.date_only + " (시간 미확인)"
              : "—"),
        );
        if (row.period_match) {
          await expect(cells.nth(5)).toContainText(
            "동일 기간 참조 · 실제 발표 시각 아님",
          );
          await expect(cells.nth(5).getByRole("link")).toHaveAttribute(
            "href",
            row.period_match.source_url,
          );
        }
        await expect(cells.nth(6)).toHaveText(row.released_at ?? "—");
        await expect(cells.nth(7)).toHaveText(row.first_seen_at);
        await expect(cells.nth(8)).toHaveText(row.available_at);
        await expect(
          cells.nth(9).getByRole("link", { name: row.source_id, exact: true }),
        ).toHaveAttribute("href", row.source_url);
        if (row.response_sha256) {
          await expect(
            cells.nth(9).locator("[title='" + row.response_sha256 + "']"),
          ).toContainText("수집 권한 버전: " + row.capture_permission_version);
        }
        if (row.rate_kind) {
          const roles = {
            target_lower: "정책 목표 하단",
            target_upper: "정책 목표 상단",
            policy_rate: "정책금리 관측값",
            market_effective_rate: "시장 실효금리",
          };
          await expect(cells.nth(0)).toContainText(roles[row.rate_kind]);
          await expect(cells.nth(0)).toContainText(
            (row.rate_date_role === "decision_date" ? "결정일" : "관측일") +
              ": " +
              row.rate_reference_date,
          );
          await expect(cells.nth(0)).toContainText(
            "발효일: " + (row.rate_effective_date ?? "미확인"),
          );
        }
        if (row.fred_realtime_start && row.fred_realtime_end)
          await expect(cells.nth(9)).toContainText("(발표 시각 아님)");
        const metric =
          row.metric_id ?? (row.rate_kind ? row.event_key.split(":")[0] : null);
        const period = row.reference_period ?? row.rate_reference_date;
        if (metric && period && !row.calendar) {
          const key = [
            row.source_id,
            metric,
            row.unit,
            row.rate_kind ?? "",
          ].join(" · ");
          const group = groups.get(key) ?? [];
          group.push([period, row.actual ?? "—"]);
          groups.set(key, group);
        }
      }
      if (groups.size) {
        const select = panel.getByLabel("경제·정책 지표 그래프");
        await expect(select.locator("option")).toHaveCount(groups.size, {
          timeout,
        });
        for (const [key, values] of groups) {
          await select.selectOption(key);
          await expect(
            panel
              .getByRole("img", { name: "공식 경제·정책 지표 기간별 관측값" })
              .locator("svg"),
          ).toBeVisible({ timeout });
          const sorted = values.sort(([a], [b]) => a.localeCompare(b));
          await expect(
            panel.getByText(
              `${sorted.length}개 기간 · ${sorted.map(([period, value]) => period + ": " + value).join(" / ")}`,
              { exact: true },
            ),
          ).toBeVisible({ timeout });
        }
      }
    }
    events.length = 0;
    console.log(stage);
  }
  await ctx.close();
} finally {
  await browser.close();
  await input.return?.();
}
