import { useEffect, useState } from "react";
import {
  strategyRequest,
  type ReferenceView,
  type ReservationPage,
  type Reservation,
} from "./strategy-api";
import { VersionCompare } from "./strategy-version-compare";

const enc = encodeURIComponent;
const message = (e: unknown) => (e instanceof Error ? e.message : "요청 실패");

export function WorkflowReferences({
  workflowId,
  version,
  disabled,
  onChange,
}: {
  workflowId: string;
  version: number;
  disabled: boolean;
  onChange: () => void;
}) {
  const [view, setView] = useState<ReferenceView | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setView(null);
    setError("");
  }, [workflowId, version]);
  const path = "/workflows/" + enc(workflowId);
  async function refresh() {
    setView(null);
    setView(await strategyRequest<ReferenceView>(path + "/references"));
  }
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setView(null);
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  const blocked = disabled || busy;
  return (
    <section className="strategy-stack" aria-label="Workflow 참조 및 버전">
      <h3>Workflow 참조 및 버전</h3>
      <button disabled={blocked} onClick={() => void act(refresh)}>
        참조 및 버전 조회
      </button>
      {error && <p role="alert">{error}</p>}
      {view && (
        <>
          <p>
            원본 정의·실행 기록은 보존됩니다. 최신 및 사용 중인 버전은 보관할 수
            없습니다.
          </p>
          {view.truncated && (
            <p>
              조회 상한 초과: 일부 참조만 표시됩니다. 서버는 전체 참조를
              검증합니다.
            </p>
          )}
          {view.versions.map((v) => (
            <div className="strategy-toolbar" key={v.version}>
              <span>
                v{v.version} ·{" "}
                {v.archived ? "ARCHIVED" : v.latest ? "LATEST" : "RETAINED"} ·{" "}
                {v.blocked ? "참조 잠금" : "참조 잠금 없음"}
              </span>
              <small title={v.approval_hash}>
                {v.approval_hash.slice(0, 12)}
              </small>
              <button
                disabled={blocked || v.latest || v.archived || v.blocked}
                onClick={() =>
                  void act(async () => {
                    if (
                      !window.confirm(
                        "v" +
                          v.version +
                          "의 신규 실행·참조를 영구 중단합니까? 기존 기록은 보존됩니다.",
                      )
                    )
                      return;
                    await strategyRequest(
                      path + "/versions/" + v.version,
                      "DELETE",
                    );
                    onChange();
                    await refresh();
                  })
                }
              >
                v{v.version} 보관
              </button>
            </div>
          ))}
          {!blocked && (
            <VersionCompare workflowId={workflowId} versions={view.versions} />
          )}
          <h4>이 Workflow를 사용하는 Workflow</h4>
          {view.incoming.length === 0 && <small>표시할 참조 없음</small>}
          {view.incoming.map((r, i) => (
            <p key={i}>
              {r.workflow_name} ({r.workflow_id}) v{r.workflow_version} ·{" "}
              {r.node_id} → v{r.target_version} ·{" "}
              {r.active_pin ? "참조 잠금" : "보관된 기록"}
            </p>
          ))}
          <h4>등록 초안 참조</h4>
          {(view.draft_incoming ?? []).map((r) => (
            <p
              key={
                r.draft_id +
                ":" +
                r.revision +
                ":" +
                r.node_id +
                ":" +
                r.target_version
              }
            >
              {r.workflow_name} · {r.draft_id} r{r.revision} ·{" "}
              {r.node_id ?? "기준 버전"} → v{r.target_version} · 참조 잠금
            </p>
          ))}
          <h4>사용 중인 Workflow 및 그룹</h4>
          {view.outgoing.length === 0 && <small>표시할 참조 없음</small>}
          {view.outgoing.map((r, i) => (
            <p key={i}>
              v{r.workflow_version} · {r.node_id} → {r.kind} {r.target_id} v
              {r.target_version} · {r.active_pin ? "참조 잠금" : "보관된 기록"}
            </p>
          ))}
        </>
      )}
    </section>
  );
}

export function RunReservations({
  disabled,
  onChange,
}: {
  disabled: boolean;
  onChange: () => void;
}) {
  const [data, setData] = useState<ReservationPage | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function refresh(after = "") {
    setData(null);
    setData(
      await strategyRequest<ReservationPage>(
        "/run-reservations?" + new URLSearchParams({ after }),
      ),
    );
  }
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setData(null);
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  const blocked = disabled || busy;
  function mutate(r: Reservation, action: "recover" | "release") {
    return act(async () => {
      if (
        !window.confirm(
          action === "recover"
            ? "고정된 예약을 복구합니까?"
            : "중단된 실행 또는 미가져오기 예약의 참조를 영구 해제합니까? 실행 기록은 보존됩니다.",
        )
      )
        return;
      await strategyRequest<Reservation>(
        "/run-reservations/" + enc(r.run_id) + "/" + action,
        "POST",
      );
      onChange();
      await refresh();
    });
  }
  return (
    <section className="panel strategy-stack">
      <h2>실행 예약 대사</h2>
      <p>
        복구는 기존 해시와 동일한 예약만 재개합니다. 해제는 모드 DB에 실행이
        없는 미완료 예약 또는 Stop이 확인된 실행에 한합니다.
      </p>
      <button disabled={blocked} onClick={() => void act(() => refresh())}>
        실행 예약 조회
      </button>
      {error && <p role="alert">{error}</p>}
      {data?.data.map((r) => (
        <div key={r.run_id} className="strategy-toolbar">
          <span>
            {r.run_id} · {r.workflow_id} v{r.workflow_version} · {r.status}
          </span>
          {r.status === "reserved" && (
            <button
              disabled={blocked}
              onClick={() => void mutate(r, "recover")}
            >
              예약 복구
            </button>
          )}
          {(r.status === "reserved" || r.status === "imported") && (
            <button
              disabled={blocked}
              onClick={() => void mutate(r, "release")}
            >
              참조 해제
            </button>
          )}
        </div>
      ))}
      {data?.next_cursor && (
        <button
          disabled={blocked}
          onClick={() => void act(() => refresh(data.next_cursor!))}
        >
          다음 예약 페이지
        </button>
      )}
      {data && data.data.length === 0 && <small>예약 없음</small>}
    </section>
  );
}
