// Local HTTPS real browser; all contract evidence is synthetic.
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
  await page.locator('a.nav-link[href="/indicators"]').click();
  await page.getByRole("button", { name: "전체", exact: true }).click();
  const cards = page.locator("[data-indicator-id]");
  await expect(cards.first()).toBeVisible({ timeout });
  for (let i = 0; i < 10 && (await cards.count()) < 104; i++) {
    const more = page.getByRole("button", { name: "더 보기", exact: true });
    await expect(more).toBeVisible({ timeout });
    const before = await cards.count();
    await more.click();
    await expect.poll(() => cards.count(), { timeout }).toBeGreaterThan(before);
  }
  await expect(cards).toHaveCount(104);
  const ids = [
    "CME_INDEX_EXPIRATION",
    "US_OPTIONS_EXPIRATION",
    "US_SINGLE_STOCK_FUTURE_EXPIRATION",
    "US_WITCHING",
  ];
  for (const id of ids)
    await expect(
      page
        .locator('[data-indicator-id="' + id + '"]')
        .getByRole("link", { name: "전용 패널 조회" }),
    ).toHaveAttribute("href", "/data/expiry");
  await page
    .locator('[data-indicator-id="US_WITCHING"]')
    .getByRole("link", { name: "전용 패널 조회" })
    .click();
  const panel = page.getByRole("region", {
    name: "파생상품 만기 일정",
    exact: true,
  });
  const candidate = panel.getByLabel("조회 후보일");
  await expect(
    panel.getByText("상품별 거래 세션 근거가 없으면 거래일 DTE는 결측입니다.", {
      exact: false,
    }),
  ).toBeVisible();
  for await (const line of input) {
    const { stage, rows, refresh, resync } = JSON.parse(line);
    const [data] = rows;
    if (stage === "EMPTY") await candidate.fill(data.meta.candidate_date);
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
    await expect(candidate).toHaveValue(data.meta.candidate_date, { timeout });
    const show = (value) => String(value ?? "—");
    const projection = data.projection;
    await expect(
      panel.getByText("규칙 기반 예상 만기:", { exact: false }),
    ).toContainText(
      `규칙 기반 예상 만기: ${projection.estimated_date ?? "일정 미확인"} · 달력 DTE: ${show(projection.calendar_days)} · 주식시장 거래일 DTE: ${show(projection.equity_session_days)}`,
      { timeout },
    );
    const tables = panel.locator("table");
    await expect(tables).toHaveCount(data.evidence.length ? 2 : 1, { timeout });
    const sessions = tables.nth(0).locator("tbody tr");
    await expect(sessions).toHaveCount(data.sessions.length);
    for (const [index, row] of data.sessions.entries()) {
      const cells = sessions.nth(index).locator("td");
      await expect(cells.nth(0)).toHaveText(row.session_date ?? "미확정");
      await expect(cells.nth(1)).toHaveText(
        row.event_type + (row.conflicted ? " · 근거 충돌" : ""),
      );
      for (const [family, status] of Object.entries(row.family_status))
        await expect(
          cells.nth(2).getByText(`${family}: ${status}`, { exact: true }),
        ).toBeVisible();
      await expect(cells.nth(3)).toHaveText(show(row.calendar_days_to_session));
      await expect(cells.nth(4)).toHaveText(show(row.trading_days_to_session));
    }
    if (data.evidence.length) {
      const evidence = tables.nth(1).locator("tbody tr");
      await expect(evidence).toHaveCount(data.evidence.length);
      for (const [index, row] of data.evidence.entries()) {
        const c = row.claim;
        const cells = evidence.nth(index).locator("td");
        const expected = [
          c.family,
          c.contract_ref,
          c.nominal_expiry_date,
          c.last_trade_at ?? c.last_trade_date,
          c.processing_at ?? c.processing_date,
          c.settlement_at ?? c.settlement_date,
          row.calendar_days_to_expiry,
        ];
        for (const [i, value] of expected.entries())
          await expect(cells.nth(i)).toHaveText(show(value));
        await expect(cells.nth(7)).toContainText(
          show(row.trading_days_to_expiry),
        );
        if (row.trading_calendar_available_at) {
          await expect(cells.nth(7).locator("[title]")).toHaveAttribute(
            "title",
            row.trading_calendar_evidence_ref,
          );
          await expect(cells.nth(7)).toContainText(
            `세션 검수: ${row.trading_calendar_available_at}`,
          );
        }
        await expect(
          cells.nth(8).getByRole("link", { name: c.source_id, exact: true }),
        ).toHaveAttribute("href", c.source_url);
        await expect(cells.nth(9)).toContainText(
          `${c.status} · ${c.settlement_basis ?? "미확인"}`,
        );
        await expect(cells.nth(9)).toContainText(
          c.family_coverage ? "상품군 전체 근거" : "개별 근거",
        );
        await expect(cells.nth(9)).toContainText(c.evidence_ref);
        await expect(cells.nth(10)).toContainText(`개정 ${row.revision}`);
        await expect(cells.nth(10)).toContainText(
          `최초 확인: ${row.first_seen_at}`,
        );
        await expect(cells.nth(10)).toContainText(
          `검수 공개: ${row.available_at}`,
        );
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
