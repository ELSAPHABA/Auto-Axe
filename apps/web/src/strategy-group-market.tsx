import { useState } from "react";
import {
  strategyRequest,
  type DailyGroupPreview,
  type GroupRecord,
  type IntradayGroupPreview,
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

type IntradayPriceRef = IntradayGroupPreview["pairs"][string]["current"];

function nonemptyText(value: unknown): value is string {
  return typeof value === "string" && value.trim() !== "";
}

function hasIntradayEvidence(ref: IntradayPriceRef | undefined) {
  return (
    !!ref &&
    nonemptyText(ref.observation_id) &&
    nonemptyText(ref.source_event_at) &&
    nonemptyText(ref.available_at) &&
    Number.isInteger(ref.revision) &&
    ref.revision > 0
  );
}

function IntradayPriceEvidence({
  price,
  original,
}: {
  price: string;
  original: IntradayPriceRef;
}) {
  return (
    <>
      <strong>{price} USD</strong>
      <div>
        <time dateTime={original.source_event_at}>
          {original.source_event_at}
        </time>
      </div>
      <small>
        {original.observation_id} / rev {original.revision}
      </small>
      <div>
        <small>
          수신 가능{" "}
          <time dateTime={original.available_at}>{original.available_at}</time>
        </small>
      </div>
    </>
  );
}

export function IntradayGroupMarketPreview({
  group,
  disabled,
}: {
  group: GroupRecord;
  disabled: boolean;
}) {
  const [reference, setReference] = useState("");
  const [result, setResult] = useState<IntradayGroupPreview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const validReference =
    /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?(Z|[+-]\d{2}:\d{2})$/.test(
      reference,
    ) && Number.isFinite(Date.parse(reference));
  async function read() {
    if (!validReference) return;
    setResult(null);
    setError("");
    setBusy(true);
    try {
      const params = new URLSearchParams({
        version: String(group.data.version),
        reference_at: reference,
      });
      const r = await strategyRequest<IntradayGroupPreview>(
        "/groups/" +
          encodeURIComponent(group.data.group_id) +
          "/intraday-market-preview?" +
          params,
      );
      if (
        r.mode !== "committed_intraday_group_preview" ||
        r.execution_allowed !== false ||
        r.price_basis !== "unadjusted" ||
        r.group_id !== group.data.group_id ||
        r.version !== group.data.version ||
        r.group_checksum !== group.checksum ||
        Date.parse(r.reference_at) !== Date.parse(reference)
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
      <h2>시장 원장 장중 그룹 비교</h2>
      <p>
        저장된 {group.data.name} v{group.data.version}의 동일 정규장 비조정 USD
        가격을 비교합니다. 현재 NVDA·QLD 매핑만 지원하며 별도 공급원 승인이
        필요합니다. 일봉 또는 거래량 대체 없이 서버의 엄격한
        시각·권한·신선도·충족률 검증을 따릅니다.
      </p>
      <div className="strategy-toolbar">
        <label>
          장중 기준 시각 (ISO 8601)
          <input
            type="text"
            placeholder="2026-11-25T15:55:00Z"
            value={reference}
            disabled={disabled || busy}
            onChange={(e) => {
              setReference(e.target.value);
              setResult(null);
              setError("");
            }}
          />
        </label>
        <button
          disabled={disabled || busy || !validReference}
          onClick={() => void read()}
        >
          확정 장중 가격 조회
        </button>
      </div>
      <small>
        UTC(Z) 또는 명시적인 시간대 오프셋을 입력하세요. 실시간 주문 신호·과거
        백테스트 입력이 아닙니다.
      </small>
      {error && <p role="alert">{error}</p>}
      {result && (
        <>
          <p>
            장중 품질: {result.quality} · {result.valid_count}/
            {result.total_count} · 가중치 충족률 {result.weight_coverage}% ·
            실행 불허
          </p>
          <small>
            기준 {result.reference_at} · 조회 {result.as_of} · 해시{" "}
            {result.snapshot_hash}
          </small>
          <div className="strategy-metrics">
            {Object.entries(result.metrics).map(([k, v]) => (
              <div key={k}>
                <small>{k}</small>
                <strong>{v ?? "UNKNOWN"}</strong>
              </div>
            ))}
          </div>
          <div className="official-events-table-wrap">
            <table className="official-events-table">
              <caption>장중 구성종목별 품질</caption>
              <thead>
                <tr>
                  {[
                    "종목",
                    "설정 가중치",
                    "품질",
                    "기준가·원본",
                    "현재가·원본",
                    "수익률",
                  ].map((label) => (
                    <th key={label} scope="col">
                      {label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {group.data.members.map(({ instrument_id: id, weight }) => {
                  const excluded = Object.hasOwn(result.excluded ?? {}, id);
                  const reason = excluded ? result.excluded[id] : undefined;
                  const candidate =
                    !excluded && Object.hasOwn(result.pairs ?? {}, id)
                      ? result.pairs[id]
                      : undefined;
                  const pair =
                    candidate &&
                    nonemptyText(candidate.baseline_price) &&
                    nonemptyText(candidate.current_price) &&
                    nonemptyText(candidate.return_pct) &&
                    hasIntradayEvidence(candidate.baseline) &&
                    hasIntradayEvidence(candidate.current)
                      ? candidate
                      : undefined;
                  return (
                    <tr key={id}>
                      <th scope="row">{id}</th>
                      <td>{weight}</td>
                      <td>
                        {pair
                          ? "유효"
                          : nonemptyText(reason)
                            ? "제외 · " + reason
                            : "UNKNOWN"}
                      </td>
                      <td>
                        {pair ? (
                          <IntradayPriceEvidence
                            price={pair.baseline_price}
                            original={pair.baseline}
                          />
                        ) : (
                          "UNKNOWN"
                        )}
                      </td>
                      <td>
                        {pair ? (
                          <IntradayPriceEvidence
                            price={pair.current_price}
                            original={pair.current}
                          />
                        ) : (
                          "UNKNOWN"
                        )}
                      </td>
                      <td>{pair ? pair.return_pct + "%" : "UNKNOWN"}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}
