import { policyDefaults as defaults } from "./strategy-group-editor";

function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

type Field = keyof typeof defaults;
function field(policy: Record<string, unknown>, key: Field): unknown {
  return Object.hasOwn(policy, key) ? policy[key] : defaults[key];
}

const decimal = (v: unknown): v is string =>
  typeof v === "string" &&
  v.length <= 128 &&
  /^-?(0|[1-9][0-9]*)(\.[0-9]+)?$/.test(v);

function percentage(v: unknown): boolean {
  if (!decimal(v)) return false;
  const negative = v.startsWith("-");
  const [whole = "0", fraction = ""] = v.replace(/^-/, "").split(".");
  const zero = !/[1-9]/.test(whole + fraction);
  if (negative && !zero) return false;
  return whole.length < 3 || (whole === "100" && !/[1-9]/.test(fraction));
}

export function policyIssue(policy: unknown): string | null {
  if (!object(policy)) return "평가 정책 객체가 필요합니다.";
  for (const [key, min, max] of [
    ["max_age_seconds", 1, 86400],
    ["max_skew_seconds", 0, 86400],
    ["min_count", 1, 100],
  ] as const) {
    const value = field(policy, key);
    if (
      typeof value !== "number" ||
      !Number.isInteger(value) ||
      value < min ||
      value > max
    )
      return `${key}: ${min}~${max} 정수를 입력하세요.`;
  }
  for (const key of [
    "min_coverage",
    "min_weight_coverage",
    "epsilon",
  ] as const) {
    if (!percentage(field(policy, key)))
      return `${key}: 0~100 사이의 십진수를 입력하세요.`;
  }
  if (!decimal(field(policy, "threshold")))
    return "threshold: 십진수를 입력하세요.";
  if (typeof field(policy, "partial") !== "boolean")
    return "부분 집계는 참/거짓이어야 합니다.";
  const operator = field(policy, "threshold_operator");
  if (operator !== "GTE" && operator !== "LTE")
    return "임계값 비교 연산자를 확인하세요.";
  const adjustment = field(policy, "adjustment");
  if (adjustment !== "unadjusted" && adjustment !== "split_adjusted")
    return "가격 조정 정책을 확인하세요.";
  return null;
}

export function GroupPolicyEditor({
  text,
  onChange,
}: {
  text: string;
  onChange: (text: string) => void;
}) {
  let input: unknown;
  try {
    input = JSON.parse(text);
  } catch {
    return null;
  }
  if (!object(input) || !object(input.policy)) return null;
  const policy = input.policy;
  const issue = policyIssue(policy);
  const update = (key: Field, value: unknown) =>
    onChange(
      JSON.stringify(
        { ...input, policy: { ...policy, [key]: value } },
        null,
        2,
      ),
    );
  const value = (key: Field) => String(field(policy, key) ?? "");
  const numeric = (key: Field, label: string, integer = false) => (
    <label key={key}>
      {label}
      <input
        value={value(key)}
        inputMode={integer ? "numeric" : "decimal"}
        onChange={(e) => {
          const raw = e.target.value;
          update(
            key,
            integer && /^\d+$/.test(raw) && Number.isSafeInteger(Number(raw))
              ? Number(raw)
              : raw,
          );
        }}
      />
    </label>
  );
  return (
    <fieldset className="strategy-stack">
      <legend>현재 합성 그룹 평가 정책</legend>
      <p>
        현재 프레임만 변경합니다. 이전/비교 프레임 및 원본 가격은 그대로
        유지하며 정책이 다르면 파생 지표가 UNKNOWN일 수 있습니다.
      </p>
      <div className="strategy-toolbar">
        <label>
          <input
            type="checkbox"
            checked={field(policy, "partial") === true}
            onChange={(e) => update("partial", e.target.checked)}
          />
          부분 집계 허용
        </label>
        {numeric("max_age_seconds", "최대 관측 나이 (초)", true)}
        {numeric("max_skew_seconds", "최대 관측 시각 편차 (초)", true)}
        {numeric("min_count", "최소 유효 종목 수", true)}
        {numeric("min_coverage", "최소 종목 coverage (%)")}
        {numeric("min_weight_coverage", "최소 가중치 coverage (%)")}
        {numeric("epsilon", "보합 허용폭 (%p)")}
        {numeric("threshold", "수익률 임계값 (%)")}
        <label>
          임계값 비교
          <select
            value={value("threshold_operator")}
            onChange={(e) => update("threshold_operator", e.target.value)}
          >
            <option value="GTE">이상 (GTE)</option>
            <option value="LTE">이하 (LTE)</option>
          </select>
        </label>
        <label>
          가격 조정
          <select
            value={value("adjustment")}
            onChange={(e) => update("adjustment", e.target.value)}
          >
            <option value="unadjusted">미조정</option>
            <option value="split_adjusted">분할 조정</option>
          </select>
        </label>
      </div>
      {issue && <small role="alert">{issue}</small>}
    </fieldset>
  );
}
