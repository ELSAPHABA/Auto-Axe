import { useState } from "react";
import {
  newId,
  strategyRequest,
  type MarketCaptureReceipt,
  type CommittedCheck,
  type CommittedSequence,
} from "./strategy-api";
import { PathAudit, validPaths } from "./strategy-paths";

export function MarketCapture({
  runId,
  stopped,
  disabled,
}: {
  runId: string;
  stopped: boolean;
  disabled: boolean;
}) {
  const [id, setId] = useState("");
  const [receipt, setReceipt] = useState<MarketCaptureReceipt | null>(null);
  const [check, setCheck] = useState<CommittedCheck | null>(null);
  const [sequence, setSequence] = useState<CommittedSequence | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const path = "/dry-runs/" + encodeURIComponent(runId) + "/market-captures/";
  const valid = /^[A-Za-z0-9_.:-]{1,128}$/.test(id);
  const automatic = id.startsWith("seq-refresh:");
  const blocked = disabled || busy;
  function edit(value: string) {
    setId(value);
    setReceipt(null);
    setCheck(null);
    setSequence(null);
    setError("");
  }
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    setReceipt(null);
    setCheck(null);
    setSequence(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "요청 실패");
    } finally {
      setBusy(false);
    }
  }
  async function read(requestId: string, method = "GET", refresh = false) {
    const r = await strategyRequest<MarketCaptureReceipt>(
      path +
        encodeURIComponent(requestId) +
        (method === "POST" ? "?refresh=" + refresh : ""),
      method,
    );
    if (
      r.run_id !== runId ||
      r.request_id !== requestId ||
      (method === "POST" && r.refresh_requested !== refresh) ||
      (r.manifest && r.manifest.execution_allowed !== false)
    )
      throw Error("스냅샷 응답 불일치");
    return r;
  }
  function submit(refresh: boolean) {
    if (
      refresh &&
      !window.confirm(
        "승인된 기존 폴링 Worker에 갱신을 요청할 수 있습니다. 공급자 권한 및 수집 주기는 그대로 유지됩니다. 요청합니까?",
      )
    )
      return;
    const requestId = id || newId("capture");
    setId(requestId);
    void act(async () => setReceipt(await read(requestId, "POST", refresh)));
  }
  async function verify() {
    const r = await read(id);
    if (r.status !== "captured" || !r.manifest?.complete)
      throw Error("완료된 스냅샷이 필요합니다.");
    const c = await strategyRequest<CommittedCheck>(
      path + encodeURIComponent(id) + "/check",
    );
    if (
      c.run_id !== runId ||
      c.request_id !== id ||
      c.mode !== "historical_committed_check" ||
      c.execution_allowed !== false ||
      c.snapshot_hash !== r.manifest.snapshot_hash
    )
      throw Error("조건 검증 응답 불일치");
    setReceipt(r);
    setCheck(c);
  }
  async function readSequence(
    requestId: string,
    method = "GET",
    autoRefresh = false,
  ) {
    const r = await read(requestId);
    if (r.status !== "captured" || !r.manifest)
      throw Error("확정된 스냅샷이 필요합니다.");
    const result = await strategyRequest<CommittedSequence>(
      path +
        encodeURIComponent(requestId) +
        "/sequence" +
        (method === "POST" ? "?auto_refresh=" + autoRefresh : ""),
      method,
    );
    if (
      result.run_id !== runId ||
      result.request_id !== requestId ||
      result.mode !== "committed_condition_sequence" ||
      result.execution_allowed !== false ||
      result.snapshot_hash !== r.manifest.snapshot_hash ||
      result.approval_hash !== r.manifest.approval_hash ||
      Object.values(result.nodes).some((n) => n.value != null) ||
      !validPaths(result.paths, result.nodes, result.approval_hash) ||
      (method === "POST" && result.auto_refresh_requested !== autoRefresh)
    )
      throw Error("상태형 평가 응답 불일치");
    setReceipt(r);
    setSequence(result);
  }
  function appendSequence(autoRefresh: boolean) {
    if (
      autoRefresh &&
      !window.confirm(
        "최신 스냅샷에서 새 지표 조건이 달성되면 승인된 기존 폴링 Worker에 나머지 지표의 1회 갱신을 요청합니다. 실제 주문은 실행되지 않습니다. 계속합니까?",
      )
    )
      return;
    void act(() => readSequence(id, "POST", autoRefresh));
  }
  return (
    <details className="strategy-stack">
      <summary>시장 스냅샷 및 갱신 요청</summary>
      <p>
        스냅샷은 시장 원장의 참조를 보존합니다. 갱신은 별도 운영 설정과 기존
        공급자 권한이 필요합니다. 실제 평가·주문 실행과 분리됩니다.
      </p>
      <label>
        스냅샷 요청 ID
        <input
          value={id}
          maxLength={128}
          disabled={blocked}
          onChange={(e) => edit(e.target.value)}
        />
      </label>
      <div className="strategy-toolbar">
        <button disabled={blocked} onClick={() => edit(newId("capture"))}>
          새 스냅샷 ID
        </button>
        <button
          disabled={
            blocked ||
            stopped ||
            automatic ||
            (!!id && !valid) ||
            receipt?.refresh_requested === true
          }
          onClick={() => submit(false)}
        >
          읽기 전용 스냅샷
        </button>
        <button
          disabled={
            blocked ||
            stopped ||
            automatic ||
            (!!id && !valid) ||
            receipt?.refresh_requested === false
          }
          onClick={() => submit(true)}
        >
          승인된 갱신 요청
        </button>
        <button
          disabled={blocked || !valid}
          onClick={() => void act(async () => setReceipt(await read(id)))}
        >
          스냅샷 상태 조회
        </button>
        <button
          disabled={blocked || !valid || !receipt?.manifest?.complete}
          onClick={() => void act(verify)}
        >
          과거 조건 검증
        </button>
      </div>
      <div className="strategy-toolbar">
        <button
          disabled={
            blocked ||
            stopped ||
            automatic ||
            !valid ||
            !receipt?.manifest ||
            sequence?.auto_refresh_requested === true
          }
          onClick={() => appendSequence(false)}
        >
          상태형 조건 평가 추가
        </button>
        <button
          disabled={
            blocked ||
            stopped ||
            automatic ||
            !valid ||
            !receipt?.manifest ||
            sequence?.auto_refresh_requested === false
          }
          onClick={() => appendSequence(true)}
        >
          조건 달성 시 1회 자동 갱신
        </button>
        <button
          disabled={blocked || !valid}
          onClick={() => void act(() => readSequence(id))}
        >
          상태형 평가 및 갱신 조회
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {receipt && (
        <>
          <p>
            스냅샷: {receipt.status} ·{" "}
            {receipt.refresh_requested ? "갱신 요청" : "읽기 전용"} ·{" "}
            {receipt.reason ?? "—"}
          </p>
          <small>
            기한 {receipt.deadline_at} · 고정 평가 #{receipt.evaluation_seq} ·
            주기 {receipt.reset_epoch}
          </small>
          {receipt.dispatches.map((d) => (
            <p key={d.series_id}>
              {d.series_id} · {d.source_id} · {d.decision} · Job{" "}
              {d.job_id ?? "—"}
            </p>
          ))}
          {receipt.manifest && (
            <>
              <p>
                {receipt.manifest.complete ? "입력 준비 완료" : "입력 불완전"} ·{" "}
                {receipt.manifest.as_of} · 실행 불허
              </p>
              <small>스냅샷 해시 {receipt.manifest.snapshot_hash}</small>
              {receipt.manifest.points.map((p) => (
                <p key={p.series_id}>
                  {p.series_id} · {p.status} · {p.reason} · 관측{" "}
                  {p.observation_id ?? "—"} / rev {p.revision ?? "—"}
                </p>
              ))}
              {receipt.manifest.unsupported.map((p) => (
                <p key={p}>미지원: {p}</p>
              ))}
            </>
          )}
        </>
      )}
      {check && (
        <>
          <p>
            과거 조건 검증 · {check.as_of} ·{" "}
            {check.source_quality_ok ? "입력 유효" : "입력 불완전"} · 실행 불허
          </p>
          {Object.entries(check.nodes).map(([node, result]) => (
            <p key={node}>
              {node}: {result.raw} / {result.effective} · {result.reason}
            </p>
          ))}
        </>
      )}
      {sequence && (
        <>
          <p>
            상태형 조건 평가 #{sequence.ordinal} · 주기 {sequence.reset_epoch} ·{" "}
            {sequence.as_of} · 실행 불허
          </p>
          <small>결과 해시 {sequence.result_hash}</small>
          <p>
            {sequence.source_quality_ok ? "입력 유효" : "입력 불완전"} ·{" "}
            {sequence.auto_refresh_requested
              ? "자동 갱신 선택"
              : "자동 갱신 미선택"}
          </p>
          {Object.entries(sequence.nodes).map(([node, result]) => (
            <p key={node}>
              {node}: {result.raw} / {result.effective} · hit {result.hits} ·{" "}
              {result.reason}
              {result.selected_port ? " · 선택 " + result.selected_port : ""}
            </p>
          ))}
          <PathAudit paths={sequence.paths} />
          {sequence.generation ? (
            <>
              <p>
                갱신 generation: {sequence.generation.status} ·{" "}
                {sequence.generation.reason ?? "—"}
              </p>
              <small>
                조건 {sequence.generation.trigger_nodes.join(", ")} · 대상{" "}
                {sequence.generation.target_series.join(", ")}
              </small>
              <button
                disabled={blocked}
                onClick={() => edit(sequence.generation!.followup_request_id)}
              >
                후속 스냅샷 ID 선택
              </button>
            </>
          ) : (
            <small>생성된 갱신 generation 없음</small>
          )}
        </>
      )}
      <small>
        상태 조회는 수동입니다. 상태형 평가는 확정 스냅샷을 순서대로 최대 32개
        재생하며, 명시적으로 선택한 경우에만 1회 후속 갱신을 요청합니다. 과거
        조건 결과는 현재 시장 신호가 아닙니다.
      </small>
    </details>
  );
}
