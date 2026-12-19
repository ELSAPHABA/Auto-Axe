import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type KeyboardEvent,
} from "react";
import {
  Background,
  Controls,
  Handle,
  MarkerType,
  MiniMap,
  Position,
  ReactFlow,
  useUpdateNodeInternals,
  type Connection,
  type EdgeChange,
  type Node,
  type NodeChange,
  type NodeProps,
  type ReactFlowInstance,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  newId,
  strategyRequest,
  type Evaluation,
  type ClockStatus,
  type EvaluationPage,
  type EvaluationResult,
  type Graph,
  type GraphEdge,
  type GraphNode,
  type GraphPage,
  type GraphRecord,
  type GroupPage,
  type GroupRecord,
  type GroupSnapshot,
  type RunState,
  type RunLiveView,
  type RunSummary,
  type RunDetail,
  type MigratedDraft,
  type DraftRecord,
  type InboxReceipt,
  type StockGroup,
} from "./strategy-api";
import { RunLiveMonitor, RunMonitor } from "./strategy-monitor";
import { RunReservations, WorkflowReferences } from "./strategy-lifecycle";
import { MarketCapture } from "./strategy-capture";
import {
  GroupMarketPreview,
  IntradayGroupMarketPreview,
} from "./strategy-group-market";
import { ServerDrafts } from "./strategy-drafts";
import { WorkflowValidation } from "./strategy-validation";
import {
  canvasBranchLabel,
  canvasEvaluationStamp,
  edgeStatus,
  sameDefinition,
} from "./strategy-paths";
import { NodeSettings } from "./strategy-node-settings";
import {
  checkedOrdinaryHistoryPage,
  createOrdinaryHistoryReads,
} from "./strategy-ordinary-history";
import {
  createOrdinaryStopFence,
  ordinaryRunContext,
} from "./strategy-ordinary-stop";
import { SequenceInputOrder } from "./strategy-sequence-input-order";
import { WorkflowChildPreview } from "./strategy-child-preview";
import {
  appliedWorkflowReference,
  WorkflowReferenceBadge,
  type WorkflowReference,
} from "./strategy-workflow-ref-badge";
import { SavedWorkflowInsert } from "./strategy-saved-insert";
import { canvasShortcutAction } from "./strategy-canvas-shortcuts";
import {
  canDropNodeDrag,
  startNodeDrag,
  takeNodeDrag,
  validSavedWorkflowPin,
  type ActiveNodeDrag,
  type NodeDragPayload,
  type SavedWorkflowPin,
} from "./strategy-node-drag";
import { GroupPolicyEditor, policyIssue } from "./strategy-group-policy";
import {
  clonedGroupName,
  groupIssue,
  moveGroupMember,
  aggregateInput,
  assertAggregateResult,
} from "./strategy-group-editor";
import {
  alignSelection,
  captureSelection,
  clonedWorkflowName,
  draftNodePosition,
  pasteSelection,
  removeSelection,
  replaceConfig,
  type DraftSelection,
} from "./strategy-draft-edit";
import { connectionIssue, workflowPorts } from "./strategy-connections";
import {
  WorkflowPortConnection,
  WorkflowPortDisconnection,
  type PortConnectionOutcome,
  type PortDisconnectionOutcome,
} from "./strategy-port-connection";

function message(error: unknown): string {
  return error instanceof Error ? error.message : "요청 실패";
}

const pretty = (value: unknown) => JSON.stringify(value, null, 2);
const enc = encodeURIComponent;

function initialGroup(): StockGroup {
  return {
    schema_version: 1,
    group_id: newId("group"),
    version: 1,
    name: "새 주식 그룹",
    description: "",
    tags: [],
    weighting_method: "equal",
    members: [
      {
        instrument_id: "fixture:A:equity",
        exchange: "XNYS",
        currency: "USD",
        instrument_type: "equity",
        weight: "1",
      },
    ],
  };
}

export function GroupsPage() {
  const [items, setItems] = useState<GroupRecord[]>([]);
  const [search, setSearch] = useState("");
  const [cursor, setCursor] = useState<string | null>(null);
  const [draft, setDraft] = useState<StockGroup>(initialGroup);
  const [saved, setSaved] = useState<GroupRecord | null>(null);
  const [json, setJson] = useState("");
  const [sample, setSample] = useState("");
  const [benchmarkId, setBenchmarkId] = useState("");
  const [metrics, setMetrics] = useState<GroupSnapshot | null>(null);
  const previewRevision = useRef({ value: 0 });
  const listRevision = useRef({ value: 0 });
  const [listedSearch, setListedSearch] = useState("");
  const [memberSearch, setMemberSearch] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const draftIssue = groupIssue(draft);

  function updateSample(text: string) {
    previewRevision.current.value++;
    setMetrics(null);
    setSample(text);
  }

  async function list(after = "") {
    const revision = ++listRevision.current.value;
    const query = after ? listedSearch : search;
    const page = await strategyRequest<GroupPage>(
      "/groups?" + new URLSearchParams({ search: query, after }),
    );
    if (revision !== listRevision.current.value) return;
    setItems((old) => (after ? [...old, ...page.data] : page.data));
    setCursor(page.next_cursor);
    setListedSearch(query);
  }
  useEffect(() => {
    const listEpoch = listRevision.current;
    const previewEpoch = previewRevision.current;
    const revision = ++listEpoch.value;
    strategyRequest<GroupPage>("/groups")
      .then((page) => {
        if (revision === listRevision.current.value) {
          setItems(page.data);
          setCursor(page.next_cursor);
        }
      })
      .catch((e: unknown) => {
        if (revision === listRevision.current.value) setError(message(e));
      });
    return () => {
      listEpoch.value++;
      previewEpoch.value++;
    };
  }, []);
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  function load(record: GroupRecord) {
    previewRevision.current.value++;
    setSaved(record);
    setDraft(record.data);
    setMemberSearch("");
    setMetrics(null);
    setSample("");
  }
  function fresh() {
    previewRevision.current.value++;
    setSaved(null);
    setDraft(initialGroup());
    setMemberSearch("");
    setMetrics(null);
    setSample("");
  }
  function clone() {
    previewRevision.current.value++;
    setDraft({
      ...draft,
      group_id: newId("group"),
      version: 1,
      name: clonedGroupName(draft.name),
    });
    setSaved(null);
    setMemberSearch("");
    setMetrics(null);
    setSample("");
  }
  function updateMember(
    index: number,
    patch: Partial<StockGroup["members"][number]>,
  ) {
    setDraft({
      ...draft,
      members: draft.members.map((m, i) =>
        i === index ? { ...m, ...patch } : m,
      ),
    });
  }
  function exampleSamples() {
    if (!saved) return;
    previewRevision.current.value++;
    setMetrics(null);
    const asof = "2026-11-27T15:00:00Z",
      baseline = "2026-11-27T14:00:00Z";
    const prior = "2026-11-27T14:59:30Z";
    const policy = {
      as_of: asof,
      reference_at: baseline,
      session_id: "fixture-session",
    };
    const samples = saved.data.members.map((m, i) => ({
      instrument_id: m.instrument_id,
      observation_id: "fixture-p" + i,
      baseline_id: "fixture-b" + i,
      price: ["102", "101", "97", "100", "105"][i % 5],
      baseline: "100",
      source_event_at: asof,
      available_at: asof,
      baseline_at: baseline,
      baseline_available_at: baseline,
      session_id: "fixture-session",
      adjustment: "unadjusted",
      quality: "fixture",
    }));
    const benchmark = items.find(
      (r) =>
        r.data.group_id === benchmarkId &&
        r.data.group_id !== saved.data.group_id,
    );
    setSample(
      pretty({
        version: saved.data.version,
        policy,
        samples,
        previous: {
          group_id: saved.data.group_id,
          version: saved.data.version,
          policy: { ...policy, as_of: prior },
          samples: samples.map((s, i) => ({
            ...s,
            observation_id: "fixture-prior" + i,
            price: "100",
            source_event_at: prior,
            available_at: prior,
          })),
        },
        ...(benchmark
          ? {
              benchmark: {
                group_id: benchmark.data.group_id,
                version: benchmark.data.version,
                policy,
                samples: benchmark.data.members.map((m, i) => ({
                  ...samples[0],
                  instrument_id: m.instrument_id,
                  observation_id: "fixture-peer-p" + i,
                  baseline_id: "fixture-peer-b" + i,
                  price: "100",
                })),
              },
            }
          : {}),
      }),
    );
  }
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">PHASE 3 / FIXTURE</p>
          <h1>주식 그룹</h1>
          <p>불변 구성 버전과 가중치 · 실제 증권 주문 기능 없음</p>
        </div>
      </div>
      {error && (
        <p role="alert" className="strategy-error">
          {error}
        </p>
      )}
      <div className="strategy-layout">
        <section className="panel strategy-stack">
          <h2>저장된 그룹</h2>
          <div className="strategy-toolbar">
            <input
              aria-label="그룹 검색"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            <button disabled={busy} onClick={() => void act(() => list())}>
              검색
            </button>
            <button disabled={busy} onClick={fresh}>
              새 그룹
            </button>
          </div>
          {items.map((record) => (
            <button
              className="strategy-list-item"
              key={record.data.group_id}
              disabled={busy}
              onClick={() => load(record)}
            >
              {record.data.name} · v{record.data.version}
              <small>{record.data.members.length}개 종목</small>
            </button>
          ))}
          {cursor && (
            <button
              disabled={busy}
              onClick={() => void act(() => list(cursor))}
            >
              더 보기
            </button>
          )}
          {!items.length && <p>저장된 그룹이 없거나 조회 권한이 없습니다.</p>}
        </section>
        <section className="panel strategy-stack">
          <fieldset
            className="strategy-stack strategy-editor-fieldset"
            disabled={busy}
          >
            <h2>
              구성 편집{" "}
              {saved ? "(v" + saved.data.version + " 기반)" : "(새 그룹)"}
            </h2>
            <label>
              그룹 이름
              <input
                value={draft.name}
                onChange={(e) => setDraft({ ...draft, name: e.target.value })}
              />
            </label>
            <label>
              설명
              <input
                value={draft.description}
                onChange={(e) =>
                  setDraft({ ...draft, description: e.target.value })
                }
              />
            </label>
            <label>
              태그 (쉼표 구분)
              <input
                value={draft.tags.join(",")}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    tags: e.target.value.split(",").filter(Boolean),
                  })
                }
              />
            </label>
            <label>
              가중치 방식
              <select
                value={draft.weighting_method}
                onChange={(e) =>
                  setDraft({
                    ...draft,
                    weighting_method:
                      e.target.value === "fixed" ? "fixed" : "equal",
                    members:
                      e.target.value === "equal"
                        ? draft.members.map((m) => ({ ...m, weight: "1" }))
                        : draft.members,
                  })
                }
              >
                <option value="equal">동일</option>
                <option value="fixed">고정</option>
                <option value="market_cap" disabled>
                  시가총액 (검증된 입력 미지원)
                </option>
              </select>
            </label>
            <label>
              구성종목 검색
              <input
                value={memberSearch}
                onChange={(e) => setMemberSearch(e.target.value)}
                placeholder="종목 ID 또는 거래소"
              />
            </label>
            {draft.members.map(
              (member, i) =>
                (member.instrument_id + " " + member.exchange)
                  .toLowerCase()
                  .includes(memberSearch.trim().toLowerCase()) && (
                  <div className="strategy-member" key={i}>
                    <input
                      aria-label={"종목 ID " + (i + 1)}
                      value={member.instrument_id}
                      onChange={(e) =>
                        updateMember(i, { instrument_id: e.target.value })
                      }
                    />
                    <select
                      aria-label={"거래소 " + (i + 1)}
                      value={member.exchange}
                      onChange={(e) =>
                        updateMember(i, {
                          exchange:
                            e.target.value === "XNAS"
                              ? "XNAS"
                              : e.target.value === "ARCX"
                                ? "ARCX"
                                : "XNYS",
                        })
                      }
                    >
                      <option>XNYS</option>
                      <option>XNAS</option>
                      <option>ARCX</option>
                    </select>
                    <select
                      aria-label={"상품 유형 " + (i + 1)}
                      value={member.instrument_type}
                      onChange={(e) =>
                        updateMember(i, {
                          instrument_type:
                            e.target.value === "etf" ? "etf" : "equity",
                        })
                      }
                    >
                      <option value="equity">주식</option>
                      <option value="etf">ETF</option>
                    </select>
                    <input
                      aria-label={"가중치 " + (i + 1)}
                      value={member.weight}
                      disabled={draft.weighting_method === "equal"}
                      onChange={(e) =>
                        updateMember(i, { weight: e.target.value })
                      }
                    />
                    <button
                      aria-label={"종목 위로 이동 " + (i + 1)}
                      disabled={busy || i === 0 || !!memberSearch.trim()}
                      onClick={() => setDraft(moveGroupMember(draft, i, -1))}
                    >
                      ↑
                    </button>
                    <button
                      aria-label={"종목 아래로 이동 " + (i + 1)}
                      disabled={
                        busy ||
                        i === draft.members.length - 1 ||
                        !!memberSearch.trim()
                      }
                      onClick={() => setDraft(moveGroupMember(draft, i, 1))}
                    >
                      ↓
                    </button>
                    <button
                      aria-label={"종목 삭제 " + (i + 1)}
                      disabled={busy}
                      onClick={() =>
                        setDraft({
                          ...draft,
                          members: draft.members.filter((_, j) => i !== j),
                        })
                      }
                    >
                      ×
                    </button>
                  </div>
                ),
            )}
            <div className="strategy-toolbar">
              <button
                disabled={busy || draft.members.length >= 100}
                onClick={() =>
                  setDraft({
                    ...draft,
                    members: [
                      ...draft.members,
                      {
                        instrument_id: newId("fixture:NEW") + ":equity",
                        exchange: "XNYS",
                        currency: "USD",
                        instrument_type: "equity",
                        weight: "1",
                      },
                    ],
                  })
                }
              >
                종목 추가
              </button>
              <button disabled={busy} onClick={clone}>
                복제
              </button>
              <button
                disabled={busy || !!draftIssue}
                onClick={() =>
                  void act(async () => {
                    const expected = saved?.data.version ?? 0;
                    const result = await strategyRequest<GroupRecord>(
                      "/groups/" + enc(draft.group_id),
                      "PUT",
                      {
                        expected_version: expected,
                        definition: { ...draft, version: expected + 1 },
                      },
                    );
                    if (
                      result.data.group_id !== draft.group_id ||
                      result.data.version !== expected + 1 ||
                      groupIssue(result.data) ||
                      !/^[a-f0-9]{64}$/.test(result.checksum)
                    )
                      throw Error(
                        "그룹 저장 응답의 ID 또는 버전이 일치하지 않습니다.",
                      );
                    load(result);
                    await list();
                  })
                }
              >
                버전 저장
              </button>
              <button
                disabled={!saved || busy}
                onClick={() =>
                  void act(async () => {
                    if (
                      !saved ||
                      !window.confirm(
                        "이 그룹을 보관 처리하시겠습니까? 참조 중이면 거부됩니다.",
                      )
                    )
                      return;
                    await strategyRequest(
                      "/groups/" +
                        enc(saved.data.group_id) +
                        "?expected_version=" +
                        saved.data.version,
                      "DELETE",
                    );
                    fresh();
                    await list();
                  })
                }
              >
                보관
              </button>
            </div>
            {draftIssue && <small role="alert">{draftIssue}</small>}
            <label>
              JSON 가져오기 / 내보내기
              <textarea
                aria-label="JSON 가져오기 / 내보내기"
                rows={5}
                value={json}
                onChange={(e) => setJson(e.target.value)}
              />
            </label>
            <div className="strategy-toolbar">
              <button onClick={() => setJson(pretty(draft))}>
                JSON 내보내기
              </button>
              <button
                disabled={busy}
                onClick={() => {
                  try {
                    const parsed: unknown = JSON.parse(json);
                    const issue = groupIssue(parsed);
                    if (issue) throw Error(issue);
                    previewRevision.current.value++;
                    setMemberSearch("");
                    setSample("");
                    setDraft({
                      ...(parsed as StockGroup),
                      group_id: newId("group"),
                      version: 1,
                    });
                    setSaved(null);
                    setMetrics(null);
                  } catch (e) {
                    setError(message(e));
                  }
                }}
              >
                새 그룹으로 가져오기
              </button>
            </div>
          </fieldset>
        </section>
      </div>
      <section className="panel strategy-stack">
        <h2>합성 그룹 계산</h2>
        <p>
          저장된 버전과 명시적으로 제공한 합성 가격만 사용합니다. 실제 시장
          데이터가 아닙니다.
        </p>
        {saved && (
          <p>
            계산 대상: {saved.data.name} v{saved.data.version} · 편집 중인
            미저장 구성은 계산에 반영하지 않습니다.
          </p>
        )}
        <div className="strategy-toolbar">
          <label>
            비교 그룹 (합성 예제)
            <select
              value={benchmarkId}
              onChange={(e) => {
                previewRevision.current.value++;
                setBenchmarkId(e.target.value);
                setSample("");
                setMetrics(null);
              }}
            >
              <option value="">선택 안 함</option>
              {items
                .filter((r) => r.data.group_id !== saved?.data.group_id)
                .map((r) => (
                  <option key={r.data.group_id} value={r.data.group_id}>
                    {r.data.name} v{r.data.version}
                  </option>
                ))}
            </select>
          </label>
          <button disabled={!saved} onClick={exampleSamples}>
            예제 입력 생성
          </button>
          <button
            disabled={!saved || busy || !sample}
            onClick={() =>
              void act(async () => {
                if (!saved) return;
                const revision = ++previewRevision.current.value;
                setMetrics(null);
                try {
                  const input = aggregateInput(saved, sample);
                  const issue = policyIssue(input.policy);
                  if (issue) throw Error(issue);
                  const result = await strategyRequest<GroupSnapshot>(
                    "/groups/" + enc(saved.data.group_id) + "/aggregate",
                    "POST",
                    input,
                  );
                  if (revision !== previewRevision.current.value) return;
                  assertAggregateResult(saved, input, result);
                  setMetrics(result);
                } catch (e) {
                  if (revision === previewRevision.current.value) throw e;
                }
              })
            }
          >
            계산
          </button>
        </div>
        <GroupPolicyEditor text={sample} onChange={updateSample} />
        <textarea
          aria-label="합성 그룹 입력 JSON"
          rows={6}
          value={sample}
          onChange={(e) => updateSample(e.target.value)}
        />
        {metrics && (
          <>
            <p>
              품질: {metrics.quality} · {metrics.valid_count}/
              {metrics.total_count} · coverage {metrics.coverage}% · 가중치
              coverage {metrics.weight_coverage}% · {metrics.reason ?? "유효"}
            </p>
            <div className="strategy-metrics">
              {Object.entries(metrics.metrics).map(([key, value]) => (
                <div key={key}>
                  <small>{key}</small>
                  <strong>{value ?? "UNKNOWN"}</strong>
                </div>
              ))}
            </div>
            <p>
              그룹 정책 체크섬: <code>{metrics.policy_checksum}</code>
            </p>
            <p>
              평가 시각 {metrics.policy.as_of} · 기준{" "}
              {metrics.policy.reference_at}
            </p>
            {metrics.quality === "fixture" && (
              <div className="group-breadth" aria-label="상승·하락·보합 구성">
                {(["UP", "DOWN", "FLAT"] as const).map((k) => (
                  <span
                    key={k}
                    className={"breadth-" + k.toLowerCase()}
                    style={{
                      flexBasis:
                        (metrics.metrics["GROUP_" + k + "_PCT"] ?? "0") + "%",
                    }}
                    title={
                      k + " " + metrics.metrics["GROUP_" + k + "_PCT"] + "%"
                    }
                  />
                ))}
              </div>
            )}
            <div className="strategy-toolbar">
              <small>
                상승 {metrics.metrics.GROUP_UP_PCT ?? "UNKNOWN"}% · 하락{" "}
                {metrics.metrics.GROUP_DOWN_PCT ?? "UNKNOWN"}% · 보합{" "}
                {metrics.metrics.GROUP_FLAT_PCT ?? "UNKNOWN"}%
              </small>
            </div>
            <div className="strategy-metrics">
              {Object.entries(metrics.returns).map(([id, value]) => (
                <div key={id}>
                  <small>{id}</small>
                  <strong>{value}%</strong>
                  <span>{metrics.source_times?.[id] ?? "UNKNOWN"}</span>
                </div>
              ))}
            </div>
            {Object.entries(metrics.derived_inputs ?? {}).map(
              ([name, input]) => (
                <p key={name}>
                  {name} 입력: {input.group_id} v{input.version} · {input.as_of}
                </p>
              ),
            )}
            <pre>{pretty(metrics.excluded)}</pre>
          </>
        )}
      </section>
      {saved && (
        <GroupMarketPreview
          key={saved.checksum}
          group={saved}
          disabled={busy}
        />
      )}
      {saved && (
        <IntradayGroupMarketPreview
          key={"intraday:" + saved.checksum}
          group={saved}
          disabled={busy}
        />
      )}
    </div>
  );
}

type CanvasNode = Node<
  {
    title: string;
    kind: GraphNode["node_type"];
    result?: string;
    caseCount?: number;
    selectedPort?: string | null;
    reference?: WorkflowReference | null;
    referenceName?: string;
  },
  "workflow"
>;
function WorkflowBlock({ id, data }: NodeProps<CanvasNode>) {
  const updateInternals = useUpdateNodeInternals();
  const { inputs, outputs } = workflowPorts(data.kind, data.caseCount);
  const caseCount = inputs.length;
  useEffect(() => {
    if (data.kind === "switch") updateInternals(id);
  }, [id, data.kind, caseCount, updateInternals]);
  return (
    <div
      className={
        "workflow-block " +
        (data.result === "TRUE"
          ? "workflow-true"
          : data.result === "UNKNOWN"
            ? "workflow-unknown"
            : data.result === "SKIPPED"
              ? "workflow-skipped"
              : data.result === "UNEVALUATED" || !data.result
                ? "workflow-unevaluated"
                : "")
      }
    >
      {inputs.includes("condition") && (
        <Handle type="target" position={Position.Left} id="condition" />
      )}
      {inputs.includes("activation") && (
        <Handle type="target" position={Position.Top} id="activation" />
      )}
      <small>{data.kind}</small>
      <strong>{data.title}</strong>
      <span>{data.result ?? "UNEVALUATED"}</span>
      {data.selectedPort && <span>선택: {data.selectedPort}</span>}
      {data.reference !== undefined && (
        <WorkflowReferenceBadge
          value={data.reference}
          name={data.referenceName}
        />
      )}
      {outputs.includes("result") && (
        <Handle type="source" position={Position.Right} id="result" />
      )}
      {data.kind === "branch" &&
        outputs
          .filter((port) => port !== "result")
          .map((id, i) => (
            <Handle
              key={id}
              type="source"
              position={Position.Bottom}
              id={id}
              style={{ left: (i + 1) * 25 + "%" }}
            />
          ))}
      {data.kind === "switch" &&
        inputs.map((id, i) => (
          <Handle
            key={"in-" + id}
            type="target"
            position={Position.Left}
            id={id}
            style={{
              top: ((i + 1) * 100) / (caseCount + 1) + "%",
            }}
            title={"입력 " + id}
          />
        ))}
      {data.kind === "switch" &&
        outputs.map((id, i, ports) => (
          <Handle
            key={"out-" + id}
            type="source"
            position={Position.Right}
            id={id}
            style={{
              top: ((i + 1) * 100) / (ports.length + 1) + "%",
              background: data.selectedPort === id ? "#47ad8e" : undefined,
            }}
            title={"출력 " + id}
          />
        ))}
    </div>
  );
}
const nodeTypes = { workflow: WorkflowBlock };
const palette = [
  "indicator",
  "group_condition",
  "group_member_condition",
  "group_comparison",
  "workflow_condition",
  "controlled_loop",
  "logic",
  "latch",
  "sequence",
  "branch",
  "switch",
  "fork",
  "join",
  "wait",
  "timeout",
  "cooldown",
  "condition_result",
  "stop",
  "intent",
] as const;
type Kind = (typeof palette)[number];
function createNode(kind: Kind): GraphNode {
  const base = {
    node_id: newId("n"),
    node_schema_version: 1 as const,
    node_type: kind,
  };
  const defaults: Record<Kind, unknown> = {
    indicator: { series_id: "fixture-signal", unit: "index", threshold: "10" },
    group_condition: {
      group_id: "choose-saved-group",
      group_version: 1,
      group_checksum: "0".repeat(64),
      policy_checksum: "0".repeat(64),
      metric: "GROUP_AVG_RETURN",
      threshold: "1",
    },
    group_member_condition: {
      group_id: "choose-saved-group",
      group_version: 1,
      group_checksum: "0".repeat(64),
      policy_checksum: "0".repeat(64),
      aggregation: "N_OF_M",
      minimum: 1,
      threshold: "1",
    },
    group_comparison: {
      group_id: "choose-saved-group",
      group_version: 1,
      group_checksum: "0".repeat(64),
      policy_checksum: "0".repeat(64),
      benchmark: {
        group_id: "choose-benchmark-group",
        group_version: 1,
        group_checksum: "0".repeat(64),
        policy_checksum: "0".repeat(64),
      },
      metric: "GROUP_AVG_RETURN",
      threshold: "1",
    },
    workflow_condition: {
      workflow_id: "choose-saved-workflow",
      workflow_version: 1,
      approval_hash: "0".repeat(64),
    },
    controlled_loop: {
      workflow_id: "choose-saved-workflow",
      workflow_version: 1,
      approval_hash: "0".repeat(64),
      iterations: 2,
      timeout_seconds: 60,
    },
    logic: { operator: "AND", minimum: 1 },
    latch: { hits: 1, expires_seconds: 60 },
    sequence: {},
    branch: {},
    switch: { case_count: 2 },
    fork: {},
    join: { policy: "ALL" },
    wait: { seconds: 5 },
    timeout: { seconds: 30 },
    cooldown: { seconds: 10 },
    condition_result: {},
    stop: {},
    intent: {
      instrument_id: "fixture:A:equity",
      price_series_id: "fixture-price",
      side: "BUY",
      quantity: "1",
    },
  };
  return { ...base, config: defaults[kind] } as GraphNode;
}
const workflowTemplates = [
  {
    id: "and",
    name: "두 합성 조건 AND",
    description: "서로 다른 두 합성 지표가 모두 충족될 때 결과를 반환합니다.",
  },
  {
    id: "latch",
    name: "합성 조건 래치",
    description: "합성 조건을 두 번 달성한 뒤 결과를 60초 유지합니다.",
  },
] as const;
type WorkflowTemplate = (typeof workflowTemplates)[number];

function initialGraph(template?: WorkflowTemplate): Graph {
  const inputs = [createNode("indicator")];
  if (template?.id === "and") {
    const second = createNode("indicator");
    if (second.node_type === "indicator")
      second.config.series_id = "fixture-signal-b";
    inputs.push(second);
  }
  const middle = template
    ? createNode(template.id === "and" ? "logic" : "latch")
    : null;
  if (middle?.node_type === "latch") middle.config.hits = 2;
  const result = createNode("condition_result");
  const wire = (source: GraphNode, target: GraphNode): GraphEdge => ({
    edge_id: newId("edge"),
    source_node_id: source.node_id,
    target_node_id: target.node_id,
    source_port: "result",
    target_port: "condition",
  });
  const y = inputs.length > 1 ? 125 : 70;
  return {
    schema_version: 2,
    workflow_id: newId("workflow"),
    workflow_version: 1,
    name: template?.name ?? "새 Workflow",
    mode: "DRY_RUN",
    fixture_only: true,
    priority: 50,
    reset_policy: {
      business_days: 1,
      calendar_id: "XNYS",
      calendar_version: "xnys_regular_2024_2028_reviewed_20261129",
      timezone: "America/New_York",
    },
    nodes: [...inputs, ...(middle ? [middle] : []), result],
    edges: [
      ...inputs.map((input) => wire(input, middle ?? result)),
      ...(middle ? [wire(middle, result)] : []),
    ],
    presentation: {
      ...Object.fromEntries(
        inputs.map((input, index) => [
          input.node_id,
          { x: 30, y: 70 + index * 110 },
        ]),
      ),
      ...(middle ? { [middle.node_id]: { x: 310, y } } : {}),
      [result.node_id]: { x: middle ? 590 : 310, y },
    },
  };
}

export function WorkflowsPage() {
  const [draft, setAppliedDraft] = useState<Graph>(initialGraph);
  const draftRevision = useRef(0);
  const [validationRevision, bumpValidationRevision] = useReducer(
    (n: number) => n + 1,
    0,
  );
  const [saved, setSaved] = useState<GraphRecord | null>(null);
  const [templateId, setTemplateId] = useState("");
  const template = workflowTemplates.find((row) => row.id === templateId);
  const [registeredDraft, setRegisteredDraft] = useState<DraftRecord | null>(
    null,
  );
  const [draftBase, setDraftBase] = useState(0);
  const [items, setItems] = useState<GraphRecord[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [kind, setKind] = useState<Kind>("indicator");
  const [paletteSearch, setPaletteSearch] = useState("");
  const matchingKinds = palette.filter((k) =>
    k.includes(paletteSearch.trim().toLowerCase()),
  );
  const selectedKind = matchingKinds.includes(kind) ? kind : matchingKinds[0];
  const [flow, setFlow] = useState<ReactFlowInstance<CanvasNode> | null>(null);
  // Controlled React Flow nodes without measurements become hidden on adoption.
  // Keep their sizes in the canvas only, never in graph history or exports.
  const [measured, setMeasured] = useState(
    () => new Map<string, CanvasNode["measured"]>(),
  );
  const [selected, setSelected] = useState<string | null>(null);
  const selectedNode = draft.nodes.find((n) => n.node_id === selected);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [clipboard, setClipboard] = useState<DraftSelection | null>(null);
  const dragBefore = useRef<Graph | null>(null);
  const [snap, setSnap] = useState(false);
  const [config, setConfig] = useState("");
  const [risk, setRisk] = useState("{}");
  const [json, setJson] = useState("");
  const [mapping, setMapping] = useState("[]");
  const [migration, setMigration] = useState<MigratedDraft | null>(null);
  const [referenceRevision, setReferenceRevision] = useState(0);
  // A scope belongs to this parent and applied node selection, even across A → B → A.
  const childNameScope = useMemo(() => {
    if (
      selectedNode?.node_type !== "workflow_condition" ||
      !validSavedWorkflowPin(selectedNode.config) ||
      selectedNode.config.workflow_id === draft.workflow_id
    )
      return null;
    return {
      parent: draft.workflow_id,
      parentVersion: draft.workflow_version,
      revision: referenceRevision,
      nodeId: selectedNode.node_id,
      pin: selectedNode.config,
    };
  }, [
    draft.workflow_id,
    draft.workflow_version,
    selectedNode,
    referenceRevision,
  ]);
  const currentChildNameScope = useRef<typeof childNameScope>(null);
  const [childName, setChildName] = useState<{
    scope: NonNullable<typeof childNameScope>;
    name: string;
  } | null>(null);
  useLayoutEffect(() => {
    currentChildNameScope.current = childNameScope;
    setChildName(null);
    return () => {
      currentChildNameScope.current = null;
    };
  }, [childNameScope]);
  const selectedChildName =
    childName?.scope === childNameScope ? childName.name : undefined;

  const [catalogRevision, invalidateCatalog] = useReducer(
    (n: number) => n + 1,
    0,
  );
  const catalogRequest = useRef(0);
  const [catalogReady, setCatalogReady] = useState(false);
  const drag = useRef<ActiveNodeDrag | null>(null);
  const dragContext = JSON.stringify([
    draft.workflow_id,
    draft.workflow_version,
    referenceRevision,
    catalogRevision,
  ]);
  const finishSavedDrag = useCallback(() => {
    if (drag.current?.payload.kind === "saved") drag.current = null;
  }, []);

  const [past, setPast] = useState<Graph[]>([]);
  const [future, setFuture] = useState<Graph[]>([]);
  const [run, setRunState] = useState<RunState | null>(null);
  const activeRunId = useRef<string | null>(null);
  const [openedRun, setOpenedRun] = useState<
    (SavedWorkflowPin & { run_id: string }) | null
  >(null);
  const runOpenAttempt = useRef(0);
  const runOpening = useRef(false);
  const editorLoad = useRef(0);
  const migrationRevision = useRef(0);
  const pointerConnectLoad = useRef<number | null>(null);
  const clickConnectLoad = useRef<number | null>(null);
  const [canvasRun, setCanvasRun] = useState<{
    id: string;
    definition: GraphRecord;
  } | null>(null);
  const [committedEnrolled, setCommittedEnrolled] = useState(false);
  const [runLifecycle, setRunLifecycle] = useState<Pick<
    RunDetail,
    "reservation_status" | "definition_archived"
  > | null>(null);
  const [runId, setRunIdField] = useState("");
  const runIdInput = useRef({ value: "" });
  const [clock, setClock] = useState<ClockStatus | null>(null);
  const [receipt, setReceipt] = useState<InboxReceipt | null>(null);
  const [evaluation, setEvaluation] = useState("");
  const [result, setResult] = useState<EvaluationResult | null>(null);
  const [history, setHistory] = useState<EvaluationResult[]>([]);
  const [ordinaryHistoryCursor, setOrdinaryHistoryCursor] = useState<
    number | null
  >(null);
  const [historyPaging, setHistoryPaging] = useState(false);
  const [historyReads] = useState(createOrdinaryHistoryReads);
  const [error, setError] = useState("");
  const [working, setBusy] = useState(false);
  const [retirementPending, setRetirementPending] = useState(false);
  const busy = working || retirementPending;
  const receiptId = receipt?.event_id;
  const currentRunId = run?.run_id;
  const ordinaryEditor = editorLoad.current;
  const ordinaryContext = useMemo(
    () => ordinaryRunContext(ordinaryEditor, currentRunId, saved, canvasRun),
    [ordinaryEditor, currentRunId, saved, canvasRun],
  );
  const [ordinaryStop] = useState(createOrdinaryStopFence);
  const [, showOrdinaryStop] = useReducer(
    (revision: number) => revision + 1,
    0,
  );
  const onOrdinaryStop = useCallback(
    (view: RunLiveView) => {
      if (
        ordinaryStop.observe(
          ordinaryContext,
          view,
          editorLoad.current,
          activeRunId.current,
        )
      )
        showOrdinaryStop();
    },
    [ordinaryContext, ordinaryStop],
  );
  const plainEvaluationBlocked = ordinaryStop.blocks(
    ordinaryContext,
    ordinaryEditor,
    currentRunId ?? null,
  );
  const displayedOpenRun =
    openedRun &&
    currentRunId === openedRun.run_id &&
    saved?.data.workflow_id === openedRun.workflow_id &&
    saved.data.workflow_version === openedRun.workflow_version &&
    saved.approval_hash === openedRun.approval_hash
      ? openedRun
      : null;
  const released = runLifecycle?.reservation_status === "released";
  const archived = runLifecycle?.definition_archived === true;
  const runReadOnly =
    released || archived || (run?.stopped === true && committedEnrolled);
  const receiptPending =
    receipt?.status === "queued" || receipt?.status === "leased";
  useEffect(() => {
    if (!currentRunId || !receiptId || !receiptPending) return;
    let active = true;
    let timer: number | undefined;
    async function poll() {
      try {
        const next = await strategyRequest<InboxReceipt>(
          "/dry-runs/" + enc(currentRunId!) + "/inbox/" + enc(receiptId!),
        );
        if (!active) return;
        setReceipt(next);
        if (next.status === "queued" || next.status === "leased")
          timer = window.setTimeout(() => void poll(), 2000);
      } catch {
        if (active) {
          setReceipt(null);
          setError("대기열 상태 조회 불가. 실행 상태를 다시 확인하세요.");
        }
      }
    }
    timer = window.setTimeout(() => void poll(), 2000);
    return () => {
      active = false;
      window.clearTimeout(timer);
    };
  }, [currentRunId, receiptId, receiptPending]);
  useEffect(() => {
    let active = true;
    const request = ++catalogRequest.current;
    strategyRequest<GraphPage>("/workflows")
      .then((p) => {
        if (active && request === catalogRequest.current) {
          if (!Array.isArray(p?.data))
            throw Error("저장된 Workflow 목록을 조회할 수 없습니다.");
          setItems(p.data);
          setCursor(p.next_cursor);
          setCatalogReady(true);
        }
      })
      .catch((e: unknown) => {
        if (active && request === catalogRequest.current) setError(message(e));
      });
    return () => {
      active = false;
    };
  }, []);
  async function list(after = "") {
    const request = ++catalogRequest.current;
    invalidateCatalog();
    setCatalogReady(false);
    drag.current = null;
    const page = await strategyRequest<GraphPage>(
      "/workflows?" + new URLSearchParams({ search, after }),
    );
    if (request !== catalogRequest.current) return;
    if (!Array.isArray(page?.data))
      throw Error("저장된 Workflow 목록을 조회할 수 없습니다.");
    setItems((old) => (after ? [...old, ...page.data] : page.data));
    setCursor(page.next_cursor);
    setCatalogReady(true);
  }
  async function act(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  }
  function invalidateValidation() {
    draftRevision.current++;
    bumpValidationRevision();
  }
  function invalidateMigration() {
    // This also retires a pending report for the previous editor or input.
    migrationRevision.current++;
    setMigration(null);
  }
  function setDraft(next: Graph) {
    setAppliedDraft(next);
    // Undo may restore an old graph object, but not its earlier validation.
    invalidateValidation();
  }
  function edit(next: Graph) {
    setPast((p) => [...p.slice(-49), draft]);
    setFuture([]);
    setDraft(next);
  }
  function setRun(next: RunState | null) {
    const nextId = next?.run_id ?? null;
    if (nextId !== activeRunId.current) ordinaryStop.reset();
    activeRunId.current = nextId;
    setRunState(next);
  }
  function plainEvaluationDispatchBlocked(generation?: string) {
    return ordinaryStop.blocks(
      ordinaryContext,
      editorLoad.current,
      activeRunId.current,
      generation,
    );
  }
  function setRunId(value: string) {
    // Pair the exact field value with a new identity, even across A → B → A.
    runIdInput.current = { value };
    setRunIdField(value);
  }
  function clearOpenedRun() {
    runOpenAttempt.current++;
    setOpenedRun(null);
  }
  function invalidateOrdinaryHistoryPage() {
    historyReads.invalidate();
    setOrdinaryHistoryCursor(null);
    setHistoryPaging(false);
  }
  function load(next: Graph, record: GraphRecord | null) {
    editorLoad.current++;
    clearOpenedRun();
    setCanvasRun(null);
    setMeasured(new Map());
    setDraft(next);
    setSaved(record);
    setReferenceRevision((n) => n + 1);
    setRegisteredDraft(null);
    setDraftBase(record?.data.workflow_version ?? 0);
    setSelected(null);
    setSelectedIds([]);
    setClipboard(null);
    dragBefore.current = null;
    setConfig("");
    setRisk(pretty(next.risk ?? {}));
    setPast([]);
    setFuture([]);
    setResult(null);
    setRun(null);
    setCommittedEnrolled(false);
    setRunLifecycle(null);
    setClock(null);
    setReceipt(null);
    setRunId("");
    invalidateOrdinaryHistoryPage();
    setHistory([]);
    invalidateMigration();
  }
  function openTemplate() {
    if (
      !template ||
      busy ||
      !window.confirm(
        "현재 편집 내용을 닫고 새 합성 초안을 열까요? 미저장 변경은 사라지며 서버에 저장된 버전과 초안은 그대로입니다.",
      )
    )
      return;
    load(initialGraph(template), null);
    setTemplateId("");
    setJson("");
    setMapping("[]");
    setEvaluation("");
    setError("");
  }
  function pick(id: string | null) {
    setSelected(id);
    setSelectedIds(id ? [id] : []);
    setConfig(pretty(draft.nodes.find((n) => n.node_id === id)?.config ?? {}));
  }
  function removeNodes(ids: string[], edgeIds: string[] = []) {
    edit(removeSelection(draft, ids, edgeIds));
    pick(null);
  }
  function alignNodes(axis: "x" | "y") {
    if (busy || dragBefore.current) return;
    const next = alignSelection(draft, selectedIds, axis);
    if (next !== draft) edit(next);
  }
  function canvasGestureLocked() {
    return (
      busy ||
      dragBefore.current !== null ||
      drag.current?.context === dragContext
    );
  }
  function copyNodes() {
    if (canvasGestureLocked() || !selectedIds.length) return false;
    const selection = captureSelection(draft, selectedIds);
    if (!selection.nodes.length) return false;
    setClipboard(selection);
    return true;
  }
  function pasteNodes() {
    if (canvasGestureLocked() || !clipboard?.nodes.length) return false;
    try {
      const next = pasteSelection(draft, clipboard, newId);
      edit(next.graph);
      setSelectedIds(next.ids);
      const only = next.ids.length === 1 ? next.ids[0]! : null;
      setSelected(only);
      setConfig(
        pretty(next.graph.nodes.find((n) => n.node_id === only)?.config ?? {}),
      );
      setError("");
    } catch (e) {
      setError(message(e));
    }
    return true;
  }
  function moveDraftHistory(direction: "undo" | "redo") {
    if (canvasGestureLocked()) return;
    const undo = direction === "undo";
    const next = undo ? past.at(-1) : future[0];
    if (!next) return;
    if (undo) {
      setFuture((f) => [draft, ...f]);
      setPast((p) => p.slice(0, -1));
    } else {
      setPast((p) => [...p, draft]);
      setFuture((f) => f.slice(1));
    }
    setDraft(next);
    pick(null);
    return next;
  }
  function onCanvasKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const action = canvasShortcutAction(event);
    if (!action) return;
    if (action === "copy" || action === "paste") {
      if (action === "copy" ? copyNodes() : pasteNodes())
        event.preventDefault();
      return;
    }
    const next = moveDraftHistory(action);
    if (!next) return;
    event.preventDefault();

    const target = event.target;
    if (!(target instanceof Element)) return;
    const id = target.getAttribute("data-id");
    if (
      id &&
      ((target.matches(".react-flow__node") &&
        !next.nodes.some((node) => node.node_id === id)) ||
        (target.matches(".react-flow__edge") &&
          !next.edges.some((edge) => edge.edge_id === id)))
    )
      event.currentTarget.focus({ preventScroll: true });
  }
  function onNodesChange(changes: NodeChange<CanvasNode>[]) {
    const removed = changes.filter((c) => c.type === "remove").map((c) => c.id);
    if (removed.length) {
      removeNodes(removed);
      return;
    }
    const dimensions = changes.filter((c) => c.type === "dimensions");
    if (dimensions.length) {
      const updates = new Map(dimensions.map((c) => [c.id, c.dimensions]));
      setMeasured((current) => {
        const next = new Map<string, CanvasNode["measured"]>();
        for (const { node_id: id } of draft.nodes) {
          const size = updates.get(id) ?? current.get(id);
          if (size) next.set(id, size);
        }
        return next;
      });
    }
    const selections = changes.filter((c) => c.type === "select");
    if (selections.length) {
      const ids = new Set(selectedIds);
      for (const c of selections) {
        if (c.selected) ids.add(c.id);
        else ids.delete(c.id);
      }
      const next = [...ids];
      setSelectedIds(next);
      const only = next.length === 1 ? next[0]! : null;
      if (only !== selected) {
        setSelected(only);
        setConfig(
          pretty(draft.nodes.find((n) => n.node_id === only)?.config ?? {}),
        );
      }
    }
    const positions = changes.filter(
      (c) => c.type === "position" && c.position,
    );
    if (positions.length) {
      const presentation = { ...draft.presentation };
      for (const c of positions) {
        if (c.type === "position" && c.position)
          presentation[c.id] = c.position;
      }
      const next = { ...draft, presentation };
      if (positions.some((c) => c.type === "position" && c.dragging)) {
        dragBefore.current ??= draft;
        setDraft(next);
      } else if (dragBefore.current) {
        const before = dragBefore.current;
        dragBefore.current = null;
        setPast((p) => [...p.slice(-49), before]);
        setFuture([]);
        setDraft(next);
      } else if (
        positions.some(
          (c) =>
            c.type === "position" &&
            c.position &&
            (draft.presentation?.[c.id]?.x !== c.position.x ||
              draft.presentation?.[c.id]?.y !== c.position.y),
        )
      ) {
        edit(next);
      }
    }
  }
  function onEdgesChange(changes: EdgeChange[]) {
    const removed = new Set(
      changes.filter((c) => c.type === "remove").map((c) => c.id),
    );
    if (removed.size)
      edit({
        ...draft,
        edges: draft.edges.filter((e) => !removed.has(e.edge_id)),
      });
  }
  function hasCurrentPortGesture() {
    return (
      pointerConnectLoad.current === editorLoad.current ||
      clickConnectLoad.current === editorLoad.current
    );
  }
  function disconnect(edgeId: string): PortDisconnectionOutcome {
    if (canvasGestureLocked() || hasCurrentPortGesture())
      return {
        status: "rejected",
        reason: "진행 중인 편집이 끝난 뒤 다시 시도하세요.",
      };
    if (
      !edgeId.trim() ||
      draft.edges.filter((edge) => edge.edge_id === edgeId).length !== 1
    )
      return {
        status: "rejected",
        reason: "현재 초안에 유효한 연결을 선택하세요.",
      };
    edit({ ...draft, edges: removeSelection(draft, [], [edgeId]).edges });
    return { status: "removed", edgeId };
  }
  function connect(
    c: Connection,
    fromInspector = false,
  ): PortConnectionOutcome {
    const load = editorLoad.current;
    const gestureLoad = pointerConnectLoad.current ?? clickConnectLoad.current;
    const blocked = fromInspector
      ? hasCurrentPortGesture()
      : gestureLoad !== null && gestureLoad !== load;
    if (canvasGestureLocked() || blocked)
      return {
        status: "rejected",
        reason: "진행 중인 편집이 끝난 뒤 다시 시도하세요.",
      };
    if (!c.source || !c.target)
      return { status: "rejected", reason: "연결할 노드가 유효하지 않습니다." };
    if (fromInspector && (!c.sourceHandle || !c.targetHandle))
      return {
        status: "rejected",
        reason: "출력 포트와 입력 포트를 선택하세요.",
      };
    const source = c.sourceHandle ?? "result",
      target = c.targetHandle ?? "condition";
    const edge: GraphEdge = {
      edge_id: newId("edge"),
      source_node_id: c.source,
      target_node_id: c.target,
      source_port: source as GraphEdge["source_port"],
      target_port: target as GraphEdge["target_port"],
    };
    const issue = connectionIssue(draft, edge);
    if (issue) return { status: "rejected", reason: issue };
    setError("");
    edit({ ...draft, edges: [...draft.edges, edge] });
    return { status: "added", edgeId: edge.edge_id };
  }
  function add(
    kind: Kind,
    copy?: GraphNode,
    position?: { x: number; y: number },
  ) {
    putNode(
      copy ? { ...copy, node_id: newId("n") } : createNode(kind),
      position,
    );
  }
  function insertSaved(
    pin: SavedWorkflowPin,
    position?: { x: number; y: number },
  ) {
    if (
      busy ||
      !validSavedWorkflowPin(pin) ||
      pin.workflow_id === draft.workflow_id
    )
      return;
    putNode(
      {
        node_id: newId("n"),
        node_type: "workflow_condition",
        node_schema_version: 1,
        config: {
          workflow_id: pin.workflow_id,
          workflow_version: pin.workflow_version,
          approval_hash: pin.approval_hash,
        },
      },
      position,
    );
  }
  function beginNodeDrag(transfer: DataTransfer, payload: NodeDragPayload) {
    if (busy || draft.nodes.length >= 100) return false;
    drag.current = startNodeDrag(transfer, dragContext, payload);
    return true;
  }
  function putNode(n: GraphNode, position?: { x: number; y: number }) {
    if (draft.nodes.length >= 100) {
      setError("노드는 최대 100개입니다.");
      return;
    }
    edit({
      ...draft,
      nodes: [...draft.nodes, n],
      presentation: {
        ...draft.presentation,
        [n.node_id]: position ?? {
          x: 50 + (draft.nodes.length % 3) * 210,
          y: 50 + Math.floor(draft.nodes.length / 3) * 120,
        },
      },
    });
    setSelected(n.node_id);
    setSelectedIds([n.node_id]);
    setConfig(pretty(n.config));
  }
  function exampleEvaluation() {
    if (!saved || !run) return;
    const at = new Date(
      clock?.status === "active"
        ? Date.now()
        : run.evaluation_at
          ? Date.parse(run.evaluation_at) + 1000
          : Date.parse("2026-11-27T15:00:00Z"),
    ).toISOString();
    const values = new Map<string, { unit: string; value: string }>();
    for (const n of saved.data.nodes) {
      if (n.node_type === "indicator")
        values.set(n.config.series_id, {
          unit: n.config.unit,
          value: n.config.threshold,
        });
      if (n.node_type === "intent")
        values.set(n.config.price_series_id, { unit: "USD", value: "100" });
    }
    setEvaluation(
      pretty({
        event_id: newId("event"),
        evaluation_at: at,
        observations: [...values].map(([series_id, v]) => ({
          series_id,
          observation_id: newId("obs"),
          ...v,
          source_event_at: at,
          available_at: at,
          quality: "fixture",
        })),
        groups: [],
        refresh: null,
      }),
    );
  }
  async function evaluateEvent(
    generation?: string,
    status: "completed" | "failed" = "completed",
  ) {
    if (
      !run ||
      run.stopped ||
      committedEnrolled ||
      runReadOnly ||
      plainEvaluationDispatchBlocked(generation)
    )
      return;
    const targetRunId = run.run_id;
    // Only load changes the saved pin. Local edits do not supersede this run.
    const editorAtRequest = editorLoad.current;
    const evaluationIsCurrent = () =>
      editorAtRequest === editorLoad.current &&
      activeRunId.current === targetRunId;
    if (!evaluationIsCurrent()) return;
    try {
      const data = JSON.parse(evaluation) as Evaluation;
      const answer = await strategyRequest<EvaluationResult>(
        "/dry-runs/" +
          enc(targetRunId) +
          (generation ? "/refresh/" + enc(generation) : "/evaluate"),
        "POST",
        generation ? { status, event: { ...data, refresh: null } } : data,
      );
      if (!evaluationIsCurrent()) return;
      if (answer?.state?.run_id !== targetRunId)
        throw Error("실행 ID 확인 불가");
      invalidateOrdinaryHistoryPage();
      setResult(answer);
      setRun(answer.state);
      const nextClock = await strategyRequest<ClockStatus>(
        "/dry-runs/" + enc(targetRunId) + "/clock",
      );
      if (!evaluationIsCurrent()) return;
      setClock(nextClock);
      invalidateOrdinaryHistoryPage();
      setHistory((h) =>
        [
          ...h.filter(
            (x) => x.state.evaluation_seq !== answer.state.evaluation_seq,
          ),
          answer,
        ].sort((a, b) => a.state.evaluation_seq - b.state.evaluation_seq),
      );
    } catch (error) {
      if (evaluationIsCurrent()) throw error;
    }
  }
  async function enqueueEvent(
    generation?: string,
    status: "completed" | "failed" = "completed",
  ) {
    if (
      !run ||
      run.stopped ||
      committedEnrolled ||
      runReadOnly ||
      plainEvaluationDispatchBlocked(generation)
    )
      return;
    const targetRunId = run.run_id;
    // Both queue routes return a receipt for the requesting editor and run.
    const editorAtRequest = editorLoad.current;
    const enqueueIsCurrent = () =>
      editorAtRequest === editorLoad.current &&
      activeRunId.current === targetRunId;
    if (!enqueueIsCurrent()) return;
    try {
      const data = JSON.parse(evaluation) as Evaluation;
      const answer = await strategyRequest<InboxReceipt>(
        "/dry-runs/" +
          enc(targetRunId) +
          (generation ? "/inbox-refresh/" + enc(generation) : "/inbox"),
        "POST",
        generation ? { status, event: { ...data, refresh: null } } : data,
      );
      if (!enqueueIsCurrent()) return;
      if (answer?.event_id !== data.event_id)
        throw Error("대기열 이벤트 ID 확인 불가");
      setReceipt(answer);
    } catch (error) {
      if (enqueueIsCurrent()) throw error;
    }
  }
  async function stopRun() {
    if (!run || run.stopped || runReadOnly) return;
    const targetRunId = run.run_id;
    const editorAtRequest = editorLoad.current;
    const stopIsCurrent = () =>
      editorAtRequest === editorLoad.current &&
      activeRunId.current === targetRunId;
    if (!stopIsCurrent()) return;
    try {
      const stopped = await strategyRequest<RunState>(
        "/dry-runs/" + enc(targetRunId) + "/stop",
        "POST",
      );
      if (!stopIsCurrent()) return;
      if (stopped?.run_id !== targetRunId) throw Error("실행 ID 확인 불가");
      if (stopped.stopped !== true) throw Error("중단 상태 확인 불가");
      setRun(stopped);
      const nextClock = await strategyRequest<ClockStatus>(
        "/dry-runs/" + enc(targetRunId) + "/clock",
      );
      if (stopIsCurrent()) setClock(nextClock);
    } catch (error) {
      if (stopIsCurrent()) throw error;
    }
  }
  async function enrollClock() {
    if (!run || run.stopped || runReadOnly || committedEnrolled) return;
    const targetRunId = run.run_id;
    const editorAtRequest = editorLoad.current;
    const enrollmentIsCurrent = () =>
      editorAtRequest === editorLoad.current &&
      activeRunId.current === targetRunId;
    if (
      !enrollmentIsCurrent() ||
      !window.confirm(
        "이 합성 실행에 실제 UTC 시계 기반 리셋·갱신 만료만 활성화합니다. 과거 시각 재생은 허용되지 않으며, 해제하려면 Stop 후 새 실행을 시작해야 합니다. 계속하시겠습니까?",
      )
    )
      return;
    try {
      const nextClock = await strategyRequest<ClockStatus>(
        "/dry-runs/" + enc(targetRunId) + "/clock",
        "POST",
      );
      if (!enrollmentIsCurrent()) return;
      setClock(nextClock);
      setEvaluation("");
    } catch (error) {
      if (enrollmentIsCurrent()) throw error;
    }
  }
  async function previewMigration() {
    invalidateMigration();
    const submitted = migrationRevision.current;
    try {
      const report = await strategyRequest<MigratedDraft>(
        "/workflow-migration",
        "POST",
        {
          source_json: json,
          new_workflow_id: newId("workflow"),
          mappings: JSON.parse(mapping),
        },
      );
      if (submitted === migrationRevision.current) setMigration(report);
    } catch (error) {
      if (submitted === migrationRevision.current) throw error;
    }
  }
  async function saveVersion() {
    const expected = saved?.data.workflow_version ?? draftBase;
    const definition = { ...draft, workflow_version: expected + 1 };
    let owningEditor: number | null = editorLoad.current;
    setReferenceRevision((n) => n + 1);
    try {
      const record = await strategyRequest<GraphRecord>(
        "/workflows/" + enc(definition.workflow_id),
        "PUT",
        { expected_version: expected, definition },
      );
      if (owningEditor === editorLoad.current) {
        if (
          record?.data?.workflow_id !== definition.workflow_id ||
          record.data.workflow_version !== definition.workflow_version
        )
          throw Error("저장 버전 확인 불가");
        load(record.data, record);
        // This saved editor owns its refresh even though load advances the epoch.
        owningEditor = editorLoad.current;
      } else {
        owningEditor = null;
      }
      // A valid save still changes the shared catalogue.
      await list();
    } catch (error) {
      if (owningEditor === editorLoad.current) throw error;
    }
  }
  async function readOrdinaryHistory(after?: number) {
    if (!run || activeRunId.current !== run.run_id) return;
    const targetRunId = run.run_id;
    const editorAtRequest = editorLoad.current;
    const request = historyReads.begin(after);
    if (request === null) return;
    setHistoryPaging(after !== undefined);
    if (after !== undefined) setError("");

    const historyIsCurrent = () =>
      editorAtRequest === editorLoad.current &&
      activeRunId.current === targetRunId &&
      historyReads.current(request);
    try {
      const page = await strategyRequest<EvaluationPage>(
        "/dry-runs/" +
          enc(targetRunId) +
          "/evaluations" +
          (after === undefined ? "" : "?after=" + after),
      );
      if (!historyIsCurrent()) return;
      const accepted = checkedOrdinaryHistoryPage(page, targetRunId, after);
      if (!historyReads.accept(request, accepted.next_cursor)) return;
      setHistory(accepted.data);
      setOrdinaryHistoryCursor(accepted.next_cursor);
    } catch (error) {
      if (!historyIsCurrent()) return;
      if (after === undefined) throw error;
      setError(message(error));
    } finally {
      if (historyReads.finish(request)) setHistoryPaging(false);
    }
  }
  async function startRun() {
    if (!saved || registeredDraft || runReadOnly) return;
    clearOpenedRun();
    // A reservation may already be pinned even if import fails.
    setReferenceRevision((n) => n + 1);
    const id = newId("run");
    const editorAtRequest = editorLoad.current;
    const attemptAtRequest = runOpenAttempt.current;
    const startIsCurrent = () =>
      editorAtRequest === editorLoad.current &&
      attemptAtRequest === runOpenAttempt.current;
    setRunId(id);
    try {
      const value = await strategyRequest<RunState>("/dry-runs", "POST", {
        run_id: id,
        workflow_id: saved.data.workflow_id,
        workflow_version: saved.data.workflow_version,
        approval_hash: saved.approval_hash,
      });
      if (!startIsCurrent()) return;
      if (value?.run_id !== id) throw Error("실행 ID 확인 불가");
      setRun(value);
      setCanvasRun({ id, definition: saved });
      setCommittedEnrolled(false);
      setRunLifecycle(null);
      setClock(null);
      setReceipt(null);
      setResult(null);
      invalidateOrdinaryHistoryPage();
      setHistory([]);
    } catch (error) {
      if (startIsCurrent()) throw error;
    }
  }
  function openRun(id: string, row?: RunSummary) {
    if (busy || runOpening.current || (!row && !id)) return;
    clearOpenedRun();
    if (
      row &&
      (typeof id !== "string" ||
        id !== id.trim() ||
        !/^[A-Za-z0-9_.:-]{1,128}$/.test(id))
    ) {
      setError("실행 ID 확인 불가");
      return;
    }
    runOpening.current = true;
    const request = {
      attempt: runOpenAttempt.current,
      row: row
        ? { workflowId: row.workflow_id, version: row.workflow_version }
        : undefined,
    };
    void act(async () => {
      try {
        await readRunDetail(id, request);
      } finally {
        runOpening.current = false;
      }
    });
  }
  function refreshCurrentRun() {
    if (
      busy ||
      runOpening.current ||
      !run ||
      !saved ||
      activeRunId.current !== run.run_id
    )
      return;
    runOpening.current = true;
    const request = { attempt: runOpenAttempt.current, refresh: saved };
    void act(async () => {
      try {
        await readRunDetail(run.run_id, request);
      } finally {
        runOpening.current = false;
      }
    });
  }
  async function readRunDetail(
    id: string,
    opening: { attempt: number } & (
      | { row?: { workflowId: string; version: number } }
      | { refresh: GraphRecord }
    ),
  ) {
    const loadAtRequest = editorLoad.current;
    const revisionAtRequest = draftRevision.current;
    const inputAtRequest = runIdInput.current;
    const row = "row" in opening ? opening.row : undefined;
    const refresh = "refresh" in opening ? opening.refresh : null;
    const openingIsCurrent = () =>
      opening.attempt === runOpenAttempt.current &&
      loadAtRequest === editorLoad.current &&
      (refresh
        ? activeRunId.current === id
        : revisionAtRequest === draftRevision.current &&
          (row !== undefined || inputAtRequest === runIdInput.current));
    let detail: RunDetail;
    try {
      detail = await strategyRequest<RunDetail>(
        "/dry-runs/" + enc(id) + "/detail",
      );
    } catch (error) {
      if (!openingIsCurrent()) return;
      throw error;
    }
    if (!openingIsCurrent()) return;
    if (detail?.state?.run_id !== id) throw Error("실행 ID 확인 불가");

    let accepted: typeof openedRun = null;
    if (row || refresh) {
      const definition = detail.definition;
      const pin = {
        workflow_id: definition?.data?.workflow_id,
        workflow_version: definition?.data?.workflow_version,
        approval_hash: definition?.approval_hash,
      };
      if (
        definition?.data?.mode !== "DRY_RUN" ||
        definition.data.fixture_only !== true ||
        !validSavedWorkflowPin(pin) ||
        pin.approval_hash.length !== 64 ||
        pin.workflow_id !== pin.workflow_id.trim() ||
        (row &&
          (pin.workflow_id !== row.workflowId ||
            pin.workflow_version !== row.version)) ||
        (refresh &&
          (pin.workflow_id !== refresh.data.workflow_id ||
            pin.workflow_version !== refresh.data.workflow_version ||
            pin.approval_hash !== refresh.approval_hash))
      )
        throw Error("실행 고정 버전 확인 불가");
      if (row) accepted = { run_id: id, ...pin };
    }
    if (!refresh) {
      load(detail.definition.data, detail.definition);
      setRunId(id);
      setEvaluation("");
    } else {
      invalidateOrdinaryHistoryPage();
    }
    setRun(detail.state);
    if (accepted) setOpenedRun(accepted);
    setCanvasRun({ id, definition: refresh ?? detail.definition });
    setCommittedEnrolled(detail.committed_enrolled === true);
    setRunLifecycle({
      reservation_status: detail.reservation_status,
      definition_archived: detail.definition_archived,
    });
    setClock(detail.clock);
    setResult(detail.state.stopped ? null : detail.latest);
    if (detail.latest) {
      const latest = detail.latest;
      setHistory((old) =>
        refresh
          ? [
              ...old.filter(
                (r) =>
                  r.state.run_id === id &&
                  r.state.evaluation_seq !== latest.state.evaluation_seq,
              ),
              latest,
            ].sort((a, b) => a.state.evaluation_seq - b.state.evaluation_seq)
          : [latest],
      );
    }
  }
  const canvasEvaluation =
    saved &&
    run &&
    result &&
    canvasRun?.id === run.run_id &&
    canvasRun.definition.approval_hash === saved.approval_hash &&
    canvasRun.definition.data.workflow_id === saved.data.workflow_id &&
    canvasRun.definition.data.workflow_version ===
      saved.data.workflow_version &&
    run.run_id === result.state.run_id &&
    run.evaluation_seq === result.state.evaluation_seq &&
    run.stopped === false &&
    result.state.stopped === false &&
    sameDefinition(draft, saved.data)
      ? result
      : undefined;
  const canvasResult = canvasEvaluation?.nodes;
  const canvasStamp =
    canvasEvaluation && canvasResult
      ? canvasEvaluationStamp(
          canvasEvaluation.state.evaluation_seq,
          canvasEvaluation.state.evaluation_at,
        )
      : null;
  const flowNodes = useMemo(
    () =>
      draft.nodes.map<CanvasNode>((n, i) => ({
        id: n.node_id,
        type: "workflow",
        measured: measured.get(n.node_id),
        selected: selectedIds.includes(n.node_id),
        position: draftNodePosition(draft.presentation, n.node_id, i),
        data: {
          title: n.node_id.slice(0, 12),
          kind: n.node_type,
          result: canvasResult?.[n.node_id]?.effective,
          caseCount: n.node_type === "switch" ? n.config.case_count : undefined,
          selectedPort: canvasResult?.[n.node_id]?.selected_port,
          reference: appliedWorkflowReference(draft.workflow_id, n),
          referenceName: n.node_id === selected ? selectedChildName : undefined,
        },
      })),
    [
      draft.nodes,
      draft.workflow_id,
      draft.presentation,
      selected,
      selectedIds,
      selectedChildName,
      canvasResult,
      measured,
    ],
  );
  return (
    <div className="dashboard-view">
      <div className="page-heading">
        <div>
          <p className="eyebrow">PHASE 3 / DRY_RUN</p>
          <h1>워크플로</h1>
          <p>버전 정의 · 합성 평가 · 실제 매수/매도 호출 없음</p>
        </div>
      </div>
      {error && (
        <p role="alert" className="strategy-error">
          {error}
        </p>
      )}
      <RunMonitor
        disabled={busy}
        openedRun={displayedOpenRun}
        onSelect={(row) => openRun(row.run_id, row)}
      />
      <RunReservations
        disabled={busy}
        onChange={() => setReferenceRevision((n) => n + 1)}
      />
      <section className="panel strategy-stack">
        <div className="strategy-toolbar">
          <input
            aria-label="Workflow 검색"
            value={search}
            disabled={busy}
            onChange={(e) => {
              invalidateCatalog();
              drag.current = null;
              setSearch(e.target.value);
            }}
          />
          <button disabled={busy} onClick={() => void act(() => list())}>
            검색
          </button>
          <button onClick={() => load(initialGraph(), null)}>
            새 Workflow
          </button>
          {items.map((r) => (
            <button key={r.data.workflow_id} onClick={() => load(r.data, r)}>
              {r.data.name} v{r.data.workflow_version}
            </button>
          ))}
          {cursor && (
            <button
              disabled={busy}
              onClick={() => void act(() => list(cursor))}
            >
              더 보기
            </button>
          )}
        </div>
        <details>
          <summary>Workflow 템플릿</summary>
          <div className="strategy-stack">
            <p>
              합성 DRY_RUN 전용 예시입니다. 열기만 해서는 저장하거나 실행하지
              않습니다.
            </p>
            <div className="strategy-toolbar">
              <label>
                기본 템플릿
                <select
                  aria-label="기본 템플릿"
                  value={templateId}
                  disabled={busy}
                  onChange={(e) => setTemplateId(e.target.value)}
                >
                  <option value="">템플릿 선택</option>
                  {workflowTemplates.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.name}
                    </option>
                  ))}
                </select>
              </label>
              <button disabled={busy || !template} onClick={openTemplate}>
                템플릿으로 새 초안 열기
              </button>
            </div>
            {template && <small>{template.description}</small>}
          </div>
        </details>
        <label>
          Workflow 이름
          <input
            value={draft.name}
            onChange={(e) => edit({ ...draft, name: e.target.value })}
          />
        </label>
        <div className="strategy-toolbar">
          <label>
            리셋 거래일 수
            <input
              type="number"
              min={1}
              max={250}
              value={draft.reset_policy.business_days}
              onChange={(e) =>
                edit({
                  ...draft,
                  reset_policy: {
                    ...draft.reset_policy,
                    business_days: Number(e.target.value),
                  },
                })
              }
            />
          </label>
          <label>
            기준 캘린더
            <select
              value={draft.reset_policy.calendar_version}
              onChange={(e) =>
                edit({
                  ...draft,
                  reset_policy: {
                    ...draft.reset_policy,
                    calendar_version: e.target.value,
                  },
                })
              }
            >
              <option value="xnys_regular_2024_2028_reviewed_20261129">
                XNYS 2024–2028
              </option>
              <option value="fixture-1">기존 fixture 2024–2026</option>
              <option value="us_equity_regular_2024_2026_reviewed_20261127">
                기존 검수 2024–2026
              </option>
            </select>
          </label>
          <label>
            실행 정책
            <select
              value={draft.execution_policy ?? "once"}
              onChange={(e) =>
                edit({
                  ...draft,
                  execution_policy:
                    e.target.value === "repeat_per_activation"
                      ? "repeat_per_activation"
                      : e.target.value === "repeat_per_cycle"
                        ? "repeat_per_cycle"
                        : "once",
                })
              }
            >
              <option value="once">노드당 1회</option>
              <option value="repeat_per_cycle">
                리셋 주기당 1회 (누적 한도 유지)
              </option>
              <option value="repeat_per_activation">
                유효 FALSE 후 재활성화 (합성 DRY_RUN, 누적 한도 유지)
              </option>
            </select>
          </label>
        </div>
        <div className="strategy-toolbar">
          <input
            aria-label="노드 검색"
            placeholder="노드 종류 검색"
            value={paletteSearch}
            onChange={(e) => setPaletteSearch(e.target.value)}
          />
          <select
            aria-label="노드 종류"
            value={selectedKind ?? ""}
            disabled={!selectedKind}
            onChange={(e) => setKind(e.target.value as Kind)}
          >
            {!selectedKind && <option value="">검색 결과 없음</option>}
            {matchingKinds.map((k) => (
              <option key={k}>{k}</option>
            ))}
          </select>
          <button
            disabled={!selectedKind}
            onClick={() => selectedKind && add(selectedKind)}
          >
            노드 추가
          </button>
          <span
            className="strategy-drag-source"
            aria-disabled={!selectedKind || busy}
            draggable={!!selectedKind && !busy}
            onDragStart={(e) => {
              if (
                !selectedKind ||
                !beginNodeDrag(e.dataTransfer, {
                  kind: "palette",
                  nodeType: selectedKind,
                })
              )
                e.preventDefault();
            }}
            onDragEnd={() => {
              drag.current = null;
            }}
          >
            캔버스로 끌기
          </span>
          <button
            disabled={busy || !past.length}
            onClick={() => moveDraftHistory("undo")}
          >
            실행 취소
          </button>
          <button
            disabled={busy || !future.length}
            onClick={() => moveDraftHistory("redo")}
          >
            다시 실행
          </button>
          <button
            disabled={!selected}
            onClick={() => {
              const n = draft.nodes.find((n) => n.node_id === selected);
              if (n) add(n.node_type, n);
            }}
          >
            노드 복제
          </button>
          <button
            disabled={!selectedIds.length}
            onClick={() => removeNodes(selectedIds)}
          >
            노드 삭제
          </button>
          <button
            disabled={busy || selectedIds.length < 2}
            onClick={() => alignNodes("x")}
          >
            왼쪽 정렬
          </button>
          <button
            disabled={busy || selectedIds.length < 2}
            onClick={() => alignNodes("y")}
          >
            위쪽 정렬
          </button>
          <button disabled={busy || !selectedIds.length} onClick={copyNodes}>
            선택 복사
          </button>
          <button
            disabled={busy || !clipboard?.nodes.length}
            onClick={pasteNodes}
          >
            붙여넣기
          </button>
          <label>
            <input
              type="checkbox"
              checked={snap}
              onChange={(e) => setSnap(e.target.checked)}
            />{" "}
            격자 스냅
          </label>
          <small>Ctrl/Shift로 다중 선택 · 선택 {selectedIds.length}개</small>
          <button
            onClick={() =>
              load(
                {
                  ...draft,
                  workflow_id: newId("workflow"),
                  workflow_version: 1,
                  name: clonedWorkflowName(draft.name),
                },
                null,
              )
            }
          >
            Workflow 복제
          </button>
          <WorkflowValidation
            key={JSON.stringify([
              validationRevision,
              selectedIds,
              draftBase,
              registeredDraft?.draft_id,
              registeredDraft?.revision,
            ])}
            disabled={busy}
            definition={draft}
          />
          <button disabled={busy} onClick={() => void act(saveVersion)}>
            버전 저장
          </button>
        </div>
        {saved && (
          <WorkflowReferences
            key={JSON.stringify([
              saved.data.workflow_id,
              saved.data.workflow_version,
              saved.approval_hash,
              referenceRevision,
            ])}
            workflowId={saved.data.workflow_id}
            version={saved.data.workflow_version}
            approvalHash={saved.approval_hash}
            disabled={busy}
            onRetirementPending={setRetirementPending}
            onRetired={() =>
              void act(async () => {
                load(initialGraph(), null);
                await list();
              })
            }
          />
        )}
        <ServerDrafts
          key={draft.workflow_id + ":" + draftBase}
          graph={draft}
          baseVersion={saved?.data.workflow_version ?? draftBase}
          registered={registeredDraft}
          disabled={busy}
          onOpen={(record) => {
            load(record.definition, null);
            setDraftBase(record.base_version);
            setRegisteredDraft(record);
            setReferenceRevision((r) => r + 1);
          }}
          onRegister={(record) => {
            setRegisteredDraft(record);
            setReferenceRevision((r) => r + 1);
          }}
          onClose={(id) => {
            setRegisteredDraft((r) => (r?.draft_id === id ? null : r));
            setReferenceRevision((r) => r + 1);
          }}
        />
        <div className="workflow-editor">
          <div
            className="workflow-canvas"
            role="region"
            aria-label="Workflow 캔버스"
            aria-keyshortcuts="Control+C Meta+C Control+V Meta+V Control+Z Meta+Z Control+Shift+Z Meta+Shift+Z Control+Y"
            tabIndex={0}
            onKeyDown={onCanvasKeyDown}
            onDragOver={(e) => {
              if (
                !flow ||
                busy ||
                !canDropNodeDrag(drag.current, e.dataTransfer, dragContext)
              )
                return;
              e.preventDefault();
              e.dataTransfer.dropEffect = "copy";
            }}
            onDrop={(e) => {
              const payload = takeNodeDrag(drag, e.dataTransfer, dragContext);
              if (!payload || !flow || busy) return;
              const position = flow.screenToFlowPosition({
                x: e.clientX,
                y: e.clientY,
              });
              if (!Number.isFinite(position.x) || !Number.isFinite(position.y))
                return;
              e.preventDefault();
              if (payload.kind === "saved") insertSaved(payload.pin, position);
              else if (palette.includes(payload.nodeType))
                add(payload.nodeType, undefined, position);
            }}
          >
            <small className="workflow-path-legend">
              {canvasResult ? (
                <>
                  마지막 합성 평가
                  {canvasStamp && (
                    <>
                      {" #" + canvasStamp.ordinal + " · "}
                      {canvasStamp.at ? (
                        <>
                          서버 평가 시각{" "}
                          <time dateTime={canvasStamp.at}>
                            {canvasStamp.at}
                          </time>
                        </>
                      ) : (
                        "평가 시각 확인 불가"
                      )}
                    </>
                  )}
                  {" · 녹색: 평가 경로 · 점선: 미선택 · 회색: 미평가"}
                </>
              ) : (
                "미평가 · 고정 정의와 일치하는 평가만 표시"
              )}
              {
                " · 캔버스에서 Ctrl/Cmd+C 복사 · Ctrl/Cmd+V 붙여넣기 (편집기 내부)"
              }
              {
                " · Ctrl/Cmd+Z 실행 취소 · Ctrl/Cmd+Shift+Z 또는 Ctrl+Y 다시 적용"
              }
            </small>
            <ReactFlow<CanvasNode>
              nodes={flowNodes}
              edges={draft.edges.map((e) => {
                const status = edgeStatus(draft, e, canvasResult);
                const label = canvasBranchLabel(e, status);
                return {
                  id: e.edge_id,
                  source: e.source_node_id,
                  target: e.target_node_id,
                  sourceHandle: e.source_port,
                  targetHandle: e.target_port,
                  markerEnd: {
                    type: MarkerType.ArrowClosed,
                    color: status === "evaluated" ? "#47ad8e" : "#64748b",
                  },
                  label,
                  ariaLabel:
                    e.source_node_id +
                    " → " +
                    e.target_node_id +
                    (label ? " · " + label : ""),
                  className: "workflow-path-" + status,
                  animated:
                    status === "evaluated" && e.source_port !== "result",
                };
              })}
              nodeTypes={nodeTypes}
              onInit={setFlow}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnectStart={() => {
                pointerConnectLoad.current = editorLoad.current;
              }}
              onConnectEnd={() => {
                pointerConnectLoad.current = null;
              }}
              onClickConnectStart={() => {
                clickConnectLoad.current = editorLoad.current;
              }}
              onClickConnectEnd={() => {
                clickConnectLoad.current = null;
              }}
              onConnect={(connection) => {
                const outcome = connect(connection);
                if (outcome.status === "rejected") setError(outcome.reason);
              }}
              onBeforeDelete={async ({ nodes, edges }) => {
                removeNodes(
                  nodes.map((n) => n.id),
                  edges.map((e) => e.id),
                );
                return false;
              }}
              snapToGrid={snap}
              snapGrid={[15, 15]}
              fitView
              colorMode="dark"
              deleteKeyCode={["Backspace", "Delete"]}
            >
              <Background />
              <Controls />
              <MiniMap />
            </ReactFlow>
          </div>
          <div className="strategy-stack">
            <SavedWorkflowInsert
              key={dragContext}
              items={catalogReady ? items : []}
              parentId={draft.workflow_id}
              disabled={busy || draft.nodes.length >= 100}
              onInsert={insertSaved}
              onDrag={(transfer, pin) =>
                beginNodeDrag(transfer, { kind: "saved", pin })
              }
              onFinishDrag={finishSavedDrag}
            />
            <details>
              <summary>포트 연결</summary>
              <WorkflowPortConnection
                key={JSON.stringify([
                  draft.workflow_id,
                  draft.workflow_version,
                  referenceRevision,
                  draft.nodes.map((node) => [
                    node.node_id,
                    node.node_type,
                    node.node_type === "switch" ? node.config.case_count : null,
                  ]),
                ])}
                definition={draft}
                draftRevision={validationRevision}
                disabled={busy}
                onConnect={(connection) => connect(connection, true)}
              />
              <WorkflowPortDisconnection
                edges={draft.edges}
                draftRevision={validationRevision}
                disabled={busy}
                onDisconnect={disconnect}
              />
            </details>
            <h3>노드 설정</h3>
            <p>{selected ?? "노드 선택"}</p>
            {selectedNode && (
              <NodeSettings
                key={selectedNode.node_id}
                workflowId={draft.workflow_id}
                kind={selectedNode.node_type}
                value={config}
                onChange={(value) => {
                  setConfig(value);
                  invalidateValidation();
                }}
                onApply={(value) => {
                  try {
                    if (selected) edit(replaceConfig(draft, selected, value));
                    setError("");
                  } catch (e) {
                    setError(message(e));
                  }
                }}
              />
            )}
            {selectedNode?.node_type === "sequence" && (
              <SequenceInputOrder
                definition={draft}
                nodeId={selectedNode.node_id}
              />
            )}
            {selectedNode?.node_type === "workflow_condition" && (
              <WorkflowChildPreview
                key={JSON.stringify([
                  draft.workflow_id,
                  draft.workflow_version,
                  referenceRevision,
                  selectedNode.node_id,
                ])}
                pin={selectedNode.config}
                parentWorkflowId={draft.workflow_id}
                disabled={busy}
                onExactName={(name) => {
                  if (childNameScope !== currentChildNameScope.current) return;
                  setChildName(
                    name && childNameScope
                      ? { scope: childNameScope, name }
                      : null,
                  );
                }}
              />
            )}
            <label>
              위험 정책 JSON
              <textarea
                rows={6}
                value={risk}
                onChange={(e) => {
                  setRisk(e.target.value);
                  invalidateValidation();
                }}
              />
            </label>
            <button
              onClick={() => {
                try {
                  edit({ ...draft, risk: JSON.parse(risk) as Graph["risk"] });
                } catch (e) {
                  setError(message(e));
                }
              }}
            >
              위험 정책 적용
            </button>
          </div>
        </div>
        <label>
          Workflow JSON 가져오기 / 내보내기
          <textarea
            rows={5}
            value={json}
            onChange={(e) => {
              setJson(e.target.value);
              invalidateMigration();
              invalidateValidation();
            }}
          />
        </label>
        <div className="strategy-toolbar">
          <button
            onClick={() => {
              setJson(pretty(draft));
              invalidateMigration();
            }}
          >
            JSON 내보내기
          </button>
          <button
            onClick={() => {
              try {
                const next = JSON.parse(json) as Graph;
                if (
                  next.schema_version !== 2 ||
                  next.mode !== "DRY_RUN" ||
                  next.fixture_only !== true ||
                  typeof next.name !== "string" ||
                  !Array.isArray(next.nodes) ||
                  !Array.isArray(next.edges) ||
                  next.nodes.some(
                    (n) =>
                      !n ||
                      typeof n.node_id !== "string" ||
                      !palette.includes(n.node_type),
                  )
                )
                  throw Error("Workflow v2 합성 계약 필요");
                load(
                  {
                    ...next,
                    workflow_id: newId("workflow"),
                    workflow_version: 1,
                  },
                  null,
                );
              } catch (e) {
                setError(message(e));
              }
            }}
          >
            새 Workflow로 가져오기
          </button>
        </div>
        <details>
          <summary>v1 → v2 신규 초안 변환</summary>
          <p>
            위 JSON에 v1 원본을 입력하고 각 indicator_id에 대한 합성 series_id와
            unit을 지정합니다. 원본 및 승인된 실행은 변경하지 않습니다.
          </p>
          <label>
            지표 매핑 JSON
            <textarea
              rows={4}
              value={mapping}
              onChange={(e) => {
                setMapping(e.target.value);
                invalidateMigration();
              }}
              placeholder='[{"indicator_id":"VIX","series_id":"fixture-vix","unit":"index"}]'
            />
          </label>
          <button
            disabled={busy || !json}
            onClick={() => void act(previewMigration)}
          >
            v1 변환 검토
          </button>
          {migration && (
            <div className="strategy-stack">
              <p>
                원본 {migration.source_workflow_id} v{migration.source_version}{" "}
                · {migration.source_approval_hash}
              </p>
              <p>
                신규 초안 해시 {migration.draft_approval_hash} · 미저장 · 주문
                한도 0
              </p>
              <small>
                기존 숫자 threshold를 문자열로 변환합니다. 매핑은 실제 시장
                데이터 권한이 아니며 새 버전의 명시 저장이 필요합니다.
              </small>
              <button
                disabled={busy}
                onClick={() => {
                  load(migration.draft, null);
                }}
              >
                변환 초안 열기
              </button>
            </div>
          )}
        </details>
      </section>
      <section className="panel strategy-stack">
        <h2>DRY_RUN 실행 및 이력</h2>
        <p>
          저장된 버전만 실행합니다. 명시적 합성 이벤트와 갱신 응답을 사용하며
          외부 주문을 제출하지 않습니다.
        </p>
        {saved && (
          <p>
            고정 버전 v{saved.data.workflow_version} · {saved.approval_hash}
          </p>
        )}
        <div className="strategy-toolbar">
          <button
            disabled={!saved || busy || registeredDraft !== null || runReadOnly}
            onClick={() => void act(startRun)}
          >
            합성 실행 시작
          </button>
          <input
            aria-label="실행 ID"
            value={runId}
            onChange={(e) => setRunId(e.target.value)}
          />
          <button
            disabled={busy || !runId}
            onClick={() => openRun(runIdInput.current.value)}
          >
            실행 조회
          </button>
          <button
            disabled={!run || busy || run.stopped || runReadOnly}
            onClick={() => void act(stopRun)}
          >
            Stop
          </button>
        </div>
        {run && (
          <p>
            실행 {run.run_id} ·{" "}
            {run.stopped
              ? "STOPPED"
              : committedEnrolled
                ? "COMMITTED CONDITION"
                : clock?.status === "active"
                  ? "WALL CLOCK FIXTURE"
                  : clock?.status === "failed"
                    ? "CLOCK BLOCKED"
                    : "MANUAL FIXTURE"}{" "}
            · {committedEnrolled ? "합성 원장" : "평가"} #{run.evaluation_seq} ·
            의도 {run.emitted.length}개 · 주기 {run.reset_epoch}
          </p>
        )}
        {run && runReadOnly && (
          <div className="strategy-stack">
            <strong>
              {run.stopped && committedEnrolled
                ? "중단된 확정 실행 · 기록 조회 전용"
                : "실행 기록 조회 전용"}
            </strong>
            {released && <small>예약 참조 해제</small>}
            {archived && <small>고정 정의 보관됨</small>}
            <small>
              새로 실행하려면 목록에서 실행 가능한 정의를 선택하세요.
            </small>
          </div>
        )}
        {run?.cycle && (
          <p>
            주기 시작 {run.cycle.first_open} · 종료 {run.cycle.last_close} (UTC)
          </p>
        )}
        {run && (
          <RunLiveMonitor
            key={"live:" + run.run_id}
            runId={run.run_id}
            pinned={saved ?? undefined}
            suppressLevelComparison={
              runReadOnly || run.stopped !== false || committedEnrolled
            }
            onCommitted={setCommittedEnrolled}
            onOrdinaryStop={onOrdinaryStop}
          />
        )}
        {run && !committedEnrolled && (
          <MarketCapture
            key={"capture:" + run.run_id}
            runId={run.run_id}
            stopped={run.stopped || runReadOnly}
            disabled={busy}
          />
        )}
        {run && !committedEnrolled && (
          <div className="strategy-stack">
            <div className="strategy-toolbar">
              <button
                disabled={
                  busy ||
                  run.stopped ||
                  runReadOnly ||
                  (clock !== null && clock.status !== "manual")
                }
                onClick={() => void act(enrollClock)}
              >
                시계 Worker 활성화
              </button>
              <button disabled={busy || !saved} onClick={refreshCurrentRun}>
                시계 및 실행 상태 조회
              </button>
            </div>
            {clock && (
              <p>
                시계: {clock.status} · 다음 기한 {clock.next_due ?? "-"} ·
                마지막 처리 {clock.last_tick ?? "-"} (UTC)
                {clock.due_now ? " · 처리 대기(Worker 동작 미확인)" : ""}
                {clock.reason ? " · " + clock.reason : ""}
              </p>
            )}
            <small>
              독립 Worker는 리셋과 갱신 만료만 처리합니다. 시장 데이터를
              수집하거나 주문을 만들지 않습니다.
            </small>
          </div>
        )}
        {committedEnrolled ? (
          <small>
            확정 시장 조건 전용 실행 · 합성 평가 및 별도 스냅샷 입력 불가
          </small>
        ) : (
          <>
            {Object.values(run?.pending ?? {}).map((req) => (
              <div key={req.generation} className="strategy-toolbar">
                <small>
                  대기 중인 갱신 {req.node_id} · {req.deadline_at}
                </small>
                <button
                  disabled={busy || !evaluation || run?.stopped || runReadOnly}
                  onClick={() => void act(() => evaluateEvent(req.generation))}
                >
                  합성 갱신 완료
                </button>
                <button
                  disabled={busy || !evaluation || run?.stopped || runReadOnly}
                  onClick={() =>
                    void act(() => evaluateEvent(req.generation, "failed"))
                  }
                >
                  합성 갱신 실패
                </button>
                <button
                  disabled={
                    busy ||
                    !evaluation ||
                    run?.stopped ||
                    runReadOnly ||
                    clock?.status === "active" ||
                    receiptPending
                  }
                  onClick={() => void act(() => enqueueEvent(req.generation))}
                >
                  갱신 대기열 완료
                </button>
              </div>
            ))}
            <div className="strategy-toolbar">
              <button
                disabled={!run || !saved || run.stopped || runReadOnly}
                onClick={exampleEvaluation}
              >
                합성 이벤트 예제
              </button>
              <button
                disabled={
                  !run ||
                  run.stopped ||
                  runReadOnly ||
                  !evaluation ||
                  busy ||
                  plainEvaluationBlocked
                }
                onClick={() => void act(() => evaluateEvent())}
              >
                평가
              </button>
              <button
                disabled={
                  !run ||
                  run.stopped ||
                  runReadOnly ||
                  !evaluation ||
                  busy ||
                  plainEvaluationBlocked ||
                  clock?.status === "active" ||
                  receiptPending
                }
                onClick={() => void act(() => enqueueEvent())}
              >
                합성 평가 대기열 등록
              </button>
              <button
                disabled={!run || busy}
                onClick={() => void act(readOrdinaryHistory)}
              >
                이력 조회
              </button>
              {ordinaryHistoryCursor !== null && (
                <button
                  disabled={!run || busy || historyPaging}
                  onClick={() =>
                    void readOrdinaryHistory(ordinaryHistoryCursor)
                  }
                >
                  다음 이력
                </button>
              )}
            </div>
            <textarea
              aria-label="합성 평가 입력 JSON"
              rows={7}
              value={evaluation}
              onChange={(e) => setEvaluation(e.target.value)}
            />
            {receipt && (
              <p>
                대기열 #{receipt.ordinal} · {receipt.event_id} ·{" "}
                {receipt.status}
                {receipt.evaluation_seq != null
                  ? " · 평가 #" + receipt.evaluation_seq
                  : ""}
                {receipt.reason ? " · " + receipt.reason : ""} · 실행 상태
                조회로 결과 확인
              </p>
            )}
            {result && (
              <>
                <div className="strategy-metrics">
                  {Object.entries(result.nodes ?? {}).map(([id, n]) => (
                    <div key={id}>
                      <small>{id}</small>
                      <strong>
                        {n.raw} / {n.effective}
                      </strong>
                      <span>
                        {n.reason} · hit {n.hits}
                      </span>
                    </div>
                  ))}
                </div>
                {result.refresh_requests.map((r) => (
                  <p key={r.generation}>
                    갱신 요청 {r.generation} · 만료 {r.deadline_at}
                  </p>
                ))}
                <pre>{pretty(result.new_intents)}</pre>
              </>
            )}
            {history.length > 0 && (
              <details>
                <summary>실행 이력 ({history.length})</summary>
                <pre>{pretty(history)}</pre>
              </details>
            )}
          </>
        )}
      </section>
    </div>
  );
}
