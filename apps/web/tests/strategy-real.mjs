// Explicit local HTTPS/PG acceptance helper; credentials arrive only via stdin.
/* global URL, document, window */
import { readFileSync } from "node:fs";
import console from "node:console";
import { env } from "node:process";
import { chromium, expect } from "@playwright/test";

const {
  origin,
  sid,
  csrf,
  spki,
  committedRun,
  groupRun,
  mixedRun,
  archivedMixed,
  mixedDirectAuditCounts,
  mixedReadyChildAcceptance,
  archivedGroup,
  archivedIngress,
  statefulEditor,
  absoluteExpiryEditor,
  templateAcceptance,
  alignmentAcceptance,
  validationAcceptance,
  workflowImportAcceptance,
  typedWorkflowRoundtripAcceptance,
  manualSaveReplyAcceptance,
  manualHistoryReplyAcceptance,
  workflowCycleRepairAcceptance,
  workflowDraftConflictAcceptance,
  comparisonAcceptance,
  retirementAcceptance,
  childPreviewAcceptance,
  childDragAcceptance,
  childCardAcceptance,
  childNameAcceptance,
  branchEdgeAcceptance,
  nestedBranchAcceptance,
  clipboardShortcutAcceptance,
  retainedLatchAcceptance,
  activeOverviewAcceptance,
  manualEvaluationReplyAcceptance,
  manualRefreshReplyAcceptance,
  manualStopReplyAcceptance,
  manualClockEnrollmentAcceptance,
  manualStartReplyAcceptance,
  inboxReplyAcceptance,
  groupQuantitativeAcceptance,
  groupReweightAcceptance,
  runSessionExpiryAcceptance,
  runReconnectAcceptance,
  intradayRevisionAcceptance,
} = JSON.parse(readFileSync(0, "utf8"));
if (!/^https:\/\/127\.0\.0\.1:\d+$/.test(origin))
  throw Error("fixture origin required");
function previewStage(label) {
  if (absoluteExpiryEditor) console.error("absolute-expiry: " + label);
  if (childPreviewAcceptance) console.error("child-preview: " + label);
  if (childDragAcceptance) console.error("child-drag: " + label);
  if (childCardAcceptance) console.error("child-card: " + label);
  if (childNameAcceptance) console.error("child-name: " + label);
  if (branchEdgeAcceptance) console.error("branch-edges: " + label);
  if (nestedBranchAcceptance) console.error("nested-branch: " + label);
  if (mixedReadyChildAcceptance) console.error("mixed-ready-child: " + label);
  if (retainedLatchAcceptance) console.error("retained-latch: " + label);
  if (activeOverviewAcceptance) console.error("active-overview: " + label);
  if (manualEvaluationReplyAcceptance)
    console.error("manual-evaluation-reply: " + label);
  if (inboxReplyAcceptance) console.error("inbox-reply: " + label);
  if (manualRefreshReplyAcceptance)
    console.error("manual-refresh-reply: " + label);
  if (manualStopReplyAcceptance) console.error("manual-stop-reply: " + label);
  if (manualClockEnrollmentAcceptance)
    console.error("manual-clock-enrollment: " + label);
  if (manualStartReplyAcceptance) console.error("manual-start-reply: " + label);
  if (groupQuantitativeAcceptance)
    console.error("group-quantitative: " + label);
  if (groupReweightAcceptance) console.error("group-reweight: " + label);
  if (runReconnectAcceptance) console.error("run-reconnect: " + label);
  if (runSessionExpiryAcceptance) console.error("run-session-expiry: " + label);
  if (workflowImportAcceptance) console.error("workflow-import: " + label);
  if (typedWorkflowRoundtripAcceptance)
    console.error("typed-workflow-roundtrip: " + label);
  if (manualSaveReplyAcceptance) console.error("manual-save-reply: " + label);
  if (manualHistoryReplyAcceptance)
    console.error("manual-history-reply: " + label);
  if (workflowCycleRepairAcceptance)
    console.error("workflow-cycle-repair: " + label);
  if (workflowDraftConflictAcceptance)
    console.error("workflow-draft-conflict: " + label);
  if (clipboardShortcutAcceptance)
    console.error("clipboard-shortcuts: " + label);
  if (intradayRevisionAcceptance?.revokePermission)
    console.error("committed-intraday-permission: " + label);
  else if (intradayRevisionAcceptance)
    console.error("committed-intraday-revision: " + label);
}
previewStage("starting Chromium");
const browser = await chromium.launch({
  args: ["--ignore-certificate-errors-spki-list=" + spki],
});
previewStage("Chromium launched");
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
  if (intradayRevisionAcceptance) {
    const { record, later, earlier, revised, original, revokePermission } =
      intradayRevisionAcceptance;
    const catalogUrl = origin + "/api/v1/strategy/groups";
    const previewPath =
      catalogUrl +
      "/" +
      encodeURIComponent(record.data.group_id) +
      "/intraday-market-preview";
    const groupReads = [];
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push([request.method(), url]);
      else if (
        url === catalogUrl ||
        url.startsWith(catalogUrl + "/") ||
        url.startsWith(catalogUrl + "?")
      )
        groupReads.push(url);
    });
    const [catalog] = await Promise.all([
      page.waitForResponse(
        (r) => r.url() === catalogUrl && r.request().method() === "GET",
      ),
      page.goto(origin + "/groups"),
    ]);
    expect(catalog.status()).toBe(200);
    expect(await catalog.json()).toEqual({ data: [record], next_cursor: null });
    const saved = page
      .getByRole("heading", { name: "저장된 그룹", exact: true })
      .locator("..");
    await saved.getByRole("button", { name: /Regular prices · v1/ }).click();
    const preview = page
      .getByRole("heading", { name: "시장 원장 장중 그룹 비교", exact: true })
      .locator("..");
    await expect(
      preview.getByText(/저장된 Regular prices v1의 동일 정규장/),
    ).toBeVisible();
    if (!revokePermission) {
      const dirtyWeight = page.getByRole("textbox", {
        name: "가중치 1",
        exact: true,
      });
      await dirtyWeight.fill("99");
      await expect(dirtyWeight).toHaveValue("99");
    }
    const at = preview.getByLabel("장중 기준 시각 (ISO 8601)", { exact: true });
    const apply = preview.getByRole("button", {
      name: "확정 장중 가격 조회",
      exact: true,
    });
    const metric = (key) =>
      preview.getByText(key, { exact: true }).locator("..").locator("strong");
    const url = (reference) =>
      previewPath +
      "?" +
      new globalThis.URLSearchParams({ version: "1", reference_at: reference });
    const nvda = "XNAS:NVDA:equity";
    const qld = "ARCX:QLD:etf";
    async function read(reference) {
      const [response] = await Promise.all([
        page.waitForResponse(
          (r) => r.url() === url(reference) && r.request().method() === "GET",
        ),
        apply.click(),
      ]);
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      const result = await response.json();
      expect(result).toMatchObject({
        group_id: record.data.group_id,
        version: 1,
        group_checksum: record.checksum,
        mode: "committed_intraday_group_preview",
        price_basis: "unadjusted",
        execution_allowed: false,
        reference_at: reference,
        as_of: "2026-11-25T16:00:00Z",
      });
      expect(result.snapshot_hash).toMatch(/^[a-f0-9]{64}$/);
      await expect(
        preview.getByText(
          "기준 " +
            reference +
            " · 조회 " +
            result.as_of +
            " · 해시 " +
            result.snapshot_hash,
          { exact: true },
        ),
      ).toBeVisible();
      return result;
    }
    async function showLegacyPair(id, pair) {
      const card = preview
        .getByText(id + ": " + pair.return_pct + "%", { exact: true })
        .locator("..");
      await expect(
        card.getByText(
          pair.baseline_price + " USD → " + pair.current_price + " USD",
          { exact: true },
        ),
      ).toBeVisible();
      for (const [label, proof] of [
        ["기준", pair.baseline],
        ["현재", pair.current],
      ]) {
        await expect(
          card.getByText(
            label +
              " " +
              proof.source_event_at +
              " · " +
              proof.observation_id +
              " / rev " +
              proof.revision +
              " · 수신 가능 " +
              proof.available_at,
            { exact: true },
          ),
        ).toBeVisible();
      }
    }

    const memberTable = preview.getByRole("table", {
      name: "장중 구성종목별 품질",
      exact: true,
    });
    async function proveMembers(report) {
      // Keep the former assertions in the predecessor RED so it validates
      // the approved wire and still fails specifically on missing row UX.
      if ((await memberTable.count()) === 0) {
        for (const [id, pair] of Object.entries(report.pairs))
          await showLegacyPair(id, pair);
        for (const [id, reason] of Object.entries(report.excluded))
          await expect(
            preview.getByText(id + ": " + reason, { exact: true }),
          ).toBeVisible();
        return false;
      }
      await expect(memberTable).toBeVisible();
      await expect(memberTable.getByRole("columnheader")).toHaveText([
        "종목",
        "설정 가중치",
        "품질",
        "기준가·원본",
        "현재가·원본",
        "수익률",
      ]);
      await expect(memberTable.getByRole("rowheader")).toHaveText(
        record.data.members.map((member) => member.instrument_id),
      );
      for (const member of record.data.members) {
        const id = member.instrument_id;
        const row = memberTable.getByRole("row").filter({
          has: page.getByRole("rowheader", { name: id, exact: true }),
        });
        const cells = row.getByRole("cell");
        await expect(cells).toHaveCount(5);
        await expect(cells.nth(0)).toHaveText(member.weight);
        const pair = report.pairs[id];
        if (!pair) {
          await expect(cells.nth(1)).toHaveText(
            "제외 · " + report.excluded[id],
          );
          for (const index of [2, 3, 4])
            await expect(cells.nth(index)).toHaveText("UNKNOWN");
          await expect(row.locator("time")).toHaveCount(0);
          continue;
        }
        await expect(cells.nth(1)).toHaveText("유효");
        await expect(cells.nth(4)).toHaveText(pair.return_pct + "%");
        for (const [index, side] of [
          [2, "baseline"],
          [3, "current"],
        ]) {
          const cell = cells.nth(index);
          const ref = pair[side];
          const stamps = cell.locator("time");
          await expect(
            cell.getByText(pair[side + "_price"] + " USD", { exact: true }),
          ).toBeVisible();
          await expect(
            cell.getByText(ref.observation_id + " / rev " + ref.revision, {
              exact: true,
            }),
          ).toBeVisible();
          await expect(stamps).toHaveText([
            ref.source_event_at,
            ref.available_at,
          ]);
          await expect(stamps.nth(0)).toHaveAttribute(
            "datetime",
            ref.source_event_at,
          );
          await expect(stamps.nth(1)).toHaveAttribute(
            "datetime",
            ref.available_at,
          );
        }
      }
      return true;
    }

    await at.fill(later);
    expect(groupReads).toEqual([catalogUrl]);
    const full = await read(later);
    expect(full).toMatchObject({
      quality: "committed_regular_prices",
      valid_count: 2,
      total_count: 2,
      weight_coverage: "100",
      metrics: {
        GROUP_AVG_RETURN: "1",
        GROUP_WEIGHTED_RETURN: "2.5",
        GROUP_COVERAGE: "100",
        GROUP_UP_PCT: "50",
        GROUP_DOWN_PCT: "50",
        GROUP_FLAT_PCT: "0",
        GROUP_RETURN_SPEED: null,
        GROUP_RELATIVE_RETURN: null,
      },
    });
    expect(full.excluded).toEqual({});
    expect(full.pairs[nvda]).toMatchObject({
      return_pct: "4",
      current_price: "104",
      baseline_price: "100",
      baseline: {
        observation_id: revised,
        revision: 2,
        source_event_at: "2026-11-25T15:54:58Z",
        available_at: "2026-11-25T15:55:01Z",
      },
    });
    expect(full.pairs[qld]).toMatchObject({
      return_pct: "-2",
      current_price: "49",
      baseline_price: "50",
    });
    await expect(
      preview.getByText(
        "장중 품질: committed_regular_prices · 2/2 · 가중치 충족률 100% · 실행 불허",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(metric("GROUP_AVG_RETURN")).toHaveText("1");
    await expect(metric("GROUP_WEIGHTED_RETURN")).toHaveText("2.5");
    const completeTable = await proveMembers(full);
    previewStage(
      "exact v1 later reference displayed the revised baseline and both stored pairs",
    );

    if (revokePermission) {
      const ackPath = env.AUTOAXE_GROUP_REVOCATION_ACK;
      if (!ackPath) throw Error("fixture grant acknowledgment path required");
      console.error("AUTOAXE_S171_INTRADAY_APPROVED_VISIBLE");
      await expect
        .poll(() => {
          try {
            return readFileSync(ackPath, "utf8");
          } catch (error) {
            if (error?.code === "ENOENT") return null;
            throw error;
          }
        })
        .toBe("revoked\n");
      previewStage(
        "fixture revocation committed and independent reader denied",
      );
      await expect(at).toHaveValue(later);
      expect(groupReads).toEqual([catalogUrl, url(later)]);
      const denied = await read(later);
      expect(denied).toMatchObject({
        quality: "UNKNOWN",
        valid_count: 0,
        total_count: 2,
        weight_coverage: "0",
      });
      expect(denied.pairs).toEqual({});
      expect(denied.excluded).toEqual({
        [nvda]: "source_permission_denied",
        [qld]: "source_permission_denied",
      });
      expect(denied.metrics).toEqual(
        Object.fromEntries(
          Object.keys(full.metrics).map((key) => [
            key,
            key === "GROUP_COVERAGE" ? "0" : null,
          ]),
        ),
      );
      expect(denied.snapshot_hash).not.toBe(full.snapshot_hash);
      await expect(
        preview.getByText(
          "장중 품질: UNKNOWN · 0/2 · 가중치 충족률 0% · 실행 불허",
          { exact: true },
        ),
      ).toBeVisible();
      await expect(metric("GROUP_AVG_RETURN")).toHaveText("UNKNOWN");
      await expect(metric("GROUP_WEIGHTED_RETURN")).toHaveText("UNKNOWN");
      await expect(metric("GROUP_COVERAGE")).toHaveText("0");
      const deniedTable = await proveMembers(denied);
      for (const [id, pair] of Object.entries(full.pairs)) {
        await expect(
          preview.getByText(id + ": " + pair.return_pct + "%", { exact: true }),
        ).toHaveCount(0);
        await expect(
          preview.getByText(
            pair.baseline_price + " USD → " + pair.current_price + " USD",
            { exact: true },
          ),
        ).toHaveCount(0);
        for (const ref of [pair.baseline, pair.current])
          await expect(
            preview.getByText(new RegExp(ref.observation_id)),
          ).toHaveCount(0);
      }
      await expect(
        preview.getByText(new RegExp(full.snapshot_hash)),
      ).toHaveCount(0);
      await expect(at).toHaveValue(later);
      expect(groupReads).toEqual([catalogUrl, url(later), url(later)]);
      expect(writes).toEqual([]);
      previewStage(
        "same owner and reference reread removed both now-denied committed pairs",
      );
      console.log(
        JSON.stringify({
          full,
          denied,
          memberTables: [completeTable, deniedTable],
        }),
      );
    } else {
      await at.fill(earlier);
      await expect(metric("GROUP_AVG_RETURN")).toHaveCount(0);
      await expect(memberTable).toHaveCount(0);
      expect(groupReads).toEqual([catalogUrl, url(later)]);
      const restricted = await read(earlier);
      expect(restricted).toMatchObject({
        quality: "UNKNOWN",
        valid_count: 1,
        total_count: 2,
        weight_coverage: "25",
      });
      expect(restricted.pairs).toEqual({ [qld]: full.pairs[qld] });
      expect(restricted.excluded).toEqual({
        [nvda]: "missing_or_unverified_price_pair",
      });
      expect(restricted.metrics).toEqual(
        Object.fromEntries(
          Object.keys(full.metrics).map((key) => [
            key,
            key === "GROUP_COVERAGE" ? "50" : null,
          ]),
        ),
      );
      expect(restricted.snapshot_hash).not.toBe(full.snapshot_hash);
      await expect(
        preview.getByText(
          "장중 품질: UNKNOWN · 1/2 · 가중치 충족률 25% · 실행 불허",
          { exact: true },
        ),
      ).toBeVisible();
      await expect(metric("GROUP_AVG_RETURN")).toHaveText("UNKNOWN");
      await expect(metric("GROUP_WEIGHTED_RETURN")).toHaveText("UNKNOWN");
      await expect(metric("GROUP_COVERAGE")).toHaveText("50");
      const restrictedTable = await proveMembers(restricted);
      await expect(
        preview.getByText("100 USD → 104 USD", { exact: true }),
      ).toHaveCount(0);
      await expect(preview.getByText(new RegExp(revised))).toHaveCount(0);
      await expect(preview.getByText(new RegExp(original))).toHaveCount(0);
      await expect(
        page.getByRole("textbox", { name: "가중치 1", exact: true }),
      ).toHaveValue("99");
      expect(groupReads).toEqual([catalogUrl, url(later), url(earlier)]);
      expect(writes).toEqual([]);
      previewStage(
        "earlier reference rejected the unseen correction without rev1 fallback",
      );
      console.log(
        JSON.stringify({
          full,
          restricted,
          memberTables: [completeTable, restrictedTable],
        }),
      );
    }
  } else if (runSessionExpiryAcceptance || runReconnectAcceptance) {
    const { saved, runId, proof, fresh, second, switched, modeReadFault } =
      runSessionExpiryAcceptance ?? runReconnectAcceptance;
    const base =
      origin + "/api/v1/strategy/dry-runs/" + encodeURIComponent(runId);
    const streamUrl = base + "/stream";
    const restUrl = base + "/live-view";
    const detailUrl = base + "/detail";
    const peerBase = switched
      ? origin + "/api/v1/strategy/dry-runs/" + encodeURIComponent(switched.id)
      : null;
    const selectedPaths = new Set([detailUrl, streamUrl, restUrl]);
    if (peerBase)
      for (const suffix of ["/detail", "/stream", "/live-view"])
        selectedPaths.add(peerBase + suffix);

    async function openMonitor(targetContext, targetPage) {
      const requests = [];
      const writes = [];
      targetPage.on("request", (r) => {
        if (!r.url().startsWith(origin + "/api/")) return;
        if (r.method() !== "GET") writes.push(r.method());
        else if (selectedPaths.has(r.url())) {
          requests.push(r.url());
          if (modeReadFault && r.url() === restUrl)
            previewStage("native browser requested the exact fallback");
        }
      });
      const cdp = await targetContext.newCDPSession(targetPage);
      const streams = new Set();
      const frames = [];
      const ended = new Map();
      cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
        if (
          request.url === streamUrl ||
          (peerBase && request.url === peerBase + "/stream")
        )
          streams.add(requestId);
      });
      if (modeReadFault)
        cdp.on("Network.responseReceived", ({ response }) => {
          if (response.url === restUrl)
            previewStage("native fallback headers: status " + response.status);
        });
      cdp.on(
        "Network.eventSourceMessageReceived",
        ({ requestId, eventName, data }) => {
          if (!streams.has(requestId)) return;
          const payload = JSON.parse(data);
          frames.push({ requestId, eventName, payload });
          if (eventName === "resync")
            previewStage(
              payload.reason === "authority_unavailable"
                ? "CDP selected Run resync authority_unavailable"
                : "CDP selected Run resync unexpected reason",
            );
        },
      );
      cdp.on("Network.loadingFinished", ({ requestId }) => {
        if (streams.has(requestId)) {
          ended.set(requestId, "finished");
          previewStage("CDP selected Run stream finished");
        }
      });
      cdp.on("Network.loadingFailed", ({ requestId, canceled, errorText }) => {
        if (
          streams.has(requestId) &&
          (canceled || errorText === "net::ERR_ABORTED")
        ) {
          ended.set(requestId, "canceled");
          previewStage("CDP selected Run stream canceled");
        }
      });
      await cdp.send("Network.enable");
      // Pause only the existing A REST response, at headers after its original
      // authenticated handler. Never issue another fetch or construct a body.
      const held = switched
        ? new Promise((resolve) => cdp.once("Fetch.requestPaused", resolve))
        : null;
      if (held)
        await cdp.send("Fetch.enable", {
          patterns: [{ urlPattern: restUrl, requestStage: "Response" }],
        });
      await targetPage.goto(origin + "/workflows", {
        waitUntil: "domcontentloaded",
      });
      const row = targetPage.locator("#run-monitor").getByRole("button", {
        name: saved.data.name + " v1 · " + runId,
        exact: true,
      });
      const [detail, stream] = await Promise.all([
        targetPage.waitForResponse(detailUrl),
        targetPage.waitForResponse(streamUrl),
        row.click(),
      ]);
      expect(detail.status()).toBe(200);
      expect(await detail.json()).toMatchObject({
        definition: saved,
        state: proof.state,
        latest: proof,
      });
      expect(stream.status()).toBe(200);
      expect(stream.headers()["content-type"]).toMatch(/^text\/event-stream\b/);
      expect(stream.headers()["cache-control"]).toBe("no-store");
      const snapshot = () =>
        frames.find((f) => f.eventName === "workflow.snapshot");
      await expect.poll(() => Boolean(snapshot())).toBe(true);
      const accepted = snapshot();
      expect(accepted.payload).toMatchObject({
        schema_version: 1,
        mode: "DRY_RUN",
        sequence: 0,
        data: {
          run_id: runId,
          workflow_id: saved.data.workflow_id,
          workflow_version: 1,
          approval_hash: saved.approval_hash,
          evaluation_seq: 1,
          evaluation_at: proof.state.evaluation_at,
          stopped: false,
          committed_enrolled: false,
        },
      });
      expect(
        accepted.payload.data.nodes.find((n) => n.node_id === "switch").result,
      ).toEqual(proof.nodes.switch);
      const live = targetPage.getByLabel("실시간 실행 상태", { exact: true });
      await expect(live.getByText(/서버 평가 순번 1 · v1/)).toBeVisible();
      await expect(
        live.getByText("switch · switch", { exact: true }),
      ).toBeVisible();
      await expect(
        live.getByText(new RegExp(saved.approval_hash)),
      ).toBeVisible();
      await expect(live.locator("time")).toHaveAttribute(
        "datetime",
        accepted.payload.as_of,
      );
      return {
        live,
        accepted,
        frames,
        ended,
        streams,
        requests,
        writes,
        cdp,
        held,
      };
    }
    // Install the observer before the real first stream can finish.
    const targetFallback = runReconnectAcceptance
      ? page.waitForResponse(restUrl)
      : null;
    const initial = await openMonitor(context, page);
    if (modeReadFault) previewStage("original authorized snapshot visible");
    if (switched) {
      const a = initial.accepted;
      const paused = await initial.held;
      expect(paused.request.url).toBe(restUrl);
      expect(paused.request.method).toBe("GET");
      expect(paused.responseStatusCode).toBe(200);
      await expect.poll(() => initial.ended.has(a.requestId)).toBe(true);
      expect(
        initial.frames
          .filter((f) => f.requestId === a.requestId)
          .map((f) => f.eventName),
      ).toEqual(["workflow.snapshot", "heartbeat", "heartbeat"]);
      const row = (id) =>
        page.locator("#run-monitor").getByRole("button", {
          name: saved.data.name + " v1 · " + id,
          exact: true,
        });
      const [detail, stream] = await Promise.all([
        page.waitForResponse(peerBase + "/detail"),
        page.waitForResponse(peerBase + "/stream"),
        row(switched.id).click(),
      ]);
      expect(detail.status()).toBe(200);
      expect(await detail.json()).toMatchObject({
        definition: saved,
        state: switched.proof.state,
        latest: switched.proof,
      });
      expect(stream.status()).toBe(200);
      expect(stream.headers()["content-type"]).toMatch(/^text\/event-stream\b/);
      const peerSnapshot = () =>
        initial.frames.find(
          (f) =>
            f.eventName === "workflow.snapshot" &&
            f.payload.data.run_id === switched.id,
        );
      await expect.poll(() => Boolean(peerSnapshot())).toBe(true);
      const b = peerSnapshot();
      expect(b.requestId).not.toBe(a.requestId);
      expect(b.payload).toMatchObject({
        schema_version: 1,
        mode: "DRY_RUN",
        sequence: 0,
        data: {
          run_id: switched.id,
          workflow_id: saved.data.workflow_id,
          workflow_version: 1,
          approval_hash: saved.approval_hash,
          evaluation_seq: 2,
          evaluation_at: switched.proof.state.evaluation_at,
          stopped: false,
        },
      });
      expect(b.payload.data.evaluation_at).not.toBe(
        a.payload.data.evaluation_at,
      );
      for (const id of ["switch", "one", "two"])
        expect(
          b.payload.data.nodes.find((n) => n.node_id === id).result,
        ).toEqual(switched.proof.nodes[id]);
      expect(switched.proof.nodes.switch.selected_port).toBe("case_1");
      expect(proof.nodes.switch.selected_port).toBe("case_2");

      async function bVisible() {
        await expect(row(switched.id)).toHaveAttribute("aria-current", "true");
        const selectedSwitch = initial.live
          .getByText("switch · switch", { exact: true })
          .locator("..");
        await expect(selectedSwitch).toContainText("case_1");
        await expect(selectedSwitch).not.toContainText("case_2");
        await expect(row(runId)).not.toHaveAttribute("aria-current", "true");
        await expect(
          initial.live.getByText(/서버 평가 순번 2 · v1/),
        ).toBeVisible();
        await expect(
          initial.live.getByText(/서버 평가 순번 1 · v1/),
        ).toHaveCount(0);
        await expect(
          initial.live.getByText(/SSE 연결 · 서버 확인/),
        ).toBeVisible();
        await expect(initial.live.locator("time")).toHaveAttribute(
          "datetime",
          b.payload.as_of,
        );
      }
      await bVisible();
      previewStage(
        "new selected run snapshot visible; original run response still held",
      );
      await initial.cdp.send("Fetch.continueRequest", {
        requestId: paused.requestId,
      });
      const delivered = await targetFallback;
      expect(delivered.status()).toBe(200);
      expect(delivered.headers()["cache-control"]).toBe("no-store");
      expect(await delivered.finished()).toBeNull();
      const { as_of: oldStamp, ...body } = await delivered.json();
      expect(body).toEqual(a.payload.data);
      expect(Date.parse(oldStamp)).toBeLessThan(Date.parse(b.payload.as_of));
      const afterDelivery = initial.frames.length;
      await bVisible();
      // A later genuine B heartbeat must reach the visible panel after A settled.
      await expect
        .poll(async () => {
          const shown = await initial.live
            .getByText(/SSE 연결 · 서버 확인/)
            .textContent();
          return initial.frames
            .slice(afterDelivery)
            .some(
              (f) =>
                f.requestId === b.requestId &&
                f.eventName === "heartbeat" &&
                f.payload.sequence === 0 &&
                !Object.hasOwn(f.payload, "data") &&
                shown?.includes(f.payload.as_of),
            );
        })
        .toBe(true);
      await bVisible();
      expect(initial.requests).toEqual([
        detailUrl,
        streamUrl,
        restUrl,
        peerBase + "/detail",
        peerBase + "/stream",
      ]);
      expect(initial.streams.size).toBe(2);
      expect(initial.writes).toEqual([]);
      console.log(
        JSON.stringify({
          result: "Late original run fallback did not replace the selected run",
        }),
      );
    } else if (runReconnectAcceptance) {
      const first = initial.accepted;
      const fallback = await targetFallback;
      expect(fallback.headers()["cache-control"]).toBe("no-store");
      let lastSnapshotAt = first.payload.as_of;
      if (modeReadFault) {
        expect(fallback.status()).toBe(503);
        expect(fallback.headers()["x-request-id"]).toMatch(/^[a-f0-9]{32}$/);
        previewStage("native fallback status and no-store confirmed");
        await expect(
          initial.live.getByText("연결 끊김 · 서버 확인 —", { exact: true }),
        ).toBeVisible();
        await expect(initial.live.locator("time")).toHaveCount(0);
        await expect(
          initial.live.getByText(/서버 평가 순번|평가 시각|REST 조회/),
        ).toHaveCount(0);
        await expect(
          initial.live.getByText("switch · switch", { exact: true }),
        ).toHaveCount(0);
        await expect(
          initial.live.getByText(new RegExp(saved.approval_hash)),
        ).toHaveCount(0);
        previewStage(
          "one native authorized 503 seen; unavailable panel holds no previous rows or timestamps",
        );
      } else {
        expect(fallback.status()).toBe(200);
        // Read the same successful REST response the page consumes; no replay/fetch().
        const { as_of: fallbackAt, ...rest } = await fallback.json();
        expect(rest).toEqual(first.payload.data);
        expect(Date.parse(fallbackAt)).toBeGreaterThan(
          Date.parse(lastSnapshotAt),
        );
        lastSnapshotAt = fallbackAt;
        await expect(
          initial.live.getByText(
            "REST 조회 (SSE 미연결) · 서버 확인 " + fallbackAt,
            { exact: true },
          ),
        ).toBeVisible();
        await expect(initial.live.locator("time")).toHaveAttribute(
          "datetime",
          fallbackAt,
        );
        await expect(
          initial.live.getByText(/서버 평가 순번 1 · v1/),
        ).toBeVisible();
      }
      await expect.poll(() => initial.ended.has(first.requestId)).toBe(true);
      expect(
        initial.frames
          .filter((f) => f.requestId === first.requestId)
          .map((f) => f.eventName),
      ).toEqual(["workflow.snapshot", "heartbeat", "heartbeat"]);
      for (const heartbeat of initial.frames.filter(
        (f) => f.requestId === first.requestId && f.eventName === "heartbeat",
      )) {
        expect(heartbeat.payload.sequence).toBe(0);
        expect(Object.hasOwn(heartbeat.payload, "data")).toBe(false);
      }
      if (!modeReadFault)
        previewStage(
          "genuine first stream ended; unchanged owner received REST evaluation one",
        );
      const replacement = () =>
        initial.frames.find(
          (f) =>
            f.requestId !== first.requestId &&
            f.eventName === "workflow.snapshot",
        );
      await expect.poll(() => Boolean(replacement())).toBe(true);
      const reopened = replacement();
      expect(
        initial.frames.find((f) => f.requestId === reopened.requestId),
      ).toEqual(reopened);
      expect(reopened.payload).toMatchObject({
        schema_version: 1,
        mode: "DRY_RUN",
        sequence: 0,
        data: {
          run_id: runId,
          workflow_id: saved.data.workflow_id,
          workflow_version: 1,
          approval_hash: saved.approval_hash,
          evaluation_seq: 2,
          evaluation_at: second.state.evaluation_at,
          stopped: false,
          committed_enrolled: false,
        },
      });
      for (const n of ["one", "two", "switch"]) {
        expect(
          reopened.payload.data.nodes.find((row) => row.node_id === n).result,
        ).toEqual(second.nodes[n]);
      }
      expect(Date.parse(reopened.payload.as_of)).toBeGreaterThan(
        Date.parse(lastSnapshotAt),
      );
      await expect(
        initial.live.getByText(/SSE 연결 · 서버 확인/),
      ).toBeVisible();
      await expect(
        initial.live.getByText(/서버 평가 순번 2 · v1/),
      ).toBeVisible();
      await expect(initial.live.locator("time")).toHaveAttribute(
        "datetime",
        reopened.payload.as_of,
      );
      if (modeReadFault) {
        const actualSwitch = initial.live
          .getByText("switch · switch", { exact: true })
          .locator("..");
        await expect(actualSwitch).toContainText("case_1");
        await expect(actualSwitch).not.toContainText("case_2");
        await expect(
          initial.live.getByText(new RegExp(saved.approval_hash)),
        ).toContainText("평가 시각 " + second.state.evaluation_at);
      }
      expect(initial.frames.some((f) => f.eventName === "resync")).toBe(false);
      expect(initial.requests).toEqual([
        detailUrl,
        streamUrl,
        restUrl,
        streamUrl,
      ]);
      expect(initial.streams.size).toBe(2);
      expect(initial.writes).toEqual([]);
      previewStage(
        "new targeted connection seq zero displayed real evaluation two",
      );
      console.log(
        JSON.stringify({
          result: modeReadFault
            ? "Transient REST failure cleared the monitor before native recovery"
            : "Same-session run reconnected to a new authoritative snapshot",
        }),
      );
    } else {
      const boot = initial.accepted.payload.as_of;
      const originalStream = initial.accepted.requestId;
      await expect
        .poll(async () => {
          const shown = await initial.live
            .getByText(/SSE 연결 · 서버 확인/)
            .textContent();
          return initial.frames.some(
            (f) =>
              f.requestId === originalStream &&
              f.eventName === "heartbeat" &&
              f.payload.mode === "DRY_RUN" &&
              f.payload.sequence === 0 &&
              !Object.hasOwn(f.payload, "data") &&
              Date.parse(f.payload.as_of) > Date.parse(boot) &&
              shown?.includes(f.payload.as_of),
          );
        })
        .toBe(true);
      await expect(initial.live.locator("time")).toHaveAttribute(
        "datetime",
        boot,
      );
      expect(initial.requests).toEqual([detailUrl, streamUrl]);
      previewStage("owner snapshot and later no-payload heartbeat visible");
      const fallback = page.waitForResponse(restUrl);
      console.error("AUTOAXE_S169_INITIAL_VIEW_VERIFIED");

      const denied = await fallback;
      previewStage("native run REST fallback status " + denied.status());
      expect(denied.status()).toBe(401);
      expect(denied.headers()["cache-control"]).toBe("no-store");
      previewStage(
        "native exact denied fallback status and no-store confirmed",
      );
      await expect
        .poll(() =>
          initial.frames.some(
            (f) => f.requestId === originalStream && f.eventName === "resync",
          ),
        )
        .toBe(true);
      const terminal = initial.frames.filter(
        (f) => f.requestId === originalStream && f.eventName === "resync",
      );
      expect(terminal.map((f) => f.payload)).toEqual([
        { reason: "authority_unavailable" },
      ]);
      expect(initial.frames.at(-1)).toEqual(terminal[0]);
      previewStage("exact terminal resync verified, checking native closure");
      await expect.poll(() => initial.ended.has(originalStream)).toBe(true);
      previewStage(
        "native old stream terminal kind " + initial.ended.get(originalStream),
      );
      await expect(
        initial.live.getByText("연결 끊김 · 서버 확인 —", { exact: true }),
      ).toBeVisible();
      await expect(
        initial.live.getByText(
          /서버 평가 순번|상태 스냅샷 수신 기준|평가 시각|switch · switch/,
        ),
      ).toHaveCount(0);
      await expect(
        initial.live.getByText(new RegExp(saved.approval_hash)),
      ).toHaveCount(0);
      await expect(
        initial.live.locator(
          "time, .strategy-metrics, [aria-label='연결 조건식 요약']",
        ),
      ).toHaveCount(0);
      previewStage(
        "real terminal resync closed the old stream and fallback denied",
      );

      previewStage(
        "old monitor proof cleared; opening independent owner context",
      );
      const independent = await browser.newContext();
      await independent.addCookies([
        {
          name: "__Host-autoaxe-sid",
          value: fresh.sid,
          url: origin,
          secure: true,
          httpOnly: true,
        },
        {
          name: "__Host-autoaxe-csrf",
          value: fresh.csrf,
          url: origin,
          secure: true,
        },
      ]);
      const freshPage = await independent.newPage();
      await freshPage.route("**/*", (route) =>
        route
          .request()
          .url()
          .startsWith(origin + "/")
          ? route.continue()
          : route.abort(),
      );
      try {
        const reopened = await openMonitor(independent, freshPage);
        previewStage(
          "fresh owner received exact immutable Run snapshot at connection sequence zero",
        );
        expect(Date.parse(reopened.accepted.payload.as_of)).toBeGreaterThan(
          Date.parse(boot),
        );
        expect(reopened.requests).toEqual([detailUrl, streamUrl]);
        expect(reopened.streams.size).toBe(1);
        expect(reopened.writes).toEqual([]);
        await expect(
          initial.live.getByText("연결 끊김 · 서버 확인 —", { exact: true }),
        ).toBeVisible();
        expect(initial.requests).toEqual([detailUrl, streamUrl, restUrl]);
        expect(initial.streams.size).toBe(1);
        expect(initial.writes).toEqual([]);
        console.log(
          JSON.stringify({
            result:
              "Exact run monitor expired and fresh owner reopened the immutable run",
            oldConnection: initial.ended.get(originalStream),
          }),
        );
      } catch (error) {
        previewStage(
          "fresh-owner assertion or operation failed before cleanup: " +
            (error instanceof Error ? error.name : "unknown"),
        );
        throw error;
      } finally {
        previewStage("closing independent native context");
        await independent.close();
      }
    }
  } else if (groupQuantitativeAcceptance) {
    const { record, body, policyChecksum } = groupQuantitativeAcceptance;
    const strategy = origin + "/api/v1/strategy";
    const groupsUrl = strategy + "/groups";
    const aggregateUrl =
      groupsUrl + "/" + encodeURIComponent(record.data.group_id) + "/aggregate";
    const groupReads = [];
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push([request.method(), url]);
      else if (
        url === groupsUrl ||
        url.startsWith(groupsUrl + "/") ||
        url.startsWith(groupsUrl + "?")
      )
        groupReads.push(url);
    });

    const [catalog] = await Promise.all([
      page.waitForResponse(
        (r) => r.url() === groupsUrl && r.request().method() === "GET",
      ),
      page.goto(origin + "/groups"),
    ]);
    expect(catalog.status()).toBe(200);
    expect(await catalog.json()).toEqual({ data: [record], next_cursor: null });
    const saved = page
      .getByRole("heading", { name: "저장된 그룹", exact: true })
      .locator("..");
    const group = saved.getByRole("button", { name: /Five stocks · v1/ });
    await expect(group).toContainText("5개 종목");
    await group.click();

    const calculation = page
      .getByRole("heading", { name: "합성 그룹 계산", exact: true })
      .locator("..");
    await expect(
      calculation.getByText(/계산 대상: Five stocks v1/),
    ).toBeVisible();
    const input = calculation.getByLabel("합성 그룹 입력 JSON", {
      exact: true,
    });
    const minMembers = calculation.getByLabel("최소 유효 종목 수", {
      exact: true,
    });
    const breadth = calculation.getByLabel("상승·하락·보합 구성", {
      exact: true,
    });
    const calculate = calculation.getByRole("button", {
      name: "계산",
      exact: true,
    });
    const metric = (name) =>
      calculation
        .getByText(name, { exact: true })
        .locator("..")
        .locator("strong");
    const member = (id) =>
      calculation.getByText(id, { exact: true }).locator("..");
    const returns = ["2", "1", "-3", "0", "5"];
    const ids = record.data.members.map((m) => m.instrument_id);
    const refs = Object.fromEntries(
      body.samples.map((s) => [
        s.instrument_id,
        [s.observation_id, s.baseline_id],
      ]),
    );
    const times = Object.fromEntries(
      body.samples.map((s) => [s.instrument_id, s.source_event_at]),
    );

    await input.fill(
      JSON.stringify({ ...body, policy: { ...body.policy, min_count: 1 } }),
    );
    await expect(minMembers).toHaveValue("1");
    await expect(
      calculation.getByLabel("부분 집계 허용", { exact: true }),
    ).not.toBeChecked();
    await expect(
      calculation.getByLabel("최소 종목 coverage (%)", { exact: true }),
    ).toHaveValue("100");
    await expect(
      calculation.getByLabel("최소 가중치 coverage (%)", { exact: true }),
    ).toHaveValue("100");
    await minMembers.fill("5");
    expect(JSON.parse(await input.inputValue())).toEqual(body);
    expect(writes).toEqual([]);

    const submit = async (expected) => {
      const [wire] = await Promise.all([
        page.waitForResponse(
          (r) => r.url() === aggregateUrl && r.request().method() === "POST",
        ),
        calculate.click(),
      ]);
      expect(wire.status()).toBe(200);
      expect(wire.headers()["cache-control"]).toBe("no-store");
      expect(wire.request().postDataJSON()).toEqual(expected);
      const result = await wire.json();
      expect(result).toMatchObject({
        group_id: record.data.group_id,
        version: 1,
        group_checksum: record.checksum,
        policy_checksum: policyChecksum,
        policy: body.policy,
      });
      await expect(calculation.locator("code")).toHaveText(policyChecksum);
      return result;
    };
    const full = await submit(body);
    const metrics = {
      GROUP_AVG_RETURN: "1",
      GROUP_WEIGHTED_RETURN: "1.2",
      GROUP_MEDIAN_RETURN: "1",
      GROUP_UP_PCT: "60",
      GROUP_DOWN_PCT: "20",
      GROUP_FLAT_PCT: "20",
      GROUP_COVERAGE: "100",
    };
    expect(full).toMatchObject({
      quality: "fixture",
      reason: null,
      valid_count: 5,
      total_count: 5,
      coverage: "100",
      weight_coverage: "100",
      excluded: {},
      input_refs: refs,
      metrics,
      returns: Object.fromEntries(ids.map((id, i) => [id, returns[i]])),
      source_times: times,
    });
    await expect(
      calculation.getByText(
        "품질: fixture · 5/5 · coverage 100% · 가중치 coverage 100% · 유효",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(
      calculation.getByText("상승 60% · 하락 20% · 보합 20%", { exact: true }),
    ).toBeVisible();
    await expect(
      calculation.getByText(
        "평가 시각 " +
          body.policy.as_of +
          " · 기준 " +
          body.policy.reference_at,
        { exact: true },
      ),
    ).toBeVisible();
    for (const [key, value] of Object.entries(metrics))
      await expect(metric(key)).toHaveText(value);
    for (const [side, percent] of [
      ["UP", "60"],
      ["DOWN", "20"],
      ["FLAT", "20"],
    ]) {
      const bar = breadth.getByTitle(side + " " + percent + "%", {
        exact: true,
      });
      await expect(bar).toHaveCSS("flex-basis", percent + "%");
    }
    for (const [i, id] of ids.entries()) {
      await expect(member(id).locator("strong")).toHaveText(returns[i] + "%");
      await expect(member(id).locator("span")).toHaveText(times[id]);
    }
    expect(times[ids[0]]).not.toBe(body.policy.as_of);
    previewStage(
      "exact v1 full coverage, equal and weighted calculations, and source stamps visible",
    );

    const [missing, ...retained] = ids;
    const reduced = {
      ...body,
      samples: body.samples.filter((s) => s.instrument_id !== missing),
    };
    await input.fill(JSON.stringify(reduced));
    await expect(metric("GROUP_AVG_RETURN")).toHaveCount(0);
    await expect(breadth).toHaveCount(0);
    expect(writes).toEqual([["POST", aggregateUrl]]);
    const strict = await submit(reduced);
    expect(strict).toMatchObject({
      quality: "UNKNOWN",
      reason: "strict_coverage",
      valid_count: 4,
      total_count: 5,
      coverage: "80",
      weight_coverage: "60",
    });
    expect(strict.excluded).toEqual({ [missing]: "missing" });
    expect(strict.returns).toEqual(
      Object.fromEntries(retained.map((id, i) => [id, returns[i + 1]])),
    );
    expect(strict.input_refs).toEqual(
      Object.fromEntries(retained.map((id) => [id, refs[id]])),
    );
    expect(strict.source_times).toEqual(
      Object.fromEntries(retained.map((id) => [id, times[id]])),
    );
    expect(strict.metrics).toEqual(
      Object.fromEntries(
        Object.keys(full.metrics).map((key) => [
          key,
          key === "GROUP_COVERAGE" ? "80" : null,
        ]),
      ),
    );
    await expect(
      calculation.getByText(
        "품질: UNKNOWN · 4/5 · coverage 80% · 가중치 coverage 60% · strict_coverage",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(
      calculation.getByText("상승 UNKNOWN% · 하락 UNKNOWN% · 보합 UNKNOWN%", {
        exact: true,
      }),
    ).toBeVisible();
    await expect(
      calculation.getByText("상승 60% · 하락 20% · 보합 20%", { exact: true }),
    ).toHaveCount(0);
    await expect(breadth).toHaveCount(0);
    await expect(member(missing)).toHaveCount(0);
    for (const key of Object.keys(metrics))
      await expect(metric(key)).toHaveText(
        key === "GROUP_COVERAGE" ? "80" : "UNKNOWN",
      );
    for (const [i, id] of retained.entries()) {
      await expect(member(id).locator("strong")).toHaveText(
        returns[i + 1] + "%",
      );
      await expect(member(id).locator("span")).toHaveText(times[id]);
    }
    expect(JSON.parse(await calculation.locator("pre").textContent())).toEqual({
      [missing]: "missing",
    });
    expect(groupReads).toEqual([groupsUrl]);
    expect(writes).toEqual([
      ["POST", aggregateUrl],
      ["POST", aggregateUrl],
    ]);
    previewStage(
      "strict 4/5 suppresses aggregate figures and keeps four valid audit rows",
    );
    console.log(JSON.stringify({ full, strict }));
  } else if (groupReweightAcceptance) {
    const { oldRecord, newRecord, body, policyChecksum } =
      groupReweightAcceptance;
    const groupsUrl = origin + "/api/v1/strategy/groups";
    const groupUrl =
      groupsUrl + "/" + encodeURIComponent(oldRecord.data.group_id);
    const aggregateUrl = groupUrl + "/aggregate";
    const methods = [];
    page.on("request", (r) => {
      if (r.url().startsWith(origin + "/api/") && r.method() !== "GET")
        methods.push([r.method(), r.url()]);
    });
    const response = (method, url) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === method,
      );
    const catalog = (data) => ({ data: [data], next_cursor: null });
    const [originalCatalog] = await Promise.all([
      response("GET", groupsUrl),
      page.goto(origin + "/groups"),
    ]);
    expect(originalCatalog.status()).toBe(200);
    expect(await originalCatalog.json()).toEqual(catalog(oldRecord));
    const listing = page
      .getByRole("heading", { name: "저장된 그룹", exact: true })
      .locator("..");
    const item = (record) =>
      listing.getByRole("button", {
        name: new RegExp("^" + record.data.name + " · v" + record.data.version),
      });
    const editor = page
      .getByRole("heading", { name: /구성 편집/ })
      .locator("..");
    const member = (i) => editor.getByLabel("종목 ID " + i, { exact: true });
    const weight = (i) => editor.getByLabel("가중치 " + i, { exact: true });
    const [a, b] = oldRecord.data.members.map((m) => m.instrument_id);
    const saved = editor.getByRole("button", {
      name: "버전 저장",
      exact: true,
    });
    async function roster(first, second, firstWeight, secondWeight) {
      await expect(member(1)).toHaveValue(first);
      await expect(member(2)).toHaveValue(second);
      await expect(weight(1)).toHaveValue(firstWeight);
      await expect(weight(2)).toHaveValue(secondWeight);
    }
    await item(oldRecord).click();
    await roster(a, b, "3", "1");
    await editor
      .getByRole("button", { name: "종목 위로 이동 2", exact: true })
      .click();
    await roster(b, a, "1", "3");
    await weight(1).fill("3");
    await weight(2).fill("1");
    await roster(b, a, "3", "1");
    expect(methods).toEqual([]);
    previewStage(
      "whole member reorder and edited weights remain only in local draft",
    );

    const calculation = page
      .getByRole("heading", { name: "합성 그룹 계산", exact: true })
      .locator("..");
    const input = calculation.getByLabel("합성 그룹 입력 JSON", {
      exact: true,
    });
    const calculate = calculation.getByRole("button", {
      name: "계산",
      exact: true,
    });
    const metric = (name) =>
      calculation
        .getByText(name, { exact: true })
        .locator("..")
        .locator("strong");
    async function preview(record, expected) {
      await expect(
        calculation.getByText(
          "계산 대상: " + record.data.name + " v" + record.data.version,
          { exact: false },
        ),
      ).toBeVisible();
      const raw = { ...body, version: record.data.version };
      await input.fill(JSON.stringify(raw));
      const [actual] = await Promise.all([
        response("POST", aggregateUrl),
        calculate.click(),
      ]);
      expect(actual.status()).toBe(200);
      expect(actual.headers()["cache-control"]).toBe("no-store");
      expect(actual.request().postDataJSON()).toEqual(raw);
      const shaped = await actual.json();
      const refs = Object.fromEntries(
        body.samples.map((s) => [
          s.instrument_id,
          [s.observation_id, s.baseline_id],
        ]),
      );
      const times = Object.fromEntries(
        body.samples.map((s) => [s.instrument_id, s.source_event_at]),
      );
      expect(shaped).toMatchObject({
        group_id: record.data.group_id,
        version: record.data.version,
        group_checksum: record.checksum,
        policy_checksum: policyChecksum,
        policy: body.policy,
        quality: "fixture",
        reason: null,
        valid_count: 2,
        total_count: 2,
        coverage: "100",
        weight_coverage: "100",
        excluded: {},
        metrics: { GROUP_AVG_RETURN: "0", GROUP_WEIGHTED_RETURN: expected },
        returns: { [a]: "2", [b]: "-2" },
        input_refs: refs,
        source_times: times,
      });
      await expect(metric("GROUP_AVG_RETURN")).toHaveText("0");
      await expect(metric("GROUP_WEIGHTED_RETURN")).toHaveText(expected);
      for (const [id, value] of [
        [a, "2"],
        [b, "-2"],
      ]) {
        const row = calculation.getByText(id, { exact: true }).locator("..");
        await expect(row.locator("strong")).toHaveText(value + "%");
        await expect(row.locator("span")).toHaveText(times[id]);
      }
      await expect(calculation.locator("code")).toHaveText(policyChecksum);
      return shaped;
    }

    const first = await preview(oldRecord, "1");
    await roster(b, a, "3", "1");
    const [savedReply, refreshed] = await Promise.all([
      response("PUT", groupUrl),
      response("GET", groupsUrl + "?search=&after="),
      saved.click(),
    ]);
    expect(savedReply.status()).toBe(200);
    expect(savedReply.request().postDataJSON()).toEqual({
      expected_version: 1,
      definition: newRecord.data,
    });
    const stored = await savedReply.json();
    expect(stored).toEqual(newRecord);
    expect(refreshed.status()).toBe(200);
    expect(await refreshed.json()).toEqual(catalog(newRecord));
    await expect(item(newRecord)).toBeVisible();
    await expect(saved).toBeEnabled();
    await expect(metric("GROUP_WEIGHTED_RETURN")).toHaveCount(0);
    previewStage("one real v2 save and legitimate catalogue refresh settled");

    const [reloaded] = await Promise.all([
      response("GET", groupsUrl),
      page.reload(),
    ]);
    expect(reloaded.status()).toBe(200);
    expect(await reloaded.json()).toEqual(catalog(newRecord));
    await item(newRecord).click();
    await expect(
      editor.getByRole("heading", { name: "구성 편집 (v2 기반)", exact: true }),
    ).toBeVisible();
    await roster(b, a, "3", "1");
    const historical = await page.evaluate(async (url) => {
      const reply = await window.fetch(url, { cache: "no-store" });
      return { status: reply.status, body: await reply.json() };
    }, groupUrl + "?version=1");
    expect(historical).toEqual({ status: 200, body: oldRecord });
    const second = await preview(newRecord, "-1");
    expect(methods).toEqual([
      ["POST", aggregateUrl],
      ["PUT", groupUrl],
      ["POST", aggregateUrl],
    ]);
    previewStage(
      "fresh v2 roster and inverted weighted metric; same raw inputs and original v1 read",
    );
    console.log(
      JSON.stringify({
        historical: historical.body,
        saved: stored,
        first,
        second,
      }),
    );
  } else if (manualEvaluationReplyAcceptance) {
    const { pinned, other } = manualEvaluationReplyAcceptance;
    const base = origin + "/api/v1/strategy/dry-runs";
    const writes = [];
    const clockReads = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push([request.method(), url]);
      else if (url.startsWith(base + "/") && url.endsWith("/clock"))
        clockReads.push(url);
    });
    await page.goto(origin + "/workflows");
    const savedItem = (record) =>
      page.getByRole("button", { name: record.data.name + " v1", exact: true });
    const execution = page
      .getByRole("heading", { name: "DRY_RUN 실행 및 이력", exact: true })
      .locator("..");
    const start = execution.getByRole("button", {
      name: "합성 실행 시작",
      exact: true,
    });
    const search = page.getByRole("button", { name: "검색", exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const runInput = execution.getByLabel("실행 ID", { exact: true });
    const evaluate = execution.getByRole("button", {
      name: "평가",
      exact: true,
    });
    const evaluation = execution.getByLabel("합성 평가 입력 JSON", {
      exact: true,
    });
    const history = (count) =>
      execution.getByText("실행 이력 (" + count + ")", { exact: true });
    const monitor = execution.getByLabel("실시간 실행 상태", { exact: true });
    const exportDraft = async () => {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(
        await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    };
    const post = (url) =>
      page.waitForResponse(
        (response) =>
          response.url() === url && response.request().method() === "POST",
      );
    await savedItem(pinned).click();
    const [started] = await Promise.all([post(base), start.click()]);
    expect(started.status()).toBe(200);
    const initial = await started.json();
    const runId = initial.run_id;
    expect(initial).toMatchObject({ evaluation_seq: 0, stopped: false });
    expect(started.request().postDataJSON()).toEqual({
      run_id: runId,
      workflow_id: pinned.data.workflow_id,
      workflow_version: 1,
      approval_hash: pinned.approval_hash,
    });
    const runUrl = base + "/" + encodeURIComponent(runId);
    const evalUrl = runUrl + "/evaluate";
    const clockUrl = runUrl + "/clock";
    const detailUrl = runUrl + "/detail";
    const header = (ordinal) =>
      execution.getByText(
        "실행 " +
          runId +
          " · MANUAL FIXTURE · 평가 #" +
          ordinal +
          " · 의도 0개 · 주기 0",
        { exact: true },
      );
    const event = (index, value) => {
      const t = new Date(
        Date.parse("2026-11-27T15:00:00Z") + (index - 1) * 1000,
      ).toISOString();
      return {
        event_id: "s165-evaluation-" + index,
        evaluation_at: t,
        observations: [
          {
            series_id: "signal",
            observation_id: "s165-observation-" + index,
            unit: "index",
            value,
            source_event_at: t,
            available_at: t,
            quality: "fixture",
          },
        ],
        groups: [],
        refresh: null,
      };
    };
    const prove = async (response, ordinal, truth) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      const body = await response.json();
      expect(body.state).toMatchObject({
        run_id: runId,
        evaluation_seq: ordinal,
        stopped: false,
        emitted: [],
      });
      expect(body).toMatchObject({
        nodes: {
          c: { raw: truth, effective: truth },
          out: { effective: truth },
        },
        new_intents: [],
        refresh_requests: [],
        source_quality_ok: true,
      });
      return body;
    };
    const proveDetail = async (response, expected) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      expect(await response.json()).toMatchObject({
        definition: pinned,
        state: expected.state,
        latest: expected,
        clock: { status: "manual" },
        committed_enrolled: false,
      });
    };
    await expect(header(0)).toBeVisible();
    const original = event(1, "11");
    const fetched = Promise.withResolvers();
    const release = Promise.withResolvers();
    await page.route(
      evalUrl,
      async (route) => {
        try {
          expect(route.request().method()).toBe("POST");
          expect(route.request().postDataJSON()).toEqual(original);
          const upstream = await route.fetch({ maxRedirects: 0 });
          fetched.resolve(upstream);
          await release.promise;
          await route.fulfill({ response: upstream });
        } catch (error) {
          fetched.reject(error);
          throw error;
        }
      },
      { times: 1 },
    );
    let first;
    let dirty;
    let delivered;
    try {
      await evaluation.fill(JSON.stringify(original));
      const [, upstream] = await Promise.all([
        evaluate.click(),
        fetched.promise,
      ]);
      first = await prove(upstream, 1, "TRUE");
      // A separate authenticated HTTP read opens its own App and Mode
      // connections while the browser is still waiting for its original POST.
      await proveDetail(
        await context.request.get(detailUrl, { maxRedirects: 0 }),
        first,
      );
      await expect(header(0)).toBeVisible();
      await expect(history(1)).toHaveCount(0);
      await expect(search).toBeDisabled();
      expect(clockReads).toEqual([]);
      previewStage(
        "original POST committed once on the fresh reader while delivery was held",
      );
      await savedItem(other).click();
      const dirtyTitle = "Local B remains selected after delayed A evaluation";
      await name.fill(dirtyTitle);
      dirty = await exportDraft();
      expect(dirty).toEqual({ ...other.data, name: dirtyTitle });
      await expect(runInput).toHaveValue("");
      await expect(header(1)).toHaveCount(0);
      await expect(monitor).toHaveCount(0);
      delivered = post(evalUrl);
    } finally {
      release.resolve();
    }
    expect(await prove(await delivered, 1, "TRUE")).toEqual(first);
    await expect(search).toBeEnabled();
    expect(await exportDraft()).toEqual(dirty);
    await expect(runInput).toHaveValue("");
    const staleUi = {
      run: (await header(1).count()) > 0,
      result:
        (await execution.locator(":scope > .strategy-metrics").count()) > 0,
      monitor: (await monitor.count()) > 0,
      history: (await history(1).count()) > 0,
      clockReads: clockReads.slice(),
    };
    previewStage(
      "delivery settled with the independently observed editor and clock state",
    );

    // Reopen A explicitly: the stale UI discard must never delete the commit.
    await runInput.fill(runId);
    const [reopened] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.url() === detailUrl && response.request().method() === "GET",
      ),
      execution.getByRole("button", { name: "실행 조회", exact: true }).click(),
    ]);
    await proveDetail(reopened, first);
    await expect(name).toHaveValue(pinned.data.name);
    await expect(header(1)).toBeVisible();
    await expect(history(1)).toBeVisible();

    // An ordinary current-context evaluation still updates the existing
    // result, follows the Clock read and appends once to the local history.
    const next = event(2, "0");
    const clockCount = clockReads.length;
    await evaluation.fill(JSON.stringify(next));
    const [current, clockWire] = await Promise.all([
      post(evalUrl),
      page.waitForResponse(
        (response) =>
          response.url() === clockUrl && response.request().method() === "GET",
      ),
      evaluate.click(),
    ]);
    expect(current.request().postDataJSON()).toEqual(next);
    const second = await prove(current, 2, "FALSE");
    expect(clockWire.status()).toBe(200);
    expect(await clockWire.json()).toMatchObject({ status: "manual" });
    await expect(header(2)).toBeVisible();
    const latestHistory = history(2);
    await expect(latestHistory).toBeVisible();
    await latestHistory.click();
    expect(
      JSON.parse(
        await latestHistory.locator("..").locator("pre").textContent(),
      ),
    ).toEqual([first, second]);
    expect(clockReads.slice(clockCount)).toEqual([clockUrl]);
    expect(writes).toEqual([
      ["POST", base],
      ["POST", evalUrl],
      ["POST", evalUrl],
    ]);
    console.log(
      JSON.stringify({
        runId,
        snapshots: [first, second],
        staleUi: { ...staleUi, clockReads: staleUi.clockReads.length },
      }),
    );
  } else if (manualStartReplyAcceptance) {
    const { pinned, other } = manualStartReplyAcceptance;
    const base = origin + "/api/v1/strategy/dry-runs";
    const writes = [];
    const reads = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push([request.method(), url]);
      else if (url.startsWith(base + "/")) reads.push(url);
    });
    const responseTo = (url, method) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === method,
      );
    const bodyOf = async (response) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response.json();
    };
    const get = async (url) => {
      // Same authorized Chromium and scoped fixture pin; paths differ from POST.
      const [status, cache, body] = await page.evaluate(async (path) => {
        const r = await window.fetch(path, {
          credentials: "same-origin",
          redirect: "error",
        });
        return [r.status, r.headers.get("cache-control"), await r.json()];
      }, url);
      expect(status).toBe(200);
      expect(cache).toBe("no-store");
      return body;
    };

    await page.goto(origin + "/workflows");
    const item = (record) =>
      page.getByRole("button", { name: record.data.name + " v1", exact: true });
    const execution = page
      .getByRole("heading", { name: "DRY_RUN 실행 및 이력", exact: true })
      .locator("..");
    const button = (name) =>
      execution.getByRole("button", { name, exact: true });
    const search = page.getByRole("button", { name: "검색", exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const runInput = execution.getByLabel("실행 ID", { exact: true });
    const entry = execution.getByLabel("합성 평가 입력 JSON", { exact: true });
    const monitor = execution.getByLabel("실시간 실행 상태", { exact: true });
    const capture = execution.getByText("시장 스냅샷 및 갱신 요청", {
      exact: true,
    });
    const header = (id) =>
      execution.getByText(
        "실행 " + id + " · MANUAL FIXTURE · 평가 #0 · 의도 0개 · 주기 0",
        { exact: true },
      );
    const exportDraft = async () => {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(
        await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    };
    const proveDetail = (detail, state) =>
      expect(detail).toMatchObject({
        definition: pinned,
        state,
        latest: null,
        clock: { status: "manual", last_tick: null, due_now: false },
        committed_enrolled: false,
        reservation_status: "imported",
        definition_archived: false,
      });

    await item(pinned).click();
    await expect(button("합성 실행 시작")).toBeEnabled();
    const cdp = await context.newCDPSession(page);
    let paused;
    const held = new Promise((resolve) =>
      cdp.once("Fetch.requestPaused", (message) => {
        paused = message;
        resolve(message);
      }),
    );
    await cdp.send("Fetch.enable", {
      patterns: [{ urlPattern: base, requestStage: "Response" }],
    });
    let initial;
    let runUrl;
    let body;
    let dirty;
    let beforeRelease;
    const localB = JSON.stringify(
      {
        event_id: "s208-b-local-only",
        observations: [],
        groups: [],
      },
      null,
      2,
    );
    const sent = page.waitForRequest(
      (req) => req.url() === base && req.method() === "POST",
    );
    const delivered = responseTo(base, "POST");
    try {
      const [request, originalPause] = await Promise.all([
        sent,
        held,
        button("합성 실행 시작").click(),
      ]);
      expect(originalPause.request.url).toBe(base);
      expect(originalPause.request.method).toBe("POST");
      expect(originalPause.responseStatusCode).toBe(200);
      body = request.postDataJSON();
      expect(body).toEqual({
        run_id: body.run_id,
        workflow_id: pinned.data.workflow_id,
        workflow_version: 1,
        approval_hash: pinned.approval_hash,
      });
      expect(body.run_id).toMatch(/^run-/);
      runUrl = base + "/" + encodeURIComponent(body.run_id);
      const [detail, history] = await Promise.all([
        get(runUrl + "/detail"),
        get(runUrl + "/evaluations"),
      ]);
      initial = detail.state;
      expect(initial).toMatchObject({
        run_id: body.run_id,
        evaluation_seq: 0,
        evaluation_at: null,
        cycle: null,
        stopped: false,
        pending: {},
        emitted: [],
      });
      proveDetail(detail, initial);
      expect(history).toEqual({ data: [], next_cursor: null });
      await expect(runInput).toHaveValue(body.run_id);
      await expect(header(body.run_id)).toHaveCount(0);
      await expect(search).toBeDisabled();
      previewStage(
        "actual A imported #0 observed before original response delivery",
      );

      await item(other).click();
      const title = "Dirty B keeps its own editor during old Start";
      await name.fill(title);
      await entry.fill(localB);
      dirty = await exportDraft();
      expect(dirty).toEqual({ ...other.data, name: title });
      await expect(runInput).toHaveValue("");
      await expect(entry).toHaveValue(localB);
      await expect(header(body.run_id)).toHaveCount(0);
      beforeRelease = reads.length;
    } finally {
      if (paused)
        await cdp.send("Fetch.continueRequest", {
          requestId: paused.requestId,
        });
      await cdp.send("Fetch.disable");
      await cdp.detach();
    }
    const original = await delivered;
    expect(original.request().postDataJSON()).toEqual(body);
    expect(await original.finished()).toBeNull();
    expect(await bodyOf(original)).toEqual(initial);
    await expect(search).toBeEnabled();
    expect(await exportDraft()).toEqual(dirty);
    await expect(entry).toHaveValue(localB);
    await expect(runInput).toHaveValue("");
    const staleUi = {
      run: (await header(body.run_id).count()) > 0,
      monitor: (await monitor.count()) > 0,
      capture: (await capture.count()) > 0,
      extraReads: reads
        .slice(beforeRelease)
        .filter((url) => url.startsWith(runUrl + "/"))
        .map((url) => url.slice(runUrl.length)),
    };
    previewStage(
      "collected exact selected B state before explicitly reopening A",
    );

    await runInput.fill(body.run_id);
    const [reopened] = await Promise.all([
      responseTo(runUrl + "/detail", "GET"),
      button("실행 조회").click(),
    ]);
    proveDetail(await bodyOf(reopened), initial);
    await expect(name).toHaveValue(pinned.data.name);
    await expect(header(body.run_id)).toBeVisible();
    await expect(monitor).toBeVisible();
    expect(writes).toEqual([["POST", base]]);
    console.log(JSON.stringify({ initial, staleUi }));
  } else if (manualClockEnrollmentAcceptance) {
    const { pinned, other, switchEditor } = manualClockEnrollmentAcceptance;
    const base = origin + "/api/v1/strategy/dry-runs";
    const writes = [];
    const reads = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push([request.method(), url]);
      else if (url.startsWith(base + "/")) reads.push(url);
    });
    const responseTo = (url, method) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === method,
      );
    const bodyOf = async (response) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response.json();
    };
    const get = async (url) => {
      // The owned GET uses this real Chromium and its scoped fixture pin.
      const [status, cache, body] = await page.evaluate(async (url) => {
        const response = await window.fetch(url, {
          credentials: "same-origin",
          redirect: "error",
        });
        return [
          response.status,
          response.headers.get("cache-control"),
          await response.json(),
        ];
      }, url);
      expect(status).toBe(200);
      expect(cache).toBe("no-store");
      return body;
    };

    await page.goto(origin + "/workflows");
    const item = (record) =>
      page.getByRole("button", { name: record.data.name + " v1", exact: true });
    const execution = page
      .getByRole("heading", { name: "DRY_RUN 실행 및 이력", exact: true })
      .locator("..");
    const button = (name) =>
      execution.getByRole("button", { name, exact: true });
    const search = page.getByRole("button", { name: "검색", exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const runInput = execution.getByLabel("실행 ID", { exact: true });
    const entry = execution.getByLabel("합성 평가 입력 JSON", { exact: true });
    const enroll = button("시계 Worker 활성화");
    const active = execution.getByText(/^시계: active/);
    const monitor = execution.getByLabel("실시간 실행 상태", { exact: true });
    const exportDraft = async () => {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(
        await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    };

    await item(pinned).click();
    const [started] = await Promise.all([
      responseTo(base, "POST"),
      button("합성 실행 시작").click(),
    ]);
    const initial = await bodyOf(started);
    const runId = initial.run_id;
    expect(initial).toMatchObject({
      evaluation_seq: 0,
      evaluation_at: null,
      cycle: null,
      stopped: false,
      emitted: [],
    });
    expect(started.request().postDataJSON()).toEqual({
      run_id: runId,
      workflow_id: pinned.data.workflow_id,
      workflow_version: 1,
      approval_hash: pinned.approval_hash,
    });
    const runUrl = base + "/" + encodeURIComponent(runId);
    const clockUrl = runUrl + "/clock";
    const detailUrl = runUrl + "/detail";
    const historyUrl = runUrl + "/evaluations";
    const header = (kind) =>
      execution.getByText(
        "실행 " + runId + " · " + kind + " · 평가 #0 · 의도 0개 · 주기 0",
        { exact: true },
      );
    const proveDetail = (detail, clock) =>
      expect(detail).toMatchObject({
        definition: pinned,
        state: initial,
        latest: null,
        clock,
        committed_enrolled: false,
      });
    await expect(header("MANUAL FIXTURE")).toBeVisible();
    await expect(enroll).toBeEnabled();
    expect(await get(clockUrl)).toMatchObject({
      status: "manual",
      next_due: null,
      last_tick: null,
      due_now: false,
    });
    const localA = JSON.stringify({
      event_id: "s207-a-local-only",
      observations: [],
    });
    const localB = JSON.stringify(
      {
        event_id: "s207-b-local-only",
        observations: [],
        groups: [],
        refresh: null,
      },
      null,
      2,
    );
    await entry.fill(localA);

    const cdp = await context.newCDPSession(page);
    let paused;
    const held = new Promise((resolve) =>
      cdp.once("Fetch.requestPaused", (message) => {
        paused = message;
        resolve(message);
      }),
    );
    await cdp.send("Fetch.enable", {
      patterns: [{ urlPattern: clockUrl, requestStage: "Response" }],
    });
    let clock;
    let dirty;
    let beforeRelease;
    const delivered = responseTo(clockUrl, "POST");
    try {
      page.once("dialog", async (dialog) => {
        expect(dialog.type()).toBe("confirm");
        expect(dialog.message()).toContain("실제 UTC 시계 기반");
        await dialog.accept();
      });
      const [, originalPause] = await Promise.all([enroll.click(), held]);
      expect(originalPause.request.url).toBe(clockUrl);
      expect(originalPause.request.method).toBe("POST");
      expect(originalPause.responseStatusCode).toBe(200);
      // The CDP URL pattern also matches GET /clock. Read the authoritative
      // Clock status from /detail while the original POST response is held.
      const [detail, past] = await Promise.all([
        get(detailUrl),
        get(historyUrl),
      ]);
      const current = detail.clock;
      expect(current).toMatchObject({
        status: "active",
        due_now: true,
        last_tick: null,
        reason: null,
      });
      expect(current.next_due).toBeTruthy();
      clock = current;
      proveDetail(detail, clock);
      expect(past).toEqual({ data: [], next_cursor: null });
      await expect(header("MANUAL FIXTURE")).toBeVisible();
      await expect(active).toHaveCount(0);
      await expect(entry).toHaveValue(localA);
      await expect(search).toBeDisabled();
      previewStage(
        "real A schedule committed before original response delivery",
      );

      if (switchEditor) {
        await item(other).click();
        const title = "Dirty B keeps locally entered evaluation";
        await name.fill(title);
        await entry.fill(localB);
        await expect(entry).toHaveValue(localB);
        dirty = await exportDraft();
        expect(dirty).toEqual({ ...other.data, name: title });
        await expect(runInput).toHaveValue("");
      }
      beforeRelease = reads.length;
    } finally {
      if (paused)
        await cdp.send("Fetch.continueRequest", {
          requestId: paused.requestId,
        });
      await cdp.send("Fetch.disable");
      await cdp.detach();
    }
    const original = await delivered;
    expect(original.request().postData()).toBeNull();
    expect(await original.finished()).toBeNull();
    expect(await bodyOf(original)).toEqual(clock);
    await expect(search).toBeEnabled();
    let projection;
    if (switchEditor) {
      expect(await exportDraft()).toEqual(dirty);
      await expect(runInput).toHaveValue("");
      projection = {
        inputRetained: (await entry.inputValue()) === localB,
        oldClockVisible: (await active.count()) > 0,
        oldRunVisible:
          (await monitor.count()) > 0 ||
          (await header("WALL CLOCK FIXTURE").count()) > 0,
        extraReads: reads
          .slice(beforeRelease)
          .filter((url) => [clockUrl, detailUrl, historyUrl].includes(url)),
      };
      previewStage("settled the original reply before explicitly reopening A");

      await runInput.fill(runId);
      const [reopened] = await Promise.all([
        responseTo(detailUrl, "GET"),
        button("실행 조회").click(),
      ]);
      proveDetail(await bodyOf(reopened), clock);
      await expect(name).toHaveValue(pinned.data.name);
    } else {
      projection = {
        inputCleared: (await entry.inputValue()) === "",
        activeVisible: (await active.count()) > 0,
      };
    }
    await expect(header("WALL CLOCK FIXTURE")).toBeVisible();
    await expect(active).toBeVisible();
    await expect(
      execution.getByText(/처리 대기\(Worker 동작 미확인\)/),
    ).toHaveCount(1);
    await expect(enroll).toBeDisabled();
    expect(writes).toEqual([
      ["POST", base],
      ["POST", clockUrl],
    ]);
    console.log(JSON.stringify({ initial, clock, projection }));
  } else if (manualStopReplyAcceptance) {
    const { pinned, other, seed } = manualStopReplyAcceptance;
    const base = origin + "/api/v1/strategy/dry-runs";
    const writes = [];
    const reads = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push([request.method(), url]);
      else if (url.startsWith(base + "/")) reads.push(url);
    });
    const responseTo = (url, method) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === method,
      );
    const bodyOf = async (response) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response.json();
    };
    const get = async (url) => {
      // Same real Chromium with its fixture certificate pin and owner session.
      const [status, cache, body] = await page.evaluate(async (url) => {
        const r = await window.fetch(url, {
          credentials: "same-origin",
          redirect: "error",
        });
        return [r.status, r.headers.get("cache-control"), await r.json()];
      }, url);
      expect(status).toBe(200);
      expect(cache).toBe("no-store");
      return body;
    };

    await page.goto(origin + "/workflows");
    const item = (record) =>
      page.getByRole("button", { name: record.data.name + " v1", exact: true });
    const execution = page
      .getByRole("heading", { name: "DRY_RUN 실행 및 이력", exact: true })
      .locator("..");
    const button = (name) =>
      execution.getByRole("button", { name, exact: true });
    const search = page.getByRole("button", { name: "검색", exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const runInput = execution.getByLabel("실행 ID", { exact: true });
    const monitor = execution.getByLabel("실시간 실행 상태", { exact: true });
    const exportDraft = async () => {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(
        await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    };

    await item(pinned).click();
    const [started] = await Promise.all([
      responseTo(base, "POST"),
      button("합성 실행 시작").click(),
    ]);
    const initial = await bodyOf(started);
    const runId = initial.run_id;
    expect(initial).toMatchObject({ evaluation_seq: 0, stopped: false });
    expect(started.request().postDataJSON()).toEqual({
      run_id: runId,
      workflow_id: pinned.data.workflow_id,
      workflow_version: 1,
      approval_hash: pinned.approval_hash,
    });
    const runUrl = base + "/" + encodeURIComponent(runId);
    const evalUrl = runUrl + "/evaluate";
    const stopUrl = runUrl + "/stop";
    const clockUrl = runUrl + "/clock";
    const detailUrl = runUrl + "/detail";
    const historyUrl = runUrl + "/evaluations";
    const header = (status) =>
      execution.getByText(
        "실행 " + runId + " · " + status + " · 평가 #1 · 의도 0개 · 주기 0",
        { exact: true },
      );
    const manual = header("MANUAL FIXTURE");
    const terminal = header("STOPPED");
    await execution
      .getByLabel("합성 평가 입력 JSON", { exact: true })
      .fill(JSON.stringify(seed));
    const [evaluated] = await Promise.all([
      responseTo(evalUrl, "POST"),
      button("평가").click(),
    ]);
    expect(evaluated.request().postDataJSON()).toEqual(seed);
    const first = await bodyOf(evaluated);
    expect(first).toMatchObject({
      state: { run_id: runId, evaluation_seq: 1, stopped: false, emitted: [] },
      nodes: { out: { effective: "TRUE" } },
      source_quality_ok: true,
      new_intents: [],
      refresh_requests: [],
    });
    await expect(manual).toBeVisible();
    await expect(button("Stop")).toBeEnabled();
    expect(reads.filter((url) => url === clockUrl)).toEqual([clockUrl]);
    const history = { data: [first], next_cursor: null };
    const stopped = { ...first.state, stopped: true, stop_reason: "operator" };
    const proveDetail = (detail) =>
      expect(detail).toMatchObject({
        definition: pinned,
        state: stopped,
        latest: first,
        clock: { status: "manual" },
        committed_enrolled: false,
      });

    const cdp = await context.newCDPSession(page);
    let paused;
    const held = new Promise((resolve) =>
      cdp.once("Fetch.requestPaused", (message) => {
        paused = message;
        resolve(message);
      }),
    );
    await cdp.send("Fetch.enable", {
      patterns: [{ urlPattern: stopUrl, requestStage: "Response" }],
    });
    let dirty;
    let beforeRelease;
    const delivered = responseTo(stopUrl, "POST");
    try {
      const [, originalPause] = await Promise.all([
        button("Stop").click(),
        held,
      ]);
      expect(originalPause.request.url).toBe(stopUrl);
      expect(originalPause.request.method).toBe("POST");
      expect(originalPause.responseStatusCode).toBe(200);
      const [detail, past] = await Promise.all([
        get(detailUrl),
        get(historyUrl),
      ]);
      proveDetail(detail);
      expect(past).toEqual(history);
      await expect(manual).toBeVisible();
      await expect(terminal).toHaveCount(0);
      await expect(search).toBeDisabled();
      previewStage("actual operator Stop committed before original reply");

      await item(other).click();
      const title = "Dirty B keeps no delayed Stop status";
      await name.fill(title);
      dirty = await exportDraft();
      expect(dirty).toEqual({ ...other.data, name: title });
      await expect(runInput).toHaveValue("");
      await expect(terminal).toHaveCount(0);
      beforeRelease = reads.length;
    } finally {
      if (paused)
        await cdp.send("Fetch.continueRequest", {
          requestId: paused.requestId,
        });
      await cdp.send("Fetch.disable");
      await cdp.detach();
    }
    const original = await delivered;
    expect(original.request().postData()).toBeNull();
    expect(await original.finished()).toBeNull();
    expect(await bodyOf(original)).toEqual(stopped);
    await expect(search).toBeEnabled();
    expect(await exportDraft()).toEqual(dirty);
    await expect(runInput).toHaveValue("");
    const followups = reads.slice(beforeRelease);
    const staleUi = {
      run: (await terminal.count()) > 0,
      monitor: (await monitor.count()) > 0,
      clock: (await execution.getByText(/^시계: /).count()) > 0,
      clockReads: followups.filter((url) => url === clockUrl).length,
      historyReads: followups.filter((url) => url === historyUrl).length,
    };
    previewStage("delivered original response and settled B before A reopen");

    await runInput.fill(runId);
    const [reopened] = await Promise.all([
      responseTo(detailUrl, "GET"),
      button("실행 조회").click(),
    ]);
    proveDetail(await bodyOf(reopened));
    await expect(name).toHaveValue(pinned.data.name);
    await expect(terminal).toBeVisible();
    await expect(button("Stop")).toBeDisabled();
    const [historyReply] = await Promise.all([
      responseTo(historyUrl, "GET"),
      button("이력 조회").click(),
    ]);
    expect(await bodyOf(historyReply)).toEqual(history);
    const recovered = execution.getByText("실행 이력 (1)", { exact: true });
    await recovered.click();
    expect(
      JSON.parse(await recovered.locator("..").locator("pre").textContent()),
    ).toEqual([first]);
    expect(writes).toEqual([
      ["POST", base],
      ["POST", evalUrl],
      ["POST", stopUrl],
    ]);
    console.log(JSON.stringify({ initial, first, stopped, staleUi }));
  } else if (manualRefreshReplyAcceptance) {
    const { pinned, other, seed, low } = manualRefreshReplyAcceptance;
    const base = origin + "/api/v1/strategy/dry-runs";
    const writes = [];
    const clockReads = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push([request.method(), url]);
      else if (url.startsWith(base + "/") && url.endsWith("/clock"))
        clockReads.push(url);
    });
    const responseTo = (url, method) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === method,
      );
    const bodyOf = async (response) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response.json();
    };
    const get = async (url) => {
      // This real Chromium uses the original fixture SPKI and signed cookie.
      const [status, cache, body] = await page.evaluate(async (path) => {
        const r = await window.fetch(path, {
          credentials: "same-origin",
          redirect: "error",
        });
        return [r.status, r.headers.get("cache-control"), await r.json()];
      }, url);
      expect(status).toBe(200);
      expect(cache).toBe("no-store");
      return body;
    };

    await page.goto(origin + "/workflows");
    const item = (record) =>
      page.getByRole("button", { name: record.data.name + " v1", exact: true });
    const execution = page
      .getByRole("heading", { name: "DRY_RUN 실행 및 이력", exact: true })
      .locator("..");
    const button = (name) =>
      execution.getByRole("button", { name, exact: true });
    const search = page.getByRole("button", { name: "검색", exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const runInput = execution.getByLabel("실행 ID", { exact: true });
    const evaluation = execution.getByLabel("합성 평가 입력 JSON", {
      exact: true,
    });
    const history = (count) =>
      execution.getByText("실행 이력 (" + count + ")", { exact: true });
    const monitor = execution.getByLabel("실시간 실행 상태", { exact: true });
    const exportDraft = async () => {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(
        await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    };

    await item(pinned).click();
    const [started] = await Promise.all([
      responseTo(base, "POST"),
      button("합성 실행 시작").click(),
    ]);
    const initial = await bodyOf(started);
    const runId = initial.run_id;
    expect(initial).toMatchObject({ evaluation_seq: 0, stopped: false });
    expect(started.request().postDataJSON()).toEqual({
      run_id: runId,
      workflow_id: pinned.data.workflow_id,
      workflow_version: 1,
      approval_hash: pinned.approval_hash,
    });
    const runUrl = base + "/" + encodeURIComponent(runId);
    const evalUrl = runUrl + "/evaluate";
    const clockUrl = runUrl + "/clock";
    const detailUrl = runUrl + "/detail";
    const historyUrl = runUrl + "/evaluations";
    const header = (seq) =>
      execution.getByText(
        "실행 " +
          runId +
          " · MANUAL FIXTURE · 평가 #" +
          seq +
          " · 의도 0개 · 주기 0",
        { exact: true },
      );
    const proveResult = (result, seq, truth) => {
      expect(result).toMatchObject({
        state: {
          run_id: runId,
          evaluation_seq: seq,
          stopped: false,
          emitted: [],
        },
        nodes: { c: { effective: truth }, stop: { effective: "FALSE" } },
        source_quality_ok: true,
        new_intents: [],
      });
      return result;
    };
    const proveDetail = (detail, current) =>
      expect(detail).toMatchObject({
        definition: pinned,
        state: current.state,
        latest: current,
        clock: { status: "manual" },
        committed_enrolled: false,
      });
    await evaluation.fill(JSON.stringify(seed));
    const [entered] = await Promise.all([
      responseTo(evalUrl, "POST"),
      button("평가").click(),
    ]);
    expect(entered.request().postDataJSON()).toEqual(seed);
    const first = proveResult(await bodyOf(entered), 1, "TRUE");
    expect(first.refresh_requests).toHaveLength(1);
    const [request] = first.refresh_requests;
    expect(request.generation).toMatch(/^[a-f0-9]{64}$/);
    expect(first.state.pending).toEqual({ intent: request });
    expect(Date.parse(low.evaluation_at)).toBeLessThan(
      Date.parse(request.deadline_at),
    );
    await expect(header(1)).toBeVisible();
    await expect(history(1)).toBeVisible();
    await expect(search).toBeEnabled();
    expect(clockReads).toEqual([clockUrl]);
    const clockBefore = clockReads.length;

    const manualUrl =
      runUrl + "/refresh/" + encodeURIComponent(request.generation);
    const payload = { status: "completed", event: low };
    const cdp = await context.newCDPSession(page);
    let paused;
    const held = new Promise((resolve) =>
      cdp.once("Fetch.requestPaused", (message) => {
        paused = message;
        resolve(message);
      }),
    );
    await cdp.send("Fetch.enable", {
      patterns: [{ urlPattern: manualUrl, requestStage: "Response" }],
    });
    let second;
    let dirty;
    const delivered = responseTo(manualUrl, "POST");
    try {
      await evaluation.fill(JSON.stringify(low));
      const [, originalPause] = await Promise.all([
        button("합성 갱신 완료").click(),
        held,
      ]);
      expect(originalPause.request.url).toBe(manualUrl);
      expect(originalPause.request.method).toBe("POST");
      expect(originalPause.responseStatusCode).toBe(200);
      const [detail, past] = await Promise.all([
        get(detailUrl),
        get(historyUrl),
      ]);
      second = proveResult(detail.latest, 2, "FALSE");
      expect(second).toMatchObject({
        state: { pending: {} },
        nodes: { intent: { effective: "FALSE", reason: "intent" } },
        refresh_requests: [],
      });
      expect(second.state.pending).toEqual({});
      proveDetail(detail, second);
      expect(past).toEqual({ data: [first, second], next_cursor: null });
      await expect(header(1)).toBeVisible();
      await expect(header(2)).toHaveCount(0);
      await expect(search).toBeDisabled();
      expect(clockReads).toHaveLength(clockBefore);
      previewStage("actual A #2 durable before original response delivery");

      await item(other).click();
      const title = "Dirty B keeps no delayed manual Refresh result";
      await name.fill(title);
      dirty = await exportDraft();
      expect(dirty).toEqual({ ...other.data, name: title });
      await expect(runInput).toHaveValue("");
      await expect(header(2)).toHaveCount(0);
    } finally {
      if (paused)
        await cdp.send("Fetch.continueRequest", {
          requestId: paused.requestId,
        });
      await cdp.send("Fetch.disable");
      await cdp.detach();
    }
    const originalReply = await delivered;
    expect(originalReply.request().postDataJSON()).toEqual(payload);
    expect(await originalReply.finished()).toBeNull();
    expect(await bodyOf(originalReply)).toEqual(second);
    await expect(search).toBeEnabled();
    expect(await exportDraft()).toEqual(dirty);
    await expect(runInput).toHaveValue("");
    const staleUi = {
      run: (await header(2).count()) > 0,
      result:
        (await execution.locator(":scope > .strategy-metrics").count()) > 0,
      monitor: (await monitor.count()) > 0,
      history: (await history(1).count()) > 0 || (await history(2).count()) > 0,
      clockReads: clockReads.length - clockBefore,
    };
    previewStage("delivered original response and settled B before A reopen");

    await runInput.fill(runId);
    const [reopened] = await Promise.all([
      responseTo(detailUrl, "GET"),
      button("실행 조회").click(),
    ]);
    proveDetail(await bodyOf(reopened), second);
    await expect(name).toHaveValue(pinned.data.name);
    await expect(header(2)).toBeVisible();
    const [historyReply] = await Promise.all([
      responseTo(historyUrl, "GET"),
      button("이력 조회").click(),
    ]);
    expect(await bodyOf(historyReply)).toEqual({
      data: [first, second],
      next_cursor: null,
    });
    const recovered = history(2);
    await recovered.click();
    expect(
      JSON.parse(await recovered.locator("..").locator("pre").textContent()),
    ).toEqual([first, second]);
    expect(writes).toEqual([
      ["POST", base],
      ["POST", evalUrl],
      ["POST", manualUrl],
    ]);
    console.log(JSON.stringify({ initial, history: [first, second], staleUi }));
  } else if (inboxReplyAcceptance) {
    const { pinned, other, refresh } = inboxReplyAcceptance;
    const base = origin + "/api/v1/strategy/dry-runs";
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (url.startsWith(origin + "/api/") && request.method() !== "GET")
        writes.push([request.method(), url]);
    });
    await page.goto(origin + "/workflows");
    const item = (record) =>
      page.getByRole("button", { name: record.data.name + " v1", exact: true });
    const execution = page
      .getByRole("heading", { name: "DRY_RUN 실행 및 이력", exact: true })
      .locator("..");
    const queue = execution.getByRole("button", {
      name: refresh ? "갱신 대기열 완료" : "합성 평가 대기열 등록",
      exact: true,
    });
    const search = page.getByRole("button", { name: "검색", exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const runInput = execution.getByLabel("실행 ID", { exact: true });
    const evaluation = execution.getByLabel("합성 평가 입력 JSON", {
      exact: true,
    });
    const exportDraft = async () => {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(
        await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    };
    const post = (url) =>
      page.waitForResponse(
        (response) =>
          response.url() === url && response.request().method() === "POST",
      );
    await item(pinned).click();
    const [started] = await Promise.all([
      post(base),
      execution
        .getByRole("button", { name: "합성 실행 시작", exact: true })
        .click(),
    ]);
    expect(started.status()).toBe(200);
    const initial = await started.json();
    const runId = initial.run_id;
    expect(initial).toMatchObject({ evaluation_seq: 0, stopped: false });
    expect(started.request().postDataJSON()).toEqual({
      run_id: runId,
      workflow_id: pinned.data.workflow_id,
      workflow_version: 1,
      approval_hash: pinned.approval_hash,
    });
    const runUrl = base + "/" + encodeURIComponent(runId);
    let seeded = null;
    let generation;
    if (refresh) {
      // Real ordinary evaluation opens pending G1; no worker is running.
      const seedUrl = runUrl + "/evaluate";
      await evaluation.fill(JSON.stringify(refresh.seed));
      const [evaluated] = await Promise.all([
        post(seedUrl),
        execution.getByRole("button", { name: "평가", exact: true }).click(),
      ]);
      expect(evaluated.status()).toBe(200);
      expect(evaluated.request().postDataJSON()).toEqual(refresh.seed);
      seeded = await evaluated.json();
      expect(seeded).toMatchObject({
        state: {
          run_id: runId,
          evaluation_seq: 1,
          stopped: false,
          emitted: [],
        },
        new_intents: [],
        source_quality_ok: true,
      });
      expect(seeded.refresh_requests).toHaveLength(1);
      generation = seeded.refresh_requests[0].generation;
      expect(generation).toMatch(/^[a-f0-9]{64}$/);
      expect(seeded.state.pending).toEqual({
        intent: seeded.refresh_requests[0],
      });
      await expect(queue).toBeEnabled();
      previewStage("ordinary evaluation committed one pending A generation");
    }
    const inboxUrl = generation
      ? runUrl + "/inbox-refresh/" + encodeURIComponent(generation)
      : runUrl + "/inbox";
    const ordinaryTime = "2026-11-27T15:00:00Z";
    const original = refresh?.completion ?? {
      event_id: "s196-queued-original",
      evaluation_at: ordinaryTime,
      observations: [
        {
          series_id: "signal",
          observation_id: "s196-queued-observation",
          unit: "index",
          value: "11",
          source_event_at: ordinaryTime,
          available_at: ordinaryTime,
          quality: "fixture",
        },
      ],
      groups: [],
      refresh: null,
    };
    const payload = generation
      ? { status: "completed", event: original }
      : original;
    const receiptUrl = runUrl + "/inbox/" + original.event_id;
    const receiptLabel = execution.getByText(
      "대기열 #1 · " +
        original.event_id +
        " · queued · 실행 상태 조회로 결과 확인",
      { exact: true },
    );
    const checkReceipt = (status, cacheControl, receipt) => {
      expect(status).toBe(200);
      expect(cacheControl).toBe("no-store");
      expect(receipt).toMatchObject({
        event_id: original.event_id,
        ordinal: 1,
        status: "queued",
        finished_at: null,
        evaluation_seq: null,
        evaluation_at: original.evaluation_at,
        reason: null,
      });
      expect(Number.isFinite(Date.parse(receipt.queued_at))).toBe(true);
      return receipt;
    };
    const exactReceipt = async (response) =>
      checkReceipt(
        response.status(),
        response.headers()["cache-control"],
        await response.json(),
      );
    const getReceipt = async () => {
      // This is a separate authenticated API request from native Chromium,
      // using the same certificate pin, not Playwright's Node HTTPS client.
      const observed = await page.evaluate(async (url) => {
        const response = await window.fetch(url, {
          credentials: "same-origin",
          redirect: "error",
        });
        return [
          response.status,
          response.headers.get("cache-control"),
          await response.json(),
        ];
      }, receiptUrl);
      return checkReceipt(...observed);
    };
    const cdp = await context.newCDPSession(page);
    let paused;
    const held = new Promise((resolve) =>
      cdp.once("Fetch.requestPaused", (message) => {
        paused = message;
        resolve(message);
      }),
    );
    // Hold only the original Chromium response after its real API handler.
    await cdp.send("Fetch.enable", {
      patterns: [{ urlPattern: inboxUrl, requestStage: "Response" }],
    });
    let queued;
    let dirty;
    const delivered = post(inboxUrl);
    try {
      await evaluation.fill(JSON.stringify(original));
      const [, originalPause] = await Promise.all([queue.click(), held]);
      expect(originalPause.request.url).toBe(inboxUrl);
      expect(originalPause.request.method).toBe("POST");
      expect(originalPause.responseStatusCode).toBe(200);
      queued = await getReceipt();
      await expect(receiptLabel).toHaveCount(0);
      await expect(search).toBeDisabled();
      previewStage("independent owner read saw A queued before delivery");
      await item(other).click();
      const title = "Dirty B keeps no stale inbox receipt";
      await name.fill(title);
      dirty = await exportDraft();
      expect(dirty).toEqual({ ...other.data, name: title });
      await expect(runInput).toHaveValue("");
      await expect(receiptLabel).toHaveCount(0);
    } finally {
      if (paused)
        await cdp.send("Fetch.continueRequest", {
          requestId: paused.requestId,
        });
      await cdp.send("Fetch.disable");
      await cdp.detach();
    }
    const originalReply = await delivered;
    expect(originalReply.request().postDataJSON()).toEqual(payload);
    expect(await originalReply.finished()).toBeNull();
    expect(await exactReceipt(originalReply)).toEqual(queued);
    await expect(search).toBeEnabled();
    expect(await exportDraft()).toEqual(dirty);
    await expect(runInput).toHaveValue("");
    const staleReceipt = (await receiptLabel.count()) !== 0;
    previewStage("held original response delivered and editor action settled");
    expect(await getReceipt()).toEqual(queued);

    // Reopen A and send an intentional exact idempotent retry. The same
    // receipt is shown for its accepted current context without a second row.
    const detailUrl = runUrl + "/detail";
    await runInput.fill(runId);
    const [detail] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.url() === detailUrl && response.request().method() === "GET",
      ),
      execution.getByRole("button", { name: "실행 조회", exact: true }).click(),
    ]);
    expect(detail.status()).toBe(200);
    expect(await detail.json()).toMatchObject({
      definition: pinned,
      state: seeded?.state ?? initial,
      ...(seeded ? { latest: seeded } : {}),
    });
    await expect(name).toHaveValue(pinned.data.name);
    await expect(receiptLabel).toHaveCount(0);
    await evaluation.fill(JSON.stringify(original));
    const [retry] = await Promise.all([post(inboxUrl), queue.click()]);
    expect(retry.request().postDataJSON()).toEqual(payload);
    expect(await exactReceipt(retry)).toEqual(queued);
    await expect(receiptLabel).toBeVisible();
    expect(writes).toEqual([
      ["POST", base],
      ...(seeded ? [["POST", runUrl + "/evaluate"]] : []),
      ["POST", inboxUrl],
      ["POST", inboxUrl],
    ]);
    console.log(
      JSON.stringify({ initial, original, queued, seeded, staleReceipt }),
    );
  } else if (activeOverviewAcceptance) {
    const { saved, overviewStatuses, activeIds } = activeOverviewAcceptance;
    const base = origin + "/api/v1/strategy";
    const overviewUrl = base + "/dry-runs-stream?after=&limit=20";
    const activeUrl = overviewUrl + "&active_only=true";
    const knownOverviewReads = new Set(
      ["/dry-runs", "/dry-runs-stream"].flatMap((path) => [
        base + path + "?after=&limit=1",
        base + path + "?after=&limit=20",
        base + path + "?after=&limit=20&active_only=true",
      ]),
    );
    const detailPath = (id) => base + "/dry-runs/" + encodeURIComponent(id);
    for (const id of activeIds) {
      knownOverviewReads.add(detailPath(id) + "/stream");
      knownOverviewReads.add(detailPath(id) + "/live-view");
    }
    const foreground = [];
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (url.startsWith(base + "/") && !knownOverviewReads.has(url))
        foreground.push(url);
    });
    const cdp = await context.newCDPSession(page);
    const streamUrls = new Map();
    const snapshots = new Map();
    cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
      if (request.url === overviewUrl || request.url === activeUrl)
        streamUrls.set(requestId, request.url);
    });
    cdp.on(
      "Network.eventSourceMessageReceived",
      ({ requestId, eventName, data }) => {
        const url = streamUrls.get(requestId);
        if (url && eventName === "workflow.snapshot")
          snapshots.set(url, JSON.parse(data));
      },
    );
    await cdp.send("Network.enable");
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    const panel = page.locator("#run-monitor");
    const row = (id) =>
      panel.getByRole("button", {
        name: saved.name + " v1 · " + id,
        exact: true,
      });
    const allIds = Object.keys(overviewStatuses);
    const currentButtons = panel.locator('button[aria-current="true"]');
    const openMarks = panel.getByText("상세 열림", { exact: true });
    const activeButtons = page.getByRole("link", {
      name: "활성 Workflow 1개 (DRY_RUN)",
      exact: true,
    });
    for (const id of allIds) {
      await expect(row(id)).toBeVisible();
    }
    await expect.poll(() => snapshots.has(overviewUrl)).toBe(true);
    function expectedOverview(frame, ids) {
      expect(frame).toMatchObject({
        mode: "DRY_RUN",
        sequence: 0,
        data: {
          active_definitions: 1,
          active_runs: 2,
          next_cursor: null,
        },
      });
      expect(frame.data.data.map((entry) => entry.run_id)).toEqual(ids);
      for (const entry of frame.data.data)
        expect(entry).toMatchObject({
          workflow_id: saved.workflow_id,
          workflow_version: saved.workflow_version,
          status: overviewStatuses[entry.run_id],
        });
    }
    expectedOverview(snapshots.get(overviewUrl), allIds);
    await expect(currentButtons).toHaveCount(0);
    await expect(openMarks).toHaveCount(0);

    const activePath = "/workflows?active_only=true#run-monitor";
    await expect(activeButtons).toHaveAttribute("href", activePath);
    const activeResponse = page.waitForResponse(activeUrl);
    await activeButtons.click();
    await expect(page).toHaveURL(origin + activePath);
    const response = await activeResponse;
    expect(response.status()).toBe(200);
    expect(response.headers()["content-type"]).toMatch(/^text\/event-stream\b/);
    expect(response.headers()["cache-control"]).toBe("no-store");
    await expect.poll(() => snapshots.has(activeUrl)).toBe(true);
    expectedOverview(snapshots.get(activeUrl), activeIds);
    await expect(
      panel.getByRole("button", { name: "활성 실행만", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
      panel.getByText("활성 정의 1개 · 활성 실행 2개", { exact: true }),
    ).toBeVisible();
    for (const id of allIds) {
      if (activeIds.includes(id)) await expect(row(id)).toBeVisible();
      else await expect(row(id)).toHaveCount(0);
    }
    await expect(
      panel.getByRole("button", { name: "다음 실행 페이지", exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByLabel("실시간 실행 상태", { exact: true }),
    ).toHaveCount(0);
    const expectedReads = [base + "/workflows"];
    expect(foreground).toEqual(expectedReads);
    expect(writes).toEqual([]);
    await expect(currentButtons).toHaveCount(0);
    await expect(openMarks).toHaveCount(0);
    previewStage(
      "exact owner active overview stream filtered before map without any detail read",
    );

    async function currentRow(id) {
      await expect(row(id)).toHaveAttribute("aria-current", "true");
      await expect(
        row(id).locator("..").getByText("상세 열림", { exact: true }),
      ).toBeVisible();
      await expect(currentButtons).toHaveCount(1);
      await expect(openMarks).toHaveCount(1);
    }
    const provenPins = new Map();
    async function readExactRow(id) {
      const url = detailPath(id) + "/detail";
      const loading = page.waitForResponse(url);
      await row(id).click();
      const response = await loading;
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      const detail = await response.json();
      expect(detail.state.run_id).toBe(id);
      expect(detail.definition.data).toEqual(saved);
      provenPins.set(id, detail.definition.approval_hash);
      expectedReads.push(url);
      expect(foreground).toEqual(expectedReads);
      await currentRow(id);
      await expect(
        page.getByLabel("실시간 실행 상태", { exact: true }),
      ).toBeVisible();
    }

    const [first, second] = activeIds;
    await readExactRow(first);
    await page.getByLabel("실행 ID", { exact: true }).fill(second);
    await currentRow(first);
    expect(foreground).toEqual(expectedReads);
    await panel.getByRole("button", { name: "전체 실행", exact: true }).click();
    await expect(page).toHaveURL(origin + "/workflows#run-monitor");
    await expect(row("a-filter-manual")).toBeVisible();
    await currentRow(first);
    expect(foreground).toEqual(expectedReads);

    await readExactRow(second);
    await page
      .getByRole("button", { name: saved.name + " v1", exact: true })
      .click();
    await expect(
      page.getByLabel("실시간 실행 상태", { exact: true }),
    ).toHaveCount(0);
    await expect(currentButtons).toHaveCount(0);
    await expect(openMarks).toHaveCount(0);
    expect(foreground).toEqual(expectedReads);
    expect(writes).toEqual([]);
    await cdp.detach();
    previewStage(
      "two exact run details moved the only marker and reopening the graph cleared it",
    );

    // Hold only delivery of a genuine already-authorized same-origin GET.
    // The server response body, status and headers are passed through unchanged.
    const oldUrl = detailPath(first) + "/detail";
    const newUrl = detailPath(second) + "/detail";
    const lookupInput = page.getByLabel("실행 ID", { exact: true });
    const lookup = page.getByRole("button", { name: "실행 조회", exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const monitor = page.getByLabel("실시간 실행 상태", { exact: true });
    const editorError = page.locator(".strategy-error");
    const liveReads = [];
    page.on("request", (request) => {
      if (
        activeIds.some((id) =>
          ["/stream", "/live-view"].some(
            (suffix) => request.url() === detailPath(id) + suffix,
          ),
        )
      )
        liveReads.push(request.url());
    });
    async function holdDetail(url) {
      const fetched = Promise.withResolvers();
      const release = Promise.withResolvers();
      await page.route(
        url,
        async (route) => {
          try {
            const upstream = await route.fetch({ maxRedirects: 0 });
            fetched.resolve(upstream);
            await release.promise;
            await route.fulfill({ response: upstream });
          } catch (error) {
            fetched.reject(error);
            throw error;
          }
        },
        { times: 1 },
      );
      return { fetched: fetched.promise, release: release.resolve };
    }
    async function exportGraph() {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
      return JSON.parse(await json.inputValue());
    }
    async function actualDetail(response, id) {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      const detail = await response.json();
      expect(detail.state.run_id).toBe(id);
      expect(detail.definition).toMatchObject({
        data: saved,
        approval_hash: provenPins.get(id),
      });
      return detail;
    }

    const title = "Keep new draft after the old explicit run lookup";
    const heldLookup = await holdDetail(oldUrl);
    let oldDelivery;
    let authentic;
    let dirty;
    try {
      await lookupInput.fill(first);
      await lookup.click();
      expectedReads.push(oldUrl);
      authentic = await actualDetail(await heldLookup.fetched, first);
      await expect(lookup).toBeDisabled();
      await expect(monitor).toHaveCount(0);
      await expect(currentButtons).toHaveCount(0);
      await page
        .getByRole("button", { name: "새 Workflow", exact: true })
        .click();
      await name.fill(title);
      dirty = await exportGraph();
      expect(dirty.name).toBe(title);
      expect(dirty.workflow_id).not.toBe(saved.workflow_id);
      await lookupInput.fill(second);
      expect(foreground).toEqual(expectedReads);
      oldDelivery = page.waitForResponse(oldUrl);
    } finally {
      heldLookup.release();
    }
    expect(await actualDetail(await oldDelivery, first)).toEqual(authentic);
    await expect(lookup).toBeEnabled();
    await expect(lookupInput).toHaveValue(second);
    await expect(name).toHaveValue(title);
    expect(await exportGraph()).toEqual(dirty);
    await expect(monitor).toHaveCount(0);
    await expect(currentButtons).toHaveCount(0);
    await expect(openMarks).toHaveCount(0);
    await expect(editorError).toHaveCount(0);
    expect(liveReads).toEqual([]);
    expect(foreground).toEqual(expectedReads);
    previewStage(
      "actual held manual detail settled without replacing the newer dirty editor",
    );

    const newDelivery = page.waitForResponse(newUrl);
    await lookup.click();
    expectedReads.push(newUrl);
    await actualDetail(await newDelivery, second);
    await expect(monitor).toBeVisible();
    await expect(lookupInput).toHaveValue(second);
    expect(await exportGraph()).toEqual(saved);
    await expect(currentButtons).toHaveCount(0);
    await expect(editorError).toHaveCount(0);
    expect(foreground).toEqual(expectedReads);
    expect(writes).toEqual([]);

    const refresh = page.getByRole("button", {
      name: "시계 및 실행 상태 조회",
      exact: true,
    });
    const clock = page.getByText(/^시계: /);
    const undo = page.getByRole("button", { name: "실행 취소", exact: true });
    const redo = page.getByRole("button", { name: "다시 실행", exact: true });
    const pinnedDirty = {
      ...saved,
      name: "Keep same-run draft during clock refresh",
    };
    await name.fill(pinnedDirty.name);
    expect(await exportGraph()).toEqual(pinnedDirty);
    const refreshDelivery = page.waitForResponse(newUrl);
    await refresh.click();
    expectedReads.push(newUrl);
    const refreshed = await actualDetail(await refreshDelivery, second);
    expect(refreshed.clock).toMatchObject({
      status: "active",
      last_tick: expect.any(String),
    });
    await expect(refresh).toBeEnabled();
    await expect(clock).toContainText("시계: active");
    await expect(clock).toContainText(refreshed.clock.last_tick);
    await expect(lookupInput).toHaveValue(second);
    expect(await exportGraph()).toEqual(pinnedDirty);
    await undo.click();
    expect(await exportGraph()).toEqual(saved);
    await redo.click();
    expect(await exportGraph()).toEqual(pinnedDirty);
    await expect(monitor.getByText(/SSE 연결/)).toBeVisible();
    await expect(currentButtons).toHaveCount(0);
    expect(foreground).toEqual(expectedReads);

    const heldRefresh = await holdDetail(newUrl);
    const previousLiveReads = liveReads.length;
    let staleDelivery;
    let authenticRefresh;
    let newDraft;
    try {
      await refresh.click();
      expectedReads.push(newUrl);
      authenticRefresh = await actualDetail(await heldRefresh.fetched, second);
      await expect(refresh).toBeDisabled();
      await page
        .getByRole("button", { name: "새 Workflow", exact: true })
        .click();
      const nextTitle = "Keep a newer canvas after stale clock refresh";
      await name.fill(nextTitle);
      newDraft = await exportGraph();
      expect(newDraft.name).toBe(nextTitle);
      expect(newDraft.workflow_id).not.toBe(saved.workflow_id);
      await lookupInput.fill(first);
      expect(foreground).toEqual(expectedReads);
      staleDelivery = page.waitForResponse(newUrl);
    } finally {
      heldRefresh.release();
    }
    expect(await actualDetail(await staleDelivery, second)).toEqual(
      authenticRefresh,
    );
    await expect(lookup).toBeEnabled();
    await expect(lookupInput).toHaveValue(first);
    expect(await exportGraph()).toEqual(newDraft);
    await expect(monitor).toHaveCount(0);
    await expect(refresh).toHaveCount(0);
    await expect(clock).toHaveCount(0);
    await expect(page.getByText(/^실행 이력 \(\d+\)$/)).toHaveCount(0);
    await expect(currentButtons).toHaveCount(0);
    await expect(openMarks).toHaveCount(0);
    await expect(editorError).toHaveCount(0);
    expect(liveReads).toHaveLength(previousLiveReads);
    expect(foreground).toEqual(expectedReads);
    expect(writes).toEqual([]);
    previewStage(
      "actual clock detail preserved same-run edits and never restored a stale run",
    );
    console.log(
      JSON.stringify({
        result: "Real browser active owner overview remained read-only",
      }),
    );
  } else if (retainedLatchAcceptance) {
    const { saved, runId, latchProof } = retainedLatchAcceptance;
    const base = origin + "/api/v1/strategy";
    const overviewUrl = base + "/dry-runs-stream?after=&limit=20";
    const runPath = base + "/dry-runs/" + encodeURIComponent(runId);
    const streamUrl = runPath + "/stream";
    const detailUrl = runPath + "/detail";
    const background = new Set([
      ...["/dry-runs", "/dry-runs-stream"].flatMap((path) =>
        [1, 20].map((limit) => base + path + "?after=&limit=" + limit),
      ),
      streamUrl,
      runPath + "/live-view",
    ]);
    const reads = [];
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (url.startsWith(base + "/") && !background.has(url))
        reads.push(url);
    });
    const cdp = await context.newCDPSession(page);
    const streamIds = new Set();
    const overviewIds = new Set();
    const overviewBeats = [];
    let frame;
    let overview;
    cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
      if (request.url === streamUrl) streamIds.add(requestId);
      if (request.url === overviewUrl) overviewIds.add(requestId);
    });
    cdp.on(
      "Network.eventSourceMessageReceived",
      ({ requestId, eventName, data }) => {
        if (
          !frame &&
          streamIds.has(requestId) &&
          eventName === "workflow.snapshot"
        )
          frame = JSON.parse(data);
        if (!overviewIds.has(requestId)) return;
        if (!overview && eventName === "workflow.snapshot")
          overview = { requestId, frame: JSON.parse(data) };
        if (overview?.requestId === requestId && eventName === "heartbeat")
          overviewBeats.push(JSON.parse(data));
      },
    );
    await cdp.send("Network.enable");
    const overviewOpen = page.waitForResponse(overviewUrl);
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    const open = page.getByRole("button", {
      name: saved.name + " v1 · " + runId,
      exact: true,
    });
    await expect(open).toBeVisible();
    const listResponse = await overviewOpen;
    expect(listResponse.status()).toBe(200);
    expect(listResponse.headers()["content-type"]).toMatch(
      /^text\/event-stream\b/,
    );
    expect(listResponse.headers()["cache-control"]).toBe("no-store");
    await expect
      .poll(() =>
        overview?.frame?.data?.data?.some((row) => row.run_id === runId),
      )
      .toBe(true);
    const acceptedOverview = overview.frame;
    expect(acceptedOverview).toMatchObject({ mode: "DRY_RUN", sequence: 0 });
    const evaluationAt = latchProof.state.evaluation_at;
    const rowSource = acceptedOverview.data.data.find(
      (entry) => entry.run_id === runId,
    );
    expect(rowSource).toMatchObject({
      run_id: runId,
      workflow_id: saved.workflow_id,
      workflow_version: saved.workflow_version,
      evaluation_seq: 2,
      evaluation_at: evaluationAt,
    });
    expect(Number.isFinite(Date.parse(evaluationAt))).toBe(true);
    expect(evaluationAt).not.toBe(acceptedOverview.as_of);
    const row = open.locator("..");
    await expect(row).toContainText("평가 #2");
    await expect(row).toContainText("실행 상태 평가 시각");
    const rowTime = row.locator("time");
    async function checkRowTime() {
      await expect(rowTime).toBeVisible();
      await expect(rowTime).toHaveAttribute("datetime", evaluationAt);
      await expect(rowTime).toHaveText(evaluationAt);
    }
    await checkRowTime();
    const runList = page.locator("#run-monitor");
    const overviewTime = runList
      .getByText(/활성 집계 스냅샷 수신 기준/)
      .locator("time");
    await expect(overviewTime).toHaveAttribute(
      "datetime",
      acceptedOverview.as_of,
    );
    const contact = runList.getByText(/서버 확인 \d{4}-\d{2}-\d{2}T/);
    await expect
      .poll(async () => {
        const shown = await contact.textContent();
        return overviewBeats.some(
          (beat) =>
            beat.mode === "DRY_RUN" &&
            beat.sequence === acceptedOverview.sequence &&
            !Object.hasOwn(beat, "data") &&
            Date.parse(beat.as_of) > Date.parse(acceptedOverview.as_of) &&
            shown?.includes(beat.as_of),
        );
      })
      .toBe(true);
    await expect(overviewTime).toHaveAttribute(
      "datetime",
      acceptedOverview.as_of,
    );
    await checkRowTime();
    await expect(
      page.getByLabel("실시간 실행 상태", { exact: true }),
    ).toHaveCount(0);
    await expect(page.getByText(/달성 후 유지/)).toHaveCount(0);
    expect(reads).toEqual([base + "/workflows"]);
    expect(writes).toEqual([]);
    previewStage(
      "exact overview row time held during heartbeat before any detail read",
    );

    const loading = page.waitForResponse(detailUrl);
    const streamOpen = page.waitForResponse(streamUrl);
    await open.click();
    const response = await loading;
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const detail = await response.json();
    expect(detail.definition.data).toEqual(saved);
    expect(detail.committed_enrolled).toBe(false);
    expect(detail.state.stopped).toBe(false);
    expect(detail.state.evaluation_seq).toBe(2);
    expect(detail.latest).toEqual(latchProof);
    await expect.poll(() => frame?.data?.run_id).toBe(runId);
    const transport = await streamOpen;
    expect(transport.status()).toBe(200);
    expect(transport.headers()["content-type"]).toMatch(
      /^text\/event-stream\b/,
    );
    expect(transport.headers()["cache-control"]).toBe("no-store");
    expect(frame).toMatchObject({
      mode: "DRY_RUN",
      sequence: 0,
      data: {
        run_id: runId,
        workflow_id: saved.workflow_id,
        workflow_version: saved.workflow_version,
        approval_hash: detail.definition.approval_hash,
        stopped: false,
        committed_enrolled: false,
        evaluation_seq: 2,
        evaluation_at: latchProof.state.evaluation_at,
      },
    });
    await cdp.detach();
    previewStage("matched pinned normal synthetic live snapshot #2");

    const live = page.getByLabel("실시간 실행 상태", { exact: true });
    await expect(live.getByText(/서버 평가 순번 2 · v1/)).toBeVisible();
    const metrics = live.locator(".strategy-metrics");
    for (const [id, raw, label] of [
      ["from-false", "FALSE", "달성 후 유지"],
      ["from-unknown", "UNKNOWN", "달성 후 유지 · 원본 확인 불가"],
    ]) {
      const expiry = latchProof.state.memory[id].expires;
      const node = frame.data.nodes.find((n) => n.node_id === id);
      expect(node).toMatchObject({
        kind: "latch",
        required_hits: 1,
        expires_at: expiry,
        result: { raw, effective: "TRUE", reason: "latched", hits: 1 },
      });
      const row = metrics.locator(":scope > div").filter({
        has: page.getByText(id + " · latch", { exact: true }),
      });
      await expect(
        row.getByText(raw + " / TRUE", { exact: true }),
      ).toBeVisible();
      await expect(row).toContainText("latched · hit 1/1");
      await expect(
        row.getByText("만료 " + expiry, { exact: true }),
      ).toBeVisible();
      await expect(row.getByText(label, { exact: true })).toBeVisible();
    }
    await expect(page.getByText(/달성 후 유지/)).toHaveCount(2);

    const evidenceLabel = { name: "합성 지표 평가 근거", exact: true };
    const indicatorRow = (id) =>
      metrics.locator(":scope > div").filter({
        has: page.getByText(id + " · indicator", { exact: true }),
      });
    const definition = detail.definition.data.nodes;
    const pinnedSignal = definition.find((n) => n.node_id === "signal");
    const signal = frame.data.nodes.find((n) => n.node_id === "signal");
    expect(pinnedSignal).toMatchObject({
      node_type: "indicator",
      config: {
        trigger: "level",
        operator: "GTE",
        threshold: "10",
        unit: "index",
      },
    });
    expect(signal).toMatchObject({
      kind: "indicator",
      result: {
        raw: "FALSE",
        effective: "FALSE",
        reason: "evaluated",
        value: "0",
      },
    });
    expect(signal.result).toEqual(latchProof.nodes.signal);
    expect(signal.result.input_refs).toHaveLength(1);
    const evidence = indicatorRow("signal").getByRole("group", evidenceLabel);
    await expect(
      evidence.getByText("마지막 합성 평가 관측값 · 0 index", { exact: true }),
    ).toBeVisible();
    await expect(
      evidence.getByText("고정 비교 기준 · ≥ 10 index", { exact: true }),
    ).toBeVisible();
    await expect(evidence).not.toContainText(signal.result.input_refs[0]);

    const halt = frame.data.nodes.find((n) => n.node_id === "halt");
    expect(halt).toMatchObject({
      kind: "indicator",
      result: {
        raw: "UNKNOWN",
        effective: "UNKNOWN",
        reason: "invalid_input",
        value: null,
      },
    });
    expect(halt.result).toEqual(latchProof.nodes.halt);
    await expect(
      indicatorRow("halt").getByText("UNKNOWN / UNKNOWN", { exact: true }),
    ).toBeVisible();
    await expect(
      indicatorRow("halt").getByRole("group", evidenceLabel),
    ).toHaveCount(0);
    await expect(live.getByRole("group", evidenceLabel)).toHaveCount(1);
    expect(reads).toEqual([base + "/workflows", detailUrl]);
    expect(writes).toEqual([]);
    previewStage(
      "raw false and unknown retained latch labels from actual snapshot without writes",
    );
    console.log(
      JSON.stringify({
        result: "Real browser retained latch evidence remained read-only",
      }),
    );
  } else if (clipboardShortcutAcceptance) {
    const { saved } = clipboardShortcutAcceptance;
    const base = origin + "/api/v1/strategy";
    const overview = new Set(
      ["/dry-runs", "/dry-runs-stream"].flatMap((path) =>
        [1, 20].map((limit) => base + path + "?after=&limit=" + limit),
      ),
    );
    const reads = [];
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (url.startsWith(base + "/") && !overview.has(url))
        reads.push(url);
    });
    await page.setViewportSize({ width: 1440, height: 1250 });
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    const open = page.getByRole("button", {
      name: saved.name + " v1",
      exact: true,
    });
    await open.click();
    const name = page.getByLabel("Workflow 이름", { exact: true });
    await expect(name).toHaveValue(saved.name);
    const canvas = page.getByRole("region", {
      name: "Workflow 캔버스",
      exact: true,
    });
    const node = (id) =>
      canvas.locator('.react-flow__node[data-id="' + id + '"]');
    const copy = page.getByRole("button", { name: "선택 복사", exact: true });
    const paste = page.getByRole("button", { name: "붙여넣기", exact: true });
    const undo = page.getByRole("button", { name: "실행 취소", exact: true });
    const redo = page.getByRole("button", { name: "다시 실행", exact: true });
    const exportButton = page.getByRole("button", {
      name: "JSON 내보내기",
      exact: true,
    });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    async function exportGraph() {
      await exportButton.click();
      return JSON.parse(await json.inputValue());
    }
    // Observe handoff after the app handlers, then suppress native clipboard
    // and field history defaults in the disposable window. No contents accessed.
    await name.evaluate((field) => {
      window.addEventListener("keydown", (event) => {
        const key = event.key.toLowerCase();
        if (!event.ctrlKey && !event.metaKey) return;
        const clipboardChord = key === "c" || key === "v";
        const inField = event.target === field;
        const historyChord = inField && (key === "z" || key === "y");
        if (inField && clipboardChord)
          field.dataset.fixtureClipboardHandoff =
            (field.dataset.fixtureClipboardHandoff ?? "") +
            key +
            ":" +
            event.isTrusted +
            ":" +
            event.defaultPrevented +
            ";";
        if (historyChord)
          field.dataset.fixtureHistoryHandoff =
            (field.dataset.fixtureHistoryHandoff ?? "") +
            (event.shiftKey ? "shift+" : "") +
            key +
            ":" +
            event.isTrusted +
            ":" +
            event.defaultPrevented +
            ";";
        if (clipboardChord || historyChord) event.preventDefault();
      });
    });
    await expect(copy).toBeDisabled();
    await expect(paste).toBeDisabled();
    await expect(undo).toBeDisabled();
    expect(await exportGraph()).toEqual(saved);
    const dirty = { ...saved, name: "Unsaved clipboard shortcut fixture" };
    await name.fill(dirty.name);
    await node("hold").click();
    await node("nested").click({ modifiers: ["Control"] });
    await expect(page.getByText(/선택 2개$/)).toBeVisible();
    await expect(copy).toBeEnabled();
    await canvas.focus();
    await expect(canvas).toBeFocused();
    await page.keyboard.press("Control+c");
    await expect(paste).toBeEnabled();
    expect(await exportGraph()).toEqual(dirty);

    // Pasting with an armed private selection while typing must not edit the graph.
    await name.press("Control+v");
    await name.press("Control+c");
    await expect(name).toHaveAttribute(
      "data-fixture-clipboard-handoff",
      "v:true:false;c:true:false;",
    );
    expect(await exportGraph()).toEqual(dirty);
    previewStage("copied local selection; field kept native chord handoff");

    await canvas.focus();
    await page.keyboard.press("Control+v");
    await expect(canvas.locator(".react-flow__node")).toHaveCount(5);
    const pasted = await exportGraph();
    const duplicates = pasted.nodes.slice(dirty.nodes.length);
    const source = dirty.nodes.filter((entry) =>
      ["nested", "hold"].includes(entry.node_id),
    );
    expect(duplicates).toHaveLength(2);
    const remap = new Map();
    for (const [index, original] of source.entries()) {
      const copyId = duplicates[index].node_id;
      remap.set(original.node_id, copyId);
      await expect(node(copyId)).toHaveClass(/\bselected\b/);
    }
    const originalEdge = dirty.edges.find(
      (entry) => entry.target_node_id === "hold",
    );
    const copiedEdge = pasted.edges.at(-1);
    expect(
      new Set([
        ...pasted.nodes.map((entry) => entry.node_id),
        ...pasted.edges.map((entry) => entry.edge_id),
      ]).size,
    ).toBe(pasted.nodes.length + pasted.edges.length);
    expect(pasted).toEqual({
      ...dirty,
      nodes: [
        ...dirty.nodes,
        ...source.map((entry) => ({
          ...entry,
          node_id: remap.get(entry.node_id),
        })),
      ],
      edges: [
        ...dirty.edges,
        {
          ...originalEdge,
          edge_id: copiedEdge.edge_id,
          source_node_id: remap.get("nested"),
          target_node_id: remap.get("hold"),
        },
      ],
      presentation: {
        ...dirty.presentation,
        ...Object.fromEntries(
          source.map(({ node_id }) => {
            const { x, y } = dirty.presentation[node_id];
            return [remap.get(node_id), { x: x + 30, y: y + 30 }];
          }),
        ),
      },
    });
    async function canvasHistory(chord) {
      await canvas.focus();
      await expect(canvas).toBeFocused();
      await page.keyboard.press(chord);
    }
    await canvasHistory("Control+z");
    expect(await exportGraph()).toEqual(dirty);
    await expect(page.getByText(/선택 0개$/)).toBeVisible();
    await expect(undo).toBeEnabled();
    await expect(redo).toBeEnabled();
    // Both graph history directions are available while the text field owns the keys.
    await name.press("Control+z");
    await name.press("Control+Shift+z");
    await name.press("Control+y");
    await expect(name).toHaveAttribute(
      "data-fixture-history-handoff",
      "z:true:false;shift+z:true:false;y:true:false;",
    );
    expect(await exportGraph()).toEqual(dirty);
    await canvasHistory("Control+Shift+z");
    expect(await exportGraph()).toEqual(pasted);
    await expect(canvas.locator(".react-flow__node.selected")).toHaveCount(0);
    await expect(redo).toBeDisabled();
    await undo.click();
    expect(await exportGraph()).toEqual(dirty);
    await canvasHistory("Control+y");
    expect(await exportGraph()).toEqual(pasted);
    await canvasHistory("Control+z");
    await canvasHistory("Control+z");
    await expect(undo).toBeDisabled();
    expect(await exportGraph()).toEqual(saved);
    await open.click();
    await expect(paste).toBeDisabled();
    await expect(undo).toBeDisabled();
    await expect(redo).toBeDisabled();
    expect(await exportGraph()).toEqual(saved);
    previewStage(
      "verified exact graph, shared toolbar/keyboard history, and load reset",
    );

    const ports = page.locator("summary").filter({ hasText: /^포트 연결$/ });
    await ports.focus();
    await expect(ports).toBeFocused();
    await page.keyboard.press("Enter");
    const inspector = page.getByRole("region", {
      name: "편집기 포트 연결",
      exact: true,
    });
    await expect(inspector).toBeVisible();
    const field = (name) =>
      inspector.getByRole("combobox", { name, exact: true });
    const from = field("출발 노드");
    const output = field("출력 포트");
    const to = field("도착 노드");
    const input = field("입력 포트");
    const connect = inspector.getByRole("button", {
      name: "연결 추가",
      exact: true,
    });
    await expect(connect).toBeDisabled();
    async function chooseOption(control, value) {
      await expect(control).toBeFocused();
      const choices = await control
        .locator("option:enabled")
        .evaluateAll((options) => options.map((option) => option.value));
      const index = choices.indexOf(value);
      expect(index).toBeGreaterThanOrEqual(0);
      await page.keyboard.press("Home");
      for (let i = 0; i < index; i++) await page.keyboard.press("ArrowDown");
      await expect(control).toHaveValue(value);
    }
    for (const [control, value] of [
      [from, "nested"],
      [output, "result"],
      [to, "hold"],
      [input, "condition"],
    ]) {
      await page.keyboard.press("Tab");
      await chooseOption(control, value);
    }
    await page.keyboard.press("Tab");
    await expect(connect).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(inspector.getByRole("alert")).toHaveText(
      "이미 존재하는 연결입니다.",
    );
    expect(await exportGraph()).toEqual(saved);
    await expect(undo).toBeDisabled();

    await input.focus();
    await chooseOption(input, "activation");
    await page.keyboard.press("Tab");
    await expect(connect).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(inspector.getByRole("status")).toHaveText(
      "현재 초안에 연결을 추가했습니다.",
    );
    const connected = await exportGraph();
    const added = connected.edges.at(-1);
    expect(added.edge_id).toEqual(expect.any(String));
    expect(saved.edges.some((edge) => edge.edge_id === added.edge_id)).toBe(
      false,
    );
    expect(connected).toEqual({
      ...saved,
      edges: [
        ...saved.edges,
        {
          edge_id: added.edge_id,
          source_node_id: "nested",
          source_port: "result",
          target_node_id: "hold",
          target_port: "activation",
        },
      ],
    });
    await undo.click();
    await expect(undo).toBeDisabled();
    expect(await exportGraph()).toEqual(saved);
    await redo.click();
    expect(await exportGraph()).toEqual(connected);
    previewStage(
      "native keyboard added one exact edge; duplicate and ledger were unchanged",
    );

    await node("out").focus();
    await page.keyboard.press("Enter");
    await expect(node("out")).toHaveClass(/\bselected\b/);
    const disconnector = page.getByRole("region", {
      name: "편집기 연결 분리",
      exact: true,
    });
    const edgeId = disconnector.getByRole("combobox", {
      name: "삭제할 연결",
      exact: true,
    });
    const disconnect = disconnector.getByRole("button", {
      name: "선택한 연결 삭제",
      exact: true,
    });
    const peer = saved.edges.find(
      (edge) =>
        edge.source_node_id === "nested" && edge.target_node_id === "hold",
    );
    const edgeOption = (edge) =>
      edgeId.getByRole("option", {
        name:
          edge.source_node_id +
          "/" +
          edge.source_port +
          " → " +
          edge.target_node_id +
          "/" +
          edge.target_port +
          " · 연결 ID " +
          edge.edge_id,
        exact: true,
      });
    await expect(disconnect).toBeDisabled();
    await expect(edgeOption(peer)).toHaveAttribute("value", peer.edge_id);
    await expect(edgeOption(added)).toHaveAttribute("value", added.edge_id);

    await edgeId.focus();
    await chooseOption(edgeId, added.edge_id);
    await page.keyboard.press("Tab");
    await expect(disconnect).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(disconnector.getByRole("status")).toHaveText(
      "현재 초안에서 선택한 연결을 삭제했습니다.",
    );
    await expect(node("out")).toHaveClass(/\bselected\b/);
    expect(await exportGraph()).toEqual(saved);
    await expect(edgeOption(added)).toHaveCount(0);
    await expect(edgeOption(peer)).toHaveAttribute("value", peer.edge_id);
    await expect(disconnect).toBeDisabled();

    await undo.click();
    expect(await exportGraph()).toEqual(connected);
    await expect(edgeOption(added)).toHaveAttribute("value", added.edge_id);
    await expect(disconnect).toBeDisabled();
    await undo.click();
    await expect(undo).toBeDisabled();
    expect(await exportGraph()).toEqual(saved);
    await redo.click();
    expect(await exportGraph()).toEqual(connected);
    await redo.click();
    await expect(redo).toBeDisabled();
    expect(await exportGraph()).toEqual(saved);
    expect(reads).toEqual([base + "/workflows"]);
    expect(writes).toEqual([]);
    previewStage(
      "native keyboard disconnected only the chosen peer edge and exact history restored it",
    );
    console.log(
      JSON.stringify({
        result: "Real browser workflow clipboard shortcuts remained local",
      }),
    );
  } else if (nestedBranchAcceptance) {
    const { saved, runId, proof } = nestedBranchAcceptance;
    const [knownFalse, unknown] = proof.frames;
    const base = origin + "/api/v1/strategy";
    const run = base + "/dry-runs/" + encodeURIComponent(runId);
    const detailUrl = run + "/detail";
    const historyUrl = run + "/evaluations";
    const background = new Set([
      base + "/dry-runs",
      base + "/dry-runs-stream",
      run + "/stream",
      run + "/live-view",
    ]);
    const reads = [];
    const writes = [];
    page.on("request", (r) => {
      const url = r.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (r.method() !== "GET") writes.push(r.method());
      else if (url.startsWith(base + "/") && !background.has(url.split("?")[0]))
        reads.push(url);
    });
    const exact = (url) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === "GET",
      );
    const canvas = page.getByRole("region", {
      name: "Workflow 캔버스",
      exact: true,
    });
    const legend = canvas.locator(".workflow-path-legend");
    const stamp = legend.locator("time");
    const pin = saved.nodes.find((n) => n.node_id === "nested").config;
    function check(response) {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
    }
    async function arms(evaluated) {
      for (const edge of saved.edges.filter(
        (e) => e.source_node_id === "choose",
      )) {
        const group = canvas.locator(
          '.react-flow__edge[data-id="' + edge.edge_id + '"]',
        );
        const status = !evaluated
          ? "미평가 · UNEVALUATED"
          : edge.source_port === "unknown"
            ? "평가 경로"
            : "미선택 · SKIPPED";
        const label = edge.source_port.toUpperCase() + " · " + status;
        await expect(group.locator(".react-flow__edge-text")).toHaveText(label);
        await expect(group.locator(".react-flow__edge-text")).toBeVisible();
        expect(await group.getAttribute("aria-label")).toContain(label);
      }
    }
    async function latestCanvas() {
      await arms(true);
      await expect(legend).toContainText(
        "마지막 합성 평가 #2 · 서버 평가 시각",
      );
      await expect(stamp).toHaveAttribute(
        "datetime",
        unknown.state.evaluation_at,
      );
    }
    await page.setViewportSize({ width: 1440, height: 1250 });
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    await page
      .getByRole("button", { name: saved.name + " v1", exact: true })
      .click();
    await expect(
      canvas.getByRole("group", { name: "적용된 Workflow 참조", exact: true }),
    ).toHaveText("고정 v1 · " + pin.workflow_id);
    await arms(false);
    await expect(stamp).toHaveCount(0);
    expect(reads).toEqual([base + "/workflows"]);
    previewStage("pinned child before any accepted run proof");

    const [opened] = await Promise.all([
      exact(detailUrl),
      page
        .getByRole("button", {
          name: saved.name + " v1 · " + runId,
          exact: true,
        })
        .click(),
    ]);
    check(opened);
    previewStage("exact parent detail status accepted");
    const detail = await opened.json();
    expect(detail.definition).toEqual({
      data: saved,
      approval_hash: proof.parentHash,
    });
    expect(detail.state).toEqual(unknown.state);
    expect(detail.latest).toEqual(unknown);
    expect(detail.committed_enrolled).toBe(false);
    expect(detail.reservation_status).toBe("imported");
    expect(detail.latest.nodes.nested).toMatchObject({
      raw: "UNKNOWN",
      effective: "UNKNOWN",
      reason: "child:condition_result",
      input_refs: [],
    });
    expect(detail.latest.nodes.choose).toMatchObject({
      raw: "UNKNOWN",
      effective: "UNKNOWN",
      reason: "branch",
      selected_port: null,
    });
    expect(detail.latest.nodes["on-unknown"].effective).toBe("TRUE");
    expect(detail.latest.nodes["on-false"].effective).toBe("SKIPPED");
    expect(detail.latest.nodes["on-true"].effective).toBe("SKIPPED");
    expect(detail.latest.source_quality_ok).toBe(false);
    await latestCanvas();
    expect(reads).toEqual([base + "/workflows", detailUrl]);
    previewStage("ordinary UNKNOWN proof and named canvas arms accepted");

    const [history] = await Promise.all([
      exact(historyUrl),
      page.getByRole("button", { name: "이력 조회", exact: true }).click(),
    ]);
    check(history);
    const historyPage = await history.json();
    expect(historyPage).toEqual({
      data: [knownFalse, unknown],
      next_cursor: null,
    });
    expect(historyPage.data[0].nodes.choose).toMatchObject({
      raw: "FALSE",
      effective: "FALSE",
      reason: "branch",
      selected_port: null,
    });
    expect(historyPage.data[0].nodes["on-false"].effective).toBe("TRUE");
    expect(historyPage.data[0].nodes["on-unknown"].effective).toBe("SKIPPED");
    expect(historyPage.data[0].source_quality_ok).toBe(true);
    await expect(
      page.getByText("실행 이력 (2)", { exact: true }),
    ).toBeVisible();
    await latestCanvas();
    expect(reads).toEqual([base + "/workflows", detailUrl, historyUrl]);
    expect(writes).toEqual([]);
    previewStage(
      "same-run prior FALSE read did not replace current UNKNOWN canvas",
    );
    console.log(
      JSON.stringify({
        result:
          "Real pinned child ordinary branch distinguished UNKNOWN from FALSE",
      }),
    );
  } else if (branchEdgeAcceptance) {
    const { saved, runId, branchProof } = branchEdgeAcceptance;
    const base = origin + "/api/v1/strategy";
    const runPath = base + "/dry-runs/" + encodeURIComponent(runId);
    const detailUrl = runPath + "/detail";
    const streamUrl = runPath + "/stream";
    // Observe only this page's existing authorized EventSource; never inject frames.
    const cdp = await context.newCDPSession(page);
    const streamIds = new Set();
    const frames = [];
    cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
      if (request.url === streamUrl) streamIds.add(requestId);
    });
    cdp.on(
      "Network.eventSourceMessageReceived",
      ({ requestId, eventName, data }) => {
        if (!streamIds.has(requestId)) return;
        if (eventName !== "workflow.snapshot" && eventName !== "heartbeat")
          return;
        const frame = JSON.parse(data);
        const view = frame.data;
        frames.push({
          requestId,
          eventName,
          mode: frame.mode,
          seq: frame.sequence,
          asOf: frame.as_of,
          hasPayload: Object.hasOwn(frame, "data"),
          runId: view?.run_id,
          workflowId: view?.workflow_id,
          version: view?.workflow_version,
          pin: view?.approval_hash,
          ordinal: view?.evaluation_seq,
          evaluationAt: view?.evaluation_at,
        });
      },
    );
    await cdp.send("Network.enable");
    const writes = [];
    const reads = [];
    const background = new Set([
      base + "/dry-runs",
      base + "/dry-runs-stream",
      runPath + "/stream",
      runPath + "/live-view",
    ]);
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (url.startsWith(base + "/") && !background.has(url.split("?")[0]))
        reads.push(url);
    });
    await page.setViewportSize({ width: 1440, height: 1250 });
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    await page
      .getByRole("button", { name: saved.name + " v1", exact: true })
      .click();
    const canvas = page.locator(".workflow-canvas");
    const labels = {
      case_1: "case_1",
      case_2: "case_2",
      default: "default",
      unknown: "UNKNOWN",
    };
    async function assertCanvas(verified) {
      for (const definition of saved.edges) {
        const edge = canvas.locator(
          '.react-flow__edge[data-id="' + definition.edge_id + '"]',
        );
        const path = edge.locator("path.react-flow__edge-path");
        await expect(path).toBeVisible();
        const marker = await path.evaluate((line) => {
          const ref = line.getAttribute("marker-end")?.match(/#([^'")]+)/)?.[1];
          const svg = ref ? document.getElementById(ref) : null;
          return {
            marker: svg?.tagName,
            orient: svg?.getAttribute("orient"),
            shape: !!svg?.querySelector("path, polyline, polygon"),
            applied: globalThis.getComputedStyle(line).markerEnd !== "none",
          };
        });
        expect(marker).toMatchObject({
          marker: "marker",
          shape: true,
          applied: true,
        });
        expect(["auto", "auto-start-reverse"]).toContain(marker.orient);
        const inbound = definition.target_node_id === "switch";
        if (!inbound && definition.source_node_id !== "switch") continue;
        const port = inbound ? definition.target_port : definition.source_port;
        // CASE 1 was evaluated FALSE before CASE 2 was selected; both inputs were examined.
        const picked =
          inbound || port === branchProof.nodes.switch.selected_port;
        const status = !verified
          ? "미평가 · UNEVALUATED"
          : picked
            ? "평가 경로"
            : "미선택 · SKIPPED";
        const label = labels[port] + " · " + status;
        await expect(edge.locator(".react-flow__edge-text")).toHaveText(label);
        await expect(edge.locator(".react-flow__edge-text")).toBeVisible();
        const aria = await edge.getAttribute("aria-label");
        expect(aria).toContain(definition.source_node_id);
        expect(aria).toContain(definition.target_node_id);
        expect(aria).toContain(label);
      }
    }

    const legend = canvas.locator(".workflow-path-legend");
    const stamp = legend.locator("time");
    async function noCanvasStamp() {
      await expect(legend).not.toContainText(
        /마지막 합성 평가|서버 평가 시각|평가 시각 확인 불가/,
      );
      await expect(stamp).toHaveCount(0);
    }
    await assertCanvas(false);
    await noCanvasStamp();
    expect(reads).toEqual([base + "/workflows"]);
    const loading = page.waitForResponse(detailUrl);
    const streamOpen = page.waitForResponse(streamUrl);
    await page
      .getByRole("button", { name: saved.name + " v1 · " + runId, exact: true })
      .click();
    const response = await loading;
    expect(response.status()).toBe(200);
    expect(response.headers()["cache-control"]).toBe("no-store");
    const detail = await response.json();
    expect(detail.definition.data).toEqual(saved);
    expect(detail.latest).toEqual(branchProof);
    expect(detail.state.stopped).toBe(false);
    expect(detail.latest.state.evaluation_seq).toBe(1);
    expect(detail.latest.nodes.switch.selected_port).toBe("case_2");
    const evaluationAt = detail.latest.state.evaluation_at;
    expect(Number.isFinite(Date.parse(evaluationAt))).toBe(true);
    expect(detail.state.evaluation_at).toBe(evaluationAt);
    async function checkCanvasStamp() {
      await expect(legend).toContainText(
        "마지막 합성 평가 #1 · 서버 평가 시각",
      );
      await expect(stamp).toBeVisible();
      await expect(stamp).toHaveAttribute("datetime", evaluationAt);
      await expect(stamp).toHaveText(evaluationAt);
    }
    await assertCanvas(true);
    await checkCanvasStamp();
    const live = page.getByLabel("실시간 실행 상태", { exact: true });
    const confirmed = live.getByText(/서버 확인 \d{4}-\d{2}-\d{2}T/);
    const acceptedStamp = live
      .getByText(/상태 스냅샷 수신 기준/)
      .locator("time");
    const firstSnapshot = () =>
      frames.find((f) => f.eventName === "workflow.snapshot");
    await expect.poll(() => !!firstSnapshot()).toBe(true);
    const headers = await streamOpen;
    expect(headers.status()).toBe(200);
    expect(headers.headers()["content-type"]).toMatch(/^text\/event-stream\b/);
    expect(headers.headers()["cache-control"]).toBe("no-store");
    const snapshot = firstSnapshot();
    expect(snapshot).toMatchObject({
      mode: "DRY_RUN",
      seq: 0,
      hasPayload: true,
      runId,
      workflowId: saved.workflow_id,
      version: saved.workflow_version,
      pin: detail.definition.approval_hash,
      ordinal: 1,
      evaluationAt,
    });
    expect(Number.isFinite(Date.parse(snapshot.asOf))).toBe(true);
    expect(snapshot.asOf).not.toBe(evaluationAt);
    await expect(acceptedStamp).toHaveText(snapshot.asOf);
    await expect(acceptedStamp).toHaveAttribute("datetime", snapshot.asOf);
    await expect(confirmed).toContainText("SSE 연결");

    // On the same stream, a real heartbeat advances contact only, not the payload.
    await expect
      .poll(async () => {
        const contact = await confirmed.textContent();
        return frames.some(
          (f) =>
            f.requestId === snapshot.requestId &&
            f.eventName === "heartbeat" &&
            f.mode === "DRY_RUN" &&
            f.seq === snapshot.seq &&
            !f.hasPayload &&
            Date.parse(f.asOf) > Date.parse(snapshot.asOf) &&
            contact?.includes(f.asOf),
        );
      })
      .toBe(true);
    await expect(acceptedStamp).toHaveText(snapshot.asOf);
    await expect(acceptedStamp).toHaveAttribute("datetime", snapshot.asOf);
    await expect(confirmed).not.toContainText(evaluationAt);
    await expect(live.getByText(/서버 평가 순번 1 · v1/)).toBeVisible();
    await checkCanvasStamp();
    await cdp.detach();
    previewStage(
      "genuine snapshot and heartbeat kept frame, contact and evaluation times separate",
    );

    await canvas.locator('.react-flow__node[data-id="a"]').click();
    await page.getByText("고급 설정 JSON", { exact: true }).click();
    const changed = {
      ...saved.nodes.find((n) => n.node_id === "a").config,
      threshold: "99",
    };
    await page
      .getByLabel("노드 설정 JSON", { exact: true })
      .fill(JSON.stringify(changed));
    await page.getByRole("button", { name: "설정 적용", exact: true }).click();
    await assertCanvas(false);
    await noCanvasStamp();
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    await assertCanvas(true);
    await checkCanvasStamp();
    expect(reads).toEqual([base + "/workflows", detailUrl]);
    expect(writes).toEqual([]);
    previewStage(
      "branch and timestamp proof reset and undo restored with no extra reads",
    );
    console.log(
      JSON.stringify({
        result: "Real browser branch edge status matched fixture proof",
      }),
    );
  } else if (childNameAcceptance) {
    const { saved, childDefinitions } = childNameAcceptance;
    const { pinned, later } = childDefinitions;
    const list = origin + "/api/v1/strategy/workflows";
    const reads = [];
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (
        url === list ||
        url.startsWith(list + "?") ||
        url.startsWith(list + "/")
      )
        reads.push(url);
    });
    await page.setViewportSize({ width: 1440, height: 1200 });
    const initial = page.waitForResponse(list);
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    const catalog = await initial;
    expect(catalog.status()).toBe(200);
    const items = (await catalog.json()).data;
    expect(
      items.filter((r) => r.data.workflow_id === pinned.data.workflow_id),
    ).toEqual([later]);
    await page
      .getByRole("button", { name: saved.name + " v1", exact: true })
      .click();

    const name = page.getByLabel("Workflow 이름", { exact: true });
    await expect(name).toHaveValue(saved.name);
    let dirty = {
      ...saved,
      name: "Keep a dirty parent while inspecting a child name",
    };
    await name.fill(dirty.name);
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const exportButton = page.getByRole("button", {
      name: "JSON 내보내기",
      exact: true,
    });
    async function exportGraph() {
      await exportButton.click();
      return JSON.parse(await json.inputValue());
    }
    const nested = page.locator('.react-flow__node[data-id="nested"]');
    const out = page.locator('.react-flow__node[data-id="out"]');
    const badge = nested.getByRole("group", {
      name: "적용된 Workflow 참조",
      exact: true,
    });
    const preview = page.getByRole("region", {
      name: "고정 하위 Workflow",
      exact: true,
    });
    const childReads = [];

    function pin(record) {
      return {
        workflow_id: record.data.workflow_id,
        workflow_version: record.data.workflow_version,
        approval_hash: record.approval_hash,
      };
    }
    function edited(record) {
      return {
        ...dirty,
        nodes: dirty.nodes.map((node) =>
          node.node_id === "nested" ? { ...node, config: pin(record) } : node,
        ),
      };
    }
    async function assertCard(record, verified) {
      const { workflow_version, name, workflow_id } = record.data;
      await expect(badge).toContainText(
        "고정 v" + workflow_version + " · " + workflow_id,
      );
      expect(await badge.getAttribute("title")).toContain(workflow_id);
      for (const candidate of [pinned, later]) {
        const label = badge.getByText(candidate.data.name, { exact: true });
        if (verified && candidate.data.name === name)
          await expect(label).toBeVisible();
        else await expect(label).toHaveCount(0);
      }
      if (verified) expect(await badge.getAttribute("title")).toContain(name);
      await expect(
        nested.getByText("UNEVALUATED", { exact: true }),
      ).toBeVisible();
    }
    async function verify(record) {
      const { workflow_id, workflow_version } = record.data;
      const url =
        list +
        "/" +
        encodeURIComponent(workflow_id) +
        "?version=" +
        workflow_version;
      const pending = page.waitForResponse(url);
      await preview
        .getByRole("button", { name: "하위 그래프 조회", exact: true })
        .click();
      const response = await pending;
      childReads.push(url);
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      expect(await response.json()).toEqual(record);
    }
    async function stage(record) {
      const config = page.getByLabel("노드 설정 JSON", { exact: true });
      if (!(await config.isVisible()))
        await page.getByText("고급 설정 JSON", { exact: true }).click();
      await config.fill(JSON.stringify(pin(record)));
    }
    const apply = page.getByRole("button", { name: "설정 적용", exact: true });
    const undo = page.getByRole("button", { name: "실행 취소", exact: true });

    await assertCard(pinned, false);
    await nested.click();
    await assertCard(pinned, false);
    expect(reads).toEqual([list]);
    await verify(pinned);
    await assertCard(pinned, true);
    dirty = {
      ...dirty,
      name: "Keep a second parent rename after verification",
    };
    await name.fill(dirty.name);
    await assertCard(pinned, true);
    expect(await exportGraph()).toEqual(dirty);
    await out.click();
    await assertCard(pinned, false);
    await nested.click();
    await assertCard(pinned, false);
    expect(reads).toEqual([list, ...childReads]);
    previewStage("exact v1 name shown, then cleared by selection");

    await verify(pinned);
    await assertCard(pinned, true);
    await stage(later);
    await assertCard(pinned, true);
    await apply.click();
    await assertCard(later, false);
    expect(await exportGraph()).toEqual(edited(later));
    expect(reads).toEqual([list, ...childReads]);
    await verify(later);
    await assertCard(later, true);
    await undo.click();
    await assertCard(pinned, false);
    expect(await exportGraph()).toEqual(dirty);
    expect(reads).toEqual([list, ...childReads]);
    previewStage("local repin and undo invalidated the verified names");

    expect(writes).toEqual([]);
    previewStage("exact name remained transient with no fallback or writes");
    console.log(
      JSON.stringify({
        result: "Real browser verified child name remained transient",
      }),
    );
  } else if (childCardAcceptance) {
    const { saved, childDefinitions } = childCardAcceptance;
    const { pinned, later } = childDefinitions;
    const list = origin + "/api/v1/strategy/workflows";
    const reads = [];
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (
        url === list ||
        url.startsWith(list + "?") ||
        url.startsWith(list + "/")
      )
        reads.push(url);
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    const initial = page.waitForResponse(list);
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    const catalog = await initial;
    expect(catalog.status()).toBe(200);
    expect(catalog.headers()["cache-control"]).toBe("no-store");
    const childRecords = (await catalog.json()).data.filter(
      (record) => record.data.workflow_id === pinned.data.workflow_id,
    );
    // The actual owner-visible catalog advertises latest v2, not the retained pin.
    expect(childRecords).toEqual([later]);
    await page
      .getByRole("button", { name: saved.name + " v1", exact: true })
      .click();

    const nested = page.locator('.react-flow__node[data-id="nested"]');
    const out = page.locator('.react-flow__node[data-id="out"]');
    const badgeName = { name: "적용된 Workflow 참조", exact: true };
    const badge = nested.getByRole("group", badgeName);
    const unevaluated = nested.getByText("UNEVALUATED", { exact: true });
    async function assertCard(record) {
      await expect(badge).toHaveText(
        "고정 v" +
          record.data.workflow_version +
          " · " +
          record.data.workflow_id,
      );
      await expect(unevaluated).toBeVisible();
      await expect(badge).not.toContainText("UNEVALUATED");
      await expect(nested).not.toContainText(later.data.name);
      await expect(nested).not.toContainText(pinned.data.name);
    }
    await assertCard(pinned);
    await expect(out.getByRole("group", badgeName)).toHaveCount(0);
    previewStage(
      "retained card pin visible independently of the newer catalog",
    );

    const name = page.getByLabel("Workflow 이름", { exact: true });
    await expect(name).toHaveValue(saved.name);
    const dirty = {
      ...saved,
      name: "Keep original parent edits during local repin",
    };
    await name.fill(dirty.name);
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const exportButton = page.getByRole("button", {
      name: "JSON 내보내기",
      exact: true,
    });
    async function exportGraph() {
      await exportButton.click();
      return JSON.parse(await json.inputValue());
    }

    await nested.click();
    await page.getByText("고급 설정 JSON", { exact: true }).click();
    const config = {
      workflow_id: later.data.workflow_id,
      workflow_version: later.data.workflow_version,
      approval_hash: later.approval_hash,
    };
    await page
      .getByLabel("노드 설정 JSON", { exact: true })
      .fill(JSON.stringify(config));
    await assertCard(pinned);
    expect(await exportGraph()).toEqual(dirty);
    expect(reads).toEqual([list]);

    await page.getByRole("button", { name: "설정 적용", exact: true }).click();
    const repinned = {
      ...dirty,
      nodes: dirty.nodes.map((node) =>
        node.node_id === "nested" ? { ...node, config } : node,
      ),
    };
    await assertCard(later);
    expect(await exportGraph()).toEqual(repinned);
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    await assertCard(pinned);
    expect(await exportGraph()).toEqual(dirty);
    await page.getByRole("button", { name: "다시 실행", exact: true }).click();
    await assertCard(later);
    expect(await exportGraph()).toEqual(repinned);
    expect(reads).toEqual([list]);
    expect(writes).toEqual([]);
    previewStage("applied pin and undo/redo verified without extra requests");
    console.log(
      JSON.stringify({
        result: "Real browser fixed child card remained read-only",
      }),
    );
  } else if (childDragAcceptance) {
    const { saved, childDefinitions } = childDragAcceptance;
    const { pinned, later } = childDefinitions;
    const list = origin + "/api/v1/strategy/workflows";
    const path = list + "/" + encodeURIComponent(pinned.data.workflow_id);
    const reads = [];
    const writes = [];
    page.on("request", (request) => {
      const url = request.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (
        url === list ||
        url.startsWith(list + "?") ||
        url.startsWith(list + "/")
      )
        reads.push(url);
    });
    await page.setViewportSize({ width: 1440, height: 1700 });
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    await page
      .getByRole("button", { name: saved.name + " v1", exact: true })
      .click();
    const name = page.getByLabel("Workflow 이름", { exact: true });
    await expect(name).toHaveValue(saved.name);
    const dirty = { ...saved, name: "Keep a dirty parent while dragging" };
    await name.fill(dirty.name);
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const exportButton = page.getByRole("button", {
      name: "JSON 내보내기",
      exact: true,
    });
    async function exportGraph() {
      await exportButton.click();
      return JSON.parse(await json.inputValue());
    }
    async function checkedRead(url, trigger) {
      const pending = page.waitForResponse(url);
      await trigger();
      const response = await pending;
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response;
    }
    previewStage("dirty parent loaded");

    const start = reads.length;
    const search = page.getByLabel("Workflow 검색", { exact: true });
    await search.fill(later.data.name);
    const searched = await checkedRead(
      (response) =>
        response.url().startsWith(list + "?") &&
        new URL(response.url()).searchParams.get("search") === later.data.name,
      () =>
        search
          .locator("..")
          .getByRole("button", { name: "검색", exact: true })
          .click(),
    );
    expect((await searched.json()).data).toEqual([later]);
    const zone = page.getByRole("region", { name: "저장 Workflow 삽입" });
    const source = zone.getByRole("combobox", {
      name: "삽입할 Workflow",
      exact: true,
    });
    await source.selectOption(later.data.workflow_id);
    expect(reads.slice(start)).toEqual([searched.url()]);
    const refs = await checkedRead(path + "/references", () =>
      zone
        .getByRole("button", { name: "삽입 후보 버전 조회", exact: true })
        .click(),
    );
    const metadata = await refs.json();
    expect(metadata.versions).toMatchObject([
      {
        version: 2,
        latest: true,
        archived: false,
        approval_hash: later.approval_hash,
      },
      {
        version: 1,
        latest: false,
        archived: false,
        approval_hash: pinned.approval_hash,
      },
    ]);
    const version = zone.getByRole("combobox", {
      name: "삽입할 저장 버전",
      exact: true,
    });
    await expect(version).toHaveValue("");
    await version.selectOption("1");
    await expect(zone.locator('[draggable="true"]')).toHaveCount(0);
    expect(reads.slice(start)).toEqual([searched.url(), refs.url()]);
    const exact = await checkedRead(path + "?version=1", () =>
      zone.getByRole("button", { name: "삽입 버전 확인", exact: true }).click(),
    );
    expect(await exact.json()).toEqual(pinned);
    expect(await exportGraph()).toEqual(dirty);
    const drag = zone.getByText("저장 Workflow를 캔버스로 끌기", {
      exact: true,
    });
    await expect(drag).toHaveAttribute("draggable", "true");
    previewStage("retained pin verified");

    const canvas = page.locator(".workflow-canvas");
    const pane = canvas.locator(".react-flow__pane");
    const nodes = canvas.locator(".react-flow__node");
    await expect(nodes).toHaveCount(dirty.nodes.length);
    const dropPoint = { x: 140, y: 100 };
    // Keep source and target visible together. Locator dragTo may scroll
    // between the two, leaving no physical pointer motion on the screen.
    await drag.scrollIntoViewIfNeeded();
    await pane.scrollIntoViewIfNeeded();
    const sourceBox = await drag.boundingBox();
    const targetBox = await pane.boundingBox();
    expect(sourceBox && targetBox).toBeTruthy();
    const from = {
      x: sourceBox.x + sourceBox.width / 2,
      y: sourceBox.y + sourceBox.height / 2,
    };
    const to = { x: targetBox.x + dropPoint.x, y: targetBox.y + dropPoint.y };
    previewStage("pointer source/target " + JSON.stringify([from, to]));
    const hit = await page.evaluate(
      ([from, to]) => ({
        source: !!document
          .elementFromPoint(from.x, from.y)
          ?.closest(".strategy-drag-source"),
        canvas: !!document
          .elementFromPoint(to.x, to.y)
          ?.closest(".workflow-canvas"),
      }),
      [from, to],
    );
    expect(hit).toEqual({ source: true, canvas: true });
    await page.evaluate(() => {
      window.__fixtureDragEvents = [];
      for (const name of [
        "dragstart",
        "dragenter",
        "dragover",
        "drop",
        "dragend",
      ]) {
        document.addEventListener(
          name,
          (event) => {
            if (
              window.__fixtureDragEvents.length < 16 ||
              name === "drop" ||
              name === "dragend"
            )
              window.__fixtureDragEvents.push([
                name,
                event.clientX,
                event.clientY,
              ]);
          },
          { capture: true, passive: true },
        );
      }
    });
    await page.mouse.move(from.x, from.y);
    await page.mouse.down();
    await page.mouse.move(from.x - 10, from.y, { steps: 3 });
    await page.mouse.move(to.x - 2, to.y, { steps: 12 });
    await page.mouse.move(to.x, to.y);
    await page.mouse.up();
    const events = await page.evaluate(() => window.__fixtureDragEvents);
    previewStage("native event trace " + JSON.stringify(events));
    expect(events.map(([event]) => event)).toEqual(
      expect.arrayContaining(["dragstart", "dragover", "drop", "dragend"]),
    );
    await expect(nodes).toHaveCount(dirty.nodes.length + 1);
    previewStage("browser drag inserted one node");
    const dropped = await exportGraph();
    const { node_id: newId } = dropped.nodes.at(-1);
    expect(dirty.nodes.map((node) => node.node_id)).not.toContain(newId);
    expect(pinned.data.nodes.map((node) => node.node_id)).not.toContain(newId);
    const placed = dropped.presentation[newId];
    expect(Number.isFinite(placed.x) && Number.isFinite(placed.y)).toBe(true);
    expect(dropped).toEqual({
      ...dirty,
      nodes: [
        ...dirty.nodes,
        {
          node_id: newId,
          node_type: "workflow_condition",
          node_schema_version: 1,
          config: {
            workflow_id: pinned.data.workflow_id,
            workflow_version: pinned.data.workflow_version,
            approval_hash: pinned.approval_hash,
          },
        },
      ],
      presentation: { ...dirty.presentation, [newId]: placed },
    });
    const rendered = await canvas
      .locator('.react-flow__node[data-id="' + newId + '"]')
      .boundingBox();
    const area = await pane.boundingBox();
    expect(rendered && area).toBeTruthy();
    expect(Math.abs(rendered.x - area.x - dropPoint.x)).toBeLessThan(5);
    expect(Math.abs(rendered.y - area.y - dropPoint.y)).toBeLessThan(5);

    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    expect(await exportGraph()).toEqual(dirty);
    await page.getByRole("button", { name: "다시 실행", exact: true }).click();
    expect(await exportGraph()).toEqual(dropped);
    expect(reads.slice(start)).toEqual([
      searched.url(),
      refs.url(),
      exact.url(),
    ]);
    expect(writes).toEqual([]);
    previewStage("pin and single undo step verified");
    console.log(
      JSON.stringify({
        result: "Real browser saved child drag remained local",
      }),
    );
  } else if (childPreviewAcceptance) {
    const { saved, childDefinitions } = childPreviewAcceptance;
    const { pinned, later } = childDefinitions;
    const base = origin + "/api/v1/strategy/workflows/";
    const reads = [];
    const writes = [];
    page.on("request", (request) => {
      if (!request.url().startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (request.url().startsWith(base)) reads.push(request.url());
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    previewStage("owner page loaded");
    await page
      .getByRole("button", { name: saved.name + " v1", exact: true })
      .click();
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    async function exportGraph() {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(await json.inputValue());
    }
    await expect(name).toHaveValue(saved.name);
    previewStage("parent loaded");
    const dirty = { ...saved, name: "Keep parent draft during child lookup" };
    await name.fill(dirty.name);

    const open = page.getByRole("button", {
      name: "하위 그래프 조회",
      exact: true,
    });
    const result = page.getByRole("region", { name: "하위 그래프 조회 결과" });
    const nested = page.locator('.react-flow__node[data-id="nested"]');
    const start = reads.length;
    await nested.click();
    await expect(open).toBeVisible();
    previewStage("parent node selected");
    await expect(result).toHaveCount(0);

    const nodeConfig = saved.nodes.find((n) => n.node_id === "nested").config;
    function readPin(record) {
      return {
        ...nodeConfig,
        workflow_id: record.data.workflow_id,
        workflow_version: record.data.workflow_version,
        approval_hash: record.approval_hash,
      };
    }
    async function stage(record) {
      const editor = page.getByLabel("노드 설정 JSON", { exact: true });
      if (!(await editor.isVisible()))
        await page.getByText("고급 설정 JSON", { exact: true }).click();
      const value = JSON.stringify(readPin(record), null, 2);
      await editor.fill(value);
      return { editor, value };
    }
    async function preview(record, status) {
      const { workflow_id, workflow_version } = record.data;
      const url =
        base + encodeURIComponent(workflow_id) + "?version=" + workflow_version;
      const pending = page.waitForResponse(url);
      await open.click();
      const response = await pending;
      expect(response.status()).toBe(status);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return { response, url };
    }

    const staged = await stage(later);
    expect(await exportGraph()).toEqual(dirty);
    expect(reads.slice(start)).toEqual([]);
    const original = await preview(pinned, 200);
    expect(await original.response.json()).toEqual(pinned);
    previewStage("exact child response verified");
    await expect(result).toContainText(pinned.data.name);
    await expect(result).toContainText(pinned.data.workflow_id);
    await expect(result).toContainText("v1");
    await expect(result).toContainText(pinned.approval_hash);
    await expect(result).toContainText("노드 2개 · 연결 1개");
    await expect(
      result.getByRole("list", { name: "하위 노드" }).getByRole("listitem"),
    ).toHaveText([
      "original-fixture-node · indicator",
      "out · condition_result",
    ]);
    await expect(
      result.getByRole("list", { name: "하위 연결" }).getByRole("listitem"),
    ).toHaveText([
      "original-fixture-node-out-result-condition · original-fixture-node [result] → out [condition]",
    ]);
    await expect(result).not.toContainText(later.data.name);
    await expect(result).not.toContainText("original-private-fixture-signal");
    await expect(result).not.toContainText("17.125");
    await expect(staged.editor).toHaveValue(staged.value);
    expect(await exportGraph()).toEqual(dirty);
    expect(reads.slice(start)).toEqual([original.url]);

    await page.locator('.react-flow__node[data-id="out"]').click();
    await expect(result).toHaveCount(0);
    await nested.click();
    await expect(result).toHaveCount(0);
    const undo = page.getByRole("button", { name: "실행 취소", exact: true });
    await undo.click();
    expect(await exportGraph()).toEqual(saved);
    await page.getByRole("button", { name: "다시 실행", exact: true }).click();
    expect(await exportGraph()).toEqual(dirty);
    expect(reads.slice(start)).toEqual([original.url]);
    previewStage("dirty editor and no fallback verified");
    expect(writes).toEqual([]);
    console.log(
      JSON.stringify({
        result: "Real browser pinned child preview remained read-only",
      }),
    );
  } else if (retirementAcceptance) {
    const { saved, unpinned, retirementPin } = retirementAcceptance;
    const base = origin + "/api/v1/strategy/workflows/";
    const reservationEndpoint = origin + "/api/v1/strategy/run-reservations";
    const reservationPath = reservationEndpoint + "?";
    const reads = [];
    const reservationReads = [];
    const writes = [];
    const dialogs = [];
    page.on("request", (request) => {
      if (!request.url().startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      else if (request.url().startsWith(base)) reads.push(request.url());
      else if (
        request.url() === reservationEndpoint ||
        request.url().startsWith(reservationPath)
      )
        reservationReads.push(request.url());
    });
    page.on("dialog", async (dialog) => {
      dialogs.push(dialog.type());
      await dialog.dismiss();
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.goto(origin + "/workflows");
    await page
      .getByLabel("Workflow 검색")
      .locator("..")
      .getByRole("button", { name: "검색", exact: true })
      .click();
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const retire = page.getByRole("button", { name: "보관", exact: true });
    const panel = page.getByRole("region", { name: "Workflow 보관" });
    const blockers = panel.getByRole("region", {
      name: "저장본 실행 예약 차단 근거",
      exact: true,
    });
    async function reservationProof(graph) {
      const url =
        reservationPath +
        "blocking_workflow_id=" +
        encodeURIComponent(graph.workflow_id);
      const previous = reservationReads.length;
      const pending = page.waitForResponse(url);
      await blockers
        .getByRole("button", { name: "내 미해제 실행 예약 조회", exact: true })
        .click();
      const response = await pending;
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      expect(reservationReads.slice(previous)).toEqual([url]);
      return response.json();
    }
    async function open(graph) {
      await page
        .getByRole("button", {
          name: graph.name + " v" + graph.workflow_version,
          exact: true,
        })
        .click();
      await expect(name).toHaveValue(graph.name);
    }
    async function advisory(graph) {
      const url = base + graph.workflow_id + "/references";
      const start = reads.length;
      const pending = page.waitForResponse(url);
      await page
        .getByRole("button", { name: "참조 및 버전 조회", exact: true })
        .click();
      const response = await pending;
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      expect(reads.slice(start)).toEqual([url]);
      return response.json();
    }
    async function exportGraph() {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(await json.inputValue());
    }

    await open(saved);
    const dirty = { ...saved, name: "Keep dirty retirement fixture" };
    await name.fill(dirty.name);
    expect(await exportGraph()).toEqual(dirty);
    const blocked = await advisory(saved);
    expect(blocked.versions[0]).toMatchObject({
      version: 2,
      latest: true,
      blocked: false,
    });
    expect(blocked.versions[1]).toMatchObject({
      version: 1,
      latest: false,
      blocked: true,
    });
    expect(blocked.draft_incoming[0]).toMatchObject({
      node_id: null,
      target_version: 1,
    });
    expect(blocked.retirement_blocked).toBe(true);
    await expect(retire).toBeDisabled();
    await expect(panel).toContainText("보관 잠금");
    expect(reservationReads).toEqual([]);
    expect(await reservationProof(saved)).toMatchObject({
      data: [
        {
          run_id: retirementPin,
          workflow_id: saved.workflow_id,
          workflow_version: 1,
          status: "reserved",
          released_at: null,
        },
      ],
      next_cursor: null,
    });
    await expect(blockers.getByRole("listitem")).toHaveText([
      retirementPin + " · " + saved.workflow_id + " v1 · reserved",
    ]);
    await expect(retire).toBeDisabled();
    expect(dialogs).toEqual([]);
    expect(await exportGraph()).toEqual(dirty);
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    expect(await exportGraph()).toEqual(saved);
    await page.getByRole("button", { name: "다시 실행", exact: true }).click();
    expect(await exportGraph()).toEqual(dirty);

    await open(unpinned);
    await expect(retire).toBeDisabled();
    expect(reads.filter((url) => url.endsWith("/references"))).toEqual([
      base + saved.workflow_id + "/references",
    ]);
    const allowed = await advisory(unpinned);
    expect(allowed.retirement_blocked).toBe(false);
    await expect(blockers).toHaveCount(0);
    await expect(page.getByText(retirementPin, { exact: false })).toHaveCount(
      0,
    );
    await expect(retire).toBeEnabled();
    await expect(panel).toContainText("보관 잠금 없음");
    const clearDirty = {
      ...unpinned,
      name: "Keep cancelled retirement fixture",
    };
    await name.fill(clearDirty.name);
    await retire.click();
    expect(dialogs).toEqual(["confirm"]);
    expect(await exportGraph()).toEqual(clearDirty);
    expect(reservationReads).toEqual([
      reservationPath +
        "blocking_workflow_id=" +
        encodeURIComponent(saved.workflow_id),
    ]);
    expect(writes).toEqual([]);
    console.log(
      JSON.stringify({
        result: "Real browser retirement advisory remained read-only",
      }),
    );
  } else if (comparisonAcceptance) {
    const { saved, pair } = comparisonAcceptance;
    const base = origin + "/api/v1/strategy/workflows/" + saved.workflow_id;
    const requests = [];
    const writes = [];
    page.on("request", (request) => {
      if (!request.url().startsWith(origin + "/api/")) return;
      if (request.method() !== "GET") writes.push(request.method());
      // The dashboard shell independently polls its signed snapshot.
      if (request.url() !== origin + "/api/v1/dashboard/authorized/snapshot")
        requests.push(request.url());
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.goto(origin + "/workflows");
    await page
      .getByLabel("Workflow 검색")
      .locator("..")
      .getByRole("button", { name: "검색", exact: true })
      .click();
    await page
      .getByRole("button", { name: saved.name + " v4", exact: true })
      .click();
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    async function exportGraph() {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(await json.inputValue());
    }
    await expect(name).toHaveValue(saved.name);
    expect(await exportGraph()).toEqual(saved);
    const dirty = { ...saved, name: "Keep this local edit" };
    await name.fill(dirty.name);
    expect(await exportGraph()).toEqual(dirty);
    const start = requests.length;
    await page.getByRole("button", { name: "참조 및 버전 조회" }).click();
    await expect(page.getByText(/v1 · ARCHIVED/)).toBeVisible();
    const compare = page.getByRole("region", { name: "저장 버전 비교" });
    await expect(compare).toBeVisible();
    const from = compare.getByLabel("비교 기준 버전");
    const to = compare.getByLabel("비교 대상 버전");
    const submit = compare.getByRole("button", {
      name: "두 버전 비교",
      exact: true,
    });
    const result = page.getByRole("region", { name: "버전 비교 결과" });
    for (const select of [from, to]) {
      await expect(select).toHaveValue("");
      await expect(select.locator('option[value="1"]')).toHaveCount(0);
    }
    await from.selectOption("2");
    await to.selectOption("2");
    await expect(submit).toBeDisabled();
    await to.selectOption("3");
    await expect(submit).toBeEnabled();
    await expect(result).toHaveCount(0);
    expect(requests.slice(start)).toEqual([base + "/references"]);
    const urls = pair.map(
      ({ data }) => base + "?version=" + data.workflow_version,
    );
    const responses = urls.map((url) => page.waitForResponse(url));
    await submit.click();
    for (const [i, response] of (await Promise.all(responses)).entries()) {
      expect(response.status()).toBe(200);
      expect(await response.json()).toEqual(pair[i]);
      await expect(result).toContainText(pair[i].approval_hash);
    }
    await expect(result).toContainText("v2 → v3");
    await expect(result.getByRole("heading", { level: 5 })).toHaveText([
      "실행 정의 변경",
      "메타데이터 변경 없음",
      "배치 변경",
    ]);
    await expect(result.getByRole("listitem")).toHaveText([
      "노드 hold 변경 · config.hits",
      "노드 hold 변경 · x",
    ]);
    expect(await exportGraph()).toEqual(dirty);
    await to.selectOption("4");
    await expect(result).toHaveCount(0);
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    expect(await exportGraph()).toEqual(saved);
    await page.getByRole("button", { name: "다시 실행", exact: true }).click();
    expect(await exportGraph()).toEqual(dirty);
    expect(requests.slice(start).sort()).toEqual(
      [base + "/references", ...urls].sort(),
    );
    expect(writes).toEqual([]);
    console.log(
      JSON.stringify({
        result: "Real browser retained workflow comparison remained read-only",
      }),
    );
  } else if (workflowDraftConflictAcceptance) {
    const { registered, staleClose = false } = workflowDraftConflictAcceptance;
    const base = origin + "/api/v1/strategy/workflow-drafts";
    const listing = base + "?after=&limit=20";
    const item = base + "/" + encodeURIComponent(registered.draft_id);
    // Isolate the native network pools, not the signed owner or session.
    // Both editors still keep their original server draft loaded at once.
    const staleContext = await browser.newContext();
    await staleContext.addCookies([
      {
        name: "__Host-autoaxe-sid",
        value: sid,
        url: origin,
        secure: true,
        httpOnly: true,
      },
      { name: "__Host-autoaxe-csrf", value: csrf, url: origin, secure: true },
    ]);
    const other = await staleContext.newPage();
    await other.route("**/*", (route) =>
      route
        .request()
        .url()
        .startsWith(origin + "/")
        ? route.continue()
        : route.abort(),
    );
    const label = staleClose ? "S175" : "S174";
    const winnerName = label + " first editor draft";
    const loserName = label + " second editor unsaved draft";
    const region = (tab) =>
      tab.getByRole("region", { name: "서버 초안 및 참조", exact: true });
    const button = (tab, label) =>
      region(tab).getByRole("button", { name: label, exact: true });
    const binding = (tab, revision) =>
      region(tab).getByText(
        "등록 초안 " + registered.draft_id + " · r" + revision + " · 실행 불허",
        { exact: true },
      );
    const row = (tab, name, revision) =>
      region(tab).getByText(
        name + " · r" + revision + " · 기준 v1 · 실행 불허",
        { exact: true },
      );
    const start = (tab) =>
      tab.getByRole("button", { name: "합성 실행 시작", exact: true });
    const name = (tab) => tab.getByLabel("Workflow 이름", { exact: true });
    const streamNames = new Map([
      [origin + "/api/v1/dashboard/authorized/stream", "authorized-dashboard"],
      [
        origin + "/api/v1/strategy/dry-runs-stream?after=&limit=1",
        "topbar-overview",
      ],
      [
        origin + "/api/v1/strategy/dry-runs-stream?after=&limit=20",
        "run-monitor",
      ],
    ]);
    function observe(tab, label) {
      const drafts = [];
      const writes = [];
      const seenStreams = new Set();
      tab.on("response", (response) => {
        const stream = streamNames.get(response.url());
        if (stream && !seenStreams.has(stream)) {
          seenStreams.add(stream);
          previewStage(
            label + " " + stream + " response status " + response.status(),
          );
        }
      });
      tab.on("request", (request) => {
        const url = request.url();
        const method = request.method();
        if (url === listing && method === "GET")
          previewStage(label + " draft list requested");
        if (
          url === base ||
          url.startsWith(base + "/") ||
          url.startsWith(base + "?")
        )
          drafts.push([method, url]);
        if (
          url.startsWith(origin + "/api/") &&
          !["GET", "HEAD"].includes(method)
        )
          writes.push([method, url]);
      });
      return { drafts, writes };
    }
    const firstTrace = observe(page, "first editor");
    const staleTrace = observe(other, "second editor");
    const beforeWrites = [
      ["GET", listing],
      ["GET", item],
    ];
    const write = ["PUT", item];
    const refresh = ["GET", listing];
    const staleReads = staleClose ? [...beforeWrites, refresh] : beforeWrites;
    const deniedWrite = staleClose
      ? ["DELETE", item + "?expected_revision=1"]
      : write;
    const exact = (tab, url, method) =>
      tab.waitForResponse(
        (r) => r.url() === url && r.request().method() === method,
      );
    function check(response, status) {
      expect(response.status()).toBe(status);
      expect(response.headers()["cache-control"]).toBe("no-store");
    }
    async function exportGraph(tab) {
      await tab
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(
        await tab.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    }
    async function openAndEdit(tab, renamed, label) {
      await tab.setViewportSize({ width: 1440, height: 1100 });
      await tab.bringToFront();
      await tab.goto(origin + "/workflows");
      previewStage(label + " native page mounted");
      const [listed] = await Promise.all([
        exact(tab, listing, "GET"),
        button(tab, "서버 초안 조회").click(),
      ]);
      check(listed, 200);
      previewStage(label + " initial catalogue response accepted");
      await expect(row(tab, registered.definition.name, 1)).toBeVisible();
      const [opened] = await Promise.all([
        exact(tab, item, "GET"),
        button(tab, "초안 열기").click(),
      ]);
      check(opened, 200);
      expect(await opened.json()).toEqual(registered);
      await expect(binding(tab, 1)).toBeVisible();
      await expect(start(tab)).toBeDisabled();
      expect(await exportGraph(tab)).toEqual(registered.definition);
      await name(tab).fill(renamed);
      const edited = await exportGraph(tab);
      expect(edited).toEqual({ ...registered.definition, name: renamed });
      return edited;
    }

    const first = await openAndEdit(page, winnerName, "first editor");
    previewStage("first editor accepted r1 and made local edit");
    const stale = await openAndEdit(other, loserName, "second editor");
    previewStage(
      "second editor accepted same r1 and made different local edit",
    );
    expect(firstTrace).toEqual({ drafts: beforeWrites, writes: [] });
    if (staleClose) {
      // Opening the draft can remount the inspector. Explicitly retain the
      // old listed r1 after that open; the row, not the binding, drives Close.
      const [oldListing] = await Promise.all([
        exact(other, listing, "GET"),
        button(other, "서버 초안 조회").click(),
      ]);
      check(oldListing, 200);
      await expect(row(other, registered.definition.name, 1)).toBeVisible();
      previewStage(
        "second editor explicitly listed r1 before the first update",
      );
    }
    expect(staleTrace).toEqual({ drafts: staleReads, writes: [] });

    await page.bringToFront();
    const [success, refreshed] = await Promise.all([
      exact(page, item, "PUT"),
      exact(page, listing, "GET"),
      button(page, "서버 초안 갱신").click(),
    ]);
    check(success, 200);
    check(refreshed, 200);
    expect(success.request().postDataJSON()).toEqual({
      expected_revision: 1,
      base_version: 1,
      definition: first,
    });
    previewStage("winning PUT and normal list refresh accepted");
    const winner = await success.json();
    expect(winner).toEqual({
      ...registered,
      revision: 2,
      definition: first,
      created_at: expect.any(String),
      approval_hash: expect.stringMatching(/^[a-f0-9]{64}$/),
      content_hash: expect.stringMatching(/^[a-f0-9]{64}$/),
    });
    expect(winner.content_hash).not.toBe(registered.content_hash);
    expect(winner.approval_hash).not.toBe(registered.approval_hash);
    await expect(binding(page, 2)).toBeVisible();
    await expect(row(page, winnerName, 2)).toBeVisible();
    await expect(start(page)).toBeDisabled();
    expect(await exportGraph(page)).toEqual(first);

    await other.bringToFront();
    await expect(binding(other, 1)).toBeVisible();
    expect(await exportGraph(other)).toEqual(stale);
    async function closeListedR1() {
      const oldRow = row(other, registered.definition.name, 1);
      await expect(oldRow).toBeVisible();
      const confirmation = other.waitForEvent("dialog").then(async (dialog) => {
        if (
          dialog.type() !== "confirm" ||
          dialog.message() !==
            "서버 초안을 닫고 현재 참조 잠금을 해제합니까? 이전 기록은 보존됩니다."
        ) {
          await dialog.dismiss();
          throw Error("unexpected draft close confirmation");
        }
        await dialog.accept();
        previewStage("confirmed exact stale r1 row close");
      });
      await Promise.all([
        confirmation,
        oldRow
          .locator("..")
          .getByRole("button", { name: "초안 닫기", exact: true })
          .click(),
      ]);
    }
    previewStage(
      "stale editor still bound to r1 before its explicit " + deniedWrite[0],
    );
    const [denied] = await Promise.all([
      exact(other, deniedWrite[1], deniedWrite[0]),
      staleClose ? closeListedR1() : button(other, "서버 초안 갱신").click(),
    ]);
    check(denied, 409);
    expect(denied.headers()["x-request-id"]).toBeTruthy();
    if (staleClose) {
      expect(denied.request().postData()).toBeNull();
    } else {
      expect(denied.request().postDataJSON()).toEqual({
        expected_revision: 1,
        base_version: 1,
        definition: stale,
      });
    }
    // The editor uses status only; do not re-read the rejected response body.
    previewStage(
      "stale " +
        deniedWrite[0] +
        " returned 409 for the exact original revision",
    );
    await expect(region(other).getByRole("alert")).toHaveText(
      "버전 충돌 또는 참조 중인 리소스입니다.",
    );
    await expect(binding(other, 1)).toBeVisible();
    await expect(binding(other, 2)).toHaveCount(0);
    await expect(start(other)).toBeDisabled();
    expect(await exportGraph(other)).toEqual(stale);
    if (staleClose)
      await expect(row(other, registered.definition.name, 1)).toHaveCount(0);
    expect(staleTrace).toEqual({
      drafts: [...staleReads, deniedWrite],
      writes: [deniedWrite],
    });

    const [checked] = await Promise.all([
      exact(other, listing, "GET"),
      button(other, "서버 초안 조회").click(),
    ]);
    check(checked, 200);
    await expect(row(other, winnerName, 2)).toBeVisible();
    await expect(binding(other, 1)).toBeVisible();
    await expect(binding(other, 2)).toHaveCount(0);
    await expect(name(other)).toHaveValue(loserName);
    await expect(start(other)).toBeDisabled();
    expect(await exportGraph(other)).toEqual(stale);
    expect(firstTrace).toEqual({
      drafts: [...beforeWrites, write, refresh],
      writes: [write],
    });
    expect(staleTrace).toEqual({
      drafts: [...staleReads, deniedWrite, refresh],
      writes: [deniedWrite],
    });
    previewStage(
      "explicit list saw r2 without replacing the second local draft",
    );
    console.log(
      JSON.stringify({
        result: staleClose
          ? "Real stale draft close left the current draft and local edits intact"
          : "Real two-tab draft CAS preserved both editor states",
        winner,
        stale,
      }),
    );
  } else if (workflowCycleRepairAcceptance) {
    const { saved, cycleInput } = workflowCycleRepairAcceptance;
    const catalogUrl = origin + "/api/v1/strategy/workflows";
    const validationUrl = catalogUrl + "/validate";
    const workflowRequests = [];
    const writes = [];
    const codes = [];
    page.on("request", (request) => {
      const url = request.url();
      const method = request.method();
      if (
        url === catalogUrl ||
        url.startsWith(catalogUrl + "/") ||
        url.startsWith(catalogUrl + "?")
      )
        workflowRequests.push(method + " " + url.slice(origin.length));
      if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
        writes.push(method + " " + url.slice(origin.length));
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const start = page.getByRole("button", {
      name: "합성 실행 시작",
      exact: true,
    });
    const undo = page.getByRole("button", { name: "실행 취소", exact: true });
    const redo = page.getByRole("button", { name: "다시 실행", exact: true });
    const pin = page.getByText("고정 버전 v1 · " + saved.approval_hash, {
      exact: true,
    });
    const original = page.getByRole("button", {
      name: saved.data.name + " v1",
      exact: true,
    });
    const invalidStatus = page.getByText(
      "그래프 구조 검증 실패 · 노드 설정과 연결을 확인하세요.",
      { exact: true },
    );
    const validStatus = page.getByText(
      "그래프 구조 검증 통과 · 참조 확인, 저장 또는 실행 승인과는 별개입니다.",
      { exact: true },
    );
    async function exportGraph() {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(await json.inputValue());
    }
    async function validate(graph, code, status) {
      previewStage("validation started: " + code);
      const [response] = await Promise.all([
        page.waitForResponse(
          (r) => r.url() === validationUrl && r.request().method() === "POST",
        ),
        page.getByRole("button", { name: "검증", exact: true }).click(),
      ]);
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      expect(response.request().postDataJSON()).toEqual({ definition: graph });
      previewStage("validation status and request accepted: " + code);
      expect(await response.json()).toEqual({ code });
      await expect(status).toBeVisible();
      codes.push(code);
      previewStage("validation result verified: " + code);
    }

    previewStage("original catalogue navigation started");
    const [catalog] = await Promise.all([
      page.waitForResponse(
        (r) => r.url() === catalogUrl && r.request().method() === "GET",
      ),
      page.goto(origin + "/workflows"),
    ]);
    expect(catalog.status()).toBe(200);
    expect(catalog.headers()["cache-control"]).toBe("no-store");
    expect(
      (await catalog.json()).data.find(
        (row) => row.data.workflow_id === saved.data.workflow_id,
      ),
    ).toEqual(saved);
    await original.click();
    await expect(pin).toBeVisible();
    expect(await exportGraph()).toEqual(saved.data);
    previewStage("original saved graph and pin verified");

    await json.fill(JSON.stringify(cycleInput));
    await page
      .getByRole("button", { name: "새 Workflow로 가져오기", exact: true })
      .click();
    await expect(pin).toHaveCount(0);
    await expect(start).toBeDisabled();
    const cyclic = await exportGraph();
    expect(cyclic.workflow_id).toMatch(/^workflow-[a-f0-9-]{36}$/);
    expect(cyclic.workflow_id).not.toBe(cycleInput.workflow_id);
    expect(cyclic.workflow_id).not.toBe(saved.data.workflow_id);
    expect(cyclic).toEqual({ ...cycleInput, workflow_id: cyclic.workflow_id });
    await expect(undo).toBeDisabled();
    expect(workflowRequests).toEqual(["GET /api/v1/strategy/workflows"]);
    expect(writes).toEqual([]);
    await validate(cyclic, "invalid_graph", invalidStatus);

    const back = cycleInput.edges.at(-1);
    const ports = page
      .locator("summary")
      .getByText("포트 연결", { exact: true });
    await ports.focus();
    await page.keyboard.press("Enter");
    const inspector = page.getByRole("region", {
      name: "편집기 연결 분리",
      exact: true,
    });
    const selection = inspector.getByRole("combobox", {
      name: "삭제할 연결",
      exact: true,
    });
    const remove = inspector.getByRole("button", {
      name: "선택한 연결 삭제",
      exact: true,
    });
    const target = selection.getByRole("option", {
      name: "fork-b/result → signal/activation · 연결 ID " + back.edge_id,
      exact: true,
    });
    await expect(target).toHaveAttribute("value", back.edge_id);
    await expect(remove).toBeDisabled();
    await selection.focus();
    await page.keyboard.press("End");
    await expect(selection).toHaveValue(back.edge_id);
    await page.keyboard.press("Tab");
    await expect(remove).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(inspector.getByRole("status")).toHaveText(
      "현재 초안에서 선택한 연결을 삭제했습니다.",
    );
    await expect(invalidStatus).toHaveCount(0);
    await expect(target).toHaveCount(0);
    await expect(remove).toBeDisabled();
    const repaired = await exportGraph();
    expect(repaired).toEqual({
      ...cyclic,
      edges: cyclic.edges.filter((edge) => edge.edge_id !== back.edge_id),
    });
    expect(writes).toEqual(["POST /api/v1/strategy/workflows/validate"]);
    previewStage("only named feedback edge removed from same draft");
    await validate(repaired, "valid", validStatus);

    await undo.click();
    await expect(undo).toBeDisabled();
    await expect(validStatus).toHaveCount(0);
    expect(await exportGraph()).toEqual(cyclic);
    await expect(target).toHaveAttribute("value", back.edge_id);
    await expect(remove).toBeDisabled();
    await redo.click();
    await expect(redo).toBeDisabled();
    expect(await exportGraph()).toEqual(repaired);
    await expect(target).toHaveCount(0);
    await expect(start).toBeDisabled();
    await expect(original).toBeVisible();
    expect(workflowRequests).toEqual([
      "GET /api/v1/strategy/workflows",
      "POST /api/v1/strategy/workflows/validate",
      "POST /api/v1/strategy/workflows/validate",
    ]);
    expect(writes).toEqual(workflowRequests.slice(1));
    previewStage("one undo and redo; exact request ledger verified");
    console.log(
      JSON.stringify({
        result: "Real browser repaired a cycle in the same local draft",
        codes,
        cyclic,
        repaired,
      }),
    );
  } else if (manualHistoryReplyAcceptance) {
    const { pinned, other, runId, originals, switchEditor } =
      manualHistoryReplyAcceptance;
    const base =
      origin + "/api/v1/strategy/dry-runs/" + encodeURIComponent(runId);
    const detailUrl = base + "/detail";
    const historyUrl = base + "/evaluations";
    const exactUrl = historyUrl + "?after=0&limit=20";
    const writes = [];
    const historyReads = [];
    page.on("request", (r) => {
      const url = r.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (!["GET", "HEAD"].includes(r.method())) writes.push([r.method(), url]);
      else if (url === historyUrl || url === exactUrl) historyReads.push(url);
    });
    const responseTo = (url) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === "GET",
      );
    const bodyOf = async (response) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response.json();
    };
    const getExact = async () => {
      // Real same-origin signed Chromium read; query keeps it separate from the held GET.
      const [status, cache, body] = await page.evaluate(async (url) => {
        const r = await window.fetch(url, {
          credentials: "same-origin",
          redirect: "error",
        });
        return [r.status, r.headers.get("cache-control"), await r.json()];
      }, exactUrl);
      expect(status).toBe(200);
      expect(cache).toBe("no-store");
      return body;
    };

    await page.goto(origin + "/workflows");
    const execution = page
      .getByRole("heading", { name: "DRY_RUN 실행 및 이력", exact: true })
      .locator("..");
    const button = (name) =>
      execution.getByRole("button", { name, exact: true });
    const item = (record) =>
      page.getByRole("button", { name: record.data.name + " v1", exact: true });
    const pin = (record) =>
      execution.getByText("고정 버전 v1 · " + record.approval_hash, {
        exact: true,
      });
    const runInput = execution.getByLabel("실행 ID", { exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const localInput = execution.getByLabel("합성 평가 입력 JSON", {
      exact: true,
    });
    const search = page.getByRole("button", { name: "검색", exact: true });
    const history = (count) =>
      execution.getByText("실행 이력 (" + count + ")", { exact: true });
    const anyHistory = execution.getByText(/^실행 이력 \(\d+\)$/, {
      exact: true,
    });
    const readPanel = async (summary) => {
      const pre = summary.locator("..").locator("pre");
      if (!(await pre.isVisible())) await summary.click();
      await expect(pre).toBeVisible();
      return JSON.parse(await pre.textContent());
    };
    const exportGraph = async () => {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(
        await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    };
    const historyPage = { data: originals, next_cursor: null };
    const openA = async () => {
      await runInput.fill(runId);
      const [opened] = await Promise.all([
        responseTo(detailUrl),
        button("실행 조회").click(),
      ]);
      const detail = await bodyOf(opened);
      expect(detail).toMatchObject({
        definition: pinned,
        state: originals[1].state,
        latest: originals[1],
        clock: { status: "manual" },
        reservation_status: "imported",
        definition_archived: false,
        committed_enrolled: false,
      });
      await expect(pin(pinned)).toBeVisible();
      await expect(name).toHaveValue(pinned.data.name);
      await expect(button("이력 조회")).toBeEnabled();
      expect(await readPanel(history(1))).toEqual([originals[1]]);
      await expect(history(2)).toHaveCount(0);
    };
    await openA();

    const cdp = await context.newCDPSession(page);
    let paused;
    const held = new Promise((resolve) =>
      cdp.once("Fetch.requestPaused", (message) => {
        paused = message;
        resolve(message);
      }),
    );
    await cdp.send("Fetch.enable", {
      patterns: [{ urlPattern: historyUrl, requestStage: "Response" }],
    });
    const delivered = responseTo(historyUrl);
    let dirty;
    const localB = JSON.stringify({
      event_id: "s213-b-local-only",
      observations: [],
    });
    try {
      const [, originalPause] = await Promise.all([
        button("이력 조회").click(),
        held,
      ]);
      expect(originalPause.request.url).toBe(historyUrl);
      expect(originalPause.request.method).toBe("GET");
      expect(originalPause.responseStatusCode).toBe(200);
      expect(await getExact()).toEqual(historyPage);
      expect(await readPanel(history(1))).toEqual([originals[1]]);
      await expect(history(2)).toHaveCount(0);
      await expect(search).toBeDisabled();
      previewStage(
        "exact A history independently read while the original response is held",
      );

      if (switchEditor) {
        await item(other).click();
        await expect(pin(other)).toBeVisible();
        const title = "S213 dirty B keeps no A history";
        await name.fill(title);
        await localInput.fill(localB);
        dirty = await exportGraph();
        expect(dirty).toEqual({ ...other.data, name: title });
        await expect(runInput).toHaveValue("");
        await expect(anyHistory).toHaveCount(0);
      }
    } finally {
      if (paused)
        await cdp.send("Fetch.continueRequest", {
          requestId: paused.requestId,
        });
      await cdp.send("Fetch.disable");
      await cdp.detach();
    }

    const original = await delivered;
    expect(await original.finished()).toBeNull();
    const body = await bodyOf(original);
    expect(body).toEqual(historyPage);
    await expect(search).toBeEnabled();
    let projection;
    if (switchEditor) {
      expect(await exportGraph()).toEqual(dirty);
      await expect(pin(other)).toBeVisible();
      await expect(localInput).toHaveValue(localB);
      await expect(runInput).toHaveValue("");
      const panes = await anyHistory.count();
      projection = {
        panes,
        rows: panes ? await readPanel(anyHistory.first()) : [],
      };
      previewStage("collected B projection before deliberately reopening A");
      await openA();
    } else {
      expect(await readPanel(history(2))).toEqual(originals);
      projection = {
        panes: await anyHistory.count(),
        rows: await readPanel(history(2)),
      };
    }
    expect(historyReads).toEqual([historyUrl, exactUrl]);
    expect(writes).toEqual([]);
    console.log(JSON.stringify({ history: body, projection }));
  } else if (manualSaveReplyAcceptance) {
    const { pinned, other, switchEditor } = manualSaveReplyAcceptance;
    const base = origin + "/api/v1/strategy/workflows";
    const aUrl = base + "/" + encodeURIComponent(pinned.data.workflow_id);
    const bUrl = base + "/" + encodeURIComponent(other.data.workflow_id);
    const writes = [];
    const listReads = [];
    const listUrl = base + "?search=&after=";
    page.on("request", (req) => {
      const url = req.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (!["GET", "HEAD"].includes(req.method()))
        writes.push([req.method(), url]);
      else if (url === listUrl) listReads.push(url);
    });
    const responseTo = (url, method) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === method,
      );
    const bodyOf = async (response) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response.json();
    };
    const get = async (url) => {
      // Owned signed native read; versions keep the URL distinct from the held PUT.
      const [status, cache, record] = await page.evaluate(async (path) => {
        const r = await window.fetch(path, {
          credentials: "same-origin",
          redirect: "error",
        });
        return [r.status, r.headers.get("cache-control"), await r.json()];
      }, url);
      expect(status).toBe(200);
      expect(cache).toBe("no-store");
      return record;
    };

    await page.goto(origin + "/workflows");
    const item = (graph) =>
      page.getByRole("button", {
        name: graph.name + " v" + graph.workflow_version,
        exact: true,
      });
    const button = (name) => page.getByRole("button", { name, exact: true });
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const search = button("검색");
    const undo = button("실행 취소");
    const redo = button("다시 실행");
    const pin = (record) =>
      page.getByText(
        "고정 버전 v" +
          record.data.workflow_version +
          " · " +
          record.approval_hash,
        { exact: true },
      );
    const exportGraph = async () => {
      await button("JSON 내보내기").click();
      return JSON.parse(
        await page.getByLabel("Workflow JSON 가져오기 / 내보내기").inputValue(),
      );
    };
    await item(pinned.data).click();
    await expect(pin(pinned)).toBeVisible();
    await name.fill("S211 canonical A saved");
    await page.getByLabel("리셋 거래일 수", { exact: true }).fill("3");
    const expected = {
      ...pinned.data,
      name: "S211 canonical A saved",
      workflow_version: 2,
      reset_policy: { ...pinned.data.reset_policy, business_days: 3 },
    };
    expect(await exportGraph()).toEqual({ ...expected, workflow_version: 1 });

    const cdp = await context.newCDPSession(page);
    let paused;
    const held = new Promise((resolve) =>
      cdp.once("Fetch.requestPaused", (message) => {
        paused = message;
        resolve(message);
      }),
    );
    await cdp.send("Fetch.enable", {
      patterns: [{ urlPattern: aUrl, requestStage: "Response" }],
    });
    const delivered = responseTo(aUrl, "PUT");
    const refreshed = responseTo(listUrl, "GET");
    let saved;
    let dirty = null;
    try {
      const [, originalPause] = await Promise.all([
        button("버전 저장").click(),
        held,
      ]);
      expect(originalPause.request.url).toBe(aUrl);
      expect(originalPause.request.method).toBe("PUT");
      expect(originalPause.responseStatusCode).toBe(200);
      const [current, originalB] = await Promise.all([
        get(aUrl + "?version=2"),
        get(bUrl + "?version=1"),
      ]);
      expect(current.data).toEqual(expected);
      expect(current.approval_hash).toMatch(/^[a-f0-9]{64}$/);
      expect(current.approval_hash).not.toBe(pinned.approval_hash);
      expect(originalB).toEqual(other);
      saved = current;
      await expect(pin(pinned)).toBeVisible();
      await expect(pin(current)).toHaveCount(0);
      await expect(search).toBeDisabled();
      previewStage(
        "actual App canonical A v2 committed before original response delivery",
      );

      if (switchEditor) {
        await item(other.data).click();
        await expect(pin(other)).toBeVisible();
        await name.fill("S211 unsaved B edit");
        await page
          .getByLabel("노드 종류", { exact: true })
          .selectOption("indicator");
        await button("노드 추가").click();
        dirty = await exportGraph();
        expect(dirty.name).toBe("S211 unsaved B edit");
        expect(dirty.workflow_id).toBe(other.data.workflow_id);
        expect(dirty.nodes).toHaveLength(other.data.nodes.length + 1);
        await expect(search).toBeDisabled();
      }
    } finally {
      if (paused)
        await cdp.send("Fetch.continueRequest", {
          requestId: paused.requestId,
        });
      await cdp.send("Fetch.disable");
      await cdp.detach();
    }

    const original = await delivered;
    expect(original.request().postDataJSON()).toEqual({
      expected_version: 1,
      definition: expected,
    });
    expect(await original.finished()).toBeNull();
    expect(await bodyOf(original)).toEqual(saved);
    const listing = await bodyOf(await refreshed);
    expect(listing.data).toHaveLength(2);
    expect(listing.data).toEqual(expect.arrayContaining([saved, other]));
    await expect(item(saved.data)).toBeVisible();
    await expect(search).toBeEnabled();

    let projection;
    if (switchEditor) {
      projection = {
        graph: await exportGraph(),
        pinKept: (await pin(other).count()) === 1,
        undoAvailable: await undo.isEnabled(),
        steps: null,
      };
      if (projection.pinKept && projection.undoAvailable) {
        await undo.click();
        const undone = await exportGraph();
        await expect(redo).toBeEnabled();
        await redo.click();
        projection.steps = [undone, await exportGraph()];
      }
      previewStage("collected exact B projection before explicit A v2 reopen");
      await item(saved.data).click();
      await expect(pin(saved)).toBeVisible();
      await expect(name).toHaveValue(saved.data.name);
      expect(await exportGraph()).toEqual(saved.data);
    } else {
      projection = {
        graph: await exportGraph(),
        pinAccepted: (await pin(saved).count()) === 1,
        undoCleared: await undo.isDisabled(),
        redoCleared: await redo.isDisabled(),
      };
    }
    const [oldA, currentB] = await Promise.all([
      get(aUrl + "?version=1"),
      get(bUrl + "?version=1"),
    ]);
    expect(oldA).toEqual(pinned);
    expect(currentB).toEqual(other);
    expect(writes).toEqual([["PUT", aUrl]]);
    expect(listReads).toEqual([listUrl]);
    console.log(JSON.stringify({ saved, dirty, projection }));
  } else if (typedWorkflowRoundtripAcceptance) {
    const { child, latestChild, oldParent, source } =
      typedWorkflowRoundtripAcceptance;
    const strategy = origin + "/api/v1/strategy";
    const catalogUrl = strategy + "/workflows";
    const workflowRequests = [];
    const writes = [];
    page.on("request", (r) => {
      const url = r.url();
      const method = r.method();
      if (
        url === catalogUrl ||
        url.startsWith(catalogUrl + "/") ||
        url.startsWith(catalogUrl + "?")
      )
        workflowRequests.push([method, url]);
      if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
        writes.push([method, url]);
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    const responseTo = (url, method) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === method,
      );
    const bodyOf = async (response) => {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response.json();
    };
    const getExact = async (id, version) => {
      const url =
        catalogUrl + "/" + encodeURIComponent(id) + "?version=" + version;
      const [status, cache, record] = await page.evaluate(async (url) => {
        const response = await window.fetch(url, {
          credentials: "same-origin",
          redirect: "error",
        });
        return [
          response.status,
          response.headers.get("cache-control"),
          await response.json(),
        ];
      }, url);
      expect(status).toBe(200);
      expect(cache).toBe("no-store");
      return record;
    };
    const item = (definition) =>
      page.getByRole("button", {
        name: definition.name + " v" + definition.workflow_version,
        exact: true,
      });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const start = page.getByRole("button", {
      name: "합성 실행 시작",
      exact: true,
    });
    const pin = (record) =>
      page.getByText(
        "고정 버전 v" +
          record.data.workflow_version +
          " · " +
          record.approval_hash,
        { exact: true },
      );
    const badge = page.getByRole("group", {
      name: "적용된 Workflow 참조",
      exact: true,
    });
    const inspector = page.getByRole("region", { name: "편집기 연결 분리" });
    const exportText = async () => {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return json.inputValue();
    };
    const provePorts = async (definition) => {
      await expect(badge).toHaveText("고정 v1 · " + child.data.workflow_id);
      if (!(await inspector.isVisible()))
        await page.getByText("포트 연결", { exact: true }).click();
      const entries = inspector
        .getByRole("combobox", { name: "삭제할 연결" })
        .locator("option");
      await expect(entries).toHaveText([
        "삭제할 연결 선택",
        ...definition.edges.map(
          (e) =>
            e.source_node_id +
            "/" +
            e.source_port +
            " → " +
            e.target_node_id +
            "/" +
            e.target_port +
            " · 연결 ID " +
            e.edge_id,
        ),
      ]);
    };

    const [initialCatalog] = await Promise.all([
      responseTo(catalogUrl, "GET"),
      page.goto(origin + "/workflows"),
    ]);
    const initialList = (await bodyOf(initialCatalog)).data;
    expect(initialList).toHaveLength(2);
    expect(initialList).toEqual(expect.arrayContaining([source, latestChild]));
    await item(source.data).click();
    await expect(pin(source)).toBeVisible();
    await provePorts(source.data);
    const originalText = await exportText();
    const exported = JSON.parse(originalText);
    expect(exported).toEqual(source.data);
    expect(
      exported.edges.slice(0, 3).map((e) => [e.source_port, e.target_port]),
    ).toEqual([
      ["result", "case_2"],
      ["result", "case_1"],
      ["case_2", "activation"],
    ]);
    expect(
      exported.nodes.find((node) => node.node_id === "pinned-call")?.config,
    ).toEqual({
      workflow_id: child.data.workflow_id,
      workflow_version: 1,
      approval_hash: child.approval_hash,
    });
    expect(workflowRequests).toEqual([["GET", catalogUrl]]);
    expect(writes).toEqual([]);

    // Use the exact exported text still in the actual editor, without rewriting it.
    await expect(json).toHaveValue(originalText);
    await page
      .getByRole("button", { name: "새 Workflow로 가져오기", exact: true })
      .click();
    await expect(name).toHaveValue(source.data.name);
    await expect(pin(source)).toHaveCount(0);
    await expect(start).toBeDisabled();
    const imported = JSON.parse(await exportText());
    expect(imported.workflow_id).toMatch(/^workflow-[a-f0-9-]{36}$/);
    expect(imported.workflow_id).not.toBe(source.data.workflow_id);
    expect(imported).toEqual({
      ...exported,
      workflow_id: imported.workflow_id,
      workflow_version: 1,
    });
    await provePorts(imported);
    expect(workflowRequests).toEqual([["GET", catalogUrl]]);
    expect(writes).toEqual([]);
    previewStage(
      "local import retained ordered typed ports and the older pin with no request",
    );

    const cloneUrl =
      catalogUrl + "/" + encodeURIComponent(imported.workflow_id);
    const [savedResponse] = await Promise.all([
      responseTo(cloneUrl, "PUT"),
      page.getByRole("button", { name: "버전 저장", exact: true }).click(),
    ]);
    expect(savedResponse.request().postDataJSON()).toEqual({
      expected_version: 0,
      definition: imported,
    });
    const saved = await bodyOf(savedResponse);
    expect(saved.data).toEqual(imported);
    expect(saved.approval_hash).toMatch(/^[a-f0-9]{64}$/);
    expect(saved.approval_hash).not.toBe(source.approval_hash);
    await expect(pin(saved)).toBeVisible();
    await expect(item(saved.data)).toBeVisible();
    await expect(start).toBeEnabled();
    expect(writes).toEqual([["PUT", cloneUrl]]);

    const [freshCatalog] = await Promise.all([
      responseTo(catalogUrl, "GET"),
      page.reload(),
    ]);
    const freshList = (await bodyOf(freshCatalog)).data;
    expect(freshList).toHaveLength(3);
    expect(freshList).toEqual(
      expect.arrayContaining([saved, source, latestChild]),
    );
    await item(saved.data).click();
    await expect(pin(saved)).toBeVisible();
    await provePorts(imported);
    const reloaded = JSON.parse(await exportText());
    expect(reloaded).toEqual(imported);
    expect(
      workflowRequests.filter(
        ([method, url]) => method === "GET" && url.startsWith(catalogUrl + "/"),
      ),
    ).toEqual([]);
    const records = [saved, source, oldParent, latestChild, child];
    const exact = await Promise.all(
      records.map((record) =>
        getExact(record.data.workflow_id, record.data.workflow_version),
      ),
    );
    expect(exact).toEqual(records);
    expect(writes).toEqual([["PUT", cloneUrl]]);
    console.log(JSON.stringify({ exported, imported, saved, reloaded }));
  } else if (workflowImportAcceptance) {
    const { saved } = workflowImportAcceptance;
    const strategy = origin + "/api/v1/strategy";
    const catalogUrl = strategy + "/workflows";
    const validationUrl = catalogUrl + "/validate";
    const workflowRequests = [];
    const writes = [];
    const codes = [];
    page.on("request", (r) => {
      const url = r.url();
      const method = r.method();
      if (
        url === catalogUrl ||
        url.startsWith(catalogUrl + "/") ||
        url.startsWith(catalogUrl + "?")
      )
        workflowRequests.push(method + " " + url.slice(strategy.length));
      if (url.startsWith(origin + "/api/") && !["GET", "HEAD"].includes(method))
        writes.push(method + " " + url.slice(origin.length));
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    const source = saved.data;
    const sourceButton = page.getByRole("button", {
      name: source.name + " v1",
      exact: true,
    });
    const pin = page.getByText("고정 버전 v1 · " + saved.approval_hash, {
      exact: true,
    });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const undo = page.getByRole("button", { name: "실행 취소", exact: true });
    const redo = page.getByRole("button", { name: "다시 실행", exact: true });
    const start = page.getByRole("button", {
      name: "합성 실행 시작",
      exact: true,
    });
    const importJson = page.getByRole("button", {
      name: "새 Workflow로 가져오기",
      exact: true,
    });
    async function exportGraph() {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(await json.inputValue());
    }
    async function openOriginal(navigate, phase) {
      previewStage(phase + " navigation started");
      const [response] = await Promise.all([
        page.waitForResponse(
          (r) => r.url() === catalogUrl && r.request().method() === "GET",
        ),
        navigate(),
      ]);
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      previewStage(phase + " catalogue status and headers accepted");
      const catalog = await response.json();
      previewStage(phase + " catalogue body received");
      expect(
        catalog.data.filter(
          (item) => item.data.workflow_id === source.workflow_id,
        ),
      ).toEqual([saved]);
      expect(
        catalog.data.some(
          (item) => item.data.name === "Session172 local import fixture",
        ),
      ).toBe(false);
      await sourceButton.click();
      await expect(pin).toBeVisible();
      expect(await exportGraph()).toEqual(source);
      previewStage(phase + " saved editor verified");
    }
    async function validate(graph, code, label) {
      previewStage("validation started: " + code);
      const [response] = await Promise.all([
        page.waitForResponse(
          (r) => r.url() === validationUrl && r.request().method() === "POST",
        ),
        page.getByRole("button", { name: "검증", exact: true }).click(),
      ]);
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      expect(response.request().postDataJSON()).toEqual({ definition: graph });
      previewStage("validation status and request accepted: " + code);
      expect(await response.json()).toEqual({ code });
      previewStage("validation body accepted: " + code);
      await expect(
        page.getByRole("status").getByText(label, { exact: true }),
      ).toBeVisible();
      codes.push(code);
      previewStage("validation status visible: " + code);
    }

    await openOriginal(() => page.goto(origin + "/workflows"), "initial");
    const dirty = { ...source, name: "S172 unsaved edit of original" };
    await name.fill(dirty.name);
    expect(await exportGraph()).toEqual(dirty);
    await json.fill(JSON.stringify({ ...source, schema_version: 3 }));
    await importJson.click();
    await expect(
      page
        .getByRole("alert")
        .getByText("Workflow v2 합성 계약 필요", { exact: true }),
    ).toBeVisible();
    await expect(pin).toBeVisible();
    expect(await exportGraph()).toEqual(dirty);
    await expect(undo).toBeEnabled();
    await undo.click();
    expect(await exportGraph()).toEqual(source);
    await expect(undo).toBeDisabled();
    await redo.click();
    expect(await exportGraph()).toEqual(dirty);
    expect(workflowRequests).toEqual(["GET /workflows"]);
    expect(writes).toEqual([]);

    previewStage("schema refusal, original pin and undo/redo verified");
    const validInput = { ...source, name: "Session172 local import fixture" };
    const invalidInput = {
      ...validInput,
      edges: [{ ...validInput.edges[0], target_port: "activation" }],
    };
    await json.fill(JSON.stringify(invalidInput));
    await importJson.click();
    await expect(name).toHaveValue(validInput.name);
    await expect(pin).toHaveCount(0);
    await expect(start).toBeDisabled();
    const invalid = await exportGraph();
    expect(invalid.workflow_id).toMatch(/^workflow-[a-f0-9-]{36}$/);
    expect(invalid.workflow_id).not.toBe(source.workflow_id);
    expect(invalid).toEqual({
      ...invalidInput,
      workflow_id: invalid.workflow_id,
    });
    expect(workflowRequests).toEqual(["GET /workflows"]);
    expect(writes).toEqual([]);
    await validate(
      invalid,
      "invalid_graph",
      "그래프 구조 검증 실패 · 노드 설정과 연결을 확인하세요.",
    );
    previewStage("invalid import remained local");
    const savePath = "/workflows/" + invalid.workflow_id;
    previewStage("explicit invalid save started");
    const [rejected] = await Promise.all([
      page.waitForResponse(
        (r) =>
          r.url() === strategy + savePath && r.request().method() === "PUT",
      ),
      page.getByRole("button", { name: "버전 저장", exact: true }).click(),
    ]);
    expect(rejected.status()).toBe(422);
    const headers = rejected.headers();
    expect(headers["cache-control"]).toBe("no-store");
    expect(headers["x-request-id"]).toBeTruthy();
    // The editor uses the rejected response's status, not its body. Verify
    // the native refusal and rendered error without re-reading that body.
    previewStage("invalid save returned expected status and headers");
    expect(rejected.request().postDataJSON()).toEqual({
      expected_version: 0,
      definition: invalid,
    });
    await expect(
      page
        .getByRole("alert")
        .getByText("요청 검증에 실패했습니다.", { exact: true }),
    ).toBeVisible();
    await expect(start).toBeDisabled();
    expect(await exportGraph()).toEqual(invalid);
    previewStage("invalid save denial visible; same local draft");

    // Explicitly reopen the original catalogue after denial. A corrected
    // import is still only a new local draft, not a server-side save.
    await openOriginal(() => page.reload(), "restored");
    await json.fill(JSON.stringify(validInput));
    await importJson.click();
    await expect(name).toHaveValue(validInput.name);
    await expect(pin).toHaveCount(0);
    await expect(start).toBeDisabled();
    const corrected = await exportGraph();
    expect(corrected.workflow_id).toMatch(/^workflow-[a-f0-9-]{36}$/);
    expect(corrected.workflow_id).not.toBe(source.workflow_id);
    expect(corrected.workflow_id).not.toBe(invalid.workflow_id);
    expect(corrected).toEqual({
      ...validInput,
      workflow_id: corrected.workflow_id,
    });
    await validate(
      corrected,
      "valid",
      "그래프 구조 검증 통과 · 참조 확인, 저장 또는 실행 승인과는 별개입니다.",
    );
    await expect(sourceButton).toBeVisible();
    await expect(start).toBeDisabled();
    expect(workflowRequests).toEqual([
      "GET /workflows",
      "POST /workflows/validate",
      "PUT " + savePath,
      "GET /workflows",
      "POST /workflows/validate",
    ]);
    expect(writes).toEqual([
      "POST /api/v1/strategy/workflows/validate",
      "PUT /api/v1/strategy" + savePath,
      "POST /api/v1/strategy/workflows/validate",
    ]);
    previewStage("corrected draft and request ledger verified");
    console.log(
      JSON.stringify({
        result: "Real browser workflow import rejected invalid structures",
        codes,
        invalid,
        corrected,
      }),
    );
  } else if (validationAcceptance) {
    const { registered } = validationAcceptance;
    const validationUrl = origin + "/api/v1/strategy/workflows/validate";
    const posts = [];
    const writes = [];
    page.on("request", (r) => {
      if (r.url() === validationUrl && r.method() === "POST") {
        posts.push(r.postDataJSON());
      } else if (
        r.url().startsWith(origin + "/api/") &&
        !["GET", "HEAD"].includes(r.method())
      ) {
        writes.push(r.method());
      }
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.goto(origin + "/workflows");
    const registry = page.getByRole("region", { name: "서버 초안 및 참조" });
    await registry.getByRole("button", { name: "서버 초안 조회" }).click();
    await registry
      .getByRole("button", { name: "초안 열기", exact: true })
      .click();
    const binding = page.getByText(
      "등록 초안 " + registered.draft_id + " · r1 · 실행 불허",
      { exact: true },
    );
    await expect(binding).toBeVisible();
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    async function exportGraph() {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(await json.inputValue());
    }
    const validate = page.getByRole("button", { name: "검증", exact: true });
    const good = page.getByText(/그래프 구조 검증 통과/);
    const arity = page.getByText(/필수 입력 연결 수를 확인하세요/);
    const codes = [];
    async function check(wanted, graph) {
      const pending = page.waitForResponse(
        (r) => r.url() === validationUrl && r.request().method() === "POST",
      );
      await validate.click();
      const response = await pending;
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      expect(await response.json()).toEqual({ code: wanted });
      codes.push(wanted);
      expect(posts).toHaveLength(codes.length);
      expect(posts.at(-1)).toEqual({ definition: graph });
      await expect(wanted === "valid" ? good : arity).toBeVisible();
      expect(await exportGraph()).toEqual(graph);
      await expect(binding).toBeVisible();
    }

    const initial = await exportGraph();
    expect(initial).toEqual(registered.definition);
    expect(posts).toEqual([]);
    await expect(validate).toBeVisible();
    await check("valid", initial);
    await page
      .getByLabel("노드 종류", { exact: true })
      .selectOption("condition_result");
    await page.getByRole("button", { name: "노드 추가", exact: true }).click();
    await expect(good).toHaveCount(0);
    expect(posts).toHaveLength(1);
    const incomplete = await exportGraph();
    expect(incomplete.nodes).toHaveLength(initial.nodes.length + 1);
    expect(incomplete.nodes.at(-1).node_type).toBe("condition_result");
    expect(incomplete.edges).toEqual(initial.edges);
    await check("invalid_input_arity", incomplete);
    await page.getByRole("button", { name: "실행 취소", exact: true }).click();
    await expect(arity).toHaveCount(0);
    expect(await exportGraph()).toEqual(initial);
    expect(posts).toHaveLength(2);
    await check("valid", initial);
    expect(writes).toEqual([]);
    console.log(
      JSON.stringify({
        result: "Real browser structural validation remained read-only",
        codes,
      }),
    );
  } else if (alignmentAcceptance) {
    const { registered, saved, runId } = alignmentAcceptance;
    const apiWrites = [];
    page.on("request", (request) => {
      if (
        request.url().startsWith(origin + "/api/") &&
        !["GET", "HEAD"].includes(request.method())
      )
        apiWrites.push(request.method());
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.goto(origin + "/workflows");
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const run = page.getByLabel("실행 ID", { exact: true });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const undo = page.getByRole("button", { name: "실행 취소", exact: true });
    const redo = page.getByRole("button", { name: "다시 실행", exact: true });
    const left = page.getByRole("button", { name: "왼쪽 정렬", exact: true });
    const top = page.getByRole("button", { name: "위쪽 정렬", exact: true });
    const node = (id) =>
      page.locator('.react-flow__node[data-id="' + id + '"]');
    const selection = page.getByText(/선택 2개$/);
    const registeredMark = page.getByText(
      "등록 초안 " + registered.draft_id + " · r1 · 실행 불허",
      { exact: true },
    );
    async function exportGraph() {
      await page
        .getByRole("button", { name: "JSON 내보내기", exact: true })
        .click();
      return JSON.parse(await json.inputValue());
    }
    await page
      .getByRole("button", { name: saved.name + " v1 · " + runId, exact: true })
      .click();
    await expect(run).toHaveValue(runId);
    await expect(name).toHaveValue(saved.name);
    expect(await exportGraph()).toEqual(saved);
    const start = page.getByRole("button", {
      name: "합성 실행 시작",
      exact: true,
    });
    const stop = page.getByRole("button", { name: "Stop", exact: true });
    const startWasDisabled = await start.isDisabled();
    await expect(stop).toBeDisabled();
    await expect(left).toBeVisible();
    await expect(top).toBeVisible();
    await expect(left).toBeDisabled();
    await expect(top).toBeDisabled();
    await page
      .getByRole("checkbox", { name: "격자 스냅", exact: true })
      .check();

    async function align(axis, base, action) {
      await expect(undo).toBeDisabled();
      // Select in the opposite order to the anchored minimum; the unselected
      // latch also has a smaller coordinate and must not be used as the anchor.
      await node("out").click();
      await expect(action).toBeDisabled();
      await node("nested").click({ modifiers: ["Control"] });
      await expect(selection).toBeVisible();
      await expect(action).toBeEnabled();
      const positions = {
        ...base.presentation,
        out: {
          ...base.presentation.out,
          [axis]: base.presentation.nested[axis],
        },
      };
      const expected = { ...base, presentation: positions };
      await action.click();
      await expect(selection).toBeVisible();
      expect(await exportGraph()).toEqual(expected);
      if (await action.isEnabled()) {
        await action.click();
        expect(await exportGraph()).toEqual(expected);
      }
      await undo.click();
      await expect(undo).toBeDisabled();
      expect(await exportGraph()).toEqual(base);
      await redo.click();
      await expect(redo).toBeDisabled();
      const result = await exportGraph();
      expect(result).toEqual(expected);
      return result;
    }
    const savedMove = await align("x", saved, left);
    await expect(run).toHaveValue(runId);
    await expect(stop).toBeDisabled();
    expect(await start.isDisabled()).toBe(startWasDisabled);

    const registry = page.getByRole("region", { name: "서버 초안 및 참조" });
    await registry.getByRole("button", { name: "서버 초안 조회" }).click();
    await registry
      .getByRole("button", { name: "초안 열기", exact: true })
      .click();
    await expect(registeredMark).toBeVisible();
    expect(await exportGraph()).toEqual(registered.definition);
    const draftMove = await align("y", registered.definition, top);
    await expect(registeredMark).toBeVisible();
    await expect(run).toHaveValue("");

    // Reopening the signed registry reads loses only the local presentation.
    await registry.getByRole("button", { name: "서버 초안 조회" }).click();
    await registry
      .getByRole("button", { name: "초안 열기", exact: true })
      .click();
    await expect
      .poll(async () => (await exportGraph()).presentation)
      .toEqual(registered.definition.presentation);
    expect(await exportGraph()).toEqual(registered.definition);
    await page
      .getByRole("button", { name: saved.name + " v1 · " + runId, exact: true })
      .click();
    await expect(run).toHaveValue(runId);
    expect(await exportGraph()).toEqual(saved);
    expect(apiWrites).toEqual([]);
    console.log(
      JSON.stringify({
        result: "Real browser local workflow alignment passed",
        graphs: [savedMove, draftMove],
      }),
    );
  } else if (templateAcceptance) {
    const { registered, saved } = templateAcceptance;
    const writes = [];
    page.on("request", (r) => {
      if (
        r.url().startsWith(origin + "/api/") &&
        r.method() !== "GET" &&
        r.method() !== "HEAD"
      )
        writes.push(r.method());
    });
    await page.setViewportSize({ width: 1440, height: 1100 });
    await page.goto(origin + "/workflows");
    const name = page.getByLabel("Workflow 이름", { exact: true });
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const exportButton = page.getByRole("button", {
      name: "JSON 내보내기",
      exact: true,
    });
    const undo = page.getByRole("button", { name: "실행 취소", exact: true });
    const redo = page.getByRole("button", { name: "다시 실행", exact: true });
    const registeredMark = page.getByText(
      "등록 초안 " + registered.draft_id + " · r1 · 실행 불허",
      { exact: true },
    );
    async function exportGraph() {
      await exportButton.click();
      return JSON.parse(await json.inputValue());
    }
    await page
      .getByLabel("Workflow 검색")
      .locator("..")
      .getByRole("button", { name: "검색", exact: true })
      .click();
    const savedButton = page.getByRole("button", {
      name: saved.name + " v1",
      exact: true,
    });
    await savedButton.click();
    await expect(name).toHaveValue(saved.name);
    expect(await exportGraph()).toEqual(saved);
    const registry = page.getByRole("region", { name: "서버 초안 및 참조" });
    await registry.getByRole("button", { name: "서버 초안 조회" }).click();
    await registry
      .getByRole("button", { name: "초안 열기", exact: true })
      .click();
    await expect(registeredMark).toBeVisible();
    expect(await exportGraph()).toEqual(registered.definition);
    const unsaved = "keep this unsaved edit on cancel";
    const staleJson = '{"oldEditorInput":true}';
    await name.fill(unsaved);
    await json.fill(staleJson);
    await expect(undo).toBeEnabled();

    const templates = page.locator("summary").filter({
      hasText: /^Workflow 템플릿$/,
    });
    await expect(templates).toBeVisible();
    await templates.click();
    const preset = page.getByLabel("기본 템플릿", { exact: true });
    const apply = page.getByRole("button", {
      name: "템플릿으로 새 초안 열기",
      exact: true,
    });
    async function choose(kind, accepted) {
      await preset.selectOption(kind);
      const dialog = page.waitForEvent("dialog").then(async (d) => {
        const type = d.type();
        const message = d.message();
        if (accepted) await d.accept();
        else await d.dismiss();
        expect(type).toBe("confirm");
        expect(message).toContain("새 합성 초안을 열까요?");
      });
      await Promise.all([dialog, apply.click()]);
    }
    function expectLocal(g, kind) {
      expect(g).toMatchObject({
        schema_version: 2,
        workflow_version: 1,
        mode: "DRY_RUN",
        fixture_only: true,
      });
      expect(g.workflow_id).not.toBe(saved.workflow_id);
      expect(g.risk).toBeUndefined();
      expect(Object.keys(g.presentation).sort()).toEqual(
        g.nodes.map((node) => node.node_id).sort(),
      );
      const nodes = g.nodes.map((n) => n.node_type).sort();
      expect(nodes).toEqual(
        kind === "and"
          ? ["condition_result", "indicator", "indicator", "logic"]
          : ["condition_result", "indicator", "latch"],
      );
      const signals = g.nodes
        .filter((n) => n.node_type === "indicator")
        .map((n) => n.config.series_id)
        .sort();
      expect(signals).toEqual(
        kind === "and"
          ? ["fixture-signal", "fixture-signal-b"]
          : ["fixture-signal"],
      );
      expect(g.edges).toHaveLength(kind === "and" ? 3 : 2);
      if (kind === "and")
        expect(
          g.nodes.find((n) => n.node_type === "logic").config.operator,
        ).toBe("AND");
      else
        expect(
          g.nodes.find((n) => n.node_type === "latch").config,
        ).toMatchObject({
          hits: 2,
          expires_seconds: 60,
        });
    }
    async function expectCleared() {
      await expect(registeredMark).toHaveCount(0);
      await expect(json).toBeEmpty();
      await expect(undo).toBeDisabled();
      await expect(redo).toBeDisabled();
      await expect(
        page.getByRole("button", { name: "합성 실행 시작", exact: true }),
      ).toBeDisabled();
    }
    await expect(apply).toBeDisabled();
    await choose("and", false);
    await expect(name).toHaveValue(unsaved);
    await expect(json).toHaveValue(staleJson);
    await expect(registeredMark).toBeVisible();
    await expect(undo).toBeEnabled();

    await choose("and", true);
    await expectCleared();
    const and = await exportGraph();
    expectLocal(and, "and");
    await name.fill("modified first template");
    await choose("and", true);
    await expectCleared();
    const again = await exportGraph();
    expectLocal(again, "and");
    expect(again.name).toBe(and.name);
    expect(again.workflow_id).not.toBe(and.workflow_id);
    expect(
      again.nodes.some((node) =>
        and.nodes.some((p) => p.node_id === node.node_id),
      ),
    ).toBe(false);
    await name.fill("modified second template");
    await choose("latch", true);
    await expectCleared();
    const latch = await exportGraph();
    expectLocal(latch, "latch");
    expect(latch.workflow_id).not.toBe(and.workflow_id);
    expect(latch.workflow_id).not.toBe(again.workflow_id);

    await savedButton.click();
    await expect(name).toHaveValue(saved.name);
    expect(await exportGraph()).toEqual(saved);
    await registry.getByRole("button", { name: "서버 초안 조회" }).click();
    await registry
      .getByRole("button", { name: "초안 열기", exact: true })
      .click();
    await expect(registeredMark).toBeVisible();
    expect(await exportGraph()).toEqual(registered.definition);
    expect(writes).toEqual([]);
    console.log(
      JSON.stringify({
        result: "Real browser local workflow templates passed",
        templates: [and, again, latch],
      }),
    );
  } else if (statefulEditor || absoluteExpiryEditor) {
    // Exercise typed editor -> owner session/CSRF -> immutable save -> actual
    // PG-backed synthetic evaluation, including recovery through a new page.
    await page.setViewportSize({ width: 1440, height: 1100 });
    const strategy = origin + "/api/v1/strategy";
    const writes = [];
    if (absoluteExpiryEditor) {
      page.on("request", (request) => {
        if (
          request.url().startsWith(strategy + "/") &&
          request.method() !== "GET"
        )
          writes.push([request.method(), request.url()]);
      });
    }
    await page.goto(origin + "/workflows");
    await page.getByRole("button", { name: "JSON 내보내기" }).click();
    const json = page.getByLabel("Workflow JSON 가져오기 / 내보내기");
    const graph = JSON.parse(await json.inputValue());
    const node = (node_id, node_type, config) => ({
      node_id,
      node_type,
      node_schema_version: 1,
      config,
    });
    const edge = (source_node_id, target_node_id) => ({
      edge_id: source_node_id + "-" + target_node_id,
      source_node_id,
      target_node_id,
      source_port: "result",
      target_port: "condition",
    });
    const definition = {
      ...graph,
      name: absoluteExpiryEditor
        ? "Session159 absolute expiry editor"
        : "Session95 stateful editor",
      nodes: [
        node("raw", "indicator", {
          series_id: "fixture-signal",
          unit: "index",
          threshold: "10",
        }),
        node("latch", "latch", { hits: 1, expires_seconds: 60 }),
        node("continuous", "condition_result", {}),
        node("latched", "condition_result", {}),
      ],
      edges: [
        edge("raw", "latch"),
        edge("raw", "continuous"),
        edge("latch", "latched"),
      ],
      presentation: {
        raw: { x: 40, y: 100 },
        latch: { x: 300, y: 100 },
        continuous: { x: 300, y: 300 },
        latched: { x: 560, y: 100 },
      },
    };
    await json.fill(JSON.stringify(definition));
    await page.getByRole("button", { name: "새 Workflow로 가져오기" }).click();
    await page.locator('.react-flow__node[data-id="latch"]').click();
    const absoluteLabel = "절대 만료 시각 (UTC/오프셋)";
    const absoluteOffset = "2026-11-27T10:00:10-05:00";
    const absoluteUtc = "2026-11-27T15:00:10Z";
    const secondsLabel = "유효 기한 (초, 비우면 리셋까지)";
    const daysLabel = "유효 기한 (영업일)";
    if (absoluteExpiryEditor) {
      await page.getByLabel("필요 달성 횟수").fill("1");
      await expect(page.getByLabel(secondsLabel)).toHaveValue("60");
      await page.getByLabel(secondsLabel).fill("");
      await expect(page.getByLabel(daysLabel)).toHaveValue("");
      await page.getByLabel(absoluteLabel).fill(absoluteOffset);
      await expect(page.getByLabel(absoluteLabel)).toHaveValue(absoluteOffset);
      await expect(page.getByLabel("리셋 거래일 수")).toHaveValue("1");
      await expect(page.getByLabel("기준 캘린더")).toHaveValue(
        "xnys_regular_2024_2028_reviewed_20261129",
      );
    } else {
      await page.getByLabel("필요 달성 횟수").fill("2");
      await page.getByLabel("유효 기한 (초, 비우면 리셋까지)").fill("5");
    }
    await page.getByRole("button", { name: "설정 적용", exact: true }).click();
    const saveWire = absoluteExpiryEditor
      ? page.waitForResponse(
          (r) =>
            r.request().method() === "PUT" &&
            r.url().startsWith(strategy + "/workflows/"),
        )
      : undefined;
    await page.getByRole("button", { name: "버전 저장", exact: true }).click();
    const catalogItem = page.getByRole("button", {
      name: definition.name + " v1",
      exact: true,
    });
    await catalogItem.waitFor();
    let savedGraph;
    let startPin;
    if (absoluteExpiryEditor) {
      const saved = await saveWire;
      expect(saved.status()).toBe(200);
      savedGraph = await saved.json();
      const appliedAbs = {
        hits: 1,
        expires_seconds: null,
        expires_at: absoluteUtc,
      };
      const lookupLatch = (data) =>
        data.nodes.find(({ node_id }) => node_id === "latch").config;
      expect(saved.request().postDataJSON()).toMatchObject({
        expected_version: 0,
        definition: {
          workflow_id: savedGraph.data.workflow_id,
          workflow_version: 1,
        },
      });
      expect(lookupLatch(saved.request().postDataJSON().definition)).toEqual({
        ...appliedAbs,
        expires_at: absoluteOffset,
      });
      expect(lookupLatch(savedGraph.data)).toEqual(appliedAbs);
      expect(savedGraph.data).toMatchObject({
        name: definition.name,
        workflow_version: 1,
        fixture_only: true,
        mode: "DRY_RUN",
        reset_policy: definition.reset_policy,
        edges: definition.edges,
      });
      expect(savedGraph.approval_hash).toMatch(/^[0-9a-f]{64}$/);
      const catalogRead = page.waitForResponse(
        (r) =>
          r.request().method() === "GET" &&
          new URL(r.url()).pathname === "/api/v1/strategy/workflows",
      );
      await page.reload();
      const catalog = await catalogRead;
      expect(catalog.status()).toBe(200);
      expect((await catalog.json()).data).toEqual([savedGraph]);
      await catalogItem.click();
      await expect(page.getByLabel("Workflow 이름")).toHaveValue(
        definition.name,
      );
      await page.locator('.react-flow__node[data-id="latch"]').click();
      await expect(page.getByLabel(absoluteLabel)).toHaveValue(absoluteUtc);
      await expect(page.getByLabel(secondsLabel)).toHaveValue("");
      await expect(page.getByLabel(daysLabel)).toHaveValue("");
      await expect(page.getByLabel("필요 달성 횟수")).toHaveValue("1");
      startPin = {
        workflow_id: savedGraph.data.workflow_id,
        workflow_version: savedGraph.data.workflow_version,
        approval_hash: savedGraph.approval_hash,
      };
      previewStage("immutable v1 saved and reopened from owner catalog");
    }
    const started = page.waitForResponse(
      (r) =>
        r.request().method() === "POST" &&
        r.url().endsWith("/api/v1/strategy/dry-runs"),
    );
    await page
      .getByRole("button", { name: "합성 실행 시작", exact: true })
      .click();
    const start = await started;
    expect(start.ok()).toBeTruthy();
    const run = await start.json();
    const runId = run.run_id;
    if (absoluteExpiryEditor) {
      expect(start.request().postDataJSON()).toEqual({
        ...startPin,
        run_id: runId,
      });
      expect(run).toMatchObject({
        evaluation_seq: 0,
        reset_epoch: 0,
        stopped: false,
      });
    }
    const base = Date.parse("2026-11-27T15:00:00Z");
    let ordinal = 0;
    async function step(at, value, observation, sourceAt = at) {
      const event = {
        event_id: "editor-event-" + ++ordinal,
        evaluation_at: new Date(at).toISOString(),
        observations: [
          {
            series_id: "fixture-signal",
            observation_id: observation,
            unit: "index",
            value,
            source_event_at: new Date(sourceAt).toISOString(),
            available_at: new Date(sourceAt).toISOString(),
            quality: "fixture",
          },
        ],
        groups: [],
        refresh: null,
      };
      await page.getByLabel("합성 평가 입력 JSON").fill(JSON.stringify(event));
      const response = page.waitForResponse(
        (r) => r.request().method() === "POST" && r.url().endsWith("/evaluate"),
      );
      await page.getByRole("button", { name: "평가", exact: true }).click();
      const result = await response;
      if (!result.ok())
        throw Error("stateful editor evaluation failed: " + result.status());
      const body = await result.json();
      expect(body.new_intents).toEqual([]);
      expect(body.refresh_requests).toEqual([]);
      await expect(
        page.getByText(new RegExp("실행 .*평가 #" + ordinal)).first(),
      ).toBeVisible();
      return body;
    }
    if (absoluteExpiryEditor) {
      const evaluationSet = [
        [base, "11", "obs-first", "TRUE", "TRUE", "latched", 1, 0, absoluteUtc],
        [
          base + 9999,
          "9",
          "obs-before",
          "FALSE",
          "TRUE",
          "latched",
          1,
          0,
          absoluteUtc,
        ],
        [
          base + 10000,
          "11",
          "obs-cutoff",
          "TRUE",
          "FALSE",
          "latch_absolute_expired",
          0,
          0,
          null,
        ],
        [
          Date.parse("2026-11-30T15:00:00Z"),
          "11",
          "obs-next-session",
          "TRUE",
          "FALSE",
          "latch_absolute_expired",
          0,
          1,
          null,
        ],
      ];
      const evaluations = [];
      for (const [
        at,
        value,
        observation,
        raw,
        effective,
        reason,
        hits,
        epoch,
        expires,
      ] of evaluationSet) {
        const result = await step(at, value, observation);
        expect(result.source_quality_ok).toBe(true);
        expect(result.nodes.raw).toMatchObject({ raw, effective: raw, value });
        expect(result.nodes.continuous.effective).toBe(raw);
        expect(result.nodes.latch).toMatchObject({
          raw,
          effective,
          reason,
          hits,
        });
        expect(result.nodes.latched.effective).toBe(effective);
        expect(result.state).toMatchObject({
          run_id: runId,
          evaluation_seq: evaluations.length + 1,
          reset_epoch: epoch,
          stopped: false,
          memory: { latch: { hits, expires } },
          emitted: [],
        });
        expect(result.state.pending).toEqual({});
        expect(Date.parse(result.state.evaluation_at)).toBe(at);
        expect(result.state.cycle).toEqual(
          epoch === 0
            ? {
                first_open: "2026-11-27T14:30:00Z",
                last_close: "2026-11-27T18:00:00Z",
              }
            : {
                first_open: "2026-11-30T14:30:00Z",
                last_close: "2026-11-30T21:00:00Z",
              },
        );
        evaluations.push(result);
      }
      await expect(
        page.getByText(/MANUAL FIXTURE · 평가 #4 · 의도 0개 · 주기 1/),
      ).toBeVisible();
      const runPath = strategy + "/dry-runs/" + encodeURIComponent(runId);
      expect(writes).toEqual([
        [
          "PUT",
          strategy + "/workflows/" + encodeURIComponent(startPin.workflow_id),
        ],
        ["POST", strategy + "/dry-runs"],
        ...evaluationSet.map(() => ["POST", runPath + "/evaluate"]),
      ]);
      console.log(
        JSON.stringify({
          result:
            "Real browser absolute expiry editor HTTPS/PG roundtrip passed",
          savedGraph,
          runId,
          evaluations,
        }),
      );
    } else {
      let result = await step(base, "11", "obs-one");
      expect(result.nodes.continuous.effective).toBe("TRUE");
      expect(result.nodes.latch.hits).toBe(1);
      expect(result.nodes.latched.effective).toBe("FALSE");
      // Reload UI and the actual persisted run before replaying an observation.
      await page.reload();
      await page.getByLabel("실행 ID").fill(runId);
      const [detail] = await Promise.all([
        page.waitForResponse(
          (r) =>
            r.request().method() === "GET" &&
            r.url() ===
              strategy + "/dry-runs/" + encodeURIComponent(runId) + "/detail",
        ),
        page.getByRole("button", { name: "실행 조회", exact: true }).click(),
      ]);
      expect(detail.status()).toBe(200);
      const { workflow_id, workflow_version, approval_hash } = start
        .request()
        .postDataJSON();
      expect(await detail.json()).toMatchObject({
        definition: {
          data: {
            workflow_id,
            workflow_version,
            mode: "DRY_RUN",
            fixture_only: true,
          },
          approval_hash,
        },
        state: { run_id: runId, evaluation_seq: 1, stopped: false },
        latest: result,
      });
      // The overview's aggregate row can already show #1 while manual detail
      // is in flight. Wait for the selected form that detail actually installs.
      const execution = page
        .getByRole("heading", { name: "DRY_RUN 실행 및 이력", exact: true })
        .locator("..");
      await expect(
        execution.getByText(
          "실행 " + runId + " · MANUAL FIXTURE · 평가 #1 · 의도 0개 · 주기 0",
          { exact: true },
        ),
      ).toBeVisible();
      result = await step(base + 1000, "11", "obs-one", base);
      expect(result.nodes.latch.hits).toBe(1);
      result = await step(base + 2000, "9", "obs-two");
      expect(result.nodes.continuous.effective).toBe("FALSE");
      result = await step(base + 3000, "11", "obs-three");
      expect(result.nodes.latch.hits).toBe(2);
      expect(result.nodes.latched.effective).toBe("TRUE");
      result = await step(base + 4000, "9", "obs-four");
      expect(result.nodes.continuous.effective).toBe("FALSE");
      expect(result.nodes.latched.effective).toBe("TRUE");
      result = await step(base + 8000, "9", "obs-five");
      expect(result.nodes.latch.hits).toBe(0);
      expect(result.nodes.latched.effective).toBe("FALSE");
      const priorEpoch = result.state.reset_epoch;
      result = await step(
        Date.parse("2026-11-30T15:00:00Z"),
        "11",
        "obs-next-session",
      );
      expect(result.state.reset_epoch).toBeGreaterThan(priorEpoch);
      expect(result.nodes.latch.hits).toBe(1);
      await page.getByRole("button", { name: "Stop", exact: true }).click();
      await page.getByText(/STOPPED/).waitFor();
      console.log("Session95 stateful editor HTTPS/PG roundtrip passed");
    }
  } else if (mixedReadyChildAcceptance) {
    const { parent, child, proofs } = mixedReadyChildAcceptance;
    const [, latest] = proofs;
    const base = origin + "/api/v1/strategy";
    const run = base + "/dry-runs/" + encodeURIComponent(latest.run_id);
    const detail = run + "/detail";
    const history = run + "/mixed-sequence";
    const listUrl = history + "?limit=10";
    const writes = [];
    const reads = [];
    const background = new Set([
      base + "/dry-runs",
      base + "/dry-runs-stream",
      run + "/stream",
      run + "/live-view",
    ]);
    page.on("request", (r) => {
      const url = r.url();
      if (!url.startsWith(origin + "/api/")) return;
      if (r.method() !== "GET") writes.push(r.method());
      else if (url.startsWith(base + "/") && !background.has(url.split("?")[0]))
        reads.push(url);
    });
    const exact = (url) =>
      page.waitForResponse(
        (r) => r.url() === url && r.request().method() === "GET",
      );
    const monitor = page.getByRole("region", {
      name: "확정 혼합 조건 모니터링",
      exact: true,
    });
    const top = (id) =>
      monitor
        .locator(".strategy-metrics")
        .getByText(id, { exact: true })
        .first()
        .locator("..");
    function checked(response) {
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
    }
    async function read(url, button) {
      const [response] = await Promise.all([
        exact(url),
        monitor.getByRole("button", { name: button, exact: true }).click(),
      ]);
      checked(response);
      return response.json();
    }

    await page.setViewportSize({ width: 1440, height: 1200 });
    await page.goto(origin + "/workflows", { waitUntil: "domcontentloaded" });
    const [selectedRun] = await Promise.all([
      exact(detail),
      page
        .getByRole("button", {
          name: parent.data.name + " v1 · " + latest.run_id,
          exact: true,
        })
        .click(),
    ]);
    checked(selectedRun);
    const runData = await selectedRun.json();
    expect(runData.definition).toEqual(parent);
    expect(runData.state).toMatchObject({
      run_id: latest.run_id,
      evaluation_seq: 0,
      stopped: false,
    });
    expect(runData.latest).toBeNull();
    expect(runData.committed_enrolled).toBe(true);
    await expect(
      monitor.getByText(
        "등록 상태 manual · 혼합 평가 #2 · ready · Checkpoint #0",
        { exact: true },
      ),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "평가", exact: true }),
    ).toHaveCount(0);
    expect(reads).toEqual([base + "/workflows", detail]);
    previewStage("exact run pin and separate manual Mixed lane accepted");

    const listed = await read(listUrl, "혼합 평가 목록 조회");
    expect(listed).toEqual({
      run_id: latest.run_id,
      workflow_id: parent.data.workflow_id,
      workflow_version: 1,
      approval_hash: parent.approval_hash,
      data: [...proofs]
        .reverse()
        .map(({ ordinal, request_id, frame_hash, reason, as_of }) => ({
          ordinal,
          request_id,
          frame_hash,
          reason,
          as_of,
        })),
      next_cursor: null,
    });
    const selector = monitor.getByLabel("과거 혼합 평가", { exact: true });
    const pathAudit = monitor.getByRole("region", {
      name: "과거 평가 경로 감사",
      exact: true,
    });
    await expect(selector).toHaveValue("");
    const expectedReads = [base + "/workflows", detail, listUrl];
    for (const [index, proof] of proofs.entries()) {
      const truth = index === 0 ? "UNKNOWN" : "FALSE";
      await selector.selectOption(String(proof.ordinal));
      expect(reads).toEqual(expectedReads);
      await expect(pathAudit).toHaveCount(0);
      const url =
        history +
        "/" +
        encodeURIComponent(proof.request_id) +
        "?condition_counts=true";
      const actual = await read(url, "원본 검증 및 상세 조건 조회");
      expectedReads.push(url);
      expect(actual).toEqual(proof);
      expect(actual).toMatchObject({
        ordinal: index + 1,
        reason: "ready",
        source_quality_ok: true,
        execution_allowed: false,
      });
      expect(actual.action_decisions).toBeUndefined();
      expect(actual.paths).toHaveLength(2);
      const [root, invocation] = actual.paths;
      expect(root).toMatchObject({
        path: [],
        workflow_version: 1,
        approval_hash: parent.approval_hash,
      });
      expect(invocation).toMatchObject({
        path: ["nested"],
        workflow_id: child.workflow_id,
        workflow_version: 1,
        approval_hash: child.approval_hash,
      });
      expect(invocation.nodes["cross-source"]).toMatchObject({
        raw: truth,
        effective: truth,
        reason: "evaluated",
        value: null,
      });
      expect(invocation.nodes["child-out"]).toMatchObject({
        raw: truth,
        effective: truth,
        value: null,
      });
      expect(actual.nodes.nested).toMatchObject({
        raw: truth,
        effective: truth,
        reason: "child:condition_result",
        value: null,
      });
      expect(actual.nodes.group.effective).toBe("TRUE");
      await expect(
        monitor.getByText("선택한 평가 #" + proof.ordinal + " · ready", {
          exact: false,
        }),
      ).toBeVisible();
      await expect(
        monitor.getByText("과거 평가 원본 재생 · 당시 입력 품질 확인", {
          exact: true,
        }),
      ).toBeVisible();
      await expect(top("nested").locator("strong")).toHaveText(
        truth + " / " + truth,
      );
      await expect(top("group").locator("strong")).toHaveText("TRUE / TRUE");
      const summary = pathAudit.getByText(
        "nested · " + child.workflow_id + " v1",
        { exact: true },
      );
      await summary.click();
      const path = summary.locator("..");
      await expect(
        path.getByText(
          "리셋 주기 " + invocation.reset_epoch + " · " + child.approval_hash,
          {
            exact: true,
          },
        ),
      ).toBeVisible();
      for (const id of ["cross-source", "child-out"])
        await expect(
          path.getByText(id, { exact: true }).locator("..").locator("strong"),
        ).toHaveText(truth + " / " + truth);
      previewStage(
        "exact healthy history and direct child truth accepted: " + truth,
      );
    }
    expect(reads).toEqual(expectedReads);
    expect(writes).toEqual([]);
    console.log(
      JSON.stringify({
        result:
          "Real committed Mixed history distinguishes healthy child UNKNOWN and FALSE",
      }),
    );
  } else if (archivedMixed || archivedGroup || archivedIngress) {
    const originals = archivedMixed ?? archivedGroup ?? archivedIngress;
    const latest = originals.at(-1);
    const mixed = !!archivedMixed;
    const ingress = !!archivedIngress;
    const lane = ingress ? "ingress" : mixed ? "mixed" : "group";
    const label = ingress ? "시장" : mixed ? "혼합" : "그룹";
    expect(
      originals.map((r) => [r.ordinal, ingress ? r.frame_kind : r.reason]),
    ).toEqual(
      ingress
        ? [
            [1, "market"],
            [2, "clock"],
            [3, "market"],
          ]
        : mixed
          ? [
              [4, "ready"],
              [5, "clock"],
              [6, "ready"],
            ]
          : [
              [2, "clock"],
              [4, "ready"],
              [5, "unknown"],
              [7, "ready"],
            ],
    );
    if (ingress) expect(latest.source_quality_ok).toBe(false);
    const root = latest.paths[0];
    const runPath =
      origin + "/api/v1/strategy/dry-runs/" + encodeURIComponent(latest.run_id);
    const history =
      runPath + (ingress ? "/ingress-history" : "/" + lane + "-sequence");
    const streamUrl = runPath + "/stream";
    const monitored = new Set([
      ...["/dry-runs", "/dry-runs-stream"].flatMap((path) =>
        [1, 20].map(
          (limit) =>
            origin + "/api/v1/strategy" + path + "?after=&limit=" + limit,
        ),
      ),
      streamUrl,
      runPath + "/live-view",
    ]);
    const foreground = [];
    const mutations = [];
    const reads = [];
    const otherLaneReads = [];
    page.on("request", (request) => {
      if (
        mixed &&
        request.method() === "GET" &&
        request.url().startsWith(origin + "/api/v1/strategy/") &&
        !monitored.has(request.url())
      )
        foreground.push(request.url());
      if (
        request.url().startsWith(origin + "/api/v1/strategy/") &&
        request.method() !== "GET"
      )
        mutations.push(request.method());
      if (request.url().startsWith(history)) reads.push(request.url());
      if (
        ["/group-sequence", "/mixed-sequence", "/ingress-history"].some(
          (segment) =>
            request.url().startsWith(runPath + segment) &&
            runPath + segment !== history,
        )
      )
        otherLaneReads.push(request.url());
    });
    const cdp = mixed ? await context.newCDPSession(page) : undefined;
    let stoppedFrame;
    if (cdp) {
      const streamIds = new Set();
      cdp.on("Network.requestWillBeSent", ({ requestId, request }) => {
        if (request.url === streamUrl) streamIds.add(requestId);
      });
      cdp.on(
        "Network.eventSourceMessageReceived",
        ({ requestId, eventName, data }) => {
          if (
            !stoppedFrame &&
            streamIds.has(requestId) &&
            eventName === "workflow.snapshot"
          )
            stoppedFrame = JSON.parse(data);
        },
      );
      await cdp.send("Network.enable");
    }
    await page.goto(origin + "/workflows");
    const detailWait = page.waitForResponse(
      (r) => r.url() === runPath + "/detail",
    );
    const streamOpen = mixed ? page.waitForResponse(streamUrl) : undefined;
    const historyRow = page.getByRole("button", {
      name: new RegExp(latest.run_id),
    });
    if (mixed)
      await expect(
        historyRow.locator("..").getByText(/^STOPPED · 평가/),
      ).toBeVisible();
    await historyRow.click();
    const detailResponse = await detailWait;
    expect(detailResponse.status()).toBe(200);
    const detailBody = await detailResponse.json();
    expect(detailBody).toMatchObject({
      definition: {
        data: { workflow_id: root.workflow_id, workflow_version: 1 },
        approval_hash: root.approval_hash,
      },
      state: { stopped: true },
      reservation_status: "released",
      definition_archived: true,
    });
    if (mixed) {
      expect(detailResponse.headers()["cache-control"]).toBe("no-store");
      expect(detailBody.state).toMatchObject({
        run_id: latest.run_id,
        stop_reason: "operator",
      });
      await expect.poll(() => stoppedFrame?.data?.run_id).toBe(latest.run_id);
      const streamResponse = await streamOpen;
      expect(streamResponse.status()).toBe(200);
      expect(streamResponse.headers()["content-type"]).toMatch(
        /^text\/event-stream\b/,
      );
      expect(streamResponse.headers()["cache-control"]).toBe("no-store");
      expect(stoppedFrame).toMatchObject({
        mode: "DRY_RUN",
        sequence: 0,
        data: {
          run_id: latest.run_id,
          workflow_id: root.workflow_id,
          workflow_version: 1,
          approval_hash: root.approval_hash,
          stopped: true,
          stop_reason: detailBody.state.stop_reason,
          committed_enrolled: true,
        },
      });
      const live = page.getByLabel("실시간 실행 상태", { exact: true });
      await expect(
        live.getByText("중단 사유 · 명시적 중단 요청", { exact: true }),
      ).toBeVisible();
      await expect(live.getByText(/중단 사유/)).toHaveCount(1);
      await expect(live.getByText("operator", { exact: true })).toHaveCount(0);
      await expect(live.getByText(/달성 후 유지/)).toHaveCount(0);
      await expect(
        page
          .getByRole("region", { name: "Workflow 캔버스", exact: true })
          .getByText(/마지막 합성 평가 #/),
      ).toHaveCount(0);
      await cdp.detach();
    }
    await expect(
      page.getByText("중단된 확정 실행 · 기록 조회 전용"),
    ).toBeVisible();
    await expect(
      page.getByText("예약 참조 해제", { exact: false }),
    ).toBeVisible();
    await expect(
      page.getByText("고정 정의 보관됨", { exact: false }),
    ).toBeVisible();
    const start = page.getByRole("button", {
      name: "합성 실행 시작",
      exact: true,
    });
    if (await start.count()) await expect(start).toBeDisabled();
    await expect(
      page.getByRole("button", { name: "평가", exact: true }),
    ).toHaveCount(0);
    await expect(page.getByLabel("합성 평가 입력 JSON")).toHaveCount(0);
    const monitor = page.getByRole("region", {
      name: "확정 " + label + " 조건 모니터링",
    });
    const head = monitor.getByText(
      "등록 상태 stopped · " +
        (ingress ? "별도" : label) +
        " 평가 #" +
        latest.ordinal,
    );
    await expect(head).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Stop", exact: true }),
    ).toBeDisabled();
    expect(reads).toEqual([]);
    async function read(path, button) {
      const wait = page.waitForResponse((r) => r.url() === path);
      await monitor.getByRole("button", { name: button }).click();
      const response = await wait;
      expect(response.request().method()).toBe("GET");
      expect(response.status()).toBe(200);
      expect(response.headers()["cache-control"]).toBe("no-store");
      return response.json();
    }
    const expected = [history + "?limit=10"];
    const list = await read(expected[0], label + " 평가 목록 조회");
    expect(list).toMatchObject({
      run_id: latest.run_id,
      workflow_id: root.workflow_id,
      workflow_version: root.workflow_version,
      approval_hash: root.approval_hash,
      next_cursor: null,
    });
    expect(list.data.map((r) => r.ordinal)).toEqual(
      Array.from({ length: latest.ordinal }, (_, i) => latest.ordinal - i),
    );
    const select = monitor.getByLabel("과거 " + label + " 평가", {
      exact: true,
    });
    await expect(select).toHaveValue("");
    const paths = monitor.getByRole("region", { name: "과거 평가 경로 감사" });
    const countLabel = { name: "직접 호출 감사 노드 집계", exact: true };
    const conditionLabel = { name: "직접 호출 감사 조건식 집계", exact: true };
    const counts = monitor.getByRole("group", countLabel);
    const conditionCounts = monitor.getByRole("group", conditionLabel);
    await expect(counts).toHaveCount(0);
    await expect(conditionCounts).toHaveCount(0);
    for (const original of originals) {
      const { ordinal, request_id, frame_hash, reason, as_of, frame_kind } =
        original;
      const kind = ingress ? frame_kind : reason;
      if (ingress) {
        if (kind === "clock") {
          expect(original.paths).toHaveLength(1);
          expect(
            original.paths[0].edges.every((e) => e.status === "unevaluated"),
          ).toBe(true);
        } else expect(original.paths.length).toBeGreaterThanOrEqual(1);
      } else if (mixed && reason === "ready")
        expect(original.paths.length).toBeGreaterThan(1);
      else expect(original.paths).toHaveLength(1);
      expect(list.data[latest.ordinal - ordinal]).toEqual({
        ordinal,
        frame_hash,
        as_of,
        ...(ingress ? { frame_kind } : { request_id, reason }),
      });
      await select.selectOption(String(ordinal));
      await expect(paths).toHaveCount(0);
      await expect(counts).toHaveCount(0);
      await expect(conditionCounts).toHaveCount(0);
      expect(reads).toEqual(expected);
      const requestedConditions = mixed && reason === "ready";
      const auditPath =
        history +
        "/" +
        (ingress ? ordinal : encodeURIComponent(request_id)) +
        (requestedConditions ? "?condition_counts=true" : "");
      const exactAudit = await read(auditPath, "원본 검증 및 상세 조건 조회");
      // The archived v1 child is relative -> short latch -> out:
      // only the canonical outer latch expression counts, not three audit nodes.
      const typed = requestedConditions
        ? { fulfilled: ordinal === 4 ? 1 : 0, total: 1 }
        : null;
      expect(
        exactAudit.paths
          .filter((p) => Object.hasOwn(p, "condition_counts"))
          .map(({ path, condition_counts }) => ({ path, condition_counts })),
      ).toEqual(
        typed ? [{ path: ["due-child"], condition_counts: typed }] : [],
      );
      const oldPaths = exactAudit.paths.map((path) => {
        const old = { ...path };
        delete old.condition_counts;
        return old;
      });
      expect({ ...exactAudit, paths: oldPaths }).toEqual(original);
      expected.push(auditPath);
      await expect(
        monitor.getByText("선택한 평가 #" + ordinal + " · " + kind),
      ).toBeVisible();
      await expect(paths.locator("summary")).toHaveCount(original.paths.length);
      const wanted = mixed ? mixedDirectAuditCounts[String(ordinal)] : [];
      expect(wanted).toHaveLength(mixed && reason === "ready" ? 1 : 0);
      for (const invocation of original.paths) {
        const title =
          (invocation.path.length
            ? invocation.path.join(" / ")
            : "최상위 Workflow") +
          " · " +
          invocation.workflow_id +
          " v" +
          invocation.workflow_version;
        const summary = paths.getByText(title, { exact: true });
        await expect(summary).toBeVisible();
        if (invocation.path.length) await summary.click();
        await expect(
          summary
            .locator("xpath=..")
            .getByText(
              "리셋 주기 " +
                invocation.reset_epoch +
                " · " +
                invocation.approval_hash,
              { exact: true },
            ),
        ).toBeVisible();
        const direct = summary
          .locator("xpath=..")
          .getByRole("group", countLabel);
        const count = wanted.find(
          (row) => JSON.stringify(row.path) === JSON.stringify(invocation.path),
        );
        if (count)
          await expect(direct).toHaveText(
            "유효 TRUE " + count.true + " / 감사 노드 " + count.total,
          );
        else await expect(direct).toHaveCount(0);
        const conditionGroup = summary
          .locator("xpath=..")
          .getByRole("group", conditionLabel);
        if (
          typed &&
          invocation.path.length === 1 &&
          invocation.path[0] === "due-child"
        )
          await expect(conditionGroup).toHaveText(
            "유효 충족 " + typed.fulfilled + " / 조건식 " + typed.total,
          );
        else await expect(conditionGroup).toHaveCount(0);
      }
      await expect(counts).toHaveCount(wanted.length);
      await expect(conditionCounts).toHaveCount(typed ? 1 : 0);
      if (mixed && reason === "clock") {
        await expect(
          monitor.getByText(/mixed_clock_child_transition/).first(),
        ).toBeVisible();
        await expect(
          monitor.getByText(/mixed_clock_wait_invalidated/).first(),
        ).toBeVisible();
      }
      if (ingress) {
        await expect(
          monitor.getByText(
            "과거 Ingress 평가 #" + ordinal + " 원본 재생 · 실행 불허",
          ),
        ).toBeVisible();
        await expect(
          monitor.getByText("마지막 확정 평가 기록 (과거)"),
        ).toBeVisible();
      }
      if (!ingress && !mixed && reason === "unknown") {
        expect(original.refresh_reason).toBe("unsupported_group_transport");
        expect(original.refresh_generation).toMatch(/^[a-f0-9]{64}$/);
        await expect(
          monitor.getByText(
            "갱신 차단 · " +
              original.refresh_reason +
              " · " +
              original.refresh_generation,
          ),
        ).toBeVisible();
        await expect(
          monitor.getByText("UNKNOWN / UNKNOWN").first(),
        ).toBeVisible();
      } else {
        await expect(
          monitor.getByText(/갱신 차단 · unsupported_group_transport/),
        ).toHaveCount(0);
      }
      await expect(head).toBeVisible();
      if (await start.count()) await expect(start).toBeDisabled();
      await expect(
        page.getByRole("button", { name: "평가", exact: true }),
      ).toHaveCount(0);
    }
    expect(reads).toEqual(expected);
    expect(otherLaneReads).toEqual([]);
    expect(mutations).toEqual([]);
    if (mixed)
      expect(foreground).toEqual([
        origin + "/api/v1/strategy/workflows",
        runPath + "/detail",
        ...expected,
      ]);
    console.log("Real browser archived " + lane + " monitor passed");
  } else if (mixedRun) {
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
} catch (error) {
  if (
    runSessionExpiryAcceptance ||
    runReconnectAcceptance ||
    workflowImportAcceptance ||
    workflowCycleRepairAcceptance ||
    workflowDraftConflictAcceptance ||
    nestedBranchAcceptance ||
    mixedReadyChildAcceptance
  )
    previewStage(
      "assertion or operation failed before browser cleanup: " +
        (error instanceof Error ? error.name : "unknown"),
    );
  throw error;
} finally {
  if (
    runSessionExpiryAcceptance ||
    runReconnectAcceptance ||
    workflowImportAcceptance ||
    workflowCycleRepairAcceptance ||
    workflowDraftConflictAcceptance ||
    nestedBranchAcceptance ||
    mixedReadyChildAcceptance
  )
    previewStage("closing native browser");
  await browser.close();
  if (
    workflowImportAcceptance ||
    workflowCycleRepairAcceptance ||
    workflowDraftConflictAcceptance ||
    nestedBranchAcceptance ||
    mixedReadyChildAcceptance
  )
    previewStage("native browser closed");
}
