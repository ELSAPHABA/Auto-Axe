import type { GroupRecord, StockGroup, GroupSnapshot } from "./strategy-api";
import type { components } from "../../../packages/contracts/generated/api";

type GroupInput = components["schemas"]["GroupInput"];
const groupNameLimit = 128;
const object = (v: unknown): v is Record<string, unknown> =>
  v !== null && typeof v === "object" && !Array.isArray(v);
const id = (v: unknown): v is string =>
  typeof v === "string" && /^[A-Za-z0-9_.:-]{1,128}$/.test(v);
const plainDecimal = (v: unknown): v is string =>
  typeof v === "string" &&
  v.length <= 128 &&
  /^-?(0|[1-9][0-9]*)(\.[0-9]+)?$/.test(v);
function canonicalDecimal(v: string): string {
  const normalized = v.includes(".")
    ? v.replace(/0+$/, "").replace(/\.$/, "")
    : v;
  return normalized === "-0" ? "0" : normalized;
}
function boundedWeight(v: unknown): v is string {
  if (!plainDecimal(v)) return false;
  const n = canonicalDecimal(v);
  if (n.startsWith("-")) return false;
  const [whole = "0", fraction = ""] = n.split(".");
  return whole.length < 13 || (whole === "1000000000000" && !fraction);
}
export function clonedGroupName(name: string): string {
  const suffix = " 복제";
  const prefixLimit = groupNameLimit - [...suffix].length;
  const prefix =
    [...name].length > prefixLimit
      ? [...name.trim()].slice(0, prefixLimit).join("").trimEnd()
      : name;
  return prefix + suffix;
}
export function groupIssue(v: unknown): string | null {
  if (
    !object(v) ||
    v.schema_version !== 1 ||
    !id(v.group_id) ||
    typeof v.version !== "number" ||
    !Number.isSafeInteger(v.version) ||
    v.version < 1
  )
    return "그룹 정의/버전 형식이 올바르지 않습니다.";
  if (
    typeof v.name !== "string" ||
    !v.name.trim() ||
    [...v.name.trim()].length > groupNameLimit ||
    typeof v.description !== "string" ||
    [...v.description].length > 2000
  )
    return "이름 및 설명 길이를 확인하세요.";
  if (
    !Array.isArray(v.tags) ||
    v.tags.length > 20 ||
    !v.tags.every(id) ||
    new Set(v.tags).size !== v.tags.length
  )
    return "태그는 중복 없이 20개까지 입력하세요.";
  if (v.weighting_method !== "equal" && v.weighting_method !== "fixed")
    return "지원하는 가중치 방식은 동일/고정입니다.";
  if (
    !Array.isArray(v.members) ||
    v.members.length < 1 ||
    v.members.length > 100
  )
    return "구성종목은 1~100개여야 합니다.";
  const members = new Set<string>();
  let positive = false;
  for (const m of v.members) {
    if (
      !object(m) ||
      !id(m.instrument_id) ||
      !["XNYS", "XNAS", "ARCX"].includes(String(m.exchange)) ||
      m.currency !== "USD" ||
      !["equity", "etf"].includes(String(m.instrument_type)) ||
      !m.instrument_id.endsWith(":" + String(m.instrument_type))
    )
      return "종목 ID, 거래소, 상품 유형 또는 통화가 계약과 맞지 않습니다.";
    if (members.has(m.instrument_id)) return "중복 종목은 허용되지 않습니다.";
    members.add(m.instrument_id);
    if (!boundedWeight(m.weight))
      return "가중치는 0 이상 10^12 이하의 십진수여야 합니다.";
    const weight = canonicalDecimal(m.weight);
    if (v.weighting_method === "equal" && weight !== "1")
      return "동일 가중치는 1이어야 합니다.";
    if (weight !== "0") positive = true;
  }
  if (!positive) return "양수 가중치의 합이 필요합니다.";
  return null;
}
export function moveGroupMember(
  group: StockGroup,
  index: number,
  direction: -1 | 1,
): StockGroup {
  const target = index + direction;
  if (
    !Number.isInteger(index) ||
    index < 0 ||
    index >= group.members.length ||
    target < 0 ||
    target >= group.members.length
  )
    return group;
  const members = [...group.members];
  [members[index], members[target]] = [members[target]!, members[index]!];
  return { ...group, members };
}
export function aggregateInput(group: GroupRecord, text: string): GroupInput {
  const v: unknown = JSON.parse(text);
  if (
    !object(v) ||
    v.version !== group.data.version ||
    !object(v.policy) ||
    !Array.isArray(v.samples)
  )
    throw Error("합성 입력은 현재 저장된 그룹 버전과 일치해야 합니다.");
  return v as GroupInput;
}
// Normalize offset timestamps to the server's microsecond precision. Reject
// ambiguous offset-less timestamps instead of guessing the browser timezone.
function instant(v: unknown): string | null {
  if (typeof v !== "string") return null;
  const m =
    /^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,6}))?(Z|[+-]\d\d:\d\d)$/.exec(
      v,
    );
  if (!m) return null;
  const millis = Date.parse(m[1] + m[3]!);
  if (!Number.isFinite(millis)) return null;
  return String(millis) + ":" + (m[2] ?? "").padEnd(6, "0");
}
export const policyDefaults = {
  adjustment: "unadjusted",
  max_age_seconds: 60,
  max_skew_seconds: 5,
  partial: false,
  min_count: 1,
  min_coverage: "100",
  min_weight_coverage: "100",
  epsilon: "0",
  threshold: "0",
  threshold_operator: "GTE",
} as const;
export function assertAggregateResult(
  group: GroupRecord,
  input: GroupInput,
  r: GroupSnapshot,
): void {
  const fail = () => {
    throw Error("합성 그룹 응답의 버전 또는 평가 정책이 일치하지 않습니다.");
  };
  if (
    !object(r) ||
    r.group_id !== group.data.group_id ||
    r.version !== group.data.version ||
    r.version !== input.version ||
    r.group_checksum !== group.checksum ||
    !/^[0-9a-f]{64}$/.test(r.policy_checksum) ||
    !["fixture", "UNKNOWN"].includes(r.quality) ||
    r.total_count !== group.data.members.length ||
    !Number.isSafeInteger(r.valid_count) ||
    r.valid_count < 0 ||
    r.valid_count > r.total_count ||
    !object(r.metrics) ||
    !object(r.returns) ||
    !object(r.excluded) ||
    !object(r.policy)
  )
    fail();
  for (const key of ["as_of", "reference_at"] as const) {
    const wanted = instant(input.policy[key]);
    if (wanted === null || wanted !== instant(r.policy[key])) fail();
  }
  if (r.policy.session_id !== input.policy.session_id) fail();
  for (const key of Object.keys(
    policyDefaults,
  ) as (keyof typeof policyDefaults)[]) {
    const wanted = input.policy[key] ?? policyDefaults[key],
      actual = r.policy[key];
    if (plainDecimal(wanted) && plainDecimal(actual)) {
      if (canonicalDecimal(wanted) !== canonicalDecimal(actual)) fail();
    } else if (wanted !== actual) fail();
  }
}
