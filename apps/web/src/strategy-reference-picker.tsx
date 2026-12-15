import { useState } from "react";
import {
  strategyRequest,
  type GraphRecord,
  type GroupRecord,
  type GraphPage,
  type GroupPage,
} from "./strategy-api";

type Pin = { id: string; version: number; checksum: string; name: string };
const validId = (id: string) => /^[A-Za-z0-9_.:-]{1,128}$/.test(id);
const validPin = (pin: Pin) =>
  validId(pin.id) &&
  Number.isSafeInteger(pin.version) &&
  pin.version >= 1 &&
  /^[0-9a-f]{64}$/.test(pin.checksum) &&
  typeof pin.name === "string";
const groupPin = (record: GroupRecord): Pin => ({
  id: record.data.group_id,
  version: record.data.version,
  checksum: record.checksum,
  name: record.data.name,
});
const workflowPin = (record: GraphRecord): Pin => ({
  id: record.data.workflow_id,
  version: record.data.workflow_version,
  checksum: record.approval_hash,
  name: record.data.name,
});

/** Read-only owner-scoped registry lookup; never changes a pin without explicit selection. */
export function ReferencePicker({
  kind,
  label,
  currentId,
  currentVersion,
  excludeId,
  onPick,
}: {
  kind: "group" | "workflow";
  label: string;
  currentId: unknown;
  currentVersion: unknown;
  excludeId?: string;
  onPick: (pin: Pin) => void;
}) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Pin[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [searched, setSearched] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const path = kind === "group" ? "/groups" : "/workflows";
  async function request(after = "") {
    const search = after ? searched : query;
    setBusy(true);
    setError("");
    if (!after) {
      setItems([]);
      setCursor(null);
    }
    try {
      const url = path + "?" + new URLSearchParams({ search, after });
      const page =
        kind === "group"
          ? await strategyRequest<GroupPage>(url)
          : await strategyRequest<GraphPage>(url);
      const pins = page.data.map((record) =>
        kind === "group"
          ? groupPin(record as GroupRecord)
          : workflowPin(record as GraphRecord),
      );
      if (pins.some((p) => !validPin(p))) throw Error("잘못된 참조 응답");
      setItems((old) => [
        ...(after ? old : []),
        ...pins.filter((p) => p.id !== excludeId),
      ]);
      setCursor(page.next_cursor);
      setSearched(search);
    } catch {
      setItems([]);
      setCursor(null);
      setError("저장된 참조 목록을 조회할 수 없습니다.");
    } finally {
      setBusy(false);
    }
  }
  const exact =
    typeof currentId === "string" &&
    validId(currentId) &&
    currentId !== excludeId &&
    typeof currentVersion === "number" &&
    Number.isSafeInteger(currentVersion) &&
    currentVersion >= 1;
  async function lookup() {
    if (!exact) return;
    const id = currentId as string,
      version = currentVersion as number;
    setBusy(true);
    setError("");
    setItems([]);
    setCursor(null);
    try {
      const url = path + "/" + encodeURIComponent(id) + "?version=" + version;
      const pin =
        kind === "group"
          ? groupPin(await strategyRequest<GroupRecord>(url))
          : workflowPin(await strategyRequest<GraphRecord>(url));
      if (!validPin(pin) || pin.id !== id || pin.version !== version)
        throw Error("고정 참조 불일치");
      setItems([pin]);
    } catch {
      setError("요청한 고정 버전을 확인할 수 없습니다.");
    } finally {
      setBusy(false);
    }
  }
  return (
    <details>
      <summary>{label} 선택</summary>
      <label>
        {label} 검색
        <input
          value={query}
          disabled={busy}
          onChange={(e) => setQuery(e.target.value)}
        />
      </label>
      <div className="strategy-toolbar">
        <button disabled={busy} onClick={() => void request()}>
          {label} 목록 조회
        </button>
        <button disabled={busy || !exact} onClick={() => void lookup()}>
          {label} 고정 버전 조회
        </button>
      </div>
      {error && <small role="alert">{error}</small>}
      {items.map((pin) => (
        <button
          key={pin.id + ":" + pin.version}
          disabled={busy}
          onClick={() => onPick(pin)}
        >
          {pin.name} v{pin.version} ({pin.id}) 선택
        </button>
      ))}
      {cursor && (
        <button disabled={busy} onClick={() => void request(cursor)}>
          {label} 더 보기
        </button>
      )}
      {kind === "group" && (
        <small>
          그룹 정책 체크섬은 선택한 그룹 버전의 검증된 평가 정책에서 별도로
          입력해야 합니다.
        </small>
      )}
    </details>
  );
}
