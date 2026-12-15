import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  getBinanceOptions,
  getCorporateGuidance,
  getExpiryCalendar,
  getSeibroTop50,
} from "./api";
import { useAuthorizedSession } from "./authorized-live";

export function SeibroPanel() {
  const session = useAuthorizedSession();
  const allowed = session.data === true && !session.isError;
  const [country, setCountry] = useState("US");
  const [period, setPeriod] = useState("1");
  const [basis, setBasis] = useState("4");
  const result = useQuery({
    queryKey: ["authorized", "seibro", country, period, basis],
    queryFn: () => getSeibroTop50(country, period, basis),
    enabled: allowed,
    retry: false,
    refetchInterval: 60_000,
  });
  const snapshot = result.data?.data;
  return (
    <section className="panel" aria-label="해외주식 결제 TOP50">
      <p className="eyebrow">SEIBRO / REVIEWED SETTLEMENTS</p>
      <h2>해외주식 결제 TOP50</h2>
      <p className="subline">
        검수된 결제 통계 · USD · 선택한 기간 및 정렬 기준 · 전체 시장 및 실시간
        주문 통계가 아님
      </p>
      <p className="subline">
        자동 수집 범위: 미국 · 5개 기간 × 매수/매도/순매수 (15개). 그 외 범위는
        별도로 검수된 자료가 있을 때만 표시합니다.
      </p>
      <label>
        국가{" "}
        <select
          aria-label="국가"
          value={country}
          onChange={(e) => setCountry(e.target.value)}
        >
          {[
            ["US", "미국"],
            ["ALL", "전체"],
            ["HK", "홍콩"],
            ["CN", "중국"],
            ["JP", "일본"],
            ["VN", "베트남"],
          ].map(([code, name]) => (
            <option key={code} value={code}>
              {name}
            </option>
          ))}
        </select>
      </label>
      <label>
        기간{" "}
        <select
          aria-label="기간"
          value={period}
          onChange={(e) => setPeriod(e.target.value)}
        >
          {[
            ["1", "1주"],
            ["2", "1개월"],
            ["3", "3개월"],
            ["4", "6개월"],
            ["5", "1년"],
          ].map(([code, name]) => (
            <option key={code} value={code}>
              {name}
            </option>
          ))}
        </select>
      </label>
      <label>
        순위 기준{" "}
        <select
          aria-label="순위 기준"
          value={basis}
          onChange={(e) => setBasis(e.target.value)}
        >
          {[
            ["1", "매수"],
            ["2", "매도"],
            ["3", "합계"],
            ["4", "순매수"],
          ].map(([code, name]) => (
            <option key={code} value={code}>
              {name}
            </option>
          ))}
        </select>
      </label>
      {!allowed ? (
        <p className="panel-empty">인증된 조회 권한이 필요합니다.</p>
      ) : result.isError ? (
        <p role="status" className="panel-empty">
          SEIBro 조회 권한 또는 연결 확인 필요
        </p>
      ) : result.isPending ? (
        <p className="panel-empty">검수된 결제 자료 조회 중…</p>
      ) : !snapshot ? (
        <p className="panel-empty">검수된 결제 자료가 없습니다.</p>
      ) : (
        <>
          <p className="subline">
            기준일 {snapshot.as_of_date_kst} · 기간{" "}
            {snapshot.period_start ?? "미확인"} ~{" "}
            {snapshot.period_end ?? "미확인"} · {snapshot.row_count}개 · 수정{" "}
            {snapshot.revision} ·{" "}
            {snapshot.automated_trading_allowed
              ? "자동매매 판단 활용 가능"
              : "자동매매 판단 권한 미확인"}
          </p>
          <p className="subline">
            {snapshot.last_validated_at
              ? `최근 자동 검증: ${snapshot.last_validated_at} · `
              : ""}
            {snapshot.quality === "adapter_validated"
              ? "Scrapling 자동 검증"
              : snapshot.capture_mode === "browser_capture"
                ? "브라우저 수집 · 독립 검수"
                : "수동 등록 · 독립 검수"}
            {snapshot.amount_coverage === "buy_only"
              ? " · 매수 금액만 관측"
              : ""}
            {snapshot.amount_coverage === "sell_only"
              ? " · 매도 금액만 관측"
              : ""}
            {snapshot.derived_amount
              ? ` · 산술 계산: ${snapshot.derived_amount}`
              : ""}
            {" · —는 관측되지 않은 금액"}
          </p>
          <p className="subline">
            수집: {snapshot.retrieved_at} · 조회 가능: {snapshot.available_at}
          </p>
          <div className="official-events-table-wrap">
            <table className="official-events-table">
              <thead>
                <tr>
                  {[
                    "순위",
                    "종목",
                    "ISIN",
                    "매수 결제",
                    "매도 결제",
                    "순매수 결제",
                    "합계",
                  ].map((text) => (
                    <th key={text} scope="col">
                      {text}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {snapshot.rows.map((row) => (
                  <tr key={row.isin}>
                    <td>{row.rank}</td>
                    <td>{row.security_name}</td>
                    <td>{row.isin}</td>
                    <td>{row.buy_settlement_usd ?? "—"}</td>
                    <td>{row.sell_settlement_usd ?? "—"}</td>
                    <td>{row.net_buy_settlement_usd ?? "—"}</td>
                    <td>{row.gross_settlement_usd ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

export function CorporateGuidancePanel() {
  const session = useAuthorizedSession();
  const allowed = session.data === true && !session.isError;
  const result = useQuery({
    queryKey: ["authorized", "guidance"],
    queryFn: getCorporateGuidance,
    enabled: allowed,
    retry: false,
    refetchInterval: 60_000,
  });
  return (
    <section className="panel" aria-label="기업 실적 가이던스">
      <p className="eyebrow">ISSUER OUTLOOK / SEC EDGAR</p>
      <h2>기업 실적 가이던스</h2>
      <p className="subline">
        기업 자체 전망 · GAAP / 조정 지표 · 실적 및 애널리스트 컨센서스와 구분.
        검수 공개 순서의 공시 이력이며 최신 전망을 자동 확정하지 않습니다.
      </p>
      {!allowed ? (
        <p className="panel-empty">인증된 조회 권한이 필요합니다.</p>
      ) : result.isError ? (
        <p className="panel-empty" role="status">
          가이던스 연결 또는 권한 확인 필요
        </p>
      ) : result.isPending ? (
        <p className="panel-empty">검수된 공시 조회 중…</p>
      ) : !result.data.data.length ? (
        <p className="panel-empty">검수된 기업 전망이 없습니다.</p>
      ) : (
        <div className="official-events-table-wrap">
          <table className="official-events-table">
            <thead>
              <tr>
                {[
                  "CIK",
                  "공시 / IR 문서",
                  "회계기간",
                  "지표",
                  "회계 기준",
                  "전망 범위",
                  "공개·접수 (UTC)",
                  "최초 확인 (UTC)",
                  "검수 공개 (UTC)",
                  "원본",
                ].map((text) => (
                  <th key={text} scope="col">
                    {text}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {result.data.data.map((row) => (
                <tr
                  key={[
                    row.cik,
                    row.source_id,
                    row.accession,
                    row.document_ref,
                    row.fiscal_period,
                    row.metric,
                    row.basis,
                  ].join(":")}
                >
                  <td>{row.cik}</td>
                  <td>
                    {row.accession ??
                      `IR ${row.document_ref?.slice(0, 12) ?? "미확인"}`}
                  </td>
                  <td>{row.fiscal_period}</td>
                  <td>{row.metric}</td>
                  <td>{row.basis}</td>
                  <td>
                    {row.low} ~ {row.high} {row.unit}
                  </td>
                  <td>
                    {row.source_id === "nvda_ir"
                      ? (row.issued_at ?? "미확인")
                      : (row.sec_accepted_at ?? "미확인")}
                    {row.sec_accepted_at && <div>기업 IR 발표 시각 아님</div>}
                    {row.source_id !== "nvda_ir" &&
                      !row.sec_accepted_at &&
                      row.issued_at && (
                        <div>기존 기록 시각: {row.issued_at}</div>
                      )}
                  </td>
                  <td>{row.first_seen_at}</td>
                  <td>{row.available_at}</td>
                  <td>
                    <a
                      href={row.source_url}
                      target="_blank"
                      rel="noopener noreferrer"
                    >
                      {row.source_id === "nvda_ir"
                        ? "기업 IR 원문"
                        : "SEC 원문"}
                    </a>
                    <div>
                      {row.capture_id ? "수집 기록 연결" : "수집 기록 미연결"}
                    </div>
                    {row.document_sha256 && (
                      <div title={row.document_sha256}>
                        문서 SHA-256: {row.document_sha256.slice(0, 12)}…
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function BinanceOptionsPanel() {
  const session = useAuthorizedSession();
  const allowed = session.data === true && !session.isError;
  const [underlying, setUnderlying] = useState("");
  const [selected, setSelected] = useState("");
  const [generation, setGeneration] = useState(0);
  const [position, setPosition] = useState<{
    offset: number;
    asOf: string;
    snapshotId: string;
    contentHash: string;
    total: number;
  } | null>(null);
  const queryClient = useQueryClient();
  const reset = () => {
    setPosition(null);
    setGeneration((old) => old + 1);
  };
  useEffect(() => {
    if (!allowed) {
      setPosition(null);
      setGeneration((old) => old + 1);
    }
  }, [allowed]);
  const result = useQuery({
    queryKey: ["authorized", "binance-options", selected, generation, position],
    queryFn: async ({ signal }) => {
      if (queryClient.getQueryData(["auth", "session"]) !== true)
        throw new Error("옵션 계약 권한 확인 필요");
      const data = await getBinanceOptions(selected, {
        ...position,
        signal,
      });
      signal.throwIfAborted();
      if (queryClient.getQueryData(["auth", "session"]) !== true)
        throw new Error("옵션 계약 권한 확인 필요");
      return data;
    },
    enabled: allowed,
    retry: false,
    gcTime: 0,
    refetchInterval: 60_000,
  });
  return (
    <section className="panel" aria-label="Binance 옵션 계약 만기">
      <p className="eyebrow">BINANCE OPTIONS / CONTRACT SNAPSHOT</p>
      <h2>Binance 옵션 계약 만기</h2>
      <p className="subline">
        별도 공식 계약 스냅샷 · UTC 명목 만기 · 수집 당시 상태이며 실시간 거래
        가능 여부 또는 미국 위칭 근거가 아님
      </p>
      <form
        onSubmit={(event) => {
          event.preventDefault();
          setSelected(underlying.trim().toUpperCase());
          reset();
        }}
      >
        <label>
          기초자산{" "}
          <input
            value={underlying}
            maxLength={64}
            placeholder="예: BTCUSDT"
            onChange={(event) => setUnderlying(event.target.value)}
          />
        </label>
        <button type="submit">조회</button>
        <button type="button" disabled={!allowed} onClick={reset}>
          최신 계약 스냅샷 조회
        </button>
      </form>
      {!allowed ? (
        <p className="panel-empty">인증된 조회 권한이 필요합니다.</p>
      ) : result.isError ? (
        <p role="status" className="panel-empty">
          옵션 계약 연결 또는 권한 확인 필요
        </p>
      ) : result.isPending ? (
        <p className="panel-empty">계약 스냅샷 조회 중…</p>
      ) : !result.data.snapshot ? (
        <p className="panel-empty">승인된 옵션 계약 스냅샷이 없습니다.</p>
      ) : (
        <>
          <p className="subline">
            수집: {result.data.snapshot.captured_at} · 공급원 서버:{" "}
            {result.data.snapshot.server_at} · 전체{" "}
            {result.data.snapshot.contract_count}개 · 조회{" "}
            {result.data.data.length}/{result.data.meta.total}개
          </p>
          <p className="subline">
            기준 시각 (UTC): {result.data.meta.as_of} ·{" "}
            {result.data.data.length ? result.data.meta.offset + 1 : 0}~
            {result.data.meta.offset + result.data.data.length} /{" "}
            {result.data.meta.total}개
          </p>
          <p className="subline">
            조회 가능: {result.data.snapshot.available_at} ·{" "}
            <span title={result.data.snapshot.raw_sha256}>
              원본 SHA-256: {result.data.snapshot.raw_sha256.slice(0, 12)}…
            </span>
            {" · "}
            <span title={result.data.snapshot.content_hash}>
              계약 SHA-256: {result.data.snapshot.content_hash.slice(0, 12)}…
            </span>
            {" · "}
            <a
              href="https://eapi.binance.com/eapi/v1/exchangeInfo"
              target="_blank"
              rel="noopener noreferrer"
            >
              공급원 원본 API
            </a>
          </p>
          <div role="group" aria-label="옵션 계약 페이지">
            <button
              type="button"
              disabled={result.data.meta.offset === 0 || result.isFetching}
              onClick={() => {
                const { snapshot, meta } = result.data;
                if (snapshot)
                  setPosition({
                    offset: Math.max(0, meta.offset - meta.limit),
                    asOf: meta.as_of,
                    snapshotId: snapshot.snapshot_id,
                    contentHash: snapshot.content_hash,
                    total: meta.total,
                  });
              }}
            >
              이전 계약 페이지
            </button>
            <button
              type="button"
              disabled={
                result.isFetching ||
                result.data.meta.offset + result.data.meta.limit >=
                  result.data.meta.total ||
                result.data.meta.offset + result.data.meta.limit > 10000
              }
              onClick={() => {
                const { snapshot, meta } = result.data;
                if (snapshot)
                  setPosition({
                    offset: meta.offset + meta.limit,
                    asOf: meta.as_of,
                    snapshotId: snapshot.snapshot_id,
                    contentHash: snapshot.content_hash,
                    total: meta.total,
                  });
              }}
            >
              다음 계약 페이지
            </button>
          </div>
          {result.data.meta.offset + result.data.meta.limit > 10000 &&
            result.data.meta.offset + result.data.meta.limit <
              result.data.meta.total && (
              <p className="subline">
                조회 한도 · 기초자산으로 범위를 좁혀 조회하세요.
              </p>
            )}
          <div className="official-events-table-wrap">
            <table className="official-events-table">
              <thead>
                <tr>
                  {[
                    "계약",
                    "기초자산",
                    "행사가",
                    "방향",
                    "수집 당시 상태",
                    "명목 만기 (UTC)",
                    "달력 DTE",
                  ].map((text) => (
                    <th key={text} scope="col">
                      {text}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {result.data.data.map((row) => (
                  <tr key={row.symbol}>
                    <td>{row.symbol}</td>
                    <td>{row.underlying}</td>
                    <td>
                      {row.strike_price} {row.quote_asset}
                    </td>
                    <td>{row.side}</td>
                    <td>{row.status}</td>
                    <td>{row.expiry_at}</td>
                    <td>{row.calendar_days_to_expiry ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </section>
  );
}

export function ExpiryCalendarPanel() {
  const [date, setDate] = useState("");
  const session = useAuthorizedSession();
  const allowed = session.data === true && !session.isError;
  const result = useQuery({
    queryKey: ["authorized", "expiry", date],
    queryFn: () => getExpiryCalendar(date),
    enabled: allowed,
    retry: false,
    refetchInterval: 60_000,
  });
  return (
    <section className="panel" aria-label="파생상품 만기 일정">
      <p className="eyebrow">EXPIRY / SESSION EVIDENCE</p>
      <h2>파생상품 만기 일정</h2>
      <p className="subline">
        기본 일정은 분기 셋째 금요일을 미국 주식시장 휴장일에 맞춰 이전 거래일로
        보정한 예상치입니다. 계약별 확정 근거는 별도로 표시합니다. DTE는 미국
        동부 날짜 기준이며 당일은 0일입니다. 시각별 만기 카운트다운이 아니며
        상품별 거래 세션 근거가 없으면 거래일 DTE는 결측입니다.
      </p>
      <label>
        조회 후보일{" "}
        <input
          type="date"
          value={
            date ||
            (allowed ? (result.data?.projection?.nominal_date ?? "") : "")
          }
          onChange={(event) => setDate(event.target.value)}
        />
      </label>
      <button type="button" onClick={() => setDate("")}>
        다음 만기 자동 선택
      </button>
      {!allowed ? (
        <p className="panel-empty">인증된 조회 권한이 필요합니다.</p>
      ) : result.isError ? (
        <p className="panel-empty" role="status">
          만기 일정 연결 또는 권한 확인 필요
        </p>
      ) : result.isPending ? (
        <p className="panel-empty">예상 만기 및 공식 근거 조회 중…</p>
      ) : (
        <>
          {result.data.projection && (
            <p className="subline">
              규칙 기반 예상 만기:{" "}
              {result.data.projection.estimated_date ?? "일정 미확인"}
              {" · 달력 DTE: "}
              {result.data.projection.calendar_days ?? "—"}
              {" · 주식시장 거래일 DTE: "}
              {result.data.projection.equity_session_days ?? "—"}
              {" · 상품별 실제 만기와 다를 수 있음"}
              {result.data.projection.nominal_date !==
                result.data.projection.estimated_date &&
              result.data.projection.estimated_date
                ? " · 휴장일 보정"
                : ""}
            </p>
          )}
          <div className="official-events-table-wrap">
            <table className="official-events-table">
              <thead>
                <tr>
                  {[
                    "확인 세션",
                    "판정",
                    "제품군 근거",
                    "달력 DTE",
                    "거래 세션 DTE",
                  ].map((text) => (
                    <th key={text} scope="col">
                      {text}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {result.data.sessions.map((row, index) => (
                  <tr key={row.session_date ?? index}>
                    <td>{row.session_date ?? "미확정"}</td>
                    <td>
                      {row.event_type}
                      {row.conflicted ? " · 근거 충돌" : ""}
                    </td>
                    <td>
                      {Object.entries(row.family_status).map(
                        ([family, status]) => (
                          <div key={family}>
                            {family}: {status}
                          </div>
                        ),
                      )}
                    </td>
                    <td>{row.calendar_days_to_session ?? "—"}</td>
                    <td>{row.trading_days_to_session ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {result.data.evidence.length > 0 && (
            <div className="official-events-table-wrap">
              <table className="official-events-table">
                <thead>
                  <tr>
                    {[
                      "제품군",
                      "계약",
                      "명목 만기",
                      "최종 거래",
                      "처리",
                      "결제",
                      "달력일 DTE",
                      "거래일 DTE",
                      "공식 원본",
                      "근거 상태 / 결제 기준",
                      "검수 이력",
                    ].map((text) => (
                      <th key={text} scope="col">
                        {text}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {result.data.evidence.map(
                    ({
                      claim,
                      revision,
                      calendar_days_to_expiry,
                      trading_days_to_expiry,
                      trading_calendar_available_at,
                      trading_calendar_evidence_ref,
                      first_seen_at,
                      available_at,
                    }) => (
                      <tr
                        key={[
                          claim.source_id,
                          claim.family,
                          claim.evidence_key,
                          revision,
                        ].join(":")}
                      >
                        <td>{claim.family}</td>
                        <td>{claim.contract_ref ?? "—"}</td>
                        <td>{claim.nominal_expiry_date ?? "—"}</td>
                        <td>
                          {claim.last_trade_at ?? claim.last_trade_date ?? "—"}
                        </td>
                        <td>
                          {claim.processing_at ?? claim.processing_date ?? "—"}
                        </td>
                        <td>
                          {claim.settlement_at ?? claim.settlement_date ?? "—"}
                        </td>
                        <td>{calendar_days_to_expiry ?? "—"}</td>
                        <td>
                          {trading_days_to_expiry ?? "—"}
                          {trading_calendar_available_at && (
                            <div
                              title={trading_calendar_evidence_ref ?? undefined}
                            >
                              세션 검수: {trading_calendar_available_at}
                            </div>
                          )}
                        </td>
                        <td>
                          <a
                            href={claim.source_url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {claim.source_id}
                          </a>
                        </td>
                        <td>
                          {claim.status} · {claim.settlement_basis ?? "미확인"}
                          <div>
                            {claim.family_coverage
                              ? "상품군 전체 근거"
                              : "개별 근거"}
                          </div>
                          <div>{claim.evidence_ref}</div>
                        </td>
                        <td>
                          개정 {revision}
                          <div>최초 확인: {first_seen_at}</div>
                          <div>검수 공개: {available_at}</div>
                        </td>
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </section>
  );
}
