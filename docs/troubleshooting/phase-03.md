# Phase 3 트러블슈팅

## TS-03-01 — Decimal 집계 및 evaluator typing

- 증상: 초기 그룹 집계의 `sum()` 시작값 타입 추론으로 정수/Decimal 혼합 typing, 평가 함수의 서로 다른 config 타입 재사용 및 sequence 타입 불일치로 mypy 실패.
- 조사/원인: 그룹 수익률 계산은 Decimal을 유지해야 하며 분기별 config 타입 및 읽기 전용 입력 sequence의 annotation이 정확해야 한다. 런타임 float 변환은 채택하지 않았다.
- 수정: `stock_groups.py`에서 명시적인 Decimal 시작값 및 Decimal 계산, `workflow_core.py`에서 그룹 config 별도 변수와 Sequence 기반 타입 사용. Ruff UP047의 generic 함수 문법 및 SQL 장문 포맷은 `workflow_store.py`에서 수정.
- 재검증: `ruff check apps/backend/src apps/backend/tests apps/backend/migrations`, `python -m mypy --config-file apps/backend/pyproject.toml apps/backend/src` 통과(115 source files). 도메인 및 PG17 시험 통과.

## TS-03-02 — 하위 조건 참조와 실행 재현 경계

- 설계 위험: 그룹/하위 workflow를 latest로 재조회하면 승인 hash 고정과 재시작 시 결과 재현이 깨질 수 있고 삭제와 참조 생성의 race가 발생할 수 있다.
- 수정: `0028_workflow_core.py` immutable FK refs, registry advisory lock, child graph exact version/hash 및 condition-only 검사, 최대 확장량/깊이, mode import에 transitive child snapshot 보존. 하위 호출별 상태 격리. group refs는 group lock으로 삭제와 직렬화한다.
- 검증: 도메인 child 재호출/독립 상태/missing pin/side-effect 거부, PG17 저장된 하위 정의 삭제 409 및 crash reservation→import 결과 확인. 참조 해제 및 orphan 예약 cleanup은 아직 없음. 검증은 수동 합성 모드이며 생산 worker/실제 refresh 경쟁 시험은 미수행.

## TS-03-03 — 프런트엔드 번들 크기 경고

- Vite production build는 통과했지만 500 kB 기준 초과 chunk 경고가 출력되었다(React Flow 포함 index 약 548 kB, ECharts 공용 chunk 약 506 kB). 오류가 아니며 이번에는 기준을 임의 상향하지 않았다. Phase 3 UI 후속 성능 검토에서 route-level lazy loading 등 검토 필요.

[세션 기록](../../.ai-context/phases/phase-03/2026-11-29-01.md) 및 [구현 현황](../development/PHASE_03_IMPLEMENTATION.md) 참조.
