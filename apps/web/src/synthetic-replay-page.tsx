import { useQuery } from "@tanstack/react-query";
import { useAuthorizedSession } from "./authorized-live";
import {
  readApprovedReplayReport,
  ReplayReportError,
  truthLabels,
  type ApprovedReplayReport,
} from "./synthetic-replay-report";

export const replayReportQueryKey = [
  "authorized",
  "synthetic-replay-report",
  "approved-registry",
] as const;

function Coverage({ report }: { report: ApprovedReplayReport }) {
  return (
    <section className="panel" aria-labelledby="replay-coverage-title">
      <h2 id="replay-coverage-title">관측 및 입력 품질</h2>
      <p>
        가상 평가 시점 {report.cut_count}개를 기준으로 집계합니다. 관측값이
        있어도 입력 품질 요건을 충족하지 못할 수 있습니다.
      </p>
      <dl className="strategy-metrics" aria-label="평가 시점별 입력 상태">
        <div>
          <dt>제공된 관측값 있음</dt>
          <dd>
            {report.offered_cut_count} / {report.cut_count}개
          </dd>
        </div>
        <div>
          <dt>제공된 관측값 없음</dt>
          <dd>
            {report.missing_offer_cut_count} / {report.cut_count}개
          </dd>
        </div>
        <div>
          <dt>입력 품질 요건 충족</dt>
          <dd>
            {report.source_quality_ok_cut_count} / {report.cut_count}개
          </dd>
        </div>
        <div>
          <dt>입력 품질 요건 미충족</dt>
          <dd>
            {report.source_quality_not_ok_cut_count} / {report.cut_count}개
          </dd>
        </div>
      </dl>
    </section>
  );
}

function Results({ report }: { report: ApprovedReplayReport }) {
  const cells = report.cut_count * report.condition_result_count;
  return (
    <section className="panel" aria-labelledby="replay-results-title">
      <h2 id="replay-results-title">조건 결과별 집계</h2>
      <p>
        {report.cut_count}개 평가 시점 × {report.condition_result_count}개 최종
        조건 노드 = {cells}개 조건 결과
      </p>
      <p>
        참·거짓으로 판정된 결과: {report.definite_support_count} / {cells}개.
        여러 조건 노드의 결과를 합산한 값이며, 전략 전체의 성공률이나 거래 수가
        아닙니다.
      </p>
      <div className="official-events-table-wrap">
        <table
          className="official-events-table"
          aria-label="최종 조건 상태별 개수"
        >
          <thead>
            <tr>
              <th scope="col">조건 상태</th>
              <th scope="col">결과 수</th>
            </tr>
          </thead>
          <tbody>
            {(Object.keys(truthLabels) as (keyof typeof truthLabels)[]).map(
              (truth) => (
                <tr key={truth}>
                  <th scope="row">{truthLabels[truth]}</th>
                  <td>{report.effective_truth_counts[truth]}</td>
                </tr>
              ),
            )}
          </tbody>
        </table>
      </div>
      <p>
        알 수 없음, 건너뜀 및 평가하지 않음은 거짓이나 0으로 대체하지 않습니다.
      </p>
    </section>
  );
}

function OwnerReport() {
  const query = useQuery({
    queryKey: replayReportQueryKey,
    queryFn: ({ signal }) => readApprovedReplayReport(signal),
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    refetchInterval: 10_000,
    retry: false,
  });
  // Hide even previously cached private values while a new owner-authorized
  // check is in flight. The old result is not a substitute for a failed read.
  if (query.isFetching || query.isPending) {
    return (
      <p className="panel" role="status">
        승인된 합성 리플레이 보고서를 확인하는 중입니다.
      </p>
    );
  }
  if (query.isError || !query.isFetchedAfterMount || !query.data) {
    const failure =
      query.error instanceof ReplayReportError
        ? query.error.kind
        : "unavailable";
    return (
      <div className="panel" role="alert">
        <p>
          {failure === "not-configured"
            ? "서버에 승인된 합성 리플레이 보고서가 지정되어 있지 않습니다."
            : failure === "session"
              ? "세션 또는 조회 권한을 확인할 수 없습니다. 다시 로그인해 주세요."
              : failure === "owner"
                ? "이 보고서는 소유자 계정으로만 볼 수 있습니다."
                : "승인된 합성 리플레이 보고서를 확인할 수 없습니다. 잠시 후 다시 조회해 주세요."}
        </p>
        <button type="button" onClick={() => void query.refetch()}>
          다시 조회
        </button>
      </div>
    );
  }
  return (
    <>
      <section className="panel" aria-label="승인 보고서">
        <h2>승인된 합성 보고서</h2>
        <p>
          서버에서 지정한 승인 보고서 한 건을 읽기 전용으로 표시합니다. 조회가
          불가능해도 예시 데이터나 다른 보고서로 대체하지 않습니다.
        </p>
        <button type="button" onClick={() => void query.refetch()}>
          보고서 다시 조회
        </button>
      </section>
      <Coverage report={query.data} />
      <Results report={query.data} />
    </>
  );
}

export default function SyntheticReplayPage() {
  const session = useAuthorizedSession();
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">SYNTHETIC_CONDITION_REPLAY · 조건 재생 연구</p>
          <h1>합성 리플레이 보고서</h1>
          <p>
            완료된 합성 조건 재생의 집계입니다. 실제 시장 데이터, 수익률, 모델
            성능 또는 주문 실행 결과가 아니며 이 화면에서는 거래할 수 없습니다.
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
          소유자 계정으로 로그인하면 승인된 합성 리플레이 보고서를 볼 수
          있습니다.
        </p>
      )}
    </div>
  );
}
