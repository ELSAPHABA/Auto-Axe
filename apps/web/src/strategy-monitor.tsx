import { useState } from "react";
import { Link } from "react-router";
import {
  type RunOverview,
  type RunSummary,
  type RunLiveView,
} from "./strategy-api";
import { useWorkflowStream } from "./strategy-stream";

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

function useRunOverview(after = "", limit = 20) {
  const q = "?" + new URLSearchParams({ after, limit: String(limit) });
  return useWorkflowStream("/dry-runs-stream" + q, "/dry-runs" + q, overview);
}

export function WorkflowCount() {
  const { data, status, asOf } = useRunOverview("", 1);
  return (
    <Link
      to="/workflows#run-monitor"
      className="topbar-pill"
      title={
        data
          ? "합성 DRY_RUN의 실행·시계 감시만 집계, " + status + " " + asOf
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

export function RunMonitor({
  onSelect,
  disabled,
}: {
  onSelect: (row: RunSummary) => void;
  disabled: boolean;
}) {
  const [after, setAfter] = useState("");
  const { data, status, asOf } = useRunOverview(after);
  return (
    <section className="panel strategy-stack" id="run-monitor">
      <h2>합성 실행 모니터링</h2>
      <p>
        활성 정의 {data?.active_definitions ?? "—"}개 · 활성 실행{" "}
        {data?.active_runs ?? "—"}개
      </p>
      <small>
        DRY_RUN 전용 · 수동 및 미처리 대기, 중단, 하위 호출 제외 ·{" "}
        {status === "live"
          ? "SSE 연결"
          : status === "polling"
            ? "REST 조회 (SSE 미연결)"
            : status === "unavailable"
              ? "연결 끊김"
              : "연결 중"}
      </small>
      {data ? (
        <small>
          서버 시각 {asOf ?? "—"} · 시계 Worker 최근 poll{" "}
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
      {data?.data.map((row) => (
        <div className="strategy-toolbar" key={row.run_id}>
          <button disabled={disabled} onClick={() => onSelect(row)}>
            {row.name} v{row.workflow_version} · {row.run_id}
          </button>
          <small>
            {row.status} · 평가 #{row.evaluation_seq} · 주기 {row.reset_epoch} ·
            대기 {row.pending_count} · Intent {row.intent_count}
          </small>
        </div>
      ))}
      {data && !data.data.length && <small>표시할 실행 없음</small>}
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

export function RunLiveMonitor({ runId }: { runId: string }) {
  const path = "/dry-runs/" + encodeURIComponent(runId);
  const { data, status, asOf } = useWorkflowStream(
    path + "/stream",
    path + "/live-view",
    detail,
  );
  const v = data?.run_id === runId ? data : null;
  return (
    <div className="strategy-stack" aria-label="실시간 실행 상태">
      <h3>실시간 실행 상태</h3>
      <small>
        {status === "live"
          ? "SSE 연결"
          : status === "polling"
            ? "REST 조회 (SSE 미연결)"
            : status === "unavailable"
              ? "연결 끊김"
              : "연결 중"}{" "}
        · 서버 확인 {asOf ?? "—"}
      </small>
      {v && (
        <>
          <p>
            서버 평가 순번 {v.evaluation_seq} · v{v.workflow_version} · 리셋
            주기 {v.reset_epoch} · {v.stopped ? "중단" : v.clock.status} · 대기{" "}
            {v.pending_count} · Intent {v.intent_count}
          </p>
          <small>
            평가 시각 {v.evaluation_at ?? "—"} · 다음 리셋{" "}
            {v.next_reset_at ?? "—"} · {v.approval_hash}
          </small>
          <ConditionOverview view={v} />
          <div className="strategy-metrics">
            {v.nodes.map((n) => (
              <div key={n.node_id}>
                <small>
                  {n.node_id} · {n.kind}
                </small>
                <strong>
                  {n.result ? n.result.raw + " / " + n.result.effective : "—"}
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
                {n.expires_at && <small>만료 {n.expires_at}</small>}
              </div>
            ))}
          </div>
        </>
      )}
      <small>
        서버 확정 상태 조회 전용입니다. 화면 연결 상태는 Worker 실행 상태와
        별개입니다.
      </small>
    </div>
  );
}
