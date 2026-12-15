# 공통 기술 계약

> R15 runtime 보완(2026-12-15): official GET 수신 원본 SHA-256 및 수집 당시 grant version은 개정 provenance에 nullable 보존(이전 레코드 소급 금지, 동일 의미 개정 dedup, 현재 조회권한 별도), API/UI 전달; 동일 receipt ECB/BOJ/BoE 관측일 최신순 및 source filter. Equity v1 transport 호환이나 date-only 신규 확정 불가, v2 원본 숫자 OHLCV/adjusted close/timestamp/symbol/generation fingerprint 독립 검수 및 current grant/정규화 binding 검사. Reviewed expiry 동일 계약 사실 충돌 시 확정 분류 보류/DTE 억제. Official/document/PizzINT committed exact slot/version/circuit 전후 fence, SSE suspended generator 정리 후 capacity 반환. [변경·검증](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-integrated-runtime-pass.md).

> 구현 기준. REST/MCP, Workflow, 이벤트, 데이터 및 서비스 경계를 정의한다. 실제 OpenAPI 파일·JSON Schema·migration·코드 생성물은 관련 Phase에서 본 계약에 따라 작성·검증한다. 예시는 합성 데이터이며 실제 시세·거래가 아니다. 기존 기능·거래 승인·수집 권한 정책을 변경하지 않는다.

## 1. REST API 및 공통 DTO

FastAPI/Pydantic 모델이 REST 계약의 단일 원천이며 OpenAPI 3.1 문서를 결정론적으로 생성한다. `packages/contracts/openapi.json`을 저장하고 `openapi-typescript`로 TypeScript 타입을 생성한다. 수동 복제 타입은 금지하고 UI 도메인 표현만 별도 adapter로 매핑한다. CI는 schema/type 재생성 diff, 호환성 검사, Python/TS 계약 테스트를 수행한다. Swagger UI 및 OpenAPI 공개 범위는 기존 인증·보안 정책을 따른다.

- 공용 경로 `/api/v1/`, 명시적인 method/operationId, stable resource ID, 요청·응답·오류·페이지·보안 scheme을 명세한다. MCP는 동일 Application Service/DTO/인가를 이용하되 JSON-RPC 및 MCP 프로토콜 자체의 형식을 보존한다.
- 일반 응답은 `{data, meta}`, 목록은 `{data, meta: {next_cursor, ...}}`, 변경 응답에는 resource ID/version 및 request_id. 장기 작업은 HTTP 202와 job_id/status, 204는 본문 없음.
- 오류는 `{error: {code, message, reason, retryable, request_id, details?}}`. 400 invalid request, 401 unauthenticated, 403 forbidden, 404 not found(타인 자원 열거 방지), 409 conflict/version/idempotency mismatch, 422 schema/domain validation, 429 rate limit(Retry-After), 503 dependency unavailable. FastAPI validation 오류도 공통 형식으로 변환. stacktrace/비밀 노출 금지.
- 변경 요청은 해당 use case의 expected_version과 Idempotency-Key를 적용한다. 키는 actor/resource/action/mode 및 canonical payload hash와 결합하고 동일 요청은 원래 결과, 다른 payload는 CONFLICT. 인증 actor는 서버가 결정한다.
- 호환 가능한 optional 필드 추가는 consumer 계약 검증 후 허용한다. 기존 의미·타입 변경은 migration 및 version 변경, breaking REST 변경은 새 major path로 분리. ID/enum 의미 재사용 금지.

## 2. Workflow 그래프 JSON 계약

JSON Schema Draft 2020-12를 사용한다. `packages/contracts/workflow/v1.schema.json` 및 노드 catalog의 버전별 schema를 저장한다. Pydantic discriminated union에서 schema를 생성/검증하고 편집기·REST/MCP import/export·Workflow Engine·백테스트가 동일 계약을 사용한다. schema_version은 형식 버전, workflow_version은 전략 불변 버전, node_schema_version은 노드별 설정 규격이다. 마이그레이션은 새 draft만 생성하며 배포/실행/백테스트에 고정된 원본은 불변이다.

| 영역 | 필드 |
|---|---|
| Workflow | schema_version, workflow_id, workflow_version, name, mode, priority, reset_policy, execution_policy, risk_profile_ref, dependency_refs |
| Node | node_id, node_type, node_schema_version, config; typed input/output ports, condition policy/source pin/freshness |
| Edge | edge_id, source_node_id, source_port, target_node_id, target_port |
| 참조 | workflow/group/node catalog/calendar version, indicator/series IDs, 승인된 모델 버전 정책 |
| Presentation | 별도 presentation_version, node positions, viewport, layout, UI-only labels |

mode enum은 BACKTEST, DRY_RUN, PAPER_LOCAL, PAPER_BROKER, LIVE. PAPER는 표시용 집계다. 각 모드의 배포/run은 mode/계좌/위험 정책을 별도 불변 설정으로 고정하고 다른 모드 승인·상태를 재사용하지 않는다. graph의 mode와 요청된 실행 모드는 일치해야 한다. 승인 해시는 실행 graph/config/dependencies/mode/risk policy를 포함하며 UI 좌표는 제외한다. canonical payload는 버전 지정 UTF-8 직렬화(객체 키 정렬, Decimal 문자열·UTC timestamp 정규화, 배열 순서 유지)의 SHA-256으로 계산한다. NaN/Infinity/중복 JSON key 금지.

간략 예시(실제 node catalog 및 risk/approval/port validation 별도):

```json
{
  "schema_version": 1,
  "workflow_id": "wf_001",
  "workflow_version": 3,
  "mode": "PAPER_LOCAL",
  "priority": 50,
  "reset_policy": {"business_days": 5, "calendar_id": "XNYS", "calendar_version": "fixture-1", "timezone": "America/New_York"},
  "nodes": [
    {"node_id": "c1", "node_type": "indicator", "node_schema_version": 1,
     "config": {"indicator_id": "VIX", "operator": "LTE", "threshold": 20, "freshness_seconds": 10}},
    {"node_id": "n2", "node_type": "condition_result", "node_schema_version": 1, "config": {}}
  ],
  "edges": [
    {"edge_id": "e1", "source_node_id": "c1", "source_port": "result", "target_node_id": "n2", "target_port": "condition"}
  ]
}
```

구조 검증 외 서버 graph semantic validation(포트·타입·필수 입력·순환·참조·권한·한도·조건 호출 부작용 금지) 필수. 임의 eval/코드 실행 금지. [Workflow 실행](./workflow-engine.md) 및 [기능 명세](../function/trading-workflow.md)를 적용한다.

## 3. Common Event Envelope

Pydantic discriminated payload models 및 versioned JSON Schema를 `packages/contracts/events/`에 생성한다. 이벤트는 사실/상태 변화이며 명령과 구분한다. event_type 이름을 통일한다(DB outbox column도 동일). aggregate version은 동일 origin DB/aggregate 내 단조 증가 값이며 전역 commit 순서가 아니다.

| 필드 | 의미 |
|---|---|
| event_id, event_type, schema_version | 고유 immutable ID, 종류, payload 계약 버전 |
| origin_db, aggregate_type, aggregate_id, aggregate_version | 원장/집계 식별 및 순서 |
| source, series_id, source_event_at | 외부 관측의 출처·원본 시계열·원본 시각; 비해당/미확인 null |
| occurred_at, available_at, committed_at | 도메인 발생·이용 가능·영속화 기록 시각; committed_at은 전역 순서 근거 아님 |
| correlation_id, causation_id | 요청/원인 연결(최초 causation_id null) |
| mode, account_ref | 비거래 이벤트 null, 실행 이벤트 mode 및 해당 계좌 |
| payload | event_type별 typed payload; Decimal 문자열, 비밀 및 권한 제한 자료 제외 |

```json
{
  "event_id": "evt_fixture_001",
  "event_type": "market.price.updated",
  "schema_version": 1,
  "origin_db": "autoaxe_market",
  "aggregate_type": "market_series",
  "aggregate_id": "GOLD_BINANCE_PERP",
  "aggregate_version": 42,
  "source": "binance",
  "series_id": "GOLD_BINANCE_PERP",
  "source_event_at": "2026-11-25T14:30:00Z",
  "occurred_at": "2026-11-25T14:30:00Z",
  "available_at": "2026-11-25T14:30:00.120Z",
  "committed_at": "2026-11-25T14:30:00.150Z",
  "correlation_id": "corr_fixture_001",
  "causation_id": null,
  "mode": null,
  "account_ref": null,
  "payload": {"symbol": "XAUUSDT", "price": "4100.50", "currency": "USDT"}
}
```

초기 이벤트 catalog: market.price.updated, indicator.updated(정정/revision 포함), condition.satisfied, refresh.requested, refresh.completed, workflow.reset, workflow.stopped, order.intent.created, order.conflict.detected, order.filled(부분체결 및 broker fill ID), job.status.changed, authorization.revoked.

생산자의 상태 변경과 outbox는 같은 DB transaction. 전달은 at-least-once, 소비자는 event_id unique inbox와 local state/outbox를 원자 커밋 후 ack. duplicate/late/gap/unsupported schema는 재시도/격리, 필수 신호는 UNKNOWN 또는 fail closed. 소비자 checkpoint를 영속화하고 미전달 행을 재탐색한다. cross-DB 순서는 수신 모드의 durable ingress/evaluation_seq로 기록하며 과거 주문을 소급 변경하지 않는다. 전송 retry와 외부 주문 재시도를 구분한다.

## 4. 데이터 타입 및 시간

| 의미 | Python / PostgreSQL | JSON/TypeScript |
|---|---|---|
| 가격·수량·잔고·수수료·체결금액·실제 손익 | Decimal / NUMERIC(상품별 precision/scale) | canonical decimal string / string |
| 개수·순번·영업일 | int / INTEGER 또는 BIGINT | 안전 정수 범위 내 number, 범위 초과 BIGINT는 string |
| 통계 수익률·피처·예측 확률 | float64 / DOUBLE PRECISION | finite number |
| 시각 | aware datetime / TIMESTAMPTZ | ISO 8601 UTC(Z), 원본 timezone/session 별도 |
| ID·통화·단위·enum | typed ID/string | string/enum |
| 결측 | None / NULL | null + quality/reason |

Decimal을 float에서 직접 생성하지 않고 원본 문자열로 파싱한다. 반올림/tick/lot/scale은 상품·거래소·브로커 규칙을 명시 적용하며 임의 절삭/축소 금지. JavaScript number는 금융 원장 권위 연산에 사용하지 않는다. 퍼센트·%p·bp·통화/USDT 및 계약을 별도 단위로 보존한다. NaN/Infinity는 저장/전송하지 않고 null+quality로 정규화한다. UTC와 시장 로컬 calendar/DST, source_event_at/available_at/received_at/ingested_at을 구분한다.

## 5. Database 및 Role 분리

초기 PostgreSQL 17 단일 인스턴스 내 별도 Database와 login role을 구성하고 필요 시 LIVE 인스턴스를 물리적으로 분리한다. 단일 인스턴스는 HA나 OS 수준의 완전 격리가 아니다.

| Database | 소유 데이터 |
|---|---|
| autoaxe_dev / autoaxe_test | 개발/자동 테스트, 합성 데이터 및 별도 역할; 운영 자격증명 없음 |
| autoaxe_market | 공통 허용 시장 데이터·series/catalog/수집 Job/outbox |
| autoaxe_app | Auto-Axe 권한·사용자 매핑, BFF 세션, draft/공통 정의와 버전, 배포 참조 registry, control Job/outbox |
| autoaxe_backtest | BACKTEST 데이터셋/모델/연구 및 실행·재생 상태/가상 원장 |
| autoaxe_dry_run | DRY_RUN 실행·의도·이력, 브로커 주문/체결 없음 |
| autoaxe_paper_local | PAPER_LOCAL Workflow/시뮬레이터/위험·가상 주문 원장 |
| autoaxe_paper_broker | PAPER_BROKER Workflow/공식 모의 주문·체결·위험 원장 |
| autoaxe_live | LIVE Workflow/승인/주문·체결·위험 원장 |
| autoaxe_identity | Keycloak 전용 DB, Auto-Axe 앱 세션과 별개 |

공통 정의는 app DB에서 관리하고 승인된 불변 graph/group/model/calendar/risk 버전과 입력 reference를 대상 모드 DB에 snapshot/import한다. mode DB 내부 Workflow 실행·node state·order intent·승인 grant·위험 예약·주문/체결·Kill Switch·outbox·inbox·감사는 같은 transaction boundary에 둔다. mode DB가 원장 소유자이며 UI/API/MCP 집계는 인가된 read projection으로 조회한다. BACKTEST/DRY_RUN에는 해당 모드 실행 및 필요한 가상/의도 상태만 저장한다.

DB 사이 PostgreSQL FK/단일 ACID transaction을 가정하지 않는다. 공통 시장 데이터는 immutable observation ID/revision/available_at 및 제한 read/이벤트 계약으로 이용한다. 정의/참조/배포는 control DB의 version 및 durable reference reservation을 먼저 확정하고 mode DB가 idempotent import/ack; terminal 실행/실패 대사 뒤 예약 해제. 삭제와 배포 경쟁은 control registry transaction에서 직렬화하고 대기/불명 예약이 있으면 삭제 차단. cross-DB 전달은 outbox/inbox 및 retry/reconciliation으로 처리한다. 승인/권한 철회는 해당 mode gate에 durable revoke/fence를 반영한 뒤 완료로 표시한다. 공통 인가 상태 확인 불가 또는 동기화 불일치 시 신규 주문 차단; 제출 중 주문은 대사한다. MCP client 폐기만으로 독립 승인 전략을 중단하지 않는다.

PUBLIC CONNECT/기본 권한 제한, DB별 owner/migration/runtime/read/relay/Executor role 분리. runtime superuser/CREATEDB/CREATEROLE 금지. 모드별 credential/pool/allowlist 및 연결 시작 시 환경 검증; LIVE Executor에 paper/dev 쓰기 권한 없음, 역방향도 금지. API는 해당 use case별 제한 role/권한으로 접근하며 브로커 비밀 없음. 스크래퍼 DB 연결 불가. 복원/backup/PITR 후 모드별 일관성 및 브로커 대사 확인 전 LIVE 재무장 금지.

선택적 Phase 2 BFF Connection Pool의 초기 범위는 Snapshot/SSE/Market History에 한정한다([ADR](./bff-connection-pool.md)). `autoaxe_app_runtime`과 `autoaxe_market_read`의 app별 pool/DSN/lease를 분리하고 매 checkout 현재 DB, login/session/current role, CONNECT 및 LOGIN/유효기간을 검사한다. 기존 인증·권한·PIT 및 트랜잭션 경계는 불변이다. PostgreSQL의 기존 connection은 CONNECT 철회만으로 종료되지 않으므로 재사용을 권한 증거로 취급하지 않는다. guard 실패/불일치/queue·획득 timeout은 503으로 차단하며 direct fallback·실패 업무 재시도 금지. 자격증명/HBA/TLS 회전은 별도 admission fence, drain/role session terminate, 새 인증 및 pool 재구성 필요; checkout SQL은 fresh login과 동등하지 않다. idle/reset 실패 및 깨진 세션을 폐기하고 lifecycle 종료 시 회수한다. 기본 direct, 실제 활성화는 보안·부하·운영 검수와 별도 승인 후 가능하다.

## 6. BFF 인증 세션 저장소

Keycloak은 OIDC/OAuth 사용자 인증·MFA·토큰 발급 담당. FastAPI BFF는 `autoaxe_app.identity.web_sessions`에 opaque random session ID의 hash, principal_ref, token reference 또는 암호화된 서버측 token, created/last_seen/idle/absolute expiry, CSRF secret/reference, authorization version, revoked_at을 영속화한다. 쿠키는 HttpOnly/Secure/SameSite, 좁은 scope, 세션 식별자만 저장한다. 로그인/권한 변경 시 회전, logout/revoke server state 검사, CSRF/Origin 검증, 만료 청소 및 동시 갱신 잠금. 토큰 암호화 키는 DB/backup과 별도 secret, 로그/trace에 원문 금지. 기존 보안 정책의 세션 시간 기준을 적용한다.

Valkey는 선택적 cache/알림이며 session authority가 아니다. 폐기된 세션을 캐시로 재허용하지 않는다. DB/인가 확인 불가 시 보호 요청 차단. MCP 원격 OAuth 및 stdio 신원은 BFF cookie와 분리하고 공통 권한 정책을 사용한다.

- OIDC state는 유효성 검증 및 row lock으로 단회 소비하고 외부 token 교환 전에 독립 transaction으로 commit한다. 교환/검증 실패도 state 재사용을 허용하지 않는다. 잘못된 JWT/JWKS, 암호화 verifier, 비ASCII/초과 state·nonce 입력은 일반 인증 거부로 처리하고 내부 예외/비밀을 노출하지 않는다. 세션/CSRF 입력도 hash/비교 전에 검증한다. 기존 signature/issuer/audience/expiry와 현재 grant 검증은 유지한다.

### 6.1 Authorized Market History 페이지 계약 (2026-12-15, FR-006/P2.7)

- 기존 GET /api/v1/dashboard/authorized/market/{series_id}의 기본 조회, limit 1~200, as_of, 시리즈별 순서 및 카드/FedWatch의 collector health는 유지한다. 선택적으로 paged=true 또는 range_days/start/end/quality/cursor를 전달하면 서버 필터·페이지 조회를 사용한다. 새 응답 meta 필드는 기존 응답에서 null이며, paged 모드에서는 next_cursor(종료 시 null), snapshot_version(정밀도를 보존한 10진 문자열), range_start/end, quality_filter, time_basis, scanned_count를 반환한다. paged 응답에는 현재 collector health를 역사적 상태로 섞지 않는다.
- 기간은 UTC 반개구간 [start,end). range_days=1~3650은 서버 as_of에서 역산하며 명시 start/end와 동시에 사용하지 않는다. 두 명시 경계는 최대 3650일, 단일 경계도 허용; 명시 경계와 as_of는 미래 조회 금지. 일봉은 canonical session_date 이벤트 키의 UTC 날짜 경계, 1초 누적 거래량은 로컬 received_at, 다른 시리즈는 source_event_at을 사용한다. 원본 시각 null은 기간 미지정에서만 조회 가능(누적 거래량/일봉의 별도 의미는 유지); 원본 시각으로 수신·partition 시간을 대체하지 않는다.
- 매 요청 현재 세션/indicators:read, Owner/재배포 audience, DB read role 및 기존 source 승인/저장/권한 버전·mapping gate를 재검사한다. Market DB의 REPEATABLE READ READ ONLY에서 현재 커밋된 series_version 및 cutoff를 고정한다. available_at/ingested_at≤as_of, series_version≤watermark 및 기존 mapping/권한 버전 조건 뒤 event_key별 최신 revision을 선택하고, 그 이후 기간·keyset·표시 품질을 적용한다. 늦은 commit/과거 시각으로 새로 적재된 revision 및 invalidation으로 superseded된 이전 값의 재등장을 방지한다. 기존 FedWatch capture 순서, 일봉/Archive event_key 순서, partition_at/series_version/observation_id DESC를 보존한다.
- Base64 cursor는 불투명한 위치 표현이지 인증 토큰·서명이 아니다. series/source/mapping/현재 grant version/audience/limit/기간/품질/cutoff/watermark를 scope hash에 포함하고, anchor version/UUID는 동일 PIT의 기간 내 최신 개정 후보에 존재해야 한다. 입력 최대2048자, 잘못된 형식·범위·scope·anchor·미래 version/cutoff는 400(HTTP schema 검증은422), 권한 거부403, 세션 거부401, DB 실패503. 무서명 커서는 독립적으로 인가하며 위조 불가능하다고 주장하지 않는다. 다른 승인 audience로 전환·grant 회전 시 기존 scope를 거부한다. 각 요청의 권한 snapshot은 실행 중 요청의 즉시 철회 보증이 아니다.
- 품질 필터는 저장된 raw quality가 아니라 기존 표시 정책(일봉 무효/불완전 unknown, Yahoo delayed bar 300s, 기존 VIX/oil 10s 등)을 공유한다. SQL에서 기간/anchor를 적용한 뒤 최대1000 후보와 1 lookahead를 읽어 정확한 표시 품질로 최대 limit건을 선택한다(품질 미지정 시 limit+1 후보만). next_cursor는 마지막 소비 후보 기준이며 빈 페이지에도 존재할 수 있다; scanned_count는 전체 건수가 아닌 실제 검사 후보 수. 동일 DB statement timeout5s 및 pool/direct/guard 정책 유지. DISTINCT/정렬의 실제 DB 작업량까지 1000행으로 제한하는 것은 아니므로 대규모 history query plan/index/부하 최적화는 [이관 검증](../development/PHASE_02_DEFERRED_FINAL_VALIDATION.md)에서 실측한다.
- UI는 authorized query prefix, series/filter/cursor/reset generation별 cache, no-store/AbortSignal, session 재확인 및 chain metadata 검증을 사용한다. 현재 페이지의 행만 차트/표에 표시하고 sparse quality filter는 중간 점을 누락시킬 수 있으므로 표만 표시한다. next로 기존 cutoff를 유지, refresh/filter 변경은 새 첫 페이지를 조회. 인증 상실/실패 시 기존 행 숨김; SSE 기존 purge/reset 정책 보존. 현재 승인된 단일 series/source 조회이지 서로 다른 소스의 시간축·값 병합 기능은 아니다.
- Authorized Snapshot/History bodyless REST GET만 locked FastAPI0.165 function-scoped dependency로 ASGI disconnect를 관측한다. 요청별 ContextVar에 공유 thread Event를 두고 identity transaction/loan 정상 종료 후 관측된 disconnect이면 새 market DB 작업을 시작하지 않는다(내부 HTTP503, 이미 끊긴 transport로 결과 전송 없음). 비어 있지 않은 Content-Length/Transfer-Encoding/Expect는 이 watcher 대상이 아니며 예상 밖 body를 drain하지 않는다. 응답 전 watcher 취소/join, SSE poll 및 다른 endpoint 적용 없음. 실행 중인 SQL/owner thread/lease 강제 취소·중도 반환·새 timeout/retry 없음. check 이후 경쟁 및 whole-request deadline/실제 packet fault/운영 수용은 별도 검증. 기존 권한/응답/PIT 계약과 locked runtime 유지.

### 6.2 공식 문서 탐색 및 검수 계약 (2026-12-15, FR-211/303/305/306)

- 공식 문서 수집은 고정 source ID 및 기존 공식 URL identity 검증을 사용한다. 새 자동 탐색은 명시 opt-in --discover로 기존 source별 예약 안에서만 동작하고 운영자 검수 plan/one-shot 경로와 독립이다. Fed FOMC calendar HTML, BoE 공식 News RSS (`https://www.bankofengland.co.uk/rss/news`), ECB press RSS, NVIDIA press RSS는 수집 문서에 명시된 정확한 index만 허용한다. 신규 권한/임의 URL/프록시/리디렉션/실행 코드/일반 브라우저 탐색 없음. 기존 source leader, commit-before-network reservation, 각 요청 전후 및 저장 직전 현재 permission/circuit fence 유지. source당 slot당 index 최대1 + document 최대1, 기존 21600초 cadence. BOJ/SEC 기존 주기와 절차 불변.
- 보수적 bounded parse, Fed/ECB URL 날짜, BoE 실제 완전한 날짜 근거(월별 URL로 일자 추정 금지), NVIDIA 제목과 정확한 분기 실적 URL. RSS strict UTF8/RSS2, DTD/ENTITY 금지, HTML 상대경로는 고정 index 기준으로만 해석. 기존 문서 validator의 HTTPS host/path scope 통과, query/fragment/port/credentials/redirect/임의 domain 차단. 정책 결정일/URL 양방향 중복/충돌 및 issuer URL key의 현재 grant 중복 제거. 실제 본문 제목/날짜/재무·정책 문맥 검증은 identity screen이지 실제 수치·발표시각·발효일·원문 진위 독립 검수 대체 아님.
- 자동 capture는 기존 immutable inbox(review_required, candidate=null, raw SHA256/rendered text, source_url, document_key, captured_at, permission_version)만 저장한다. 검수 전에 이벤트/가이던스/API 공개 없음. 독립 관리자 current-permission capture/hash 및 reviewer/evidence를 승인하고 runtime promote 시 재검사. first_seen/available/issued/effective 구분, 미확인 null. 원문 변경 시 기존 explicit recapture/review를 유지하고 아래 선택적 재확인도 지원한다. 목록 전체 coverage나 공급원 운영 권리 증명 아님.
- 잘못된 index/본문/HTTP 응답/권한 중도 변경은 저장/승격 없이 실패. 하나의 source에서 실패해도 다른 source를 독립적으로 처리; 실패 slot은 그대로 소비하고 기존 circuit/backoff 적용. 같은 slot에서 다른 후보로 우회하지 않는다. 자동 one-shot 일부 미도래/실패는 exit1, 기존 explicit-only CLI 종료 계약 유지. [운영 절차](../user-guide/PHASE2_OPERATIONS.md) 및 [합성 통합 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-document-discovery.md).

**후속 실제 응답 감사 및 정정 재확인 결정 (2026-12-15):** Fed/ECB의 실제 응답 차이에 따라 Fed/ECB 본문은 1MB 경계 안에서 유일한 정확한 제목과 인접 완전 날짜(±2 비어 있지 않은 줄), 모순 없는 날짜 및 후속 정책금리 문맥(16k 문자)을 검사한다. ECB RSS2의 정상 nonempty 일반 보도자료 feed에 정책 항목이 없으면 빈 후보로 처리; 빈 channel·malformed·인식한 유형/URL 불일치는 실패. BoE 기존 index는 302 오류 경로, 별도 공식 list는 정적 결정문 링크 없음으로 실제 자동 탐색 미수용; endpoint 교체/리디렉션 추적/공개일→결정일 추정 금지. NVIDIA 실제 RSS→본문 identity 표본 통과. [실제 응답 및 제한](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-audit-revisions.md).

**동일일 추가 source 계약 보완 (위 당시의 BoE 미수용/ECB 본문 판정에 대한 후속):** [공식 RSS 목록](https://www.bankofengland.co.uk/rss)이 링크한 BoE News RSS와 그 canonical 결정문에서 실제로 확인한 구조로만 변경한다. BoE 자동 탐색은 strict RSS2 title의 월·연도와 정확한 월별 HTTPS URL을 맞춰 URL 후보를 선택하며 RSS pubDate/description/월별 URL로 결정일을 추정하지 않는다. 한 slot에서 문서 최대1개를 읽고 정확한 월별 summary heading, 뒤따르는 명시적 meeting-ending day 및 Bank Rate/vote 문맥, 일치하는 minutes heading으로 회의 종료일을 확인한다. 미래 또는 불일치·모호한 날짜/본문/URL은 거부한다. 현재 grant의 알려진 URL은 기본 scan에서 body 없이 건너뛰며 기존 explicit 기록의 일자는 이 경우 재검증하지 않는다. recheck 시 body-derived day와 기존 key 양방향 충돌을 차단한다. 이전 explicit 잘못된 일자/동일 날짜 다른 URL이 발견되어도 기존 기록을 자동 수정하지 않는다. 신규 URL 우선 및 같은 raw hash dedup/독립 검수 그대로. 정상 unrelated-only BoE RSS도 빈 후보이며 빈 channel/malformed/인식된 유형·URL 불일치는 실패. 기존 잘못된 HTML index를 따라가거나 오류 redirect를 우회하지 않는다. ECB 실제 본문에는 undated navigation과 dated release에 정확한 제목이 반복되어 ECB에 한해 날짜 없는 중복 제목만 무시, 유일한 날짜 적격 제목과 일치하는 인접 날짜, 다른 dated heading의 모순 없음, 다음 동일 제목 전 및 16k 이내 후속 rate 문맥을 요구한다. Fed의 유일 제목 기준 유지. 새 공급원 권한/공개·발효 시각·금리 추출이나 자동 승격을 추가하지 않는다. [후속 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-official-policy-followup.md).

- 선택적 `--recheck-revisions`는 `--discover`가 지정된 source에만 적용한다. 기존 신규 URL 우선; 해당 index의 현재 grant 내 미수집 후보가 없을 때만 기존 canonical URL 중 하나를 순환 재확인한다. 같은 source slot에서 index≤1, body≤1 그대로, 새로운 주기/권한/네트워크 경로 없음. DB migration0076은 기존 cursor의 1~16자 legacy 범위와 별개로 해당 네 source에만 `revision:<URL SHA256>`를 허용한다. 동일 원본 hash를 현재 grant에서 이미 수집했으면 새 capture 없이 성공 cursor만 갱신, 다른 hash면 기존 append-only review_required inbox. 실패/권한 변경 시 cursor 및 capture 미기록; 저장 시 기존 source lock/current grant 재검사. A→B→A의 동일 역사 hash는 중복이며 별도 재게시 시각 이벤트를 만들지 않는다. 원본 bytes 변화는 navigation/markup 변화일 수 있으며 실제 정정 금융값을 뜻하지 않는다. ETag/Last-Modified는 의미적 정정 증거 또는 재검수 면제 조건으로 사용하지 않는다.
- 자동 재확인 범위는 현재 지원 index에 남아 있는 URL에 한정; 지속적인 신규 문서·실패가 있거나 rolling feed에서 사라진 문서는 재확인 지연/누락 가능. 정상 빈 feed에서는 body 요청 없음. 다른 URL/정정본의 결정일 충돌은 기존 차단, 사라진/지원 외 URL 및 동일 hash 재게시의 별도 시각 검수는 기존 운영자 explicit 경로. 모든 신규 실제 원본/공개/발효/정정 판단은 독립 검수 및 PIT/current permission을 그대로 요구한다.

## 7. Scrapling Job/Result 내부 API

- Fixed-document browser fallback is exact reviewed main-frame GET only, context-wide deny, no redirect/retry inside route.fetch, WS never forwarded and setup/response cleanup failures sticky. Stealth transport uses inert renderer response and original validated upstream bytes for the parser; no active upstream document script, not an interactive UI scraper. External source-specific network/TLS/DNS enforcement remains mandatory. Operational preflight verifies exact brokered worker control+own egress zone and sandbox profile, scheduler market-only and broker market+private control; configuration checks alone do not attest the gateway. PizzINT separate collector not included in five brokered worker proof.

- Current source grant admission: affected collector, review, storage, REST, snapshot/SSE and readiness paths require existing action/audience/version gates plus verified_at not later than DB current clock and nonblank evidence. No historical query cutoff may substitute for current authority. Source evidence remains exact for provenance/finality. SEIBro independent adapter grant requires nonblank evidence and current verified_at; migration0077 exposes only generated evidence_present boolean to market read role, not original evidence_ref/reviewer. Invalid adapter evidence suppresses automatic eligibility and emits refresh without implicitly revoking storage approval. Existing backup-based migration rollback policy applies.

- BLS v1 explicit CLI와 scheduler는 동일 `bls_actual` source leader/3600s durable slot/25 daily requests/circuit/current-grant fence 및 원자적 admission을 공유한다. Explicit subset도 shared slot을 소비한다; nonstored 상태로 별도 요청/재시도 우회 금지. 새 identity response SHA256/capture grant provenance는 semantic revision의 immutable receipt와 결합, 동일 의미 재수집은 최초 기록 보존. Yahoo equity의 late error/health는 source lock 하에서 pinned grant와 circuit 재확인, 기존 강한 denial 및 새 grant 상태 보존. 만기 검수 저장/읽기/SSE는 storage-only current grant에서 실제 DB 현재시각보다 미래인 검증시각 또는 공백뿐인 근거를 거부. Pinned expiry bundle ledger comparison은 read-only operator preflight이며 실제 source 권리/독립 원문 검수 대체 아님.

- 공식 BLS v1 response는 strict UTF8/JSON(no duplicate/nonfinite), exact group/series/period/decimal string 및 유일성·크기 경계 검사; 명시 '-'만 결측, malformed batch 저장 금지. identity encoding만 수용. 공식 event page의 primary available_at DESC/source_id 유지, 동일 receipt의 정확한 BLS 월간 실제값은 YYYY-MM DESC 후 event_uid 순. 공개시각 미확인은 null, receipt를 과거 공개시각으로 소급하지 않는다.
- SEIBro dedicated single/daily 예약은 commit된 exact slot/version/clock/current grant/adapter/circuit을 source lock에서 launch 직전과 stage/promotion 직전 재검사한다. 만료/교체/철회/회로 개방 결과 거부, same-slot retry 금지, 기존 86400초 cadence 유지. lock 해제 후 외부 호출 사이 즉시 취소까지 보장하지 않으며 반환 결과는 재차 차단한다.

FastAPI private scrape-broker에서 `/internal/v1/scrape/jobs/claim`, `/internal/v1/scrape/jobs/{job_id}/heartbeat`, `/internal/v1/scrape/jobs/{job_id}/result`를 구현한다. collector/scheduler가 durable job을 등록하고 isolated worker가 pull/claim한다. 내부 mTLS 서비스 인증(전용 인증서/identity, rotation), 작업 scope 및 lease/fencing token을 적용한다. worker는 broker 외 내부 접근·DB/브로커 비밀이 없다.

- 요청: job_id, source_id, adapter_version, schema_version, 허용 enum/range parameters, deadline_at, timeout_seconds, permission/mapping version, job nonce 및 lease token. 사용자 임의 URL·코드·shell/SQL/파일 경로 금지.
- 결과: job_id, source_id, adapter_version, lease token, status, source timestamps, collected_at, observation candidates(typed unit/value/provenance/quality), error_code/retryable. 응답 크기/개수 제한. raw evidence는 권한/보존 정책에 맞는 참조만.
- broker는 worker 신원·lease/nonce/source/adapter/권한·크기·schema를 재검증하고 만료/철회/중복 결과를 거부 또는 기존 처리 반환. validation writer만 적재 및 outbox 기록. lease 만료 회수·제한 retry·heartbeat·deadline·결과 멱등성. 외부 통신은 [수집](./data-collection.md) 및 [보안](./security.md)의 최신 정책을 따른다.

## 8. SSE Snapshot + Version

브라우저 기본 복구는 REST snapshot + SSE delta/invalidation. 장기 SSE replay 저장소는 초기 필수 아님. 동일 origin BFF cookie, 서버 권한 확인, heartbeat/bounded buffer.

1. 구독 ready 후 이벤트를 버퍼링하면서 snapshot을 조회한다. snapshot은 resource/aggregate ID, mode, version(또는 version vector), as_of를 포함한다.
2. delta의 aggregate version이 snapshot 이하이면 무시, 연속 버전이면 적용. 누락/역전/overflow/권한 변경/미지원 schema/coalesced invalidation은 snapshot 재조회. 복수 aggregate별 version을 관리하며 전역 commit cursor로 오용하지 않는다.
3. 재접속 시 항상 snapshot 재동기화 및 reconnecting/stale 표시. Last-Event-ID는 보조이며 장기 replay를 보장하지 않는다. Workflow 실행은 UI 연결과 독립.
4. TanStack Query key는 account/mode/resource/version/기간 구분. UI coalescing은 표시 최적화만 허용하고 원본·업무 이벤트·평가 로그는 원장에 남긴다. 상세 로그는 cursor pagination REST.
5. snapshot/delta 모두 인가 검사, 세션 만료/폐기 시 stream 종료. 권한 상실 cache 제거. DB/인가 장애 시 과거 화면을 정상 상태로 표시하지 않는다.
6. Authorized Market snapshot의 version vector는 커밋된 series head이며, PIT 시점에 값이 공개 가능한 버전과 동일하다고 가정하지 않는다. SSE replay는 인가 범위 내 커밋 원장의 연속된 identity/version만 확인하며 데이터 값·공급자 시각은 전달하지 않는다. REST 값에는 기존 available_at/ingested_at ≤ as_of 조건을 유지한다. 커밋됐지만 아직 PIT에서 보이지 않는 값은 노출하지 않고, 같은 버전에서 값이 공개 가능해지면 market.refresh로 재조회한다. 실제 누락·역전·중복·권한 변경 및 overflow는 종전과 같이 resync한다.
7. 선택적 BFF pool은 SSE 초기 및 poll 단위의 기존 DB 조회에만 적용한다. heartbeat/idle/yield 대기 중 lease를 보유하지 않고 매 poll 새 live 권한을 확인한다. DB authority/checkout 장애 시 기존 `authority_unavailable` terminal resync와 EOF, 새 연결 시 정상 snapshot 재동기화를 유지한다. DB 고갈을 이유로 세션·권한 검사를 생략하거나 stale 값을 정상으로 표시하지 않는다.
8. 기본 API 이미지의 `DashboardDrainServer`는 Uvicorn connection drain 시작 전에 프로세스/앱별 authorized dashboard SSE 종료 fence를 set한다. 신규 stream admission은 초기 조회 전/후 HTTP503으로 거부하고, 열린 stream의 poll wait를 깨워 EOF; 진행 중 권한/DB 작업은 강제 중단하거나 lease를 타 thread에서 반환하지 않고 정리된 결과 및 남은 invalidation을 폐기한다. 새 event schema나 stale 값 전송 없음, 기존 EOF reconnect/snapshot 복구 사용. 기존 authorization/PIT, poll cadence/limit, capacity/cleanup 및 timeout 계약 유지. 이 fence는 운영 ingress 전면 차단, credential rotation, 모든 API route drain, 실제 packet partition 또는 막힌 write의 해결을 보장하지 않는다.

## 9. Frontend 필수 및 선택 라이브러리

필수: React, TypeScript, Vite, React Router, TanStack Query, Zustand, Tailwind CSS/CSS variables, @xyflow/react(React Flow), TradingView Lightweight Charts, Apache ECharts, TanStack Table/Virtual, React Hook Form/Zod. 개발/검증 필수: Vitest, Testing Library, Playwright(UI E2E), TypeScript/ESLint/Prettier. ELK.js 자동 레이아웃은 선택이며 실행 순서 변경 금지. 수집 프레임워크 Scrapling과 UI E2E Playwright를 구분한다. 라이선스/버전은 Phase 0에서 검증한다.

## 10. 구현 단계 및 계약 검수

전역 개발 단계는 [testing-roadmap.md](./testing-roadmap.md)의 Phase 0~8만 사용한다. 도메인 세부 작업은 해당 Phase의 하위 작업으로 관리하며 선행 의존성 충족 시 병렬 개발 가능. Phase 0에서 OpenAPI/TS 생성, schema version, DB/role skeleton 및 계약 fixture를 검증하고 실제 도메인 스키마는 관련 Phase에서 완성한다.

| 검수 | 필수 수용 기준 |
|---|---|
| API | OpenAPI/TS drift, strict compile, 오류 매핑, pagination/version/idempotency |
| Graph | 구조/semantic validator, migration, 승인 해시와 presentation 분리, UI/API/MCP/backtest round-trip |
| Event | schema/duplicate/late/gap/unknown version, outbox/inbox crash/recovery, cross-DB 실패 주입 |
| 데이터 | Decimal precision/round-trip, UTC/DST, invalid number/null quality |
| DB | CONNECT/role, 잘못된 모드/credential, cross-mode 쓰기 차단, 참조 삭제 경쟁/revoke fence |
| 세션 | fixation/expiry/revocation/CSRF 및 DB 장애 fail closed |
| Scraper | mTLS/lease/nonce/권한/크기/schema/중복 결과와 격리 |
| SSE | 최초 snapshot race, gap/duplicate/overflow/reconnect, 권한 철회, cache 모드 분리 |
| Frontend/로드맵 | 필수 UI 기능/라이선스/빌드, Phase별 수용 기준, LIVE 별도 승인 |

[API](./backend.md) · [DB](./data-storage.md) · [Workflow](./workflow-engine.md) · [보안](./security.md) · [Frontend](./frontend.md)
