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
