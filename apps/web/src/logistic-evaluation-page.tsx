import { useQuery } from "@tanstack/react-query";
import { useAuthorizedSession } from "./authorized-live";
import {
  baselineReasonLabels,
  fitReasonLabels,
  logisticCountLabels,
  logisticTargetLabels,
  readApprovedLogisticEvaluationReport,
  LogisticEvaluationReportError,
  type ApprovedLogisticEvaluationReport,
} from "./logistic-evaluation-report";

export const logisticEvaluationReportQueryKey = [
  "authorized",
  "weekly-logistic-evaluation-report",
  "approved-registry",
] as const;

type Ratio = [string, string];
function Exact({ value }: { value: Ratio }) {
  return (
    <code style={{ overflowWrap: "anywhere", whiteSpace: "normal" }}>
      {value[0]}/{value[1]}
    </code>
  );
}
function Score({
  value,
  exact,
}: {
  value: string | null;
  exact: Ratio | null;
}) {
  return value === null ? (
    <>산출 불가</>
  ) : (
    <>
      <span>{value}</span>
      {exact !== null && (
        <details>
          <summary>정확한 분수</summary>
          <Exact value={exact} />
        </details>
      )}
    </>
  );
}
function Utc({ value }: { value: string }) {
  return (
    <time dateTime={value}>{value.replace("T", " ").replace("Z", " UTC")}</time>
  );
}

function Summary({ report }: { report: ApprovedLogisticEvaluationReport }) {
  return (
    <section className="panel" aria-labelledby="logistic-evaluation-summary">
      <h2 id="logistic-evaluation-summary">승인된 평가 요약</h2>
      <p>
        서버에서 별도로 승인된 합성 연구 평가만 표시합니다. 다른 보고서나 예시로
        대체하지 않습니다.
      </p>
      <dl className="strategy-metrics">
        <div>
          <dt>평가 대상</dt>
          <dd>{logisticTargetLabels[report.target]}</dd>
        </div>
        <div>
          <dt>학습 기준 시각</dt>
          <dd>
            <Utc value={report.window.fit_at} />
          </dd>
        </div>
        <div>
          <dt>검증 구간 종료 (미포함)</dt>
          <dd>
            <Utc value={report.window.validation_end} />
          </dd>
        </div>
        <div>
          <dt>합성 예측 발행 기준 시각</dt>
          <dd>
            <Utc value={report.issued_as_of} />
          </dd>
        </div>
        <div>
          <dt>평가 시각</dt>
          <dd>
            <Utc value={report.score_at} />
          </dd>
        </div>
        <div>
          <dt>최종 홀드아웃 시작 (평가 제외)</dt>
          <dd>
            <Utc value={report.holdout_start} />
          </dd>
        </div>
        <div>
          <dt>학습 표본</dt>
          <dd>{report.n_train}개</dd>
        </div>
        <div>
          <dt>양수 결과 학습 표본</dt>
          <dd>{report.up_count}개</dd>
        </div>
        <div>
          <dt>학습 표본 양수 비율</dt>
          <dd>
            {report.baseline_probability_exact === null ? (
              "산출 불가"
            ) : (
              <Exact value={report.baseline_probability_exact} />
            )}
          </dd>
        </div>
        <div>
          <dt>기준 모형 상태</dt>
          <dd>
            {report.baseline_reason === null
              ? "학습 비율 확인"
              : baselineReasonLabels[report.baseline_reason]}
          </dd>
        </div>
        <div>
          <dt>로지스틱 학습 상태</dt>
          <dd>
            {report.fit_reason === null
              ? "고정 합성 학습 완료"
              : fitReasonLabels[report.fit_reason]}
          </dd>
        </div>
      </dl>
    </section>
  );
}

function Support({ report }: { report: ApprovedLogisticEvaluationReport }) {
  return (
    <section className="panel" aria-labelledby="logistic-support-heading">
      <h2 id="logistic-support-heading">검증 상태와 공통 채점 표본</h2>
      <p>
        승인된 합성 발행 기록 {report.counts.validation_count}개 중 두 모형에
        동일하게 채점된 표본은 {report.counts.scored_count}개입니다.
      </p>
      <p>
        누락·미확인과 예측 보류는 채점에서 제외합니다. 모형별 보류 건수는 서로
        겹칠 수 있습니다.
      </p>
      <dl className="strategy-metrics">
        {(
          Object.keys(
            logisticCountLabels,
          ) as (keyof typeof logisticCountLabels)[]
        ).map((key) => (
          <div key={key}>
            <dt>{logisticCountLabels[key]}</dt>
            <dd>{report.counts[key]}개</dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

function Metrics({ report }: { report: ApprovedLogisticEvaluationReport }) {
  return (
    <section className="panel" aria-labelledby="logistic-metrics-heading">
      <h2 id="logistic-metrics-heading">합성 로지스틱 비교 지표</h2>
      <p>
        브라이어 점수와 로그 손실은 낮을수록, 정확도는 높을수록 동일 표본의 합성
        평가에서 좋은 값입니다. 확률 1/2는 양수 예측으로 분류하지 않습니다.
      </p>
      <p>
        서버의 정밀한 소수 문자열을 그대로 표시합니다. 예를 들어 25e-2는
        25×10⁻²입니다. 정확한 분수도 확인할 수 있습니다.
      </p>
      {report.counts.scored_count === 0 && (
        <p>
          공통으로 채점할 수 있는 표본이 없습니다. 산출 불가는 0점과 다릅니다.
        </p>
      )}
      <div className="official-events-table-wrap">
        <table
          className="official-events-table"
          aria-label="합성 로지스틱 비교 지표"
        >
          <thead>
            <tr>
              <th scope="col">모형</th>
              <th scope="col">브라이어 점수</th>
              <th scope="col">정확도</th>
              <th scope="col">로그 손실</th>
            </tr>
          </thead>
          <tbody>
            {(
              [
                ["학습 양수 비율 기준 모형", report.baseline],
                ["고정 L2 로지스틱 모형", report.logistic],
              ] as const
            ).map(([label, m]) => (
              <tr key={label}>
                <th scope="row">{label}</th>
                <td>
                  <Score value={m.brier} exact={m.brier_exact} />
                </td>
                <td>
                  <Score value={m.accuracy} exact={m.accuracy_exact} />
                </td>
                <td>
                  <Score value={m.log_loss} exact={null} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function OwnerReport() {
  const query = useQuery({
    queryKey: logisticEvaluationReportQueryKey,
    queryFn: ({ signal }) => readApprovedLogisticEvaluationReport(signal),
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    refetchInterval: 10_000,
    retry: false,
  });
  if (query.isFetching || query.isPending) {
    return (
      <p className="panel" role="status">
        승인된 합성 로지스틱 평가 보고서를 확인하는 중입니다.
      </p>
    );
  }
  if (query.isError || !query.isFetchedAfterMount || !query.data) {
    const failure =
      query.error instanceof LogisticEvaluationReportError
        ? query.error.kind
        : "unavailable";
    return (
      <div className="panel" role="alert">
        <p>
          {failure === "not-configured"
            ? "서버에 승인된 합성 로지스틱 평가 보고서가 설정되어 있지 않습니다."
            : failure === "session"
              ? "세션 또는 조회 권한을 확인할 수 없습니다. 다시 로그인해 주세요."
              : failure === "owner"
                ? "이 보고서는 승인된 사용자만 볼 수 있습니다."
                : "승인된 합성 로지스틱 평가 보고서를 확인할 수 없습니다. 잠시 후 다시 조회해 주세요."}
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
      <section className="panel" aria-label="승인된 평가 다시 확인">
        <button type="button" onClick={() => void query.refetch()}>
          보고서 다시 조회
        </button>
      </section>
      <Support report={query.data} />
      <Metrics report={query.data} />
    </>
  );
}

export default function LogisticEvaluationPage() {
  const session = useAuthorizedSession();
  // Unmount during session revalidation so a late prior owner's response
  // cannot appear after revocation, logout, account change, or a new mount.
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">RESEARCH_EOD · SYNTHETIC DEVELOPMENT</p>
          <h1>합성 로지스틱 평가 보고서</h1>
          <p>
            고정된 합성 연구 표본의 설명적 평가입니다. 실제 시장 성과, 미래 예측
            능력, 실거래 적합성 또는 주문 실행 승인을 뜻하지 않습니다. 이
            화면에서는 거래할 수 없습니다.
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
          승인된 사용자로 로그인하면 합성 로지스틱 평가 보고서를 볼 수 있습니다.
        </p>
      )}
    </div>
  );
}
