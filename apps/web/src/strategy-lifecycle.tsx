import { useLayoutEffect, useRef, useState } from "react";
import {
  strategyRequest,
  StrategyError,
  type ReferenceView,
  type ReservationPage,
  type Reservation,
} from "./strategy-api";
import { VersionCompare } from "./strategy-version-compare";

const enc = encodeURIComponent;
const message = (e: unknown) => (e instanceof Error ? e.message : "요청 실패");

const referenceUnavailable =
  "참조 또는 보관 상태를 처리하지 못했습니다. 권한과 연결을 확인하고 다시 조회하세요.";

function validVersions(value: unknown): value is ReferenceView["versions"] {
  return (
    Array.isArray(value) &&
    value.length <= 100 &&
    value.every(
      (v) =>
        v &&
        typeof v === "object" &&
        Number.isSafeInteger(v.version) &&
        v.version > 0 &&
        typeof v.latest === "boolean" &&
        typeof v.archived === "boolean" &&
        typeof v.blocked === "boolean" &&
        typeof v.approval_hash === "string" &&
        /^[0-9a-f]{64}$/.test(v.approval_hash),
    ) &&
    new Set(value.map((v) => v.version)).size === value.length
  );
}

export function retirementStatus(
  view: unknown,
  version: number,
  approvalHash: string,
) {
  if (
    !view ||
    typeof view !== "object" ||
    !Object.hasOwn(view, "retirement_blocked") ||
    !("retirement_blocked" in view) ||
    typeof view.retirement_blocked !== "boolean" ||
    !("versions" in view) ||
    !validVersions(view.versions)
  )
    return "unknown";
  const latest = view.versions.find((row) => row.latest);
  if (
    !latest ||
    view.versions.some(
      (row) => row !== latest && (row.latest || row.version > latest.version),
    )
  )
    return "unknown";
  if (latest.version !== version || latest.approval_hash !== approvalHash)
    return "stale";
  if (latest.archived) return "retired";
  // Old pinned versions can be outside this bounded view.
  return view.retirement_blocked ? "locked" : "clear";
}

const retirementMessage: Record<ReturnType<typeof retirementStatus>, string> = {
  unknown:
    "참조 및 버전을 조회한 후 전체 Workflow의 보관 가능 여부를 확인할 수 있습니다.",
  stale:
    "선택한 저장 버전과 최신 버전이 다릅니다. 미저장 편집을 정리한 뒤 최신 Workflow를 선택하세요.",
  retired: "이 Workflow는 이미 보관되었습니다.",
  locked:
    "보관 잠금 · 해제되지 않은 실행 예약, 다른 Workflow 또는 열린 등록 초안에서 참조 중입니다. 참조 목록과 실행 예약 대사를 확인하세요.",
  clear:
    "보관 잠금 없음 · 최종 권한과 버전 및 참조 상태는 서버가 다시 확인합니다.",
};

function validReservationId(id: unknown): id is string {
  return (
    typeof id === "string" &&
    id.length > 0 &&
    id.length <= 128 &&
    !/[^A-Za-z0-9_.:-]/.test(id)
  );
}

function validBlockerPage(
  page: ReservationPage,
  workflowId: string,
  after: string,
) {
  if (!page || !Array.isArray(page.data) || page.data.length > 20) return false;
  const runs = new Set<string>();
  for (const row of page.data) {
    if (
      !row ||
      !validReservationId(row.run_id) ||
      row.run_id === after ||
      runs.has(row.run_id) ||
      row.workflow_id !== workflowId ||
      !Number.isSafeInteger(row.workflow_version) ||
      row.workflow_version < 1 ||
      (row.status !== "reserved" && row.status !== "imported") ||
      row.released_at !== null
    )
      return false;
    runs.add(row.run_id);
  }
  return (
    page.next_cursor === null ||
    (validReservationId(page.next_cursor) &&
      page.next_cursor === page.data.at(-1)?.run_id)
  );
}

function BlockingReservations({ workflowId }: { workflowId: string }) {
  const [page, setPage] = useState<
    ReservationPage | "pending" | "error" | null
  >(null);
  const active = useRef<object | null>(null);
  useLayoutEffect(
    () => () => {
      active.current = null;
    },
    [],
  );

  async function read(after = "") {
    if (active.current) return;
    const request = {};
    active.current = request;
    setPage("pending");
    const query = new URLSearchParams({ blocking_workflow_id: workflowId });
    if (after) query.set("after", after);
    try {
      const next = await strategyRequest<ReservationPage>(
        "/run-reservations?" + query,
      );
      if (active.current !== request) return;
      setPage(validBlockerPage(next, workflowId, after) ? next : "error");
    } catch {
      if (active.current === request) setPage("error");
    } finally {
      if (active.current === request) active.current = null;
    }
  }

  return (
    <section className="strategy-stack" aria-label="저장본 실행 예약 차단 근거">
      <small>
        조회 시점에 이 Workflow의 모든 버전에 직접 연결된 내 미해제 실행 예약만
        표시합니다. 다른 참조 원인은 별도로 확인하세요.
      </small>
      <button
        aria-expanded={page !== null}
        onClick={() => {
          if (page === null) void read();
          else {
            active.current = null;
            setPage(null);
          }
        }}
      >
        {page === null ? "내 미해제 실행 예약 조회" : "예약 차단 근거 닫기"}
      </button>
      {page === "pending" && (
        <small role="status">미해제 실행 예약 조회 중</small>
      )}
      {page === "error" && (
        <p role="alert">
          내 미해제 실행 예약을 조회할 수 없습니다. 권한과 연결을 확인하고 다시
          시도하세요.
        </p>
      )}
      {page && typeof page === "object" && (
        <>
          {page.data.length ? (
            <ul aria-label="내 미해제 실행 예약">
              {page.data.map((row) => (
                <li key={row.run_id}>
                  <code>{row.run_id}</code> · <code>{row.workflow_id}</code> v
                  {row.workflow_version} · {row.status}
                </li>
              ))}
            </ul>
          ) : (
            <small>
              이 페이지에 표시할 내 미해제 실행 예약이 없습니다. 이 결과만으로
              보관 잠금이 해제되지는 않습니다.
            </small>
          )}
          {page.next_cursor && (
            <button onClick={() => void read(page.next_cursor!)}>
              다음 미해제 예약 페이지
            </button>
          )}
        </>
      )}
    </section>
  );
}

export function WorkflowReferences({
  workflowId,
  version,
  approvalHash,
  disabled,
  onRetired,
  onRetirementPending,
}: {
  workflowId: string;
  version: number;
  approvalHash: string;
  disabled: boolean;
  onRetired: () => void;
  onRetirementPending: (pending: boolean) => void;
}) {
  const [view, setView] = useState<ReferenceView | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const mounted = useRef(false);
  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const path = "/workflows/" + enc(workflowId);
  async function refresh() {
    setView(null);
    const next = await strategyRequest<ReferenceView>(path + "/references");
    if (
      !next ||
      !validVersions(next.versions) ||
      !Array.isArray(next.incoming) ||
      !Array.isArray(next.outgoing) ||
      (next.draft_incoming !== undefined && !Array.isArray(next.draft_incoming))
    )
      throw Error("invalid references");
    if (mounted.current) setView(next);
  }
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch {
      if (mounted.current) {
        setView(null);
        setError(referenceUnavailable);
      }
    } finally {
      if (mounted.current) setBusy(false);
    }
  }
  const blocked = disabled || busy;
  const status = retirementStatus(view, version, approvalHash);
  const canRetire = !blocked && status === "clear";
  function retire() {
    if (
      !canRetire ||
      !window.confirm(
        "Workflow를 보관 처리하시겠습니까? 보관에 성공하면 현재 미저장 편집이 닫힙니다.",
      )
    )
      return;
    void act(async () => {
      onRetirementPending(true);
      try {
        try {
          const response = await strategyRequest<unknown>(
            path + "?expected_version=" + version,
            "DELETE",
          );
          if (response !== undefined)
            throw Error("invalid retirement response");
        } catch (e) {
          if (!mounted.current) return;
          if (!(e instanceof StrategyError) || e.status !== 409) throw e;
          try {
            await refresh();
          } catch {
            if (mounted.current)
              setError(
                "보관하지 못했습니다. 서버 상태를 다시 조회할 수 없습니다.",
              );
            return;
          }
          if (mounted.current)
            setError(
              "보관하지 못했습니다. 다시 조회한 버전과 참조 상태를 확인하세요.",
            );
          return;
        }
        // A completed request for the previous editor must not reset the new one.
        if (mounted.current) onRetired();
      } finally {
        onRetirementPending(false);
      }
    });
  }
  return (
    <section className="strategy-stack" aria-label="Workflow 참조 및 버전">
      <h3>Workflow 참조 및 버전</h3>
      <button disabled={blocked} onClick={() => void act(refresh)}>
        참조 및 버전 조회
      </button>
      {error && <p role="alert">{error}</p>}
      <section className="strategy-stack" aria-label="Workflow 보관">
        <h4>전체 Workflow 보관</h4>
        <small role="status">
          {busy
            ? "보관 및 참조 상태를 처리 중입니다."
            : retirementMessage[status]}
        </small>
        <button disabled={!canRetire} onClick={retire}>
          보관
        </button>
        {status === "locked" && !blocked && validReservationId(workflowId) && (
          <BlockingReservations
            key={JSON.stringify([workflowId, version, approvalHash])}
            workflowId={workflowId}
          />
        )}
      </section>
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
