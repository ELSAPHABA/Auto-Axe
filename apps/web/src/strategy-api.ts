import type { components } from "../../../packages/contracts/generated/api";

type Schema = components["schemas"];
export type StockGroup = Schema["StockGroup"];
export type GroupRecord = Schema["GroupRecord"];
export type GroupPage = Schema["GroupPage"];
export type GroupSnapshot = Schema["GroupSnapshot"];
// Optional new expiry fields are omitted from historical serialized graphs.
export type Graph = Schema["Graph-Output"];
export type GraphRecord = Schema["GraphRecord"];
export type DraftMigration = Schema["DraftMigration"];
export type MigratedDraft = Schema["MigratedDraft"];
export type ReferenceView = Schema["ReferenceView"];
export type ReservationPage = Schema["ReservationPage"];
export type Reservation = Schema["Reservation"];
export type GraphPage = Schema["GraphPage"];
export type GraphNode = Graph["nodes"][number];
export type GraphEdge = Graph["edges"][number];
export type RunState = Schema["RunState"];
export type ClockStatus = Schema["ClockStatus"];
export type RunOverview = Schema["RunOverview"];
export type RunSummary = Schema["RunSummary"];
export type RunDetail = Schema["RunDetail"];
export type RunLiveView = Schema["RunLiveView"];
export type InboxReceipt = Schema["InboxReceipt"];
export type Evaluation = Schema["Evaluation"];
export type EvaluationResult = Schema["EvaluationResult"];
export type EvaluationPage = Schema["EvaluationPage"];
export type MarketCaptureReceipt = Schema["Receipt"];
export type CommittedCheck = Schema["CommittedCheck"];
export type CommittedSequence = Schema["SequenceResult"];
export type DailyGroupPreview = Schema["DailyGroupPreview"];
export type IntradayGroupPreview = Schema["IntradayPreview"];
export type DraftRecord = Schema["DraftRecord"];
export type DraftPage = Schema["DraftPage"];

export class StrategyError extends Error {
  constructor(public readonly status: number) {
    super(
      status === 401 || status === 403
        ? "로그인 또는 전략 권한이 필요합니다."
        : status === 409
          ? "버전 충돌 또는 참조 중인 리소스입니다."
          : status === 503
            ? "전략 저장소가 구성되지 않았습니다."
            : "요청 검증에 실패했습니다.",
    );
  }
}

function csrf(): string {
  const value = document.cookie
    .split(";")
    .map((s) => s.trim())
    .find((s) => s.startsWith("__Host-autoaxe-csrf="));
  if (!value) throw new StrategyError(403);
  return decodeURIComponent(value.slice("__Host-autoaxe-csrf=".length));
}

export async function strategyRequest<T>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const headers: Record<string, string> = {};
  if (method !== "GET") headers["X-CSRF-Token"] = csrf();
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch("/api/v1/strategy" + path, {
    method,
    headers,
    credentials: "same-origin",
    cache: "no-store",
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  });
  if (!response.ok) throw new StrategyError(response.status);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export function newId(prefix: string): string {
  return prefix + "-" + crypto.randomUUID();
}
