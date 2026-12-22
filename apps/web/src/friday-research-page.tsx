import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useAuthorizedSession } from "./authorized-live";
import {
  countLabels,
  FridayReportError,
  readFridayReport,
  readApprovedFridayReport,
  reasonLabels,
  targetLabels,
  type FridaySummary,
} from "./friday-research";

function Score({
  value,
  exact,
}: {
  value: string | null;
  exact: string | null;
}) {
  return value === null ? (
    <>산출 불가</>
  ) : (
    <>
      {value}
      <br />
      <small>정확한 값: {exact}</small>
    </>
  );
}

function Summary({ data, title }: { data: FridaySummary; title: string }) {
  return (
    <>
      <p>
        전체 {data.counts.validation_count}주 중 두 모델을 함께 채점한 표본은{" "}
        {data.counts.scored_count}주입니다.
      </p>
      <div className="official-events-table-wrap">
        <table
          className="official-events-table"
          aria-label={title + " 모델 점수"}
        >
          <thead>
            <tr>
              <th scope="col">모델</th>
              <th scope="col">브라이어 점수</th>
              <th scope="col">정확도</th>
            </tr>
          </thead>
          <tbody>
            {(
              [
                ["학습 상승률 기준 모델", data.baseline],
                ["가까운 3주 이웃 모델", data.knn],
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
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {data.counts.scored_count === 0 && (
        <p>
          공통으로 채점할 수 있는 주가 없어 점수가 없습니다. 0점이라는 뜻은
          아닙니다.
        </p>
      )}
      <details>
        <summary>{title} 표본 상태와 보류 사유</summary>
        <dl className="strategy-metrics">
          {(Object.keys(countLabels) as (keyof typeof countLabels)[]).map(
            (k) => (
              <div key={k}>
                <dt>{countLabels[k]}</dt>
                <dd>{data.counts[k]}주</dd>
              </div>
            ),
          )}
        </dl>
        <p>모델별 예측 보류는 같은 주에 겹칠 수 있습니다.</p>
        {Object.keys(data.reason_counts).length > 0 && (
          <ul aria-label={title + " 평가 시각까지 확인된 사유"}>
            {(Object.keys(reasonLabels) as (keyof typeof reasonLabels)[]).map(
              (k) =>
                data.reason_counts[k] === undefined ? null : (
                  <li key={k}>
                    {reasonLabels[k]}: {data.reason_counts[k]}주
                  </li>
                ),
            )}
          </ul>
        )}
      </details>
    </>
  );
}

function Utc({ value }: { value: string }) {
  return (
    <time dateTime={value}>{value.replace("T", " ").replace("Z", " UTC")}</time>
  );
}

type ReportKind = "demo" | "approved";

function OwnerReport({ kind }: { kind: ReportKind }) {
  const [manualRead, setManualRead] = useState(false);
  const query = useQuery({
    queryKey: [
      "authorized",
      "friday-research-report",
      kind === "demo" ? "friday-demo-v1" : "approved-registry",
    ],
    queryFn: async ({ signal }) =>
      kind === "approved"
        ? readApprovedFridayReport(signal)
        : { data: await readFridayReport(signal), reportId: null },
    staleTime: 0,
    gcTime: 0,
    refetchOnMount: "always",
    refetchOnWindowFocus: "always",
    refetchInterval: 10_000,
    retry: false,
  });
  async function readAgain() {
    setManualRead(true);
    try {
      await query.refetch();
    } finally {
      setManualRead(false);
    }
  }
  if (
    manualRead ||
    query.isPending ||
    (!query.isFetchedAfterMount && query.isFetching)
  )
    return (
      <p className="panel" role="status">
        보고서를 불러오는 중입니다.
      </p>
    );
  if (query.isError || !query.isFetchedAfterMount || !query.data) {
    const failure =
      query.error instanceof FridayReportError
        ? query.error.kind
        : "unavailable";
    return (
      <div className="panel" role="alert">
        <p>
          {failure === "not-configured"
            ? "서버에 승인된 합성 보고서가 설정되어 있지 않습니다."
            : failure === "session"
              ? "세션을 확인할 수 없습니다. 다시 로그인해 주세요."
              : failure === "owner"
                ? "이 보고서는 소유자 계정으로만 볼 수 있습니다."
                : kind === "approved"
                  ? "승인된 합성 보고서를 확인할 수 없습니다. 잠시 후 다시 조회해 주세요."
                  : "보고서를 불러올 수 없습니다. 연결 후 다시 조회해 주세요."}
        </p>
        <button type="button" onClick={() => void readAgain()}>
          다시 조회
        </button>
      </div>
    );
  }
  const { data: report, reportId } = query.data;
  return (
    <>
      <section className="panel" aria-label="보고서 기준">
        <h2>보고서 기준</h2>
        <dl className="strategy-metrics">
          {reportId !== null && (
            <div>
              <dt>승인 보고서 ID</dt>
              <dd>{reportId}</dd>
            </div>
          )}
          <div>
            <dt>합성 시계열</dt>
            <dd>{report.series_id}</dd>
          </div>
          <div>
            <dt>연구 대상</dt>
            <dd>{targetLabels[report.target]}</dd>
          </div>
          <div>
            <dt>평가 기준 시각</dt>
            <dd>
              <Utc value={report.score_at} />
            </dd>
          </div>
          <div>
            <dt>최종 검증용 보류 기간 시작</dt>
            <dd>
              <Utc value={report.holdout_start} />
            </dd>
          </div>
        </dl>
        <button type="button" onClick={() => void readAgain()}>
          보고서 다시 조회
        </button>
      </section>
      <section className="panel" aria-labelledby="friday-pooled">
        <h2 id="friday-pooled">전체 검증 결과</h2>
        <p>
          두 모델 모두 예측했고 평가 시각까지 결과가 확인된 주만 비교합니다.
          브라이어 점수는 0에, 정확도는 1에 가까울수록 좋습니다.
        </p>
        <Summary title="전체" data={report.pooled} />
      </section>
      <section className="panel" aria-labelledby="friday-folds">
        <h2 id="friday-folds">검증 구간별 결과 ({report.folds.length}개)</h2>
        {report.folds.map((fold, i) => (
          <details key={fold.fit_at}>
            <summary>
              구간 {i + 1}: 채점 {fold.counts.scored_count} /{" "}
              {fold.counts.validation_count}주
            </summary>
            <p>
              학습 마감 <Utc value={fold.fit_at} /> · 검증 종료(미포함){" "}
              <Utc value={fold.validation_end} />
            </p>
            <Summary title={"구간 " + (i + 1)} data={fold} />
          </details>
        ))}
      </section>
    </>
  );
}

function PrivateReports() {
  const [kind, setKind] = useState<ReportKind>("demo");
  return (
    <>
      <section className="panel" aria-labelledby="friday-research-source">
        <h2 id="friday-research-source">보고서 선택</h2>
        <div className="segment-tabs" role="group" aria-label="보고서 종류">
          <button
            type="button"
            aria-pressed={kind === "demo"}
            onClick={() => setKind("demo")}
          >
            고정 합성 예시
          </button>
          <button
            type="button"
            aria-pressed={kind === "approved"}
            onClick={() => setKind("approved")}
          >
            승인된 합성 보고서
          </button>
        </div>
        <p>
          {kind === "demo"
            ? "화면을 설명하기 위해 미리 정한 예시입니다. 직접 승인한 연구 결과와는 별개입니다."
            : "서버에서 지정한 승인 보고서 한 건만 조회합니다. 조회할 수 없을 때 고정 예시로 대체하지 않습니다."}
        </p>
      </section>
      <OwnerReport key={kind} kind={kind} />
    </>
  );
}

export default function FridayResearchPage() {
  const session = useAuthorizedSession();
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">RESEARCH_EOD · 합성 연구</p>
          <h1>금요일 종가 연구 보고서</h1>
          <p>
            합성 데이터로 계산한 연구 결과입니다. 실제 투자 성과가 아니며, 이
            화면에서는 주문할 수 없습니다.
          </p>
        </div>
      </div>
      {session.isPending ? (
        <p className="panel" role="status">
          세션을 확인하는 중입니다.
        </p>
      ) : session.data === true && !session.isError ? (
        <PrivateReports />
      ) : (
        <p className="panel" role="status">
          소유자 계정으로 로그인하면 연구 보고서를 볼 수 있습니다.
        </p>
      )}
    </div>
  );
}
