import { useEffect, useLayoutEffect, useState } from "react";
import { Link, useLocation, useNavigate } from "react-router";
import {
  type GraphNode,
  type GraphRecord,
  type RunOverview,
  type RunSummary,
  type RunLiveView,
  qualifiedServerTime,
  strategyRequest,
} from "./strategy-api";
import type { components } from "../../../packages/contracts/generated/api";
import { type StreamStatus, useWorkflowStream } from "./strategy-stream";
import { PathAudit, validPaths } from "./strategy-paths";
import { validSavedWorkflowPin } from "./strategy-node-drag";

function overview(raw: unknown): RunOverview {
  const v = raw as RunOverview;
  if (
    !v ||
    v.mode !== "DRY_RUN" ||
    !Array.isArray(v.data) ||
    !Number.isSafeInteger(v.active_definitions) ||
    v.active_definitions < 0 ||
    !Number.isSafeInteger(v.active_runs) ||
    v.active_runs < v.active_definitions
  )
    throw Error("invalid overview");
  return v;
}

function activeOverview(raw: unknown): RunOverview {
  const v = overview(raw);
  // A server that ignored the filter must not be mistaken for an active list.
  if (
    v.data.some(
      (run) =>
        run?.status !== "RUNNING" &&
        run?.status !== "MONITORING" &&
        run?.status !== "WAITING",
    )
  )
    throw Error("invalid active run page");
  return v;
}

function detail(raw: unknown): RunLiveView {
  const v = raw as RunLiveView;
  if (
    !v ||
    v.mode !== "DRY_RUN" ||
    !Array.isArray(v.nodes) ||
    !Array.isArray(v.condition_summary) ||
    !Number.isSafeInteger(v.evaluation_seq) ||
    !v.clock
  )
    throw Error("invalid run detail");
  return v;
}

function useRunOverview(after = "", limit = 20, activeOnly = false) {
  const query = new URLSearchParams({ after, limit: String(limit) });
  if (activeOnly) query.set("active_only", "true");
  const q = "?" + query;
  return useWorkflowStream(
    "/dry-runs-stream" + q,
    "/dry-runs" + q,
    activeOnly ? activeOverview : overview,
  );
}

const allRunMonitorPath = "/workflows#run-monitor";
const activeRunMonitorPath = "/workflows?active_only=true#run-monitor";

const connectionLabel: Record<StreamStatus, string> = {
  live: "SSE 연결",
  polling: "REST 조회 (SSE 미연결)",
  unavailable: "연결 끊김",
  connecting: "연결 중",
};
const overviewStamp = "활성 집계 스냅샷 수신 기준";

function SnapshotTime({ at }: { at: string | null }) {
  return at === null ? "—" : <time dateTime={at}>{at}</time>;
}

function RunEvaluationTime({ row }: { row: RunSummary }) {
  const { evaluation_seq: sequence, evaluation_at: recorded } = row;
  if (!Number.isSafeInteger(sequence) || sequence < 0) return null;
  if (sequence === 0)
    return recorded === null ? <small>실행 상태 평가 기록 없음</small> : null;

  const at = qualifiedServerTime(recorded);
  return at === null ? (
    <small>실행 상태 평가 시각 확인 불가</small>
  ) : (
    <small>
      실행 상태 평가 시각 <SnapshotTime at={at} />
    </small>
  );
}

export function WorkflowCount() {
  const { data, status, asOf, viewAsOf } = useRunOverview("", 1);
  return (
    <Link
      to={activeRunMonitorPath}
      className="topbar-pill"
      title={
        data
          ? [
              "합성 DRY_RUN의 실행·시계 감시만 집계",
              connectionLabel[status],
              overviewStamp + " " + (viewAsOf ?? "—"),
              "서버 확인 " + (asOf ?? "—"),
            ].join(" · ")
          : "서버 집계 미확인"
      }
    >
      활성 Workflow{" "}
      {data
        ? data.active_definitions + "개 (DRY_RUN)"
        : status === "unavailable"
          ? "조회 불가"
          : "조회 중"}
    </Link>
  );
}

type RunMonitorProps = {
  onSelect: (row: RunSummary) => void;
  disabled: boolean;
  openedRun?: Pick<
    RunSummary,
    "run_id" | "workflow_id" | "workflow_version"
  > | null;
};

export function RunMonitor(props: RunMonitorProps) {
  const { search, hash, key } = useLocation();
  const choices = new URLSearchParams(search).getAll("active_only");
  const activeOnly = choices.length === 1 && choices[0] === "true";
  useEffect(() => {
    if (hash !== "#run-monitor") return;
    const target = document.getElementById("run-monitor");
    target?.focus({ preventScroll: true });
    target?.scrollIntoView?.({ block: "start" });
  }, [hash, key]);
  // Make a scope change start at its own first page, not the old cursor.
  return (
    <RunMonitorPage
      key={activeOnly ? "active" : "all"}
      {...props}
      activeOnly={activeOnly}
    />
  );
}

function RunMonitorPage({
  onSelect,
  disabled,
  openedRun,
  activeOnly,
}: RunMonitorProps & { activeOnly: boolean }) {
  const navigate = useNavigate();
  const [after, setAfter] = useState("");
  const { data, status, asOf, viewAsOf } = useRunOverview(
    after,
    20,
    activeOnly,
  );
  const rowCounts = new Map<string, number>();
  for (const row of data?.data ?? [])
    rowCounts.set(row.run_id, (rowCounts.get(row.run_id) ?? 0) + 1);
  const current =
    openedRun && rowCounts.get(openedRun.run_id) === 1
      ? data?.data.find(
          (row) =>
            row.run_id === openedRun.run_id &&
            row.workflow_id === openedRun.workflow_id &&
            row.workflow_version === openedRun.workflow_version,
        )
      : undefined;
  return (
    <section
      className="panel strategy-stack"
      id="run-monitor"
      tabIndex={-1}
      aria-labelledby="run-monitor-title"
    >
      <h2 id="run-monitor-title">DRY_RUN 실행 모니터링</h2>
      <div className="segment-tabs" role="group" aria-label="실행 목록 범위">
        <button
          type="button"
          aria-pressed={activeOnly}
          onClick={() => {
            if (!activeOnly) void navigate(activeRunMonitorPath);
          }}
        >
          활성 실행만
        </button>
        <button
          type="button"
          aria-pressed={!activeOnly}
          onClick={() => {
            if (activeOnly) void navigate(allRunMonitorPath);
          }}
        >
          전체 실행
        </button>
      </div>
      {activeOnly && (
        <small>활성 실행만 표시 · 같은 Workflow의 여러 실행은 각각 표시</small>
      )}
      <p>
        활성 정의 {data?.active_definitions ?? "—"}개 · 활성 실행{" "}
        {data?.active_runs ?? "—"}개
      </p>
      <small>
        활성 집계는 합성 실행만 포함 · 확정 시장 등록은 별도 표시 ·{" "}
        {connectionLabel[status]} · 서버 확인 {asOf ?? "—"}
      </small>
      {data ? (
        <small>
          {overviewStamp} <SnapshotTime at={viewAsOf} /> · 시계 Worker 최근 poll{" "}
          {data.clock_pool_healthy ? "확인" : "미확인"} · 이벤트 Worker 최근
          poll {data.inbox_pool_healthy ? "확인" : "미확인"}
        </small>
      ) : (
        <p>
          {status === "unavailable"
            ? "조회 불가 (인증 또는 저장소 확인 필요)"
            : "조회 중"}
        </p>
      )}
      {data?.data.map((row, index) => (
        <div
          className="strategy-toolbar"
          key={
            rowCounts.get(row.run_id) === 1
              ? row.run_id
              : JSON.stringify([row.run_id, index])
          }
        >
          <button
            disabled={disabled}
            aria-current={current === row ? "true" : undefined}
            onClick={() => onSelect(row)}
          >
            {row.name} v{row.workflow_version} · {row.run_id}
          </button>
          {current === row && <small>상세 열림</small>}
          <small>
            {row.status} · 평가 #{row.evaluation_seq} · 주기 {row.reset_epoch} ·
            대기 {row.pending_count} · Intent {row.intent_count}
          </small>
          <RunEvaluationTime row={row} />
        </div>
      ))}
      {data && !data.data.length && (
        <small>
          {activeOnly ? "현재 페이지에 활성 실행 없음" : "표시할 실행 없음"}
        </small>
      )}
      <div className="strategy-toolbar">
        {after && <button onClick={() => setAfter("")}>첫 페이지</button>}
        {data?.next_cursor && (
          <button onClick={() => setAfter(data.next_cursor!)}>
            다음 실행 페이지
          </button>
        )}
      </div>
    </section>
  );
}

export function ConditionOverview({
  view,
}: {
  view: Pick<RunLiveView, "nodes" | "condition_summary" | "stopped">;
}) {
  const nodes = new Map(view.nodes.map((n) => [n.node_id, n]));
  const state = (id: string) =>
    view.stopped
      ? "STOPPED"
      : (nodes.get(id)?.result?.effective ?? "UNEVALUATED");
  const counts = new Map<string, number>();
  for (const item of view.condition_summary) {
    const s = state(item.node_id);
    counts.set(s, (counts.get(s) ?? 0) + 1);
  }
  return (
    <section aria-label="연결 조건식 요약" className="strategy-stack">
      <h4>연결 조건식 요약</h4>
      <p>
        충족 {counts.get("TRUE") ?? 0}/{view.condition_summary.length} · 미충족{" "}
        {counts.get("FALSE") ?? 0} · UNKNOWN {counts.get("UNKNOWN") ?? 0} ·{" "}
        미평가 {counts.get("UNEVALUATED") ?? 0} · 미선택{" "}
        {counts.get("SKIPPED") ?? 0} · 중단 {counts.get("STOPPED") ?? 0}
      </p>
      {view.condition_summary.map((item) => (
        <details key={item.node_id}>
          <summary>
            {item.node_id} {nodes.get(item.node_id)?.operator ?? ""} ·{" "}
            {state(item.node_id)}
          </summary>
          <div className="strategy-stack">
            {[item.node_id, ...(item.inputs ?? [])].map((id) => {
              const n = nodes.get(id);
              const r = view.stopped ? null : n?.result;
              return (
                <div key={id}>
                  <strong>
                    {id} {n?.operator ?? n?.kind}
                  </strong>{" "}
                  · {r?.raw ?? "—"} / {state(id)}
                  {r && (
                    <small>
                      {" · "}
                      {r.reason} · hit {r.hits}
                      {n?.required_hits != null ? "/" + n.required_hits : ""}
                      {r.value != null ? " · 값 " + r.value : ""}
                      {n?.expires_at ? " · 만료 " + n.expires_at : ""}
                    </small>
                  )}
                </div>
              );
            })}
            {(item.edges ?? []).map((e) => (
              <small key={e.edge_id}>
                {e.source_node_id}:{e.source_port} → {e.target_node_id}:
                {e.target_port}
              </small>
            ))}
          </div>
        </details>
      ))}
      <small>
        고정 그래프의 최종 유효 판정 기준 · 내부 입력은 집계 제외 · 주문 가능성
        아님
      </small>
    </section>
  );
}

function RefreshAudit({
  refresh,
}: {
  refresh: components["schemas"]["RefreshView"];
}) {
  if (
    refresh.execution_allowed !== false ||
    !/^[a-f0-9]{64}$/.test(refresh.generation) ||
    !["pending", "applied", "rejected", "canceled"].includes(refresh.status)
  )
    return <small>갱신 원장 정보 확인 불가</small>;
  return (
    <section aria-label="갱신 세대 감사" className="strategy-stack">
      <h4>갱신 세대 감사</h4>
      <strong>
        {refresh.status} · 대상 {refresh.target_count}개
      </strong>
      <small>
        시작 평가 #{refresh.parent_ordinal} · 후속 평가 #
        {refresh.followup_ordinal ?? "—"}
        {refresh.reason && " · " + refresh.reason}
      </small>
      <small>
        기한 {refresh.deadline_at}
        {refresh.deadline_elapsed && " · 기한 경과, 최종 처리 대기"}
      </small>
      <small>
        Generation {refresh.generation} · 원장 기록이며 현재 실행 허가 아님
      </small>
    </section>
  );
}

type IngressView = NonNullable<RunLiveView["committed"]>;
type IngressAudit = components["schemas"]["HistoryAudit"];
type IngressPage = components["schemas"]["IngressHistoryPage"];

function HistoricalConditions({
  projection,
}: {
  projection: NonNullable<IngressView["historical"]>;
}) {
  return (
    <>
      <small>
        리셋 주기 {projection.reset_epoch} · 당시 입력 품질{" "}
        {projection.source_quality_ok ? "확인" : "불완전"} · 실행 불허
      </small>
      <div className="strategy-metrics">
        {Object.entries(projection.nodes).map(([id, n]) => (
          <div key={id}>
            <small>{id}</small>
            <strong>
              {n.raw} / {n.effective}
            </strong>
            <span>
              {n.reason} · hit {n.hits}
            </span>
          </div>
        ))}
      </div>
    </>
  );
}

export function CommittedMonitor({
  view,
  runId,
  pinned,
}: {
  view: IngressView;
  runId?: string;
  pinned?: GraphRecord;
}) {
  return (
    <section aria-label="확정 시장 조건 모니터링" className="strategy-stack">
      <h4>확정 시장 조건 모니터링</h4>
      <p>
        등록 상태 {view.status} · 별도 평가 #{view.ordinal} ·{" "}
        {view.frame_kind === "clock"
          ? "Clock 전이"
          : view.frame_kind === "market"
            ? "시장 이벤트"
            : "미평가"}
        {view.reason && " · " + view.reason}
      </p>
      <small>
        실행 불허 · 마지막 기록 기준 {view.evaluated_at ?? "—"} · 현재 시장
        권한/신호 재검증 결과가 아님
      </small>
      {view.refresh && view.status !== "authority_changed" && (
        <RefreshAudit refresh={view.refresh} />
      )}
      {view.polls.map((p) => (
        <small key={p.kind}>
          {p.kind} Worker · {p.recent ? "최근 poll 확인" : "최근 poll 미확인"} ·{" "}
          {p.checked_at ?? "—"} · {p.result ?? "—"}
        </small>
      ))}
      <small>
        최근 poll 기준 {view.poll_recent_seconds}초 · 실행 중인 프로세스를
        보장하지 않음
      </small>
      {view.series.map((s) => (
        <div key={s.series_id}>
          <strong>{s.series_id}</strong> · 기준 {s.baseline_version} · 수신{" "}
          {s.received_version} · 평가 {s.evaluated_version}
          <div>
            평가 대기 {s.pending_evaluation} · 마지막 수신 poll 원장 head{" "}
            {s.source_head_at_poll ?? "미확인"} · 당시 수신 대기{" "}
            {s.pending_ingress_at_poll ?? "미확인"} ·{" "}
            {s.last_frame_reason ?? "미평가"}
          </div>
        </div>
      ))}
      {view.historical && (
        <>
          <h4>마지막 확정 평가 기록 (과거)</h4>
          <HistoricalConditions projection={view.historical} />
        </>
      )}
      {runId &&
        view.historical &&
        view.ordinal > 0 &&
        view.frame_hash &&
        view.approval_hash &&
        (!pinned || pinned.approval_hash === view.approval_hash) &&
        view.status !== "authority_changed" && (
          <IngressHistory
            key={JSON.stringify([
              runId,
              view.ordinal,
              view.frame_hash,
              view.approval_hash,
              view.frame_kind,
              view.evaluated_at,
              pinned?.data.workflow_id,
              pinned?.data.workflow_version,
            ])}
            runId={runId}
            view={view}
            pinned={pinned}
          />
        )}
    </section>
  );
}

function IngressHistory({
  runId,
  view,
  pinned,
}: {
  runId: string;
  view: IngressView;
  pinned?: GraphRecord;
}) {
  const path = "/dry-runs/" + encodeURIComponent(runId) + "/ingress-history";
  const history = useHistorySelection(listPage, readExact);
  const { status, result, selected } = history;

  async function listPage(before?: number) {
    const data = await strategyRequest<IngressPage>(
      path + "?limit=" + pageSize + (before ? "&before=" + before : ""),
    );
    if (
      !pinned ||
      !validLedgerPage(data, runId, pinned, view, before) ||
      (before === undefined && data.data[0]?.frame_kind !== view.frame_kind) ||
      data.data.some(
        (r) => r.frame_kind !== "clock" && r.frame_kind !== "market",
      )
    )
      throw Error("invalid ingress history page");
    return data;
  }

  async function readExact(selected?: IngressPage["data"][number]) {
    const target = selected ?? {
      ordinal: view.ordinal,
      frame_hash: view.frame_hash,
      frame_kind: view.frame_kind,
      as_of: view.evaluated_at,
    };
    const data = await strategyRequest<IngressAudit>(
      path + "/" + target.ordinal,
    );
    if (
      data.run_id !== runId ||
      data.ordinal !== target.ordinal ||
      data.frame_hash !== target.frame_hash ||
      data.approval_hash !== view.approval_hash ||
      data.as_of !== target.as_of ||
      data.frame_kind !== target.frame_kind ||
      !Number.isSafeInteger(data.reset_epoch) ||
      data.reset_epoch < 0 ||
      typeof data.source_quality_ok !== "boolean" ||
      data.execution_allowed !== false ||
      !data.nodes ||
      Object.values(data.nodes).some((n) => n.value != null) ||
      !Array.isArray(data.paths) ||
      data.paths[0]?.reset_epoch !== data.reset_epoch ||
      !validPaths(data.paths, data.nodes, data.approval_hash) ||
      (data.frame_kind === "clock" &&
        (data.paths.length !== 1 ||
          data.paths[0]?.edges.some((e) => e.status !== "unevaluated"))) ||
      (pinned && !matchesPinnedPaths(data.paths, pinned)) ||
      (target.ordinal === view.ordinal &&
        (!view.historical ||
          data.reset_epoch !== view.historical.reset_epoch ||
          data.source_quality_ok !== view.historical.source_quality_ok ||
          !validPaths(data.paths, view.historical.nodes, data.approval_hash)))
    )
      throw Error("invalid ingress history");
    return data;
  }
  return (
    <>
      {pinned && view.ordinal > 1 && (
        <HistoryNavigation
          label="시장"
          history={history}
          kind={(r) => r.frame_kind}
        />
      )}
      <button
        disabled={history.busy || (history.browsing && !selected)}
        onClick={() => void history.load()}
      >
        원본 검증 및 상세 조건 조회
      </button>
      {status === "error" && (
        <small>상세 조회 불가 · 원본 또는 권한 확인 필요</small>
      )}
      {result && (
        <>
          {selected && (
            <small>
              선택한 평가 #{selected.ordinal} · {selected.frame_kind} ·{" "}
              {selected.as_of}
            </small>
          )}
          <small>
            과거 Ingress 평가 #{result.ordinal} 원본 재생 · 실행 불허
          </small>
          {result.ordinal !== view.ordinal && (
            <HistoricalConditions projection={result} />
          )}
          <PathAudit paths={result.paths} />
        </>
      )}
    </>
  );
}

type GroupResult =
  | components["schemas"]["GroupSequenceResult"]
  | components["schemas"]["MixedSequenceResult"];

function matchesPinnedPaths(
  paths: NonNullable<GroupResult["paths"]>,
  pinned: GraphRecord,
) {
  const root = paths[0];
  return (
    root?.workflow_id === pinned.data.workflow_id &&
    root.workflow_version === pinned.data.workflow_version &&
    root.approval_hash === pinned.approval_hash &&
    paths.every((entry) => {
      if (entry.path.length !== 1) return true;
      const node = pinned.data.nodes.find((n) => n.node_id === entry.path[0]);
      return (
        node?.node_type === "workflow_condition" &&
        node.config.workflow_id === entry.workflow_id &&
        node.config.workflow_version === entry.workflow_version &&
        node.config.approval_hash === entry.approval_hash
      );
    })
  );
}

type Lane = "group" | "mixed";
type HistoryPage =
  | components["schemas"]["GroupSequencePage"]
  | components["schemas"]["MixedSequencePage"];
type LedgerPage = HistoryPage | IngressPage;
type GroupView = NonNullable<RunLiveView["committed_group"]>;
const pageSize = 10;

function laneLabel(lane: Lane) {
  return lane === "mixed" ? "혼합" : "그룹";
}

function validLedgerPage(
  page: LedgerPage,
  runId: string,
  pinned: GraphRecord,
  view: GroupView | IngressView,
  before?: number,
) {
  const top = before ? before - 1 : view.ordinal;
  if (
    page.run_id !== runId ||
    page.workflow_id !== pinned.data.workflow_id ||
    page.workflow_version !== pinned.data.workflow_version ||
    page.approval_hash !== pinned.approval_hash ||
    !Array.isArray(page.data) ||
    !Number.isSafeInteger(top) ||
    top < 1 ||
    top > 65536 ||
    page.data.length !== Math.min(top, pageSize)
  )
    return false;

  // Reject a moving head rather than mixing two snapshots. The monitor
  // remounts history on a new live frame, including late responses.
  const first = page.data[0];
  if (
    !before &&
    (!first ||
      first.frame_hash !== view.frame_hash ||
      first.as_of !== view.evaluated_at)
  )
    return false;
  const last = top - page.data.length + 1;
  return (
    page.next_cursor === (last > 1 ? last : null) &&
    new Set(page.data.map((r) => r.frame_hash)).size === page.data.length &&
    page.data.every(
      (r, i) =>
        r.ordinal === top - i &&
        typeof r.frame_hash === "string" &&
        /^[a-f0-9]{64}$/.test(r.frame_hash) &&
        typeof r.as_of === "string" &&
        Number.isFinite(Date.parse(r.as_of)),
    )
  );
}

function validSequencePage(
  page: HistoryPage,
  runId: string,
  pinned: GraphRecord,
  view: GroupView,
  before?: number,
) {
  return (
    validLedgerPage(page, runId, pinned, view, before) &&
    (before !== undefined ||
      (page.data[0]?.request_id === view.request_id &&
        page.data[0]?.reason === view.frame_kind)) &&
    new Set(page.data.map((r) => r.request_id)).size === page.data.length &&
    page.data.every(
      (r) =>
        typeof r.request_id === "string" &&
        /^[A-Za-z0-9_.:-]{1,128}$/.test(r.request_id) &&
        r.request_id !== "." &&
        r.request_id !== ".." &&
        ["ready", "clock", "unknown"].includes(r.reason),
    )
  );
}

type HistoryRef = LedgerPage["data"][number];
type HistorySlice<T> = { data: T[]; next_cursor: number | null };

function useHistorySelection<T extends HistoryRef, Audit>(
  listPage: (before?: number) => Promise<HistorySlice<T>>,
  readExact: (selected?: T) => Promise<Audit>,
) {
  const [result, setResult] = useState<Audit | null>(null);
  const [status, setStatus] = useState<"idle" | "loading" | "error">("idle");
  const [page, setPage] = useState<HistorySlice<T> | null>(null);
  const [choice, setChoice] = useState("");
  const [browsing, setBrowsing] = useState(false);
  const selected = page?.data.find((r) => String(r.ordinal) === choice);
  const busy = status === "loading";

  function choose(value: string) {
    setChoice(value);
    setResult(null);
  }

  function reset(open: boolean) {
    setBrowsing(open);
    setPage(null);
    choose("");
    setStatus("idle");
  }

  async function list(before?: number) {
    reset(true);
    setStatus("loading");
    try {
      setPage(await listPage(before));
      setStatus("idle");
    } catch {
      setStatus("error");
    }
  }

  async function load() {
    if (browsing && !selected) return;
    setResult(null);
    setStatus("loading");
    try {
      setResult(await readExact(selected));
      setStatus("idle");
    } catch {
      // Clear stale metadata as well as the audit; never fall through to latest on denial.
      setPage(null);
      setChoice("");
      setStatus("error");
    }
  }

  return {
    result,
    status,
    page,
    choice,
    browsing,
    selected,
    busy,
    list,
    load,
    choose,
    latest: () => reset(false),
  };
}

function HistoryNavigation<T extends HistoryRef>({
  label,
  history,
  kind,
}: {
  label: string;
  history: Pick<
    ReturnType<typeof useHistorySelection<T, unknown>>,
    "page" | "choice" | "busy" | "browsing" | "list" | "choose" | "latest"
  >;
  kind: (row: T) => string;
}) {
  const { browsing, busy, page, choice, list, choose, latest } = history;
  const choiceLabel = "과거 " + label + " 평가";
  const next = page?.next_cursor;
  return (
    <div className="strategy-toolbar">
      <button disabled={busy} onClick={() => void list()}>
        {label} 평가 목록 조회
      </button>
      {page && (
        <label>
          {choiceLabel}
          <select
            aria-label={choiceLabel}
            value={choice}
            disabled={busy}
            onChange={(e) => choose(e.target.value)}
          >
            <option value="">조회할 평가 선택</option>
            {page.data.map((r) => (
              <option key={r.ordinal} value={r.ordinal}>
                #{r.ordinal} · {kind(r)} · {r.as_of}
              </option>
            ))}
          </select>
        </label>
      )}
      {next && (
        <button disabled={busy} onClick={() => void list(next)}>
          더 이전 평가
        </button>
      )}
      {browsing && (
        <button disabled={busy} onClick={latest}>
          최신 평가로 돌아가기
        </button>
      )}
    </div>
  );
}

function GroupHistory({
  runId,
  view,
  lane,
  pinned,
}: {
  runId: string;
  view: NonNullable<RunLiveView["committed_group"]>;
  lane: Lane;
  pinned?: GraphRecord;
}) {
  const path =
    "/dry-runs/" + encodeURIComponent(runId) + "/" + lane + "-sequence";
  const label = laneLabel(lane);
  const history = useHistorySelection(listPage, readExact);
  const { status, result: accepted, selected } = history;
  const result = accepted?.data;
  // The exact read also checks the verified root and direct child pins.
  // Merely opening latest, a Clock frame, or reading an unbound audit is not this summary.
  const countDirectAuditNodes = !!(
    lane === "mixed" &&
    pinned &&
    selected &&
    result &&
    result.mode === "committed_mixed_condition_sequence" &&
    selected.reason === "ready" &&
    result.reason === selected.reason &&
    result.run_id === runId &&
    result.request_id === selected.request_id &&
    result.ordinal === selected.ordinal &&
    result.frame_hash === selected.frame_hash &&
    result.as_of === selected.as_of &&
    typeof result.result_hash === "string" &&
    /^[a-f0-9]{64}$/.test(result.result_hash)
  );

  async function listPage(before?: number) {
    const data = await strategyRequest<HistoryPage>(
      path + "?limit=" + pageSize + (before ? "&before=" + before : ""),
    );
    if (!pinned || !validSequencePage(data, runId, pinned, view, before))
      throw Error("invalid history page");
    return data;
  }

  async function readExact(selected?: HistoryPage["data"][number]) {
    const target = selected ?? view;
    if (!target.request_id) throw Error("missing evaluation reference");
    const requestedConditions =
      lane === "mixed" && !!pinned && selected?.reason === "ready";
    const data = await strategyRequest<GroupResult>(
      path +
        "/" +
        encodeURIComponent(target.request_id) +
        (requestedConditions ? "?condition_counts=true" : ""),
    );
    if (
      data.run_id !== runId ||
      data.request_id !== target.request_id ||
      data.ordinal !== target.ordinal ||
      data.frame_hash !== target.frame_hash ||
      (selected &&
        (data.mode !== `committed_${lane}_condition_sequence` ||
          data.as_of !== selected.as_of ||
          data.reason !== selected.reason ||
          !Array.isArray(data.paths) ||
          (lane === "group" && data.paths.length !== 1))) ||
      data.execution_allowed !== false ||
      Object.values(data.nodes).some((n) => n.value != null) ||
      !validPaths(data.paths, data.nodes) ||
      (pinned &&
        data.paths !== undefined &&
        !matchesPinnedPaths(data.paths, pinned)) ||
      (("refresh_generation" in data || "refresh_reason" in data) &&
        (data.refresh_generation != null || data.refresh_reason != null) &&
        (lane !== "group" ||
          data.reason !== "unknown" ||
          !/^[a-f0-9]{64}$/.test(data.refresh_generation ?? "") ||
          ![
            "unsupported_group_transport",
            "deadline",
            "clock_or_input_discontinuity",
          ].includes(data.refresh_reason ?? "") ||
          data.source_quality_ok !== false ||
          Object.values(data.nodes).some(
            (n) =>
              n.raw !== "UNKNOWN" ||
              n.effective !== "UNKNOWN" ||
              n.input_refs?.length,
          ))) ||
      ("action_decisions" in data &&
        (lane !== "mixed" ||
          !Array.isArray(data.action_decisions) ||
          data.action_decisions.some(
            (a) =>
              a.external_order_allowed !== false ||
              a.action_ordinal !== 0 ||
              !/^[a-f0-9]{64}$/.test(a.activation_id) ||
              !/^[a-f0-9]{64}$/.test(a.generation) ||
              !["awaiting_refresh", "intent", "rejected"].includes(a.status) ||
              !(a.node_id in data.nodes) ||
              (a.status === "intent"
                ? !/^[a-f0-9]{64}$/.test(a.intent_id ?? "")
                : a.intent_id != null),
          )))
    )
      throw Error("invalid group history");
    return { data, requestedConditions };
  }
  return (
    <>
      {pinned && view.ordinal > 1 && (
        <HistoryNavigation
          label={label}
          history={history}
          kind={(r) => r.reason}
        />
      )}
      <button
        disabled={
          history.busy || (history.browsing ? !selected : !view.request_id)
        }
        onClick={() => void history.load()}
      >
        원본 검증 및 상세 조건 조회
      </button>
      {status === "error" && (
        <small>상세 조회 불가 · 원본 또는 권한 확인 필요</small>
      )}
      {result && (
        <div className="strategy-stack">
          {selected && (
            <small>
              선택한 평가 #{selected.ordinal} · {selected.reason} ·{" "}
              {selected.as_of} · 요청 {selected.request_id}
            </small>
          )}
          <small>
            과거 평가 원본 재생 · 당시 입력 품질{" "}
            {result.source_quality_ok ? "확인" : "불완전"}
          </small>
          {"refresh_generation" in result && result.refresh_generation && (
            <small>
              갱신 차단 · {result.refresh_reason} · {result.refresh_generation}
            </small>
          )}
          <div className="strategy-metrics">
            {Object.entries(result.nodes).map(([id, n]) => (
              <div key={id}>
                <small>{id}</small>
                <strong>
                  {n.raw} / {n.effective}
                </strong>
                <span>
                  {n.reason} · hit {n.hits}
                  {n.selected_port ? " · 선택 " + n.selected_port : ""}
                </span>
              </div>
            ))}
          </div>
          <PathAudit
            paths={result.paths}
            countDirectAuditNodes={countDirectAuditNodes}
            showDirectConditionCounts={
              countDirectAuditNodes &&
              accepted?.requestedConditions === true &&
              !history.busy
            }
          />
          {"action_decisions" in result &&
            result.action_decisions &&
            result.action_decisions.length > 0 && (
              <section
                aria-label="과거 DRY_RUN 주문 의도 감사"
                className="strategy-stack"
              >
                <h4>과거 DRY_RUN 주문 의도 감사</h4>
                <small>
                  실제 주문 제출 불허 · 당시 기록이며 현재 신호가 아님
                </small>
                {result.action_decisions.map((a) => (
                  <div key={a.activation_id}>
                    <strong>
                      {a.node_id} · {a.status}
                    </strong>
                    <div>{a.reason}</div>
                    <small>
                      Activation {a.activation_id} · Action #{a.action_ordinal}
                    </small>
                    {a.intent_id && <div>Intent {a.intent_id}</div>}
                  </div>
                ))}
              </section>
            )}
        </div>
      )}
    </>
  );
}

export function GroupMonitor({
  runId,
  view,
  lane = "group",
  pinned,
}: {
  runId: string;
  view: NonNullable<RunLiveView["committed_group"]>;
  lane?: Lane;
  pinned?: GraphRecord;
}) {
  const label = laneLabel(lane);
  return (
    <section
      aria-label={"확정 " + label + " 조건 모니터링"}
      className="strategy-stack"
    >
      <h4>확정 {label} 조건 모니터링</h4>
      <p>
        등록 상태 {view.status} · {label} 평가 #{view.ordinal} ·{" "}
        {view.frame_kind ?? "—"} · Checkpoint #{view.checkpoint_ordinal}
      </p>
      <small>
        실행 불허 · 마지막 기록 {view.evaluated_at ?? "—"} · 현재 시장 신호가
        아님
      </small>
      {view.polls.map((p) => (
        <small key={p.kind}>
          {p.kind} Worker ·{" "}
          {p.recent ? "최근 정상 poll 확인" : "최근 정상 poll 미확인"} ·{" "}
          {p.checked_at ?? "—"} · {p.result ?? "—"}
        </small>
      ))}
      <small>
        최근 poll 기준 {view.poll_recent_seconds}초 · 프로세스 가동 및 현재
        공급원 권한을 보장하지 않음
      </small>
      {view.refresh && view.status !== "authority_changed" && (
        <RefreshAudit refresh={view.refresh} />
      )}
      {view.request_id && view.status !== "authority_changed" && (
        <GroupHistory
          key={JSON.stringify([
            lane,
            runId,
            view.ordinal,
            view.request_id,
            view.frame_hash,
            view.frame_kind,
            view.evaluated_at,
            pinned?.data.workflow_id,
            pinned?.data.workflow_version,
            pinned?.approval_hash,
          ])}
          runId={runId}
          view={view}
          lane={lane}
          pinned={pinned}
        />
      )}
    </section>
  );
}

function retainedLatchNotes(view: RunLiveView, pinned: GraphRecord) {
  if (
    view.stopped !== false ||
    view.committed_enrolled !== false ||
    !Number.isSafeInteger(view.evaluation_seq) ||
    view.evaluation_seq < 1
  )
    return undefined;

  // Require a unique latch in the exact pinned graph and in the live view.
  const pinnedLatches = new Map<string, boolean>();
  for (const n of pinned.data.nodes)
    pinnedLatches.set(
      n.node_id,
      !pinnedLatches.has(n.node_id) && n.node_type === "latch",
    );
  const notes = new Map<string, string | null>();
  for (const n of view.nodes) {
    const r = n.result;
    let note = null;
    if (
      !notes.has(n.node_id) &&
      pinnedLatches.get(n.node_id) === true &&
      n.kind === "latch" &&
      r?.reason === "latched" &&
      r.effective === "TRUE"
    ) {
      if (r.raw === "FALSE") note = "달성 후 유지";
      else if (r.raw === "UNKNOWN") note = "달성 후 유지 · 원본 확인 불가";
    }
    notes.set(n.node_id, note);
  }
  return notes;
}

function canonicalId(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= 128 &&
    !/[^A-Za-z0-9_.:-]/.test(value)
  );
}

function validFixturePin(view: RunLiveView, pinned: GraphRecord) {
  // Callers have already matched the accepted view against the selected run and pin.
  const pin = {
    workflow_id: pinned.data.workflow_id,
    workflow_version: pinned.data.workflow_version,
    approval_hash: pinned.approval_hash,
  };
  return (
    canonicalId(view.run_id) &&
    pinned.data.mode === "DRY_RUN" &&
    pinned.data.fixture_only === true &&
    validSavedWorkflowPin(pin) &&
    canonicalId(pin.workflow_id) &&
    pin.approval_hash.length === 64
  );
}

function verifiedStopReason(view: RunLiveView | null, pinned?: GraphRecord) {
  if (view?.stopped !== true || !pinned || !validFixturePin(view, pinned))
    return null;
  if (view.stop_reason === "operator") return "명시적 중단 요청";
  if (view.stop_reason === "interrupt") return "중단 조건 충족";
  return "확인 불가";
}

const levelOperators = { GTE: "≥", LTE: "≤", GT: ">", LT: "<", EQ: "=" };
type LevelComparison = { observed: string; criterion: string };
type IndicatorNode = Extract<GraphNode, { node_type: "indicator" }>;

function canonicalDecimal(value: unknown): value is string {
  return (
    typeof value === "string" &&
    value.length <= 128 &&
    value === value.trim() &&
    /^(?:0|-?(?:[1-9][0-9]*(?:\.[0-9]*[1-9])?|0\.[0-9]*[1-9]))$/.test(value)
  );
}

function lastLevelComparisons(view: RunLiveView, pinned: GraphRecord) {
  if (
    view.mode !== "DRY_RUN" ||
    view.stopped !== false ||
    view.committed_enrolled !== false ||
    !Number.isSafeInteger(view.evaluation_seq) ||
    view.evaluation_seq < 1 ||
    qualifiedServerTime(view.evaluation_at) === null ||
    (view.clock.status !== "manual" && view.clock.status !== "active") ||
    !validFixturePin(view, pinned) ||
    pinned.data.schema_version !== 2 ||
    !Array.isArray(pinned.data.nodes) ||
    pinned.data.nodes.length > 100 ||
    view.nodes.length > 100
  )
    return undefined;

  const indicators = new Map<string, IndicatorNode | null>();
  for (const node of pinned.data.nodes) {
    if (!node || !canonicalId(node.node_id)) continue;
    indicators.set(
      node.node_id,
      !indicators.has(node.node_id) &&
        node.node_type === "indicator" &&
        node.node_schema_version === 1
        ? node
        : null,
    );
  }

  const comparisons = new Map<string, LevelComparison | null>();
  for (const node of view.nodes) {
    if (!node || !canonicalId(node.node_id)) continue;
    const duplicate = comparisons.has(node.node_id);
    comparisons.set(node.node_id, null);
    const config = indicators.get(node.node_id)?.config;
    const operator = config?.operator;
    const result = node.result;
    // A repeated reference may carry a value with the previous truth, not a new comparison.
    if (
      duplicate ||
      node.kind !== "indicator" ||
      config?.trigger !== "level" ||
      !canonicalId(config.series_id) ||
      !canonicalId(config.unit) ||
      !canonicalDecimal(config.threshold) ||
      config.upper != null ||
      config.reversal != null ||
      typeof operator !== "string" ||
      operator === "BETWEEN" ||
      !Object.hasOwn(levelOperators, operator) ||
      result?.reason !== "evaluated" ||
      !Array.isArray(result.input_refs) ||
      result.input_refs.length !== 1 ||
      !canonicalId(result.input_refs[0]) ||
      !canonicalDecimal(result.value) ||
      (result.raw !== "TRUE" && result.raw !== "FALSE") ||
      result.effective !== result.raw
    )
      continue;
    comparisons.set(node.node_id, {
      observed: result.value + " " + config.unit,
      criterion:
        levelOperators[operator] + " " + config.threshold + " " + config.unit,
    });
  }
  return comparisons;
}

function LevelComparisonEvidence({
  value,
}: {
  value?: LevelComparison | null;
}) {
  if (!value) return null;
  return (
    <span
      className="strategy-stack"
      role="group"
      aria-label="합성 지표 평가 근거"
    >
      <small>마지막 합성 평가 관측값 · {value.observed}</small>
      <small>고정 비교 기준 · {value.criterion}</small>
    </span>
  );
}

export function RunLiveMonitor({
  runId,
  pinned,
  suppressLevelComparison = false,
  onCommitted,
  onOrdinaryStop,
}: {
  runId: string;
  pinned?: GraphRecord;
  suppressLevelComparison?: boolean;
  onCommitted?: (committed: boolean) => void;
  onOrdinaryStop?: (view: RunLiveView) => void;
}) {
  const path = "/dry-runs/" + encodeURIComponent(runId);
  const { data, status, asOf, viewAsOf } = useWorkflowStream(
    path + "/stream",
    path + "/live-view",
    detail,
  );
  const v =
    data?.run_id === runId &&
    (!pinned ||
      (data.workflow_id === pinned.data.workflow_id &&
        data.workflow_version === pinned.data.workflow_version &&
        data.approval_hash === pinned.approval_hash))
      ? data
      : null;
  const latchNotes = v && pinned ? retainedLatchNotes(v, pinned) : undefined;
  const stopReason = verifiedStopReason(v, pinned);
  const levelComparisons =
    v && pinned && !suppressLevelComparison
      ? lastLevelComparisons(v, pinned)
      : undefined;
  useEffect(() => {
    if (v?.committed_enrolled) onCommitted?.(true);
  }, [v?.committed_enrolled, onCommitted]);
  useLayoutEffect(() => {
    if (
      v?.stopped === true &&
      v.committed_enrolled === false &&
      pinned &&
      validFixturePin(v, pinned)
    )
      onOrdinaryStop?.(v);
  }, [v, pinned, onOrdinaryStop]);
  return (
    <div className="strategy-stack" aria-label="실시간 실행 상태">
      <h3>실시간 실행 상태</h3>
      <small>
        {connectionLabel[status]} · 서버 확인 {asOf ?? "—"}
      </small>
      {v && (
        <>
          {pinned && (
            <small>
              상태 스냅샷 수신 기준 <SnapshotTime at={viewAsOf} />
            </small>
          )}
          <p>
            {v.committed_enrolled ? "합성 원장 순번" : "서버 평가 순번"}{" "}
            {v.evaluation_seq} · v{v.workflow_version} · 리셋 주기{" "}
            {v.reset_epoch} · {v.stopped ? "중단" : v.clock.status} · 대기{" "}
            {v.pending_count} · Intent {v.intent_count}
          </p>
          {stopReason !== null && <small>중단 사유 · {stopReason}</small>}
          <small>
            평가 시각 {v.evaluation_at ?? "—"} · 다음 리셋{" "}
            {v.next_reset_at ?? "—"} · {v.approval_hash}
          </small>
          {v.committed_mixed ? (
            <GroupMonitor
              runId={runId}
              view={v.committed_mixed}
              lane="mixed"
              pinned={pinned}
            />
          ) : v.committed_group ? (
            <GroupMonitor
              runId={runId}
              view={v.committed_group}
              pinned={pinned}
            />
          ) : v.committed ? (
            <CommittedMonitor
              runId={runId}
              view={v.committed}
              pinned={pinned}
            />
          ) : v.committed_enrolled ? (
            <small>확정 조건 전용 실행 · 상세 조회 권한 필요</small>
          ) : (
            <>
              <ConditionOverview view={v} />
              <div className="strategy-metrics">
                {v.nodes.map((n) => (
                  <div key={n.node_id}>
                    <small>
                      {n.node_id} · {n.kind}
                    </small>
                    <strong>
                      {n.result
                        ? n.result.raw + " / " + n.result.effective
                        : "—"}
                    </strong>
                    {n.result && (
                      <span>
                        {n.result.reason} · hit {n.result.hits}
                        {n.required_hits != null ? "/" + n.required_hits : ""}
                        {n.result.selected_port
                          ? " · " + n.result.selected_port
                          : ""}
                      </span>
                    )}
                    {latchNotes?.get(n.node_id) && (
                      <small title="마지막으로 확인한 합성 평가의 유효 판정">
                        {latchNotes.get(n.node_id)}
                      </small>
                    )}
                    <LevelComparisonEvidence
                      value={levelComparisons?.get(n.node_id)}
                    />
                    {n.expires_at && <small>만료 {n.expires_at}</small>}
                  </div>
                ))}
              </div>
            </>
          )}
        </>
      )}
      <small>
        서버 확정 상태 조회 전용입니다. 화면 연결 상태는 Worker 실행 상태와
        별개입니다.
      </small>
    </div>
  );
}
