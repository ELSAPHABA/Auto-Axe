import { useState } from "react";
import type { components } from "../../../packages/contracts/generated/api";
import { strategyRequest, type Graph } from "./strategy-api";

type Code = components["schemas"]["WorkflowValidationResult"]["code"];
const outcomes: Record<Code, string> = {
  valid:
    "그래프 구조 검증 통과 · 참조 확인, 저장 또는 실행 승인과는 별개입니다.",
  invalid_input_arity:
    "그래프 구조 검증 실패 · 필수 입력 연결 수를 확인하세요.",
  invalid_graph: "그래프 구조 검증 실패 · 노드 설정과 연결을 확인하세요.",
};

function isValidationCode(value: unknown): value is Code {
  return typeof value === "string" && Object.hasOwn(outcomes, value);
}

export function WorkflowValidation({
  definition,
  disabled,
}: {
  definition: Graph;
  disabled: boolean;
}) {
  const [status, setStatus] = useState<
    Code | "checking" | "unavailable" | null
  >(null);

  async function validate() {
    setStatus("checking");
    try {
      const result = await strategyRequest<unknown>(
        "/workflows/validate",
        "POST",
        { definition },
      );
      if (
        !result ||
        typeof result !== "object" ||
        !("code" in result) ||
        Object.keys(result).length !== 1 ||
        !Object.hasOwn(result, "code") ||
        !isValidationCode(result.code)
      )
        throw Error("invalid validation response");
      setStatus(result.code);
    } catch {
      setStatus("unavailable");
    }
  }

  return (
    <>
      <button
        disabled={disabled || status === "checking"}
        title="적용된 현재 그래프 구조만 확인합니다 (저장·실행 없음)."
        onClick={() => void validate()}
      >
        검증
      </button>
      {status && (
        <small role="status">
          {status === "checking"
            ? "그래프 구조 검증 중"
            : status === "unavailable"
              ? "그래프 검증을 완료하지 못했습니다. 권한이나 연결을 확인하세요."
              : outcomes[status]}
        </small>
      )}
    </>
  );
}
