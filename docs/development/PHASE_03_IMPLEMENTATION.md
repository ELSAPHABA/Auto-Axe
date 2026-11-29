# Phase 3 — 그룹 및 Workflow Core 구현 현황

상태: **IN_PROGRESS** (2026-11-29). [실행 계획 §6](PHASE_PLAN.md), [그룹 명세](../function/stock-groups.md), [Workflow 명세](../function/trading-workflow.md), [엔진 계약](../tech-stack/workflow-engine.md)을 종료 기준으로 유지한다. 이 문서는 현재 구현 단면의 검증 범위이며 완료 선언이 아니다.

## 구현 및 검증 경계

| 작업 | 현재 구현 | 남은 수용 조건 |
|---|---|---|
| P3.1 | 버전 고정 그룹, CRUD/search/clone/import/export, 동일·고정 가중치, Decimal 수익률/평균/중앙값/breadth/분산/coverage, 이전·벤치마크 합성 frame의 변화속도·상대수익률, PIT 및 결측 검사, 종목별 관측시각/비율 UI | 실데이터 adapter, 실제 시가총액 가중(권한 미확보 시 비활성), 기간/기준가 자동 정렬·집계 추이 등 명세 잔여 범위 |
| P3.2 | v2 typed graph, 포트·arity·cycle 검사, approval hash, immutable version, control→mode 예약·import·ack, v1→v2 명시 매핑 신규 초안, version archive 및 terminal reservation release/recovery | 완전한 노드 계약, 미저장 초안 공유/참조 registry, 운영 대사 검증 |
| P3.3 | 순수 평가, row lock 단일 writer, evaluation_seq, AND/OR/NOT/N-of-M, sequence/branch/fork/join/wait/timeout/cooldown, ordered Switch, bounded condition-only loop, 독립 clock 및 합성 event inbox worker의 DB lease/fencing | 실제 시장 이벤트 adapter, committed market snapshot, 전체 활성화/분기 의미·다중 activation 검증 |
| P3.4 | threshold/cross/change/reversal, latch count/rearm/expiry, group aggregate·member ALL/ANY/N-of-M/비율·relative comparator·return speed 조건, 동일 주기 source watermark, 검수 XNYS 1/5/20/N 세션 및 경계/late-epoch 차단, 명시 repeat_per_cycle, opt-in 독립 clock tick 및 missed reset 복구 | 레거시 실행 watermark 복원, 가격 외 종목별 지표 및 실제 data adapter, 복수 activation/action ordinal |
| P3.5 | 하위 workflow version/hash pin, condition-only 결과, 경로별 상태, 참조 삭제 차단, 깊이·확장량·cycle 제한, bounded loop의 iteration invocation 및 평가시각 timeout, 과거 버전 보관/예약 해제 | 일반 하위 호출 activation/timeout 및 전체 운영 대사 검증 |
| P3.6 | 합성 refresh generation/timeout/ack, TTL·risk 재평가, 독립 Stop 우선, immutable snapshot 선행 commit 및 재평가/재시도/Stop race, 합성 refresh inbox·worker delivery, 승인/출처/TTL 검증 read-only scalar market preview | 실제 공급자 RefreshCoordinator, source rate limit/single-flight, durable market snapshot→평가 adapter, 그룹/가격 mapping, 운영 worker 경합 |
| P3.7 | React Flow canvas/palette/inspector/minimap, undo/redo, node/edge 편집, 저장/가져오기/복제, 수동 fixture 결과·이력, reset/반복 설정 및 갱신 제어, clock 등록·상태/기한 조회, Switch 포트/선택 표시, owner-scoped 활성 집계와 pinned detail SSE snapshot/delta/heartbeat 및 REST fallback | connected AND/OR 요약, 전체 branch highlight, 전체 상태·템플릿 UI, durable replay/운영 stream 검증 |
| P3.8 | 별도 DRY_RUN DB, 합성 event/intent ledger, 재시도·동시성·Stop, API 권한/CSRF, 실제 Chromium→HTTPS BFF→PG17 기본 UI roundtrip, clock/inbox lease/복구 및 populated 0028→head upgrade | 전체 명세의 property/경계 시험, 실제 provider/시장 이벤트 worker integration, Phase 3 exit 검토 |

## 현재 구조

`0028_workflow_core` migration: `autoaxe_app.control`에 immutable group/workflow versions와 참조 및 reservation, `autoaxe_dry_run.workflow`에 실행/평가/관측 ID/의도/중단 원장을 둔다. 독립 DB 간 ACID를 주장하지 않는다. 예약을 먼저 commit하고 immutable payload를 DRY_RUN DB에 import한 뒤 ack한다. 같은 run ID와 hash로 재시도 가능하다. Session 06의 0032부터 명시적인 archive/release marker를 추가하되 원본 정의, 참조 및 예약 payload는 영구 보존한다. Workflow registry mutation은 전역 advisory lock으로 직렬화하고 그룹 참조 등록은 정렬한 group lock으로 삭제와 경쟁을 제어한다.

`stock_groups.py`는 명시적 합성 가격과 일치하는 세션/기준가/조정 기준/시각/coverage로 계산한다. `workflow_core.py`는 외부 I/O 없는 순수 evaluator다. 하위 호출은 정확한 version/hash와 단일 condition_result를 요구하며 intent/stop 포함 그래프를 거부한다. 최대 깊이 8 및 확장 노드 300으로 제한한다. 실행별 자식 상태는 별도 경로로 유지한다. 기본은 한 run/node당 한 번, 명시적 repeat_per_cycle은 한 epoch/node당 한 번이다. 누적 intent/금액 한도 및 Stop은 reset과 독립이다.

`workflow_calendar.py`는 검수된 2024~2026 공통 미국 정규장 일정 및 [NYSE Group 공식 2027~2028 일정](https://ir.theice.com/press/news-details/2025/NYSE-Group-Announces-2026-2027-and-2028-Holiday-and-Early-Closings-Calendar/)을 바탕으로 XNYS 버전을 고정한다. legacy fixture-1과 기존 공통 일정 버전은 2024~2026만 허용. 1/5/20/직접 N개 세션, DST/휴장/조기 폐장, [open,close) 경계, 이벤트 도착 시 missed epoch catch-up, 과거 epoch의 source_event_at 거부. 검수 범위 밖은 실패 차단하고 평일로 추정하지 않는다. 0029는 refresh generation/snapshot 및 reset_epoch 기반 Intent uniqueness를 영속화한다. 이전 기록의 terminal status는 legacy_closed로 보존하며 성공으로 추정하지 않는다.

Session 04: `0030_workflow_clock` 및 `workflow_clock.py` / `workflow_clock_cli.py`를 추가했다. 명시 등록된 합성 run의 DB UTC 시계만 처리하며 기존 수동 재생은 자동 등록하지 않는다. next_due는 cycle close, pending refresh deadline, pending이 존재할 때 현재 정규장 close 중 최소값. 짧은 SKIP LOCKED claim transaction에서 lease/fence를 할당하고 별도 transaction에서 run row→schedule row 순서로 잠근 후 owner/import/auth_version 및 fence/expiry/due를 재검사한다. 만료된 lease는 재획득 가능하고 이전 worker는 commit 불가. Stop 및 수동 전이는 임대를 무효화한다. clock event는 내부 예약 namespace `clock:`로 원장에 기록되며 일반 평가기 대신 clock_transition으로 처리해야 한다. 조건·시장 관측을 만들거나 Intent를 생성하지 않는다. 마감/만료 시 누적 위험 이력을 보존하고 누락 reset을 catch-up한다. 권한/달력 오류는 fail closed. 등록 상태 active는 실제 worker health 보증이 아니며 due_now이면 평가가 차단된다. [독립 시계 운영 및 재현](../user-guide/PHASE3_CLOCK.md) 참조. 일반 시장 이벤트 worker 및 실제 공급자 RefreshCoordinator는 아직 없다.

합성 갱신은 `POST /api/v1/strategy/dry-runs/{run_id}/refresh/{generation}`에 별도 status와 ACK 없는 Evaluation을 제출한다. 서버는 exact immutable snapshot을 먼저 별도 transaction에 확정하고 다시 읽어 평가한다. 임의 ACK는 거부한다. 재평가 시 기존 fresh data/quality/risk/Stop/epoch를 다시 확인하며 외부 I/O나 실제 공급자 확인을 수행하지 않는다. staging 후 Stop 또는 다른 평가가 먼저 commit되면 소비 시 차단된다.

Session 05: Switch는 case_1~case_8 포트의 명시 우선순위, 첫 TRUE, 앞선 UNKNOWN/UNEVALUATED/부분 미선택이면 unknown 포트, 모두 FALSE일 때만 default. 모든 입력이 SKIPPED인 경로는 SKIPPED이며 memory/child 상태를 제거한다. 선택 포트는 평가 원장에 기록한다. 독립 Stop 경로에 Switch 또는 controlled_loop를 연결할 수 없다. Controlled loop는 임의 그래프 역방향 edge가 아니라 condition-only Workflow를 version/hash로 고정하여 2~20회, 1~3600초 기한, 이벤트당 최대 한 iteration 완료, 중복 참조 집합 차단, iteration별 독립 child state 및 재시작 복원. 완료 상태는 reset/deactivation 전까지 유지하되 재평가 때 현재 데이터 품질을 확인하며 최종 child state를 변경하지 않는다. timeout은 평가 이벤트 시점 처리(별도 범용 timer daemon 없음).

`0031_workflow_inbox`는 합성 입력을 먼저 DB에 commit하고 독립 `workflow_inbox_cli`가 FIFO/head-of-line, lease/fencing, grant/import 재검사 후 평가/Intent/receipt를 동일 mode DB transaction으로 확정한다. per-run backlog 100/총 입력 10000, immutable event hash, reserved event ID, 직접 평가와 경쟁 차단, Stop 시 미처리 취소, 실패 시 savepoint rollback 후 rejected, 만료 lease 재획득. 합성 refresh의 snapshot과 enqueue를 먼저 commit한다. 별도 실제 주문 outbox가 아니며 evaluations/intents를 기존 mode-local 결과 원장으로 사용한다. historical/manual clock과만 사용하고 wall-clock 등록 run에는 enqueue 금지.

모니터는 control의 acknowledged import와 mode ledger의 run ID/해시/owner를 대조하고 같은 mode-local SQL snapshot에서 page 및 활성 정의/실행 수를 집계한다. 유효 lease RUNNING, 최근 daemon poll 및 초기화된 정상 clock schedule MONITORING/WAITING만 활성으로 세며 수동/미처리/오류/중단/child 제외, definition ID 중복 제거. daemon pulse는 최근 성공 poll의 제한된 근거이며 전체 provider/worker health를 보장하지 않는다. 5초 REST polling, 실패/철회 시 수치 제거, poll 자체는 session idle 만료를 연장하지 않는다. pinned detail은 단일 run lock 아래 정의/state/clock/최신 평가를 읽는다. [운영 및 재현](../user-guide/PHASE3_CLOCK.md).

Session 03: `group_member_condition`은 종목별 수익률에 level/cross/reversal을 적용하고 3값 ALL/ANY/N_OF_M/PERCENT를 계산한다. 엄격 coverage 실패는 raw와 별도로 effective UNKNOWN; 명시 partial의 판정 분모는 전체 구성종목 수. 주문 의도 게이트는 전체 유효 구성과 하위 호출별 품질까지 보수적으로 요구한다. `group_comparison`은 양 그룹 version/checksum/policy checksum을 고정하고 동일 기준/시각/세션/조정 및 그룹 간 source skew 검증 후 %p 차이를 계산한다. 단일 ETF는 한 종목의 벤치마크 그룹으로 구성할 수 있으나 실제 시장 데이터는 연결하지 않는다. 기준가 ID 변경은 stateful crossing/reversal 기준을 재설정한다.

`GROUP_RETURN_SPEED`는 두 유효 완전 frame의 평균 수익률 변화와 실제 source 시각 차를 사용하며 동일 frame 재조회는 새 달성 사건이 아니다. 그룹 aggregate API는 optional previous/benchmark frame을 저장 버전으로 다시 계산하고 input ID 불변성 및 비교 조건을 검사한다. 임의 benchmark 수치나 이미 계산된 metrics를 외부 입력으로 신뢰하지 않는다. `derived_inputs`와 source_times로 입력 근거를 표시한다. RunState의 watermark는 등록된 source 및 그룹 구성원만 추적하며 이전 source_event_at 또는 같은 시각의 다른 ID를 UNKNOWN 처리한다. 과거 eval 결과는 수정하지 않는다. 기존 저장된 watermark 미포함 run은 이후 입력부터 추적하며 과거 원장 전체의 watermark backfill은 아직 수행하지 않는다. 같은 시각 정정은 보수적으로 보류한다.

`workflow_store.py`는 DB principal/owner 확인, immutable observation ID/hash 및 event ID/hash 중복 검사, row lock 아래 state/evaluation/intent atomic commit을 담당한다. `workflow_api.py`의 `/api/v1/strategy` 라우트는 기존 세션/Origin/CSRF 및 별도 groups/workflows scopes를 검사한다. 실행에는 `AUTOAXE_DRY_RUN_RUNTIME_DSN`이 명시적으로 필요하다. 미구성 시 503. 기존 운영 배포 설정이나 사용자 권한을 자동 변경하지 않는다. UI는 `/groups`, `/workflows`에서 JSON 및 canvas 편집을 제공하며 실제 시장 데이터나 실제 주문이 아니라 수동 합성 검증이라고 표시한다. 기존 v1 workflow schema는 유지하고 v2, stock-group v1 및 OpenAPI/TS를 생성한다.

## 운영 안전 및 후속 작업

Session 06: v1 원본은 기존 schema/model로 검증하고 원본 approval hash 및 명시적인 indicator→series/unit mapping을 바탕으로 새로운 미저장 v2 조건 전용 DRY_RUN 초안만 반환한다. LIVE 등 다른 모드, 불명 risk profile/dependency, 중복/누락 매핑, 미검수 달력, 동일 ID는 거부한다. 기존 float threshold의 문자열화와 zero-intent risk profile 전환을 고지한다. 별도 저장/새 해시가 필요하다.

`0032_workflow_lifecycle`: append-only archive/release marker. 미사용 과거 Workflow 버전을 명시 보관하면 신규 실행/참조를 거부하며 해당 버전의 outgoing pin은 삭제 차단에서 제외된다. 최신 버전, 다른 retained 부모의 참조, 미해제 예약은 계속 차단한다. 예약/import/ack 및 복구·해제는 같은 control registry/run lock을 사용한다. 모드 DB에 행이 없는 reserved 예약만 abandoned, 이미 import된 실행은 정확한 digest/Stop 감사/열린 refresh·inbox·clock 부재를 확인한 뒤 released 처리한다. 미확인 DB 상태는 추정하지 않는다. terminal ID 재사용 금지, 원본 평가/Intent/정의/참조/예약 보존. UI에 incoming/outgoing node별 참조, 버전 잠금 및 예약 대사 표시. 미저장 로컬 초안은 registry에 등록되지 않는다. 새 migration 및 API/worker를 적용할 때 이전 버전 writer와 혼용하지 않는다.

Session 07: 모니터 개요와 상세에 SSE를 적용했다. 매 2초 재인가·owner 검증, 접속별 전체 snapshot 및 변경 시 bounded view 교체 delta, seq/base 검사, heartbeat 및 reconnect full snapshot, 오류 시 값 제거·명시 REST fallback. stream-local 순번은 durable evaluation_seq와 다르며 중간 평가를 모두 전송하지 않는다. 상세는 최신 확정 평가의 raw/effective/hits/required hits/선택 port/만료/리셋/clock과 고정 hash를 표시한다. 편집/실행 제어에는 자동 입력하지 않는다.

시장 preview API는 configured owner의 workflows:read 및 indicators:read, acknowledged payload, 별도 market read principal과 read-only repeatable-read로 scalar dependency의 source/storage/trading permission, mapping, observation version, TTL/health를 확인한다. denied/unknown 값 숨김, revision/ID 및 응답 hash. 그룹 baseline 및 intent price mapping은 unsupported. durable snapshot 생성·실제 평가·provider refresh는 하지 않으며 실행 허용은 항상 false.

합성 DRY_RUN 전용이며 broker, 주문 credential, 실거래/외부 MCP, 실수집 권한은 추가하지 않았다. Phase 2 운영 검증 미완료(실제 provider 권한/수집, 운영 OIDC/DNS/egress 및 soak 등)는 그대로 보류한다. Phase 4~8 미착수. 승인형 durable market snapshot/coordinator 및 group adapter, activation lifecycle, 미저장 초안 registry, 나머지 monitoring 및 전체 수용 기준을 보강한 뒤 exit를 다시 평가한다. [Session 07](../../.ai-context/phases/phase-03/2026-11-29-07.md).

재현/시험 근거: [Phase 3 세션 01](../../.ai-context/phases/phase-03/2026-11-29-01.md), [세션 02](../../.ai-context/phases/phase-03/2026-11-29-02.md), [세션 03](../../.ai-context/phases/phase-03/2026-11-29-03.md), [세션 04](../../.ai-context/phases/phase-03/2026-11-29-04.md), [세션 05](../../.ai-context/phases/phase-03/2026-11-29-05.md), [세션 06](../../.ai-context/phases/phase-03/2026-11-29-06.md), [트러블슈팅](../troubleshooting/phase-03.md).
