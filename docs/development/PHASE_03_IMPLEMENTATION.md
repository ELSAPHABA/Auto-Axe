# Phase 3 — 그룹 및 Workflow Core 구현 현황

상태: **IN_PROGRESS** (2026-11-29). [실행 계획 §6](PHASE_PLAN.md), [그룹 명세](../function/stock-groups.md), [Workflow 명세](../function/trading-workflow.md), [엔진 계약](../tech-stack/workflow-engine.md)을 종료 기준으로 유지한다. 이 문서는 첫 구현 단면의 검증 범위이며 완료 선언이 아니다.

## 구현 및 검증 경계

| 작업 | 현재 구현 | 남은 수용 조건 |
|---|---|---|
| P3.1 | 버전 고정 그룹, CRUD/search/clone/import/export, 동일·고정 가중치, Decimal 수익률/평균/중앙값/breadth/분산/coverage, PIT 및 결측 검사 | 실데이터 adapter, intensity/relative-return 전체 입력 계약·UI, 시장가중 등 명세 잔여 범위 |
| P3.2 | v2 typed graph, 포트·arity·cycle 검사, approval hash, immutable version, control→mode 예약·import·ack, 삭제 차단 | v1→v2 draft migration, 참조 해제/예약 정리·복구 운영 정책, 완전한 노드 계약 |
| P3.3 | 순수 평가, row lock 단일 writer, evaluation_seq, AND/OR/NOT/N-of-M, sequence/branch/fork/join/wait/timeout/cooldown | worker lease/fencing, committed market snapshot, switch/controlled loop, 전체 경로 활성화·분기 의미 검증 |
| P3.4 | threshold/cross/change/reversal, latch count/rearm/expiry, group aggregate 조건 | 영업일 reset scheduler 및 정확한 캘린더 경계/late-event 처리, 모든 그룹 구성원 비교·intensity, 반복 활성화 키 |
| P3.5 | 하위 workflow version/hash pin, condition-only 결과, 경로별 상태, 참조 삭제 차단, 깊이·확장량·cycle 제한 | invocation/activation/timeout 및 release/reconciliation 정책 전체 검증 |
| P3.6 | 합성 refresh generation/timeout/ack, TTL·risk 재평가, 독립 Stop 우선, 영속 재시도 | 실제 RefreshCoordinator, source rate limit/single-flight, committed snapshot·권한/출처 검증, refresh/stop race 전체 검증 |
| P3.7 | React Flow canvas/palette/inspector/minimap, undo/redo, node/edge 편집, 저장/가져오기/복제, 수동 fixture 결과·이력 | 정확한 활성 top-level count, 연결 조건 요약, branch highlight, 전체 상태·reset·템플릿 UI, 실제 BFF 연결 브라우저 검증 |
| P3.8 | 별도 DRY_RUN DB, 합성 event/intent ledger, 재시도·동시성·Stop, API 권한/CSRF | 전체 명세의 property/경계 시험, 실제 브라우저→BFF→DB 통합, Phase 3 exit 검토 |

## 현재 구조

`0028_workflow_core` migration: `autoaxe_app.control`에 immutable group/workflow versions와 참조 및 reservation, `autoaxe_dry_run.workflow`에 실행/평가/관측 ID/의도/중단 원장을 둔다. 독립 DB 간 ACID를 주장하지 않는다. 예약을 먼저 commit하고 immutable payload를 DRY_RUN DB에 import한 뒤 ack한다. 같은 run ID와 hash로 재시도 가능하다. 현재 참조는 보수적으로 영구 보존하며 삭제/정리 기능은 미구현이다. Workflow registry mutation은 전역 advisory lock으로 직렬화하고 그룹 참조 등록은 정렬한 group lock으로 삭제와 경쟁을 제어한다.

`stock_groups.py`는 명시적 합성 가격과 일치하는 세션/기준가/조정 기준/시각/coverage로 계산한다. `workflow_core.py`는 외부 I/O 없는 순수 evaluator다. 하위 호출은 정확한 version/hash와 단일 condition_result를 요구하며 intent/stop 포함 그래프를 거부한다. 최대 깊이 8 및 확장 노드 300으로 제한한다. 실행별 자식 상태는 별도 경로로 유지한다. 현재 한 run의 동일 intent node는 한 번만 생성한다(반복 매매 미구현). ResetPolicy 필드는 아직 자동 reset을 수행하지 않는다. 합성 refresh ack는 실제 소스 새 데이터 확인을 뜻하지 않는다.

`workflow_store.py`는 DB principal/owner 확인, immutable observation ID/hash 및 event ID/hash 중복 검사, row lock 아래 state/evaluation/intent atomic commit을 담당한다. `workflow_api.py`의 `/api/v1/strategy` 라우트는 기존 세션/Origin/CSRF 및 별도 groups/workflows scopes를 검사한다. 실행에는 `AUTOAXE_DRY_RUN_RUNTIME_DSN`이 명시적으로 필요하다. 미구성 시 503. 기존 운영 배포 설정이나 사용자 권한을 자동 변경하지 않는다. UI는 `/groups`, `/workflows`에서 JSON 및 canvas 편집을 제공하며 실제 시장 데이터나 실제 주문이 아니라 수동 합성 검증이라고 표시한다. 기존 v1 workflow schema는 유지하고 v2, stock-group v1 및 OpenAPI/TS를 생성한다.

## 운영 안전 및 후속 작업

합성 DRY_RUN 전용이며 broker, 주문 credential, 실거래/외부 MCP, 실수집 권한은 추가하지 않았다. Phase 2 운영 검증 미완료(실제 provider 권한/수집, 운영 OIDC/DNS/egress 및 soak 등)는 그대로 보류한다. Phase 4~8 미착수. P3.4 calendar reset 및 P3.6 coordinator를 우선 보강하고 P3.2/3/5/7/8의 나머지 수용 기준을 충족한 다음 exit를 다시 평가한다.

재현/시험 근거: [Phase 3 세션 01](../../.ai-context/phases/phase-03/2026-11-29-01.md), [트러블슈팅](../troubleshooting/phase-03.md).
