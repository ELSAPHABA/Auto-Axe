import { useQuery } from "@tanstack/react-query";
import { getManualReference, type ManualReferencePage } from "./api";
import { useAuthorizedSession } from "./authorized-live";

export const MANUAL_LABELS: Readonly<Record<string, string>> = {
  EARNINGS_CONSENSUS: "실적 컨센서스",
  EARNINGS_GUIDANCE_EXCEPTION: "기업 가이던스 예외",
  US_EQUITY_WITCHING_VERIFY: "동시 만기 검수",
  EXPIRATION_EXCEPTION: "만기 일정 예외",
  ECONOMIC_FORECAST: "경제지표 전망치",
};

type Details = ManualReferencePage["data"][number]["details"];
function fields(
  detail: Details,
): [string, string | number | null | undefined][] {
  switch (detail.kind) {
    case "EARNINGS_CONSENSUS":
      return [
        ["종목", detail.ticker],
        ["회계연도", detail.fiscal_year],
        ["회계분기", detail.fiscal_quarter],
        ["예상 EPS", detail.forecast_eps],
        ["예상 매출", detail.forecast_revenue],
        ["통화", detail.currency],
        ["애널리스트 수", detail.analyst_count],
        ["조사일", detail.survey_date],
      ];
    case "EARNINGS_GUIDANCE_EXCEPTION":
      return [
        ["종목", detail.ticker],
        ["회계연도", detail.fiscal_year],
        ["회계분기", detail.fiscal_quarter],
        ["지표", detail.metric],
        ["회계 기준", detail.accounting],
        ["하한", detail.low],
        ["상한", detail.high],
        ["단위", detail.unit],
        ["최초 발표 시각", detail.published_at],
        ["발표일", detail.published_date],
        ["검수 필요 사유", detail.review_reason],
      ];
    case "US_EQUITY_WITCHING_VERIFY":
      return [["ET 세션", detail.session_date_et]];
    case "EXPIRATION_EXCEPTION":
      return [
        ["상품", detail.product],
        ["거래소", detail.venue],
        ["명목 만기일", detail.nominal_expiry_date],
        ["최종 거래일", detail.last_trade_date],
        ["최종 거래 시각", detail.last_trade_at],
        ["처리일", detail.processing_date],
        ["처리 시각", detail.processing_at],
        ["결제일", detail.settlement_date],
        ["결제 시각", detail.settlement_at],
        ["예외 사유", detail.reason],
      ];
    case "ECONOMIC_FORECAST":
      return [
        ["지표", detail.indicator],
        ["대상 기간", detail.reference_period],
        ["예상치", detail.forecast],
        ["단위", detail.unit],
        ["조사일", detail.survey_date],
        ["조사 시각", detail.survey_at],
      ];
  }
}

export function ManualReferencePanel({ series }: { series: string }) {
  const auth = useAuthorizedSession();
  const enabled = auth.data === true && !auth.isError;
  const query = useQuery({
    queryKey: ["authorized", "manual", series],
    queryFn: () => getManualReference(series),
    enabled,
    retry: false,
    refetchInterval: 15000,
  });
  const rows = enabled && !query.isError ? query.data?.data : undefined;
  return (
    <section className="panel" aria-label={MANUAL_LABELS[series]}>
      <h2>{MANUAL_LABELS[series]}</h2>
      <p>
        독립 검수된 수동 참고 자료 · 공식 발표값 및 확정 만기 원장과 별개 ·
        자동매매 사용 금지
      </p>
      {!enabled || query.isError ? (
        <p role="status">수동 검수 자료 조회 불가</p>
      ) : query.isPending ? (
        <p role="status">수동 검수 자료 조회 중</p>
      ) : !rows?.length ? (
        <p role="status">검수 완료 자료 없음</p>
      ) : (
        rows.map((row) => (
          <article
            className="indicator-card"
            key={row.event_key}
            data-manual-record={row.details.record_key}
          >
            <h3>{row.details.record_key}</h3>
            <p>개정 {row.revision} · 독립 검수 완료</p>
            <dl>
              {fields(row.details).map(([label, value]) => (
                <div key={label}>
                  <dt>{label}</dt>
                  <dd>{value ?? "미확인"}</dd>
                </div>
              ))}
            </dl>
            {row.details.kind === "US_EQUITY_WITCHING_VERIFY" && (
              <table className="official-events-table">
                <thead>
                  <tr>
                    <th>상품군</th>
                    <th>상태</th>
                    <th>계약</th>
                    <th>근거</th>
                    <th>상품군 전체 확인</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(row.details.families).map(
                    ([family, proof]) => (
                      <tr key={family}>
                        <td>{family}</td>
                        <td>{proof.state}</td>
                        <td>{proof.contract_ref ?? "미확인"}</td>
                        <td>
                          <a
                            href={proof.source_url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            {proof.evidence_ref}
                          </a>
                        </td>
                        <td>{proof.family_coverage ? "YES" : "NO"}</td>
                      </tr>
                    ),
                  )}
                </tbody>
              </table>
            )}
            <dl>
              <div>
                <dt>원본 시각</dt>
                <dd>{row.source_event_at ?? "미확인"}</dd>
              </div>
              <div>
                <dt>수집 시각</dt>
                <dd>{row.received_at}</dd>
              </div>
              <div>
                <dt>검수 시각</dt>
                <dd>{row.reviewed_at}</dd>
              </div>
              <div>
                <dt>조회 가능 시각</dt>
                <dd>{row.available_at}</dd>
              </div>
            </dl>
            <a href={row.source_url} target="_blank" rel="noopener noreferrer">
              원문 근거
            </a>
          </article>
        ))
      )}
    </section>
  );
}
