import type { GraphNode } from "./strategy-api";
import { ReferencePicker } from "./strategy-reference-picker";

type Kind = GraphNode["node_type"];
type Config = Record<string, unknown>;
type Field = {
  key: string;
  label: string;
  type: "id" | "hash" | "decimal" | "integer" | "select" | "instant";
  options?: readonly string[];
  fallback?: string | number;
  optional?: boolean;
  min?: number;
  max?: number;
};

const id = (key: string, label: string): Field => ({ key, label, type: "id" });
const hash = (key: string, label: string): Field => ({
  key,
  label,
  type: "hash",
});
const decimal = (key: string, label: string, fallback?: string): Field => ({
  key,
  label,
  type: "decimal",
  fallback,
});
const integer = (
  key: string,
  label: string,
  min: number,
  max: number,
  fallback?: number,
): Field => ({ key, label, type: "integer", min, max, fallback });
const select = (
  key: string,
  label: string,
  options: readonly string[],
  fallback?: string,
): Field => ({ key, label, type: "select", options, fallback });
const groupKinds = [
  "group_condition",
  "group_member_condition",
  "group_comparison",
];
const metrics = [
  "GROUP_AVG_RETURN",
  "GROUP_WEIGHTED_RETURN",
  "GROUP_MEDIAN_RETURN",
  "GROUP_UP_COUNT",
  "GROUP_DOWN_COUNT",
  "GROUP_FLAT_COUNT",
  "GROUP_UP_PCT",
  "GROUP_DOWN_PCT",
  "GROUP_FLAT_PCT",
  "GROUP_AVG_UP_RETURN",
  "GROUP_AVG_DOWN_RETURN",
  "GROUP_UP_DOWN_RATIO",
  "GROUP_NET_BREADTH",
  "GROUP_MAX_RETURN",
  "GROUP_MIN_RETURN",
  "GROUP_RETURN_DISPERSION",
  "GROUP_THRESHOLD_COUNT",
  "GROUP_THRESHOLD_PCT",
  "GROUP_RETURN_SPEED",
  "GROUP_COVERAGE",
];

function object(value: unknown): Config | null {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Config)
    : null;
}

function parse(value: string): Config | null {
  try {
    return object(JSON.parse(value));
  } catch {
    return null;
  }
}

function read(config: Config, key: string): unknown {
  const [parent = key, child] = key.split(".");
  return child ? object(config[parent])?.[child] : config[parent];
}

function pin(prefix = "", label = "그룹"): Field[] {
  return [
    id(prefix + "group_id", label + " ID"),
    integer(
      prefix + "group_version",
      label + " 버전",
      1,
      Number.MAX_SAFE_INTEGER,
    ),
    hash(prefix + "group_checksum", label + " 체크섬"),
    hash(prefix + "policy_checksum", label + " 정책 체크섬"),
  ];
}

function fields(kind: Kind, config: Config): Field[] {
  if (kind === "indicator" || groupKinds.includes(kind)) {
    const list: Field[] =
      kind === "indicator"
        ? [id("series_id", "시계열 ID"), id("unit", "단위")]
        : pin();
    if (kind === "group_condition")
      list.push(select("metric", "집계 지표", metrics));
    if (kind === "group_comparison")
      list.push(
        ...pin("benchmark.", "비교 그룹"),
        select("metric", "집계 지표", [
          "GROUP_AVG_RETURN",
          "GROUP_WEIGHTED_RETURN",
          "GROUP_NET_BREADTH",
        ]),
      );
    if (kind === "group_member_condition")
      list.push(
        select(
          "aggregation",
          "구성종목 집계",
          ["ALL", "ANY", "N_OF_M", "PERCENT"],
          "ALL",
        ),
        integer("minimum", "최소 종목 수", 1, 100, 1),
        decimal("percentage", "필요 비율 (%)", "100"),
      );
    list.push(
      select(
        "operator",
        "비교 연산",
        ["GTE", "LTE", "GT", "LT", "EQ", "BETWEEN"],
        "GTE",
      ),
      decimal("threshold", "임계값"),
    );
    if (config.operator === "BETWEEN") list.push(decimal("upper", "상한값"));
    list.push(
      select(
        "trigger",
        "평가 방식",
        [
          "level",
          "cross_up",
          "cross_down",
          ...(kind === "indicator" ? ["change_pct"] : []),
          "reverse_down",
          "reverse_up",
        ],
        "level",
      ),
    );
    if (config.trigger === "reverse_down" || config.trigger === "reverse_up")
      list.push(decimal("reversal", "반전 폭"));
    list.push(integer("freshness_seconds", "신선도 제한 (초)", 1, 86400, 60));
    return list;
  }
  switch (kind) {
    case "workflow_condition":
    case "controlled_loop":
      return [
        id("workflow_id", "참조 Workflow ID"),
        integer(
          "workflow_version",
          "고정 Workflow 버전",
          1,
          Number.MAX_SAFE_INTEGER,
        ),
        hash("approval_hash", "고정 승인 해시"),
        ...(kind === "controlled_loop"
          ? [
              integer("iterations", "반복 횟수", 2, 20),
              integer("timeout_seconds", "시간 제한 (초)", 1, 3600),
            ]
          : []),
      ];
    case "logic":
      return [
        select("operator", "논리 연산", ["AND", "OR", "NOT", "N_OF_M"]),
        integer("minimum", "최소 충족 수", 1, 100, 1),
      ];
    case "latch":
      return [
        integer("hits", "필요 달성 횟수", 1, 100, 1),
        {
          ...integer(
            "expires_seconds",
            "유효 기한 (초, 비우면 리셋까지)",
            1,
            86400,
          ),
          optional: true,
        },
        {
          ...integer("expires_business_days", "유효 기한 (영업일)", 1, 250),
          optional: true,
        },
        {
          key: "expires_at",
          label: "절대 만료 시각 (UTC/오프셋)",
          type: "instant",
          optional: true,
        },
      ];
    case "switch":
      return [integer("case_count", "분기 수", 2, 8, 2)];
    case "join":
      return [select("policy", "합류 정책", ["ALL", "ANY"])];
    case "wait":
      return [integer("seconds", "대기 시간 (초)", 1, 86400)];
    case "timeout":
      return [integer("seconds", "시간 제한 (초)", 1, 86400)];
    case "cooldown":
      return [integer("seconds", "재대기 시간 (초)", 1, 86400)];
    case "intent":
      return [
        id("instrument_id", "의도 대상 종목 ID"),
        id("price_series_id", "가격 시계열 ID"),
        select("side", "주문 의도 방향", ["BUY", "SELL"]),
        decimal("quantity", "수량"),
      ];
    default:
      return [];
  }
}

function fieldValue(config: Config, field: Field): unknown {
  const value = read(config, field.key);
  return value === undefined ? field.fallback : value;
}

// Compare already validated decimal strings without rounding to IEEE-754.
function decimalCompare(left: string, right: string): number {
  const fractionLength = (s: string) => s.split(".")[1]?.length ?? 0;
  const scale = Math.max(fractionLength(left), fractionLength(right));
  const scaled = (s: string) =>
    BigInt(s.replace(".", "")) * 10n ** BigInt(scale - fractionLength(s));
  const a = scaled(left),
    b = scaled(right);
  return a < b ? -1 : a > b ? 1 : 0;
}

function validInstant(value: unknown): boolean {
  if (typeof value !== "string") return false;
  const m =
    /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(Z|[+-]\d{2}:\d{2})$/.exec(
      value,
    );
  if (!m) return false;
  const [year, month, day, hour, minute, second] = m.slice(1, 7).map(Number);
  if (
    !year ||
    !month ||
    month > 12 ||
    !day ||
    hour! > 23 ||
    minute! > 59 ||
    second! > 59
  )
    return false;
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  return day <= days[month - 1]! && Number.isFinite(Date.parse(value));
}

export function configIssue(kind: Kind, value: string): string | null {
  const config = parse(value);
  if (!config) return "노드 설정은 유효한 JSON 객체여야 합니다.";
  const available = fields(kind, config);
  const allowed = new Set(available.map((f) => f.key.split(".")[0]));
  const comparison = kind === "indicator" || groupKinds.includes(kind);
  // The server accepts null for inactive optional comparison fields, but
  // rejects unknown fields (including hypothetical satisfaction_policy).
  if (comparison) {
    allowed.add("upper");
    allowed.add("reversal");
  }
  if (Object.keys(config).some((key) => !allowed.has(key)))
    return "현재 노드 유형에서 지원하지 않는 설정 필드가 있습니다.";
  if (kind === "group_comparison") {
    const benchmark = object(config.benchmark);
    if (
      benchmark &&
      Object.keys(benchmark).some(
        (key) =>
          ![
            "group_id",
            "group_version",
            "group_checksum",
            "policy_checksum",
          ].includes(key),
      )
    )
      return "비교 그룹에 지원하지 않는 설정 필드가 있습니다.";
  }
  for (const field of available) {
    const v = fieldValue(config, field);
    if (field.optional && (v === undefined || v === null)) continue;
    let valid = false;
    switch (field.type) {
      case "id":
        valid = typeof v === "string" && /^[A-Za-z0-9_.:-]{1,128}$/.test(v);
        break;
      case "hash":
        valid = typeof v === "string" && /^[0-9a-f]{64}$/.test(v);
        break;
      case "decimal":
        valid =
          typeof v === "string" &&
          v.length <= 128 &&
          /^-?(0|[1-9][0-9]*)(\.[0-9]+)?$/.test(v);
        break;
      case "integer":
        valid =
          typeof v === "number" &&
          Number.isSafeInteger(v) &&
          v >= field.min! &&
          v <= field.max!;
        break;
      case "select":
        valid = typeof v === "string" && !!field.options?.includes(v);
        break;
      case "instant":
        valid = validInstant(v);
        break;
    }
    if (!valid) return field.label + ": 유효한 값을 입력하세요.";
  }
  if (
    comparison &&
    ((config.operator !== "BETWEEN" && config.upper != null) ||
      (!["reverse_down", "reverse_up"].includes(String(config.trigger)) &&
        config.reversal != null))
  )
    return "현재 연산 또는 평가 방식과 맞지 않는 추가 값이 있습니다.";
  if (
    kind === "latch" &&
    [
      config.expires_seconds,
      config.expires_at,
      config.expires_business_days,
    ].filter((v) => v != null).length > 1
  )
    return "래치 만료 방식은 하나만 선택하세요.";
  if (
    comparison &&
    config.operator === "BETWEEN" &&
    decimalCompare(config.upper as string, config.threshold as string) < 0
  )
    return "상한값은 임계값 이상이어야 합니다.";
  if (
    comparison &&
    ["reverse_down", "reverse_up"].includes(String(config.trigger)) &&
    decimalCompare(config.reversal as string, "0") <= 0
  )
    return "반전 폭은 양수여야 합니다.";
  if (kind === "group_member_condition") {
    const percentage = (config.percentage ?? "100") as string;
    if (
      decimalCompare(percentage, "0") <= 0 ||
      decimalCompare(percentage, "100") > 0
    )
      return "필요 비율은 0 초과 100 이하여야 합니다.";
  }
  if (
    kind === "group_comparison" &&
    config.group_id === read(config, "benchmark.group_id") &&
    config.group_version === read(config, "benchmark.group_version")
  )
    return "같은 그룹의 동일 버전과 비교할 수 없습니다.";
  if (
    kind === "intent" &&
    (decimalCompare(config.quantity as string, "0") <= 0 ||
      decimalCompare(config.quantity as string, "1000000000") > 0)
  )
    return "수량은 0 초과 10억 이하여야 합니다.";
  return null;
}

export function NodeSettings({
  kind,
  value,
  onChange,
  onApply,
  workflowId,
}: {
  kind: Kind;
  value: string;
  onChange: (value: string) => void;
  onApply: (config: GraphNode["config"]) => void;
  workflowId?: string;
}) {
  const config = parse(value);
  const issue = configIssue(kind, value);
  function change(field: Field, raw: string) {
    if (!config) return;
    const next = { ...config };
    const v =
      field.type === "integer"
        ? raw === ""
          ? field.optional
            ? null
            : ""
          : /^\d+$/.test(raw) && Number.isSafeInteger(Number(raw))
            ? Number(raw)
            : raw
        : field.optional && raw === ""
          ? null
          : raw;
    const [parent = field.key, child] = field.key.split(".");
    if (child) next[parent] = { ...object(next[parent]), [child]: v };
    else next[parent] = v;
    if (
      (kind === "indicator" || groupKinds.includes(kind)) &&
      field.key === "operator" &&
      v !== "BETWEEN"
    )
      delete next.upper;
    if (field.key === "trigger" && v !== "reverse_down" && v !== "reverse_up")
      delete next.reversal;
    onChange(JSON.stringify(next, null, 2));
  }
  return (
    <div className="strategy-stack">
      {config &&
        (kind === "workflow_condition" || kind === "controlled_loop") && (
          <ReferencePicker
            kind="workflow"
            label="참조 Workflow"
            currentId={config.workflow_id}
            currentVersion={config.workflow_version}
            excludeId={workflowId}
            onPick={(pin) =>
              onChange(
                JSON.stringify(
                  {
                    ...config,
                    workflow_id: pin.id,
                    workflow_version: pin.version,
                    approval_hash: pin.checksum,
                  },
                  null,
                  2,
                ),
              )
            }
          />
        )}
      {config &&
        groupKinds.includes(kind) &&
        ["", ...(kind === "group_comparison" ? ["benchmark."] : [])].map(
          (prefix) => {
            const current = prefix ? (object(config.benchmark) ?? {}) : config;
            return (
              <ReferencePicker
                key={prefix}
                kind="group"
                label={prefix ? "비교 그룹" : "그룹"}
                currentId={current.group_id}
                currentVersion={current.group_version}
                onPick={(pin) => {
                  const same =
                    current.group_id === pin.id &&
                    current.group_version === pin.version &&
                    current.group_checksum === pin.checksum;
                  const selected = {
                    ...current,
                    group_id: pin.id,
                    group_version: pin.version,
                    group_checksum: pin.checksum,
                    policy_checksum: same ? current.policy_checksum : "",
                  };
                  onChange(
                    JSON.stringify(
                      prefix ? { ...config, benchmark: selected } : selected,
                      null,
                      2,
                    ),
                  );
                }}
              />
            );
          },
        )}
      {config &&
        fields(kind, config).map((field) => {
          const v = fieldValue(config, field);
          const display =
            typeof v === "string" || typeof v === "number" ? String(v) : "";
          return (
            <label key={field.key}>
              {field.label}
              {field.type === "select" ? (
                <select
                  value={display}
                  onChange={(e) => change(field, e.target.value)}
                >
                  {!field.options?.includes(display) && (
                    <option value={display}>선택 필요</option>
                  )}
                  {field.options?.map((o) => (
                    <option key={o} value={o}>
                      {o}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  type={field.type === "integer" ? "number" : "text"}
                  inputMode={field.type === "decimal" ? "decimal" : undefined}
                  min={field.min}
                  max={field.max}
                  step={field.type === "integer" ? 1 : undefined}
                  value={display}
                  onChange={(e) => change(field, e.target.value)}
                />
              )}
            </label>
          );
        })}
      {groupKinds.includes(kind) ||
      kind === "indicator" ||
      kind === "workflow_condition" ||
      kind === "controlled_loop" ? (
        <small>
          CONTINUOUS: 현재 조건 결과를 사용합니다. 달성 후 유지하려면 결과
          포트에 LATCHED 노드를 연결하세요.
        </small>
      ) : kind === "latch" ? (
        <small>
          LATCHED: 초, 영업일(성립 세션부터 포함), 절대 UTC/오프셋 시각 중
          하나만 설정하세요. 모두 비우면 Workflow 리셋까지 유지합니다. 절대 만료
          이후에는 다시 달성하지 않습니다.
        </small>
      ) : null}
      {config && !fields(kind, config).length && (
        <small>추가 설정이 없는 노드입니다.</small>
      )}
      <details>
        <summary>고급 설정 JSON</summary>
        <textarea
          aria-label="노드 설정 JSON"
          rows={9}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      </details>
      {issue && <small role="alert">{issue}</small>}
      <small>
        입력 형식과 지원 범위를 확인합니다. 버전·참조·권한 및 전체 그래프
        유효성은 서버에서 검증합니다.
      </small>
      <button
        disabled={!!issue}
        onClick={() => {
          if (!issue && config) onApply(config as GraphNode["config"]);
        }}
      >
        설정 적용
      </button>
    </div>
  );
}
