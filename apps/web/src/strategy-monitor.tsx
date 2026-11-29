import { useEffect, useState } from "react";
import { Link } from "react-router";
import {
  StrategyError,
  strategyRequest,
  type RunOverview,
  type RunSummary,
} from "./strategy-api";

function useRunOverview(after = "", limit = 20) {
  const [data, setData] = useState<RunOverview | null>(null);
  const [unavailable, setUnavailable] = useState(false);
  useEffect(() => {
    let active = true;
    let timer: number | undefined;
    async function poll() {
      try {
        const value = await strategyRequest<RunOverview>(
          "/dry-runs?" + new URLSearchParams({ after, limit: String(limit) }),
        );
        if (!active) return;
        if (value.mode !== "DRY_RUN" || !Array.isArray(value.data))
          throw Error("invalid overview");
        setData(value);
        setUnavailable(false);
      } catch (e) {
        if (!active) return;
        setData(null);
        setUnavailable(true);
        if (
          e instanceof StrategyError &&
          (e.status === 401 || e.status === 403)
        )
          return;
      }
      if (active) timer = window.setTimeout(() => void poll(), 5000);
    }
    void poll();
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [after, limit]);
  return { data, unavailable };
}

export function WorkflowCount() {
  const { data, unavailable } = useRunOverview("", 1);
  return (
    <Link
      to="/workflows#run-monitor"
      className="topbar-pill"
      title={
        data
          ? "합성 DRY_RUN의 실행·시계 감시만 집계, " + data.as_of
          : "서버 집계 미확인"
      }
    >
      활성 Workflow{" "}
      {data
        ? data.active_definitions + "개 (DRY_RUN)"
        : unavailable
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
  const { data, unavailable } = useRunOverview(after);
  return (
    <section className="panel strategy-stack" id="run-monitor">
      <h2>합성 실행 모니터링</h2>
      <p>
        활성 정의 {data?.active_definitions ?? "—"}개 · 활성 실행{" "}
        {data?.active_runs ?? "—"}개
      </p>
      <small>
        DRY_RUN 전용 · 수동 및 미처리 대기, 중단, 하위 호출 제외 · 5초 조회
      </small>
      {data ? (
        <small>
          서버 시각 {data.as_of} · 시계 Worker 최근 poll{" "}
          {data.clock_pool_healthy ? "확인" : "미확인"} · 이벤트 Worker 최근
          poll {data.inbox_pool_healthy ? "확인" : "미확인"}
        </small>
      ) : (
        <p>
          {unavailable ? "조회 불가 (인증 또는 저장소 확인 필요)" : "조회 중"}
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
