// Real HTTPS browser and native EventSource: no intercepted API responses.
import console from "node:console";
import process from "node:process";
import { createInterface } from "node:readline";
import { chromium, expect } from "@playwright/test";

const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
const { origin, sid, spki } = JSON.parse((await input.next()).value);
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("disposable loopback origin required");
const timeout = 20000;
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
try {
  const context = await browser.newContext({ serviceWorkers: "block" });
  await context.route("**/*", (route) =>
    route
      .request()
      .url()
      .startsWith(origin + "/")
      ? route.continue()
      : route.abort(),
  );
  await context.routeWebSocket("**/*", (ws) => ws.close());
  await context.addCookies([
    {
      name: "__Host-autoaxe-sid",
      value: sid,
      url: origin,
      secure: true,
      httpOnly: true,
      sameSite: "Lax",
    },
  ]);
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send("Network.enable");
  const events = [];
  cdp.on("Network.eventSourceMessageReceived", (message) => {
    if (
      ["market.invalidate", "market.refresh", "resync"].includes(
        message.eventName,
      )
    )
      events.push({ name: message.eventName, ...JSON.parse(message.data) });
  });
  await page.goto(origin + "/");
  const connected = page.getByText("MARKET / CONNECTED", { exact: true });
  await expect(connected).toBeVisible({ timeout });
  for await (const line of input) {
    const { stage, rows, invalidations, resync, refresh } = JSON.parse(line);
    for (const item of invalidations) {
      const [id, version] = typeof item === "string" ? [item, 1] : item;
      await expect
        .poll(
          () =>
            events.some(
              (e) =>
                e.name === "market.invalidate" &&
                e.aggregate_id === id &&
                e.aggregate_version === version &&
                e.schema_version === 1 &&
                e.mode === "market_read" &&
                e.event_type === "market.observation.recorded",
            ),
          { timeout, message: id },
        )
        .toBe(true);
    }
    if (refresh) {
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
    }
    if (resync) {
      await expect
        .poll(
          () => events.some((e) => e.name === "resync" && e.reason === resync),
          { timeout },
        )
        .toBe(true);
      await expect(connected).toBeVisible({ timeout });
    }
    for (const row of rows) {
      const card = page.locator('[data-indicator-id="' + row.id + '"]');
      await expect(card).toHaveCount(1, { timeout });
      if (row.id === "US_FED_RATE_PROBABILITY") {
        await expect(card.locator(".indicator-source")).toHaveText(row.source, {
          timeout,
        });
        if (!row.meetings?.length) {
          await expect(card.locator(".indicator-value")).toHaveText("—", {
            timeout,
          });
          await expect(card.locator("table")).toHaveCount(0);
          await expect(card.locator("select")).toHaveCount(0);
          continue;
        }
        const select = card.getByLabel("FOMC 회의");
        await expect(select.locator("option")).toHaveText(
          row.meetings.map((m) => m.meeting_date),
          { timeout },
        );
        for (const meeting of row.meetings) {
          await select.selectOption(meeting.meeting_date);
          await expect(card.locator(".indicator-value")).toHaveText(
            meeting.hike + "%",
            { timeout },
          );
          await expect(
            card.getByText(
              `인하 ${meeting.cut}% · 동결 ${meeting.hold}% · 인상 ${meeting.hike}%`,
              { exact: true },
            ),
          ).toBeVisible({ timeout });
          await expect(card.locator("tbody tr")).toHaveCount(
            meeting.probabilities.length,
          );
          for (const [index, outcome] of meeting.probabilities.entries()) {
            const cells = card.locator("tbody tr").nth(index).locator("td");
            await expect(cells).toHaveText([
              `${(outcome.lower_bp / 100).toFixed(2)}–${(outcome.upper_bp / 100).toFixed(2)}%`,
              outcome.probability + "%",
            ]);
          }
        }
        await select.selectOption(row.meetings[0].meeting_date);
        await expect(
          card.getByRole("link", { name: "CME FedWatch 원본" }),
        ).toHaveAttribute("href", "https://www.cmegroup.cn/fed-watch/");
        if (row.archiveDay) {
          await expect(card.getByRole("status")).toContainText(
            "제3자 일별 아카이브 · 기준일 " + row.archiveDay,
          );
          await expect(
            card.getByRole("link", { name: "GitHub 아카이브 출처" }),
          ).toHaveAttribute(
            "href",
            "https://github.com/zuowood1234/cme-fedwatch-tracker/blob/main/data/fedwatch_history.csv",
          );
        } else {
          await expect(
            card.getByRole("link", { name: "GitHub 아카이브 출처" }),
          ).toHaveCount(0);
          await expect(
            card.getByText("공급자 발표 시각 아님", { exact: false }),
          ).toBeVisible();
        }
        continue;
      }
      await expect(card.locator(".indicator-value")).toHaveText(
        row.value === null ? "—데이터 없음" : row.value + row.unit,
        { timeout },
      );
      await expect(card.locator(".data-status")).toHaveText(
        row.status ??
          (row.value === null ? "unavailable" : "저장 관측 · " + row.quality),
        { timeout },
      );
      if (row.title)
        await expect(card.locator("h3")).toHaveText(row.title, { timeout });
      if (row.note)
        await expect(card.locator(".indicator-note").first()).toContainText(
          row.note,
          { timeout },
        );
      await expect(
        card.getByRole("link", { name: "원본·시계열 상세" }),
      ).toHaveAttribute("href", "/market/" + (row.series ?? row.id), {
        timeout,
      });
    }
    events.length = 0;
    console.log(stage);
  }
  await context.close();
} finally {
  await browser.close();
  await input.return?.();
}
