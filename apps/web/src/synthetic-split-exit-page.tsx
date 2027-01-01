import { useQuery } from "@tanstack/react-query";
import { useAuthorizedSession } from "./authorized-live";
import {
  activityLabels,
  readApprovedSplitExitReport,
  sharpeLabels,
  splitExitStatusLabels,
  SplitExitReportError,
  type ApprovedSplitExitReport,
} from "./synthetic-split-exit-report";

export const splitExitReportQueryKey = [
  "authorized",
  "synthetic-split-exit-report",
  "approved-registry",
] as const;

function Value({ value }: { value: string | number | null }) {
  return <>{value === null ? "산출 불가" : value}</>;
}
function Utc({ value }: { value: string }) {
  return (
    <time dateTime={value}>{value.replace("T", " ").replace("Z", " UTC")}</time>
  );
}

function Summary({ report }: { report: ApprovedSplitExitReport }) {
  return (
    <section className="panel" aria-labelledby="split-exit-summary">
      <h2 id="split-exit-summary">보고서 기준</h2>
      <p>
        서버에서 지정한 승인 보고서 한 건을 읽기 전용으로 표시합니다. 조회할 수
        없어도 예시 데이터나 다른 보고서로 대체하지 않습니다.
      </p>
      <dl className="strategy-metrics">
        <div>
          <dt>시작 시각</dt>
          <dd>
            <Utc value={report.start_at} />
          </dd>
        </div>
        <div>
          <dt>종료 시각</dt>
          <dd>
            <Utc value={report.end_at} />
          </dd>
        </div>
        <div>
          <dt>합성 초기 잔액 (USD)</dt>
          <dd>{report.opening_balance}</dd>
        </div>
        <div>
          <dt>완료된 합성 작업</dt>
          <dd>{report.job_count}개</dd>
        </div>
        <div>
          <dt>전체 주차 상태</dt>
          <dd>
            {report.coverage_status === "COMPLETE"
              ? "완전"
              : "미확정 주차 포함"}
          </dd>
        </div>
      </dl>
    </section>
  );
}

function JobStatuses({ report }: { report: ApprovedSplitExitReport }) {
  return (
    <section className="panel" aria-labelledby="split-exit-jobs-heading">
      <h2 id="split-exit-jobs-heading">합성 작업 상태 집계</h2>
      <p>
        작업 완료는 가상 포지션이 모두 청산되었다는 뜻이 아닙니다. 가상 청산이
        완료된 경우라도 미확정 주차의 손익은 공개하지 않습니다.
      </p>
      <div className="official-events-table-wrap">
        <table
          className="official-events-table"
          aria-label="합성 작업 상태별 개수"
        >
          <thead>
            <tr>
              <th scope="col">가상 원장 상태</th>
              <th scope="col">작업 수</th>
            </tr>
          </thead>
          <tbody>
            {(
              Object.keys(
                splitExitStatusLabels,
              ) as (keyof typeof splitExitStatusLabels)[]
            ).map((status) => (
              <tr key={status}>
                <th scope="row">{splitExitStatusLabels[status]}</th>
                <td>{report.job_status_counts[status]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Weeks({ report }: { report: ApprovedSplitExitReport }) {
  return (
    <section className="panel" aria-labelledby="split-exit-weeks-heading">
      <h2 id="split-exit-weeks-heading">주차별 합성 결과</h2>
      <p>
        입력의 완전성 표시와 실제 집계에 사용 가능한 완전성을 구분합니다. 미확정
        주차는 0이 아니며, 공백 이후 확인된 순손익도 잔액이나 수익률을 복원하지
        않습니다. 수익률은 백분율로 바꾸지 않은 비율입니다.
      </p>
      <div className="official-events-table-wrap">
        <table
          className="official-events-table"
          aria-label="주차별 합성 손익 및 자료 완전성"
        >
          <thead>
            <tr>
              <th scope="col">기간 시작 (제외)</th>
              <th scope="col">기간 종료 (포함)</th>
              <th scope="col">제공된 완전성</th>
              <th scope="col">유효 완전성</th>
              <th scope="col">청산 활동</th>
              <th scope="col">확인된 청산 수</th>
              <th scope="col">순손익 (USD)</th>
              <th scope="col">기초 잔액 (USD)</th>
              <th scope="col">기말 잔액 (USD)</th>
              <th scope="col">수익률 (비율)</th>
            </tr>
          </thead>
          <tbody>
            {report.weeks.map((w) => (
              <tr key={w.end_at}>
                <th scope="row">
                  <Utc value={w.start_at} />
                </th>
                <td>
                  <Utc value={w.end_at} />
                </td>
                <td>{w.supplied_complete ? "완전" : "미확정"}</td>
                <td>{w.effective_complete ? "완전" : "미확정"}</td>
                <td>{activityLabels[w.activity_status]}</td>
                <td>
                  <Value value={w.trade_count} />
                </td>
                <td>
                  <Value value={w.net} />
                </td>
                <td>
                  <Value value={w.opening_balance} />
                </td>
                <td>
                  <Value value={w.ending_balance} />
                </td>
                <td>
                  <Value value={w.return_fraction} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function DisclosedCloses({ report }: { report: ApprovedSplitExitReport }) {
  return (
    <section className="panel" aria-labelledby="split-exit-closes-heading">
      <h2 id="split-exit-closes-heading">공개된 가상 청산 결과</h2>
      <p>
        유효하게 완전한 주차의 비용 차감 후 순손익만 표시합니다. 개별 진입· 분할
        체결, 미확정 손익 또는 실제 주문 내역은 포함하지 않습니다.
      </p>
      {report.trade_log.length === 0 ? (
        <p>공개된 가상 청산 결과가 없습니다.</p>
      ) : (
        <div className="official-events-table-wrap">
          <table
            className="official-events-table"
            aria-label="공개된 가상 순손익"
          >
            <thead>
              <tr>
                <th scope="col">가상 청산 시각</th>
                <th scope="col">순손익 (USD)</th>
              </tr>
            </thead>
            <tbody>
              {report.trade_log.map((trade) => (
                <tr key={trade.closed_at}>
                  <th scope="row">
                    <Utc value={trade.closed_at} />
                  </th>
                  <td>{trade.net}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Metrics({ report }: { report: ApprovedSplitExitReport }) {
  return (
    <section className="panel" aria-labelledby="split-exit-metrics-heading">
      <h2 id="split-exit-metrics-heading">합성 청산 지표</h2>
      <p>
        확정된 가상 청산만 적용한 계산입니다. 보유 중 가격 변화나 실제 계좌의
        평가액·수익률을 나타내지 않습니다.
      </p>
      {report.equity === null || report.payoff === null ? (
        <p>
          미확정 주차가 있으므로 전체 잔액·낙폭·손익비는 산출할 수 없습니다.
        </p>
      ) : (
        <dl className="strategy-metrics">
          <div>
            <dt>최종 잔액 (USD)</dt>
            <dd>{report.equity.ending_balance}</dd>
          </div>
          <div>
            <dt>최대 절대 낙폭 (USD)</dt>
            <dd>{report.equity.max_absolute_drawdown_amount}</dd>
          </div>
          <div>
            <dt>최대 상대 낙폭 (비율)</dt>
            <dd>{report.equity.max_relative_drawdown_fraction}</dd>
          </div>
          <div>
            <dt>전체 순손익 (USD)</dt>
            <dd>{report.payoff.net}</dd>
          </div>
          <div>
            <dt>이익 / 손실 / 보합 청산</dt>
            <dd>
              {report.payoff.win_count} / {report.payoff.loss_count} /{" "}
              {report.payoff.zero_count}개
            </dd>
          </div>
          <div>
            <dt>손익비 (평균 이익 / 평균 손실 절댓값)</dt>
            <dd>
              <Value value={report.payoff.payoff_ratio} />
            </dd>
          </div>
        </dl>
      )}
      <h3>주간 샤프 지수</h3>
      <dl className="strategy-metrics">
        <div>
          <dt>산출 상태</dt>
          <dd>{sharpeLabels[report.sharpe.status]}</dd>
        </div>
        <div>
          <dt>명시된 주간 무위험 수익률 (비율)</dt>
          <dd>{report.sharpe.weekly_risk_free}</dd>
        </div>
        <div>
          <dt>연율화 가정 (연간 기간 수)</dt>
          <dd>{report.sharpe.periods_per_year}</dd>
        </div>
        <div>
          <dt>주간 샤프 지수</dt>
          <dd>
            <Value value={report.sharpe.weekly_sharpe} />
          </dd>
        </div>
        <div>
          <dt>연율화 샤프 지수</dt>
          <dd>
            <Value value={report.sharpe.annualized_sharpe} />
          </dd>
        </div>
      </dl>
    </section>
  );
}

function OwnerReport() {
  const query = useQuery({
    queryKey: splitExitReportQueryKey,
    queryFn: ({ signal }) => readApprovedSplitExitReport(signal),
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    refetchInterval: 10_000,
    retry: false,
  });
  // Unmount on session revalidation. The old owner's report must not be shown
  // while a new session or report request is in flight, including poll/focus.
  if (query.isFetching || query.isPending) {
    return (
      <p className="panel" role="status">
        승인된 합성 분할청산 보고서를 확인하는 중입니다.
      </p>
    );
  }
  if (query.isError || !query.isFetchedAfterMount || !query.data) {
    const failure =
      query.error instanceof SplitExitReportError
        ? query.error.kind
        : "unavailable";
    return (
      <div className="panel" role="alert">
        <p>
          {failure === "not-configured"
            ? "서버에 승인된 합성 분할청산 보고서가 지정되어 있지 않습니다."
            : failure === "session"
              ? "세션 또는 조회 권한을 확인할 수 없습니다. 다시 로그인해 주세요."
              : failure === "owner"
                ? "이 보고서는 소유자 계정으로만 볼 수 있습니다."
                : "승인된 합성 분할청산 보고서를 확인할 수 없습니다. 잠시 후 다시 조회해 주세요."}
        </p>
        <button type="button" onClick={() => void query.refetch()}>
          다시 조회
        </button>
      </div>
    );
  }
  return (
    <>
      <Summary report={query.data} />
      <section className="panel" aria-label="승인 보고서 다시 확인">
        <button type="button" onClick={() => void query.refetch()}>
          보고서 다시 조회
        </button>
      </section>
      <JobStatuses report={query.data} />
      <Weeks report={query.data} />
      <DisclosedCloses report={query.data} />
      <Metrics report={query.data} />
    </>
  );
}

export default function SyntheticSplitExitPage() {
  const session = useAuthorizedSession();
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">
            HYPOTHETICAL_SYNTHETIC_REPLAY · 고정 분할청산 연구
          </p>
          <h1>합성 분할청산 보고서</h1>
          <p>
            제한된 합성 자료에서 계산한 가상 청산 집계입니다. 실제 시장 데이터,
            투자 성과, 모델 검증 또는 주문 실행 결과가 아니며 이 화면에서는
            거래할 수 없습니다.
          </p>
        </div>
      </div>
      {session.isPending || session.isFetching ? (
        <p className="panel" role="status">
          세션을 확인하는 중입니다.
        </p>
      ) : session.data === true && !session.isError ? (
        <OwnerReport />
      ) : (
        <p className="panel" role="status">
          소유자 계정으로 로그인하면 승인된 합성 분할청산 보고서를 볼 수
          있습니다.
        </p>
      )}
    </div>
  );
}
