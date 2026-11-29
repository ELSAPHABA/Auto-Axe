import { useEffect, useRef, useState } from "react";
import {
  newId,
  strategyRequest,
  type Graph,
  type DraftRecord,
  type DraftPage,
} from "./strategy-api";

export function ServerDrafts({
  graph,
  baseVersion,
  registered,
  disabled,
  onOpen,
  onRegister,
  onClose,
}: {
  graph: Graph;
  baseVersion: number;
  registered: DraftRecord | null;
  disabled: boolean;
  onOpen: (record: DraftRecord) => void;
  onRegister: (record: DraftRecord) => void;
  onClose: (id: string) => void;
}) {
  const [pendingId, setPendingId] = useState("");
  const [page, setPage] = useState<DraftPage | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  const blocked = disabled || busy;
  const path = "/workflow-drafts";
  const itemPath = (id: string) => path + "/" + encodeURIComponent(id);
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setPage(null);
      setError(e instanceof Error ? e.message : "초안 요청 실패");
    } finally {
      setBusy(false);
    }
  }
  async function refresh(after = "") {
    const p = await strategyRequest<DraftPage>(
      path + "?" + new URLSearchParams({ after, limit: "20" }),
    );
    setPage((old) => ({
      data: after ? [...(old?.data ?? []), ...p.data] : p.data,
      next_cursor: p.next_cursor,
    }));
  }
  function save() {
    const id = registered?.draft_id || pendingId || newId("draft");
    setPendingId(id);
    void act(async () => {
      const expected = registered?.revision ?? 0;
      const r = await strategyRequest<DraftRecord>(itemPath(id), "PUT", {
        expected_revision: expected,
        base_version: baseVersion,
        definition: { ...graph, workflow_version: baseVersion + 1 },
      });
      if (
        r.draft_id !== id ||
        r.revision !== expected + 1 ||
        r.base_version !== baseVersion ||
        r.definition.workflow_id !== graph.workflow_id ||
        r.definition.workflow_version !== baseVersion + 1 ||
        r.status !== "draft" ||
        r.execution_allowed !== false
      )
        throw Error("초안 응답 불일치");
      if (!mounted.current) return;
      onRegister(r);
      setPendingId("");
      await refresh();
    });
  }
  return (
    <section className="strategy-stack" aria-label="서버 초안 및 참조">
      <h3>서버 초안 및 참조</h3>
      <p>
        유효한 편집 초안을 별도 보관합니다. 등록한 참조는 초안을 갱신하거나 닫기
        전까지 삭제를 차단합니다. 브라우저에만 있는 미등록 변경은 보호되지
        않습니다.
      </p>
      {registered && (
        <small>
          등록 초안 {registered.draft_id} · r{registered.revision} · 실행 불허
        </small>
      )}
      <div className="strategy-toolbar">
        <button disabled={blocked} onClick={save}>
          {registered ? "서버 초안 갱신" : "서버 초안 등록"}
        </button>
        <button disabled={blocked} onClick={() => void act(() => refresh())}>
          서버 초안 조회
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {page && (
        <>
          {!page.data.length && <small>등록된 초안 없음</small>}
          {page.data.map((r) => (
            <div className="strategy-toolbar" key={r.draft_id}>
              <span>
                {r.definition.name} · r{r.revision} · 기준 v{r.base_version} ·
                실행 불허
              </span>
              <button
                disabled={blocked || r.status !== "draft"}
                onClick={() =>
                  void act(async () => {
                    const latest = await strategyRequest<DraftRecord>(
                      itemPath(r.draft_id),
                    );
                    if (
                      latest.draft_id !== r.draft_id ||
                      latest.execution_allowed !== false ||
                      latest.status !== "draft"
                    )
                      throw Error("초안 응답 불일치");
                    if (mounted.current) onOpen(latest);
                  })
                }
              >
                초안 열기
              </button>
              <button
                disabled={blocked || r.status !== "draft"}
                onClick={() =>
                  void act(async () => {
                    if (
                      !window.confirm(
                        "서버 초안을 닫고 현재 참조 잠금을 해제합니까? 이전 기록은 보존됩니다.",
                      )
                    )
                      return;
                    await strategyRequest(
                      itemPath(r.draft_id) + "?expected_revision=" + r.revision,
                      "DELETE",
                    );
                    if (pendingId === r.draft_id) setPendingId("");
                    if (!mounted.current) return;
                    onClose(r.draft_id);
                    await refresh();
                  })
                }
              >
                초안 닫기
              </button>
            </div>
          ))}
          {page.next_cursor && (
            <button
              disabled={blocked}
              onClick={() => void act(() => refresh(page.next_cursor!))}
            >
              초안 더 보기
            </button>
          )}
        </>
      )}
    </section>
  );
}
