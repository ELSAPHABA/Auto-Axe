import { useLayoutEffect, useState } from "react";
import { strategyRequest, type GraphRecord } from "./strategy-api";
import {
  validSavedWorkflowPin,
  type SavedWorkflowPin,
} from "./strategy-node-drag";

type Insertion = {
  disabled: boolean;
  onInsert: (pin: SavedWorkflowPin) => void;
  onDrag: (transfer: DataTransfer, pin: SavedWorkflowPin) => boolean;
  onFinishDrag: () => void;
};

export function retainedInsertPins(
  view: unknown,
  workflowId: string,
): SavedWorkflowPin[] | null {
  if (
    !view ||
    typeof view !== "object" ||
    !("versions" in view) ||
    !Array.isArray(view.versions) ||
    view.versions.length > 100
  )
    return null;
  const pins: SavedWorkflowPin[] = [];
  const versions = new Set<number>();
  for (const row of view.versions) {
    if (!row || typeof row.archived !== "boolean") return null;
    const pin = {
      workflow_id: workflowId,
      workflow_version: row.version,
      approval_hash: row.approval_hash,
    };
    if (!validSavedWorkflowPin(pin) || versions.has(pin.workflow_version))
      return null;
    versions.add(pin.workflow_version);
    if (!row.archived) pins.push(pin);
  }
  return pins;
}

function ConfirmedInsert({
  pin,
  disabled,
  onInsert,
  onDrag,
  onFinishDrag,
}: Insertion & { pin: SavedWorkflowPin }) {
  const [status, setStatus] = useState<"pending" | "verified" | "error" | null>(
    null,
  );
  useLayoutEffect(() => onFinishDrag, [onFinishDrag]);
  async function verify() {
    if (disabled || status === "pending") return;
    onFinishDrag();
    setStatus("pending");
    try {
      const { data, approval_hash } = await strategyRequest<GraphRecord>(
        "/workflows/" +
          encodeURIComponent(pin.workflow_id) +
          "?version=" +
          pin.workflow_version,
      );
      if (
        data?.workflow_id !== pin.workflow_id ||
        data.workflow_version !== pin.workflow_version ||
        approval_hash !== pin.approval_hash ||
        data.schema_version !== 2 ||
        data.mode !== "DRY_RUN" ||
        data.fixture_only !== true
      )
        throw Error("stale pin");
      setStatus("verified");
    } catch {
      setStatus("error");
    }
  }
  return (
    <>
      <button
        disabled={disabled || status === "pending"}
        onClick={() => void verify()}
      >
        삽입 버전 확인
      </button>
      {status === "pending" && <small role="status">고정 버전 조회 중</small>}
      {status === "error" && (
        <p role="alert">
          고정 버전을 확인할 수 없습니다. 버전 목록과 조회 권한을 확인하세요.
        </p>
      )}
      {status === "verified" && (
        <>
          <small>확인된 저장 버전 · 참조 승인이나 실행이 아닙니다.</small>
          <code>
            {pin.workflow_id} · v{pin.workflow_version} · {pin.approval_hash}
          </code>
          <div className="strategy-toolbar">
            <span
              className="strategy-drag-source"
              aria-disabled={disabled}
              draggable={!disabled}
              onDragStart={(event) => {
                if (disabled || !onDrag(event.dataTransfer, pin))
                  event.preventDefault();
              }}
              onDragEnd={onFinishDrag}
            >
              저장 Workflow를 캔버스로 끌기
            </span>
            <button
              disabled={disabled}
              onClick={() => {
                onFinishDrag();
                onInsert(pin);
              }}
            >
              고정 WorkflowCondition 추가
            </button>
          </div>
        </>
      )}
    </>
  );
}

function RetainedInsert({
  workflowId,
  ...insertion
}: Insertion & { workflowId: string }) {
  const { disabled, onFinishDrag } = insertion;
  const [versions, setVersions] = useState<SavedWorkflowPin[] | null>(null);
  const [selected, setSelected] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(false);
  async function refresh() {
    if (disabled || pending) return;
    onFinishDrag();
    setSelected("");
    setVersions(null);
    setPending(true);
    setError(false);
    try {
      const view = await strategyRequest<unknown>(
        "/workflows/" + encodeURIComponent(workflowId) + "/references",
      );
      const pins = retainedInsertPins(view, workflowId);
      if (!pins) throw Error("invalid version list");
      setVersions(pins);
    } catch {
      setError(true);
    } finally {
      setPending(false);
    }
  }
  const pin = versions?.find(
    (entry) => String(entry.workflow_version) === selected,
  );
  return (
    <>
      <button disabled={disabled || pending} onClick={() => void refresh()}>
        삽입 후보 버전 조회
      </button>
      {pending && <small role="status">저장 버전 목록 조회 중</small>}
      {error && <p role="alert">삽입할 저장 버전 목록을 조회할 수 없습니다.</p>}
      {versions &&
        (versions.length ? (
          <label>
            삽입할 저장 버전
            <select
              value={selected}
              disabled={disabled}
              onChange={(event) => {
                onFinishDrag();
                setSelected(event.target.value);
              }}
            >
              <option value="">선택</option>
              {versions.map((entry) => (
                <option
                  key={entry.workflow_version}
                  value={entry.workflow_version}
                >
                  v{entry.workflow_version}
                </option>
              ))}
            </select>
          </label>
        ) : (
          <small>조회 범위에 보관되지 않은 버전이 없습니다.</small>
        ))}
      {pin && (
        <ConfirmedInsert key={JSON.stringify(pin)} pin={pin} {...insertion} />
      )}
    </>
  );
}

export function SavedWorkflowInsert({
  items,
  parentId,
  ...insertion
}: Insertion & { items: GraphRecord[]; parentId: string }) {
  const [id, setId] = useState("");
  const occurrences = new Map<string, number>();
  for (const { data } of items) {
    if (data)
      occurrences.set(
        data.workflow_id,
        (occurrences.get(data.workflow_id) ?? 0) + 1,
      );
  }
  const choices = items.filter(
    ({ data, approval_hash }) =>
      data &&
      typeof data.name === "string" &&
      data.workflow_id !== parentId &&
      validSavedWorkflowPin({
        workflow_id: data.workflow_id,
        workflow_version: data.workflow_version,
        approval_hash,
      }) &&
      occurrences.get(data.workflow_id) === 1,
  );
  const selected = choices.find((item) => item.data.workflow_id === id);
  return (
    <section className="strategy-stack" aria-label="저장 Workflow 삽입">
      <h3>저장 Workflow 삽입</h3>
      <small>
        검색 목록에서 저장 Workflow를 선택하고 고정 버전을 확인하세요. 보관된
        버전은 제외되며, 하위 그래프 대신 참조 노드 하나를 추가합니다.
      </small>
      <label>
        삽입할 Workflow
        <select
          value={selected ? id : ""}
          disabled={!choices.length || insertion.disabled}
          onChange={(event) => {
            insertion.onFinishDrag();
            setId(event.target.value);
          }}
        >
          <option value="">선택</option>
          {choices.map(({ data }) => (
            <option key={data.workflow_id} value={data.workflow_id}>
              {data.name} ({data.workflow_id})
            </option>
          ))}
        </select>
      </label>
      {selected && (
        <RetainedInsert
          key={JSON.stringify([
            id,
            selected.data.workflow_version,
            selected.approval_hash,
          ])}
          workflowId={id}
          {...insertion}
        />
      )}
    </section>
  );
}
