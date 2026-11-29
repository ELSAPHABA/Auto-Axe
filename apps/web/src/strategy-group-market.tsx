import { useState } from "react";
import {
  strategyRequest,
  type DailyGroupPreview,
  type GroupRecord,
} from "./strategy-api";

export function GroupMarketPreview({
  group,
  disabled,
}: {
  group: GroupRecord;
  disabled: boolean;
}) {
  const [current, setCurrent] = useState("");
  const [baseline, setBaseline] = useState("");
  const [result, setResult] = useState<DailyGroupPreview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const blocked = disabled || busy;
  function clear() {
    setResult(null);
    setError("");
  }
  async function read() {
    clear();
    setBusy(true);
    try {
      const params = new URLSearchParams({
        version: String(group.data.version),
        current_session: current,
        baseline_session: baseline,
      });
      const r = await strategyRequest<DailyGroupPreview>(
        "/groups/" +
          encodeURIComponent(group.data.group_id) +
          "/daily-market-preview?" +
          params,
      );
      if (
        r.mode !== "committed_daily_group_preview" ||
        r.execution_allowed !== false ||
        r.group_id !== group.data.group_id ||
        r.version !== group.data.version ||
        r.group_checksum !== group.checksum ||
        r.current_session !== current ||
        r.baseline_session !== baseline
      )
        throw Error("시장 그룹 응답 불일치");
      setResult(r);
    } catch (e) {
      setError(e instanceof Error ? e.message : "조회 실패");
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="panel strategy-stack">
      <h2>시장 원장 일봉 그룹 비교</h2>
      <p>
        저장된 {group.data.name} v{group.data.version}의 두 정규장 확정 종가를
        비교합니다. 지원 매핑: XNAS:NVDA:equity, ARCX:QLD:etf. 공급자 조정
        종가이며 실시간 가격·주문 신호·과거 시점 백테스트 입력이 아닙니다.
      </p>
      <div className="strategy-toolbar">
        <label>
          기준 거래일
          <input
            type="date"
            value={baseline}
            disabled={blocked}
            onChange={(e) => {
              setBaseline(e.target.value);
              clear();
            }}
          />
        </label>
        <label>
          비교 거래일
          <input
            type="date"
            value={current}
            disabled={blocked}
            onChange={(e) => {
              setCurrent(e.target.value);
              clear();
            }}
          />
        </label>
        <button
          disabled={blocked || !baseline || !current || baseline >= current}
          onClick={() => void read()}
        >
          확정 일봉 조회
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {result && (
        <>
          <p>
            일봉 품질: {result.quality} · {result.valid_count}/
            {result.total_count} · 실행 불허
          </p>
          <small>
            조회 시각 {result.as_of} · 해시 {result.snapshot_hash}
          </small>
          <div className="strategy-metrics">
            {Object.entries(result.metrics).map(([k, v]) => (
              <div key={k}>
                <small>{k}</small>
                <strong>{v ?? "UNKNOWN"}</strong>
              </div>
            ))}
          </div>
          {Object.entries(result.pairs).map(([k, v]) => (
            <div key={k}>
              <strong>
                {k}: {v.return_pct}%
              </strong>
              <p>
                {v.baseline.session_date} {v.baseline_close} USD →{" "}
                {v.current.session_date} {v.current_close} USD
              </p>
              <small>
                기준 관측 {v.baseline.observation_id} / rev{" "}
                {v.baseline.revision} · 수신 가능 {v.baseline.available_at}
              </small>
              <p>
                <small>
                  비교 관측 {v.current.observation_id} / rev{" "}
                  {v.current.revision} · 수신 가능 {v.current.available_at}
                </small>
              </p>
            </div>
          ))}
          {Object.entries(result.excluded).map(([k, v]) => (
            <p key={k}>
              {k}: {v}
            </p>
          ))}
        </>
      )}
    </section>
  );
}
