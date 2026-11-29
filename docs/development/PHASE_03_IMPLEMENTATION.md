# Phase 3 — 그룹 및 Workflow Core 구현 현황

상태: **IN_PROGRESS** (2026-11-29). [실행 계획 §6](PHASE_PLAN.md), [그룹 명세](../function/stock-groups.md), [Workflow 명세](../function/trading-workflow.md), [엔진 계약](../tech-stack/workflow-engine.md)을 종료 기준으로 유지한다. 이 문서는 현재 구현 단면의 검증 범위이며 완료 선언이 아니다.

## 구현 및 검증 경계

| 작업 | 현재 구현 | 남은 수용 조건 |
|---|---|---|
| P3.1 | 버전 고정 그룹, CRUD/search/clone/import/export, 동일·고정 가중치, Decimal 수익률/평균/중앙값/breadth/분산/coverage, PIT 및 결측 검사 | 실데이터 adapter, intensity/relative-return 전체 입력 계약·UI, 시장가중 등 명세 잔여 범위 |
| P3.2 | v2 typed graph, 포트·arity·cycle 검사, approval hash, immutable version, control→mode 예약·import·ack, 삭제 차단 | v1→v2 draft migration, 참조 해제/예약 정리·복구 운영 정책, 완전한 노드 계약 |
| P3.3 | 순수 평가, row lock 단일 writer, evaluation_seq, AND/OR/NOT/N-of-M, sequence/branch/fork/join/wait/timeout/cooldown | worker lease/fencing, committed market snapshot, switch/controlled loop, 전체 경로 활성화·분기 의미 검증 |
| P3.4 | threshold/cross/change/reversal, latch count/rearm/expiry, group aggregate 조건, 검수 XNYS 1/5/20/N 세션 및 경계/late-epoch 차단, 명시 repeat_per_cycle | 독립 scheduler tick, 동일 주기 안의 과거 관측 재생 검증, 모든 그룹 구성원 비교·intensity, 복수 activation/action ordinal |
| P3.5 | 하위 workflow version/hash pin, condition-only 결과, 경로별 상태, 참조 삭제 차단, 깊이·확장량·cycle 제한 | invocation/activation/timeout 및 release/reconciliation 정책 전체 검증 |
| P3.6 | 합성 refresh generation/timeout/ack, TTL·risk 재평가, 독립 Stop 우선, immutable snapshot 선행 commit 및 재평가/재시도/Stop race | 실제 공급자 RefreshCoordinator, source rate limit/single-flight, committed market snapshot·권한/출처 검증, 운영 worker 경합 |
| P3.7 | React Flow canvas/palette/inspector/minimap, undo/redo, node/edge 편집, 저장/가져오기/복제, 수동 fixture 결과·이력, reset/반복 설정 및 갱신 제어 | 정확한 활성 top-level count, 연결 조건 요약, branch highlight, 전체 상태·템플릿 UI |
| P3.8 | 별도 DRY_RUN DB, 합성 event/intent ledger, 재시도·동시성·Stop, API 권한/CSRF, 실제 Chromium→HTTPS BFF→PG17 기본 UI roundtrip | 전체 명세의 property/경계 시험, 실제 provider/worker integration, Phase 3 exit 검토 |

## 현재 구조

`0028_workflow_core` migration: `autoaxe_app.control`에 immutable group/workflow versions와 참조 및 reservation, `autoaxe_dry_run.workflow`에 실행/평가/관측 ID/의도/중단 원장을 둔다. 독립 DB 간 ACID를 주장하지 않는다. 예약을 먼저 commit하고 immutable payload를 DRY_RUN DB에 import한 뒤 ack한다. 같은 run ID와 hash로 재시도 가능하다. 현재 참조는 보수적으로 영구 보존하며 삭제/정리 기능은 미구현이다. Workflow registry mutation은 전역 advisory lock으로 직렬화하고 그룹 참조 등록은 정렬한 group lock으로 삭제와 경쟁을 제어한다.

`stock_groups.py`는 명시적 합성 가격과 일치하는 세션/기준가/조정 기준/시각/coverage로 계산한다. `workflow_core.py`는 외부 I/O 없는 순수 evaluator다. 하위 호출은 정확한 version/hash와 단일 condition_result를 요구하며 intent/stop 포함 그래프를 거부한다. 최대 깊이 8 및 확장 노드 300으로 제한한다. 실행별 자식 상태는 별도 경로로 유지한다. 기본은 한 run/node당 한 번, 명시적 repeat_per_cycle은 한 epoch/node당 한 번이다. 누적 intent/금액 한도 및 Stop은 reset과 독립이다.

`workflow_calendar.py`는 검수된 2024~2026 공통 미국 정규장 일정 및 [NYSE Group 공식 2027~2028 일정](https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/)을 바탕으로 XNYS 버전을 고정한다. legacy fixture-1과 기존 공통 일정 버전은 2024~2026만 허용. 1/5/20/직접 N개 세션, DST/휴장/조기 폐장, [open,close) 경계, 이벤트 도착 시 missed epoch catch-up, 과거 epoch의 source_event_at 거부. 별도 실시간 clock scheduler는 아직 없다. 검수 범위 밖은 실패 차단하고 평일로 추정하지 않는다. 0029는 refresh generation/snapshot 및 reset_epoch 기반 Intent uniqueness를 영속화한다. 이전 기록의 terminal status는 legacy_closed로 보존하며 성공으로 추정하지 않는다.

합성 갱신은 `POST /api/v1/strategy/dry-runs/{run_id}/refresh/{generation}`에 별도 status와 ACK 없는 Evaluation을 제출한다. 서버는 exact immutable snapshot을 먼저 별도 transaction에 확정하고 다시 읽어 평가한다. 임의 ACK는 거부한다. 재평가 시 기존 fresh data/quality/risk/Stop/epoch를 다시 확인하며 외부 I/O나 실제 공급자 확인을 수행하지 않는다. staging 후 Stop 또는 다른 평가가 먼저 commit되면 소비 시 차단된다.

`workflow_store.py`는 DB principal/owner 확인, immutable observation ID/hash 및 event ID/hash 중복 검사, row lock 아래 state/evaluation/intent atomic commit을 담당한다. `workflow_api.py`의 `/api/v1/strategy` 라우트는 기존 세션/Origin/CSRF 및 별도 groups/workflows scopes를 검사한다. 실행에는 `AUTOAXE_DRY_RUN_RUNTIME_DSN`이 명시적으로 필요하다. 미구성 시 503. 기존 운영 배포 설정이나 사용자 권한을 자동 변경하지 않는다. UI는 `/groups`, `/workflows`에서 JSON 및 canvas 편집을 제공하며 실제 시장 데이터나 실제 주문이 아니라 수동 합성 검증이라고 표시한다. 기존 v1 workflow schema는 유지하고 v2, stock-group v1 및 OpenAPI/TS를 생성한다.

## 운영 안전 및 후속 작업

합성 DRY_RUN 전용이며 broker, 주문 credential, 실거래/외부 MCP, 실수집 권한은 추가하지 않았다. Phase 2 운영 검증 미완료(실제 provider 권한/수집, 운영 OIDC/DNS/egress 및 soak 등)는 그대로 보류한다. Phase 4~8 미착수. 독립 worker/scheduler 및 승인형 market snapshot/coordinator, 그래프/stateful 잔여 기능, monitoring 및 전체 수용 기준을 우선 보강한 뒤 exit를 다시 평가한다.

재현/시험 근거: [Phase 3 세션 01](../../.ai-context/phases/phase-03/2026-11-29-01.md), [세션 02](../../.ai-context/phases/phase-03/2026-11-29-02.md), [트러블슈팅](../troubleshooting/phase-03.md).
