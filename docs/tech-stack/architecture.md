# 시스템 기술 아키텍처

> 기술 설계안 · [전체 시스템 명세](../design/specification.md)

## 1. 배포 단위와 논리 경계

```mermaid
flowchart LR
  U[Web Browser] --> P[Caddy HTTPS]
  H[External AI Host] --> P
  P --> WEB[React static SPA]
  P --> API[FastAPI API]
  P --> MCP[Auto-Axe MCP]
  P --> IDP[Keycloak auth paths]
  API --> S[Shared Application Service]
  MCP --> S
  C[Async Collector] --> DB[(PostgreSQL databases)]
  C --> SB[Private scrape job broker]
  SB --> SW[Isolated Scrapling worker]
  SW --> EG[Restricted egress gateway]
  EG --> PUB[Approved public sources]
  S --> DB
  S --> NH[Private nhplug-mcp adapter]
  NH --> N[NH read APIs]
  DB --> W[Workflow Engine]
  DB --> J[Scheduler and Job Worker]
  J --> A[Parquet and model artifacts]
  W --> DB
  DB --> E[Isolated Trading Executor]
  E --> B[NH SDK broker API]
  DB --> F[Outbox relay]
  F --> V[Optional Valkey notifications/cache]
  F --> API
```

공통 Application Service는 독립 서버를 뜻하지 않는다. API/MCP/worker에 설치되는 공통 Python 패키지다. 모든 변경은 해당 서비스의 정책 및 Repository/UoW를 거친다. API/MCP는 별도 진입 프로세스(동일 코드베이스)이며 MCP는 하나의 논리 endpoint다. Workflow/수집/분석 프로세스는 서로의 HTTP API를 무분별하게 호출하지 않고 명시적 DB 계약과 이벤트로 협력한다. Executor는 제한된 DB role 및 독립 credential을 사용하며 일반 API/MCP의 브로커 주문 권한은 없다.

| 프로세스 | 책임 및 독립성 |
|---|---|
| api | REST, 세션/권한, SSE 스트림, 조회/변경 명령. 수집·학습·매매를 요청 스레드에서 직접 실행하지 않음 |
| mcp | 로컬 stdio 또는 원격 Streamable HTTP, 10개 도메인 등록, 공통 서비스 |
| collector | 장시간 WS, REST 폴링, 허용 파서, 정규화·품질·batch writer |
| scrape-worker | Scrapling 전용 격리 프로세스, source_id 기반 제한 job, DB·거래 비밀 접근 없음; 검증된 후보만 broker 반환 |
| scheduler | 거래소 달력 및 발표 일정 기반 durable job 생성, reset 이벤트 예약, 중복 방지 |
| workflow | 활성 run 평가, 상태/체크포인트, 주문 의도 생성 및 중단 처리 |
| worker | 백테스트, 피처, 모델, 수집 재실행 등 CPU/IO job; 동시 실행 제한 |
| outbox relay | 커밋된 이벤트 재전송, UI 알림 및 consumer 전달. 전송 중복 허용·소비자 멱등 |
| nhplug-read | 외부 MCP stdio 프로세스의 전용 adapter; 조회만 수행, private |
| executor | 주문 리스크 재검증·SDK 제출·체결 대사·Kill Switch. 독립 비밀·네트워크·실행 모드 |
| postgres / idp | PostgreSQL Database/Role 분리, Keycloak 전용 DB 및 Auto-Axe BFF 세션 분리 |

초기에는 collector/scheduler/worker/outbox를 역할별 command로 같은 이미지에서 실행 가능하게 한다. 분리 개수는 운영 프로필에 따라 조절하되 executor는 항상 격리한다.

### 1.1 진화적 아키텍처와 서비스 분리 기준

2026-12-08 사용자 승인으로 ADR-001의 장기 방향을 명시한다: **Event-driven Modular Monolith with Isolated Workers and Services**. 핵심 API/BFF는 모듈러 모놀리스로 유지하고, 독립적인 장애 격리와 확장이 필요한 서비스만 점진적으로 분리한다. Monorepo, 별도 실행 프로세스, Docker 컨테이너, 논리 DB 분리 자체는 완전한 마이크로서비스 또는 물리적 HA를 의미하지 않는다.

| 경계 | 유지/진화 방향 |
|---|---|
| Core API/BFF 및 공통 Application Service | 모듈러 모놀리스 유지. 도메인별 use case/port/repository/UoW와 인증·권한·버전 계약을 명확히 하며 API/MCP가 공통 정책을 사용 |
| Market Data / Collector | 현재 독립 실행 Worker와 공통 시장 원장 유지. 공급원별 수집 장애·자원·호출 제한을 격리하고 병목이 증명될 때만 별도 서비스/독립 배포 경계 검토 |
| Workflow Engine | 기존 별도 실행 Worker와 모드별 원장 유지. Market Journal/Inbox/Ack, versioned snapshot 및 Stop-first 계약으로 추출 가능성을 확보하되 필요성 검증 전에는 추가 네트워크 서비스로 전환하지 않음 |
| Scraper / Broker / Egress | 기존 보안 격리 유지. 제한된 typed job/result·mTLS 경계와 비밀·DB 접근 제한을 약화하지 않음 |
| Research / Backtest | durable job과 독립 Worker, 자원 한도 우선. CPU/RAM 병목 및 별도 릴리스 필요성이 입증되면 서비스 추출 검토 |
| Trading Executor | 기존 별도 패키지/이미지/비밀/네트워크/role 격리를 필수 보안 경계로 유지. 주문 권한, 모드별 원장, Stop/Kill Switch 및 대사 불변식 보존 |

추출 후보마다 다음을 ADR로 기록한다.

1. 필요성: 실제 지연(p95), backlog, CPU/RAM/DB 연결·락·저장소, 장애 전파, 독립 배포 또는 보안 요구. 단순 기술 선호가 아닌 재현 가능한 증거와 운영비 비교. 안전에 필수인 기존 격리는 실측 부하를 기다리지 않는다.
2. 대안: 현 구조 유지, 모듈 정리, Worker/리소스 격리, DB 튜닝 및 선택적 서비스 추출 비교. 비용·복잡도·실패 모드·복구 시간을 평가하고 추출 이점이 충분하지 않으면 유지한다.
3. 계약: 추출된 서비스의 데이터 쓰기 소유권과 credential/role, versioned API/이벤트, idempotency, lease/fencing, Outbox/Inbox, timeout/backpressure 및 실패 시 안전 상태. 타 서비스 소유 테이블 직접 쓰기나 cross-DB ACID 가정으로 경계를 우회하지 않는다. 기존 PostgreSQL 논리 DB가 충분하면 물리 DB 분리는 요구하지 않는다.
4. 전환: 호환 가능한 점진적 변경, 단일 writer, 마이그레이션/롤백, 이전·신규 경로의 정합성 비교, 실제 DB/프로세스 기반 계약·장애·권한·부하 회귀 검증. 기능/보안/수집/거래 정책과 Phase 승인 범위를 그대로 지킨다. 독립 배포나 물리 HA는 실제 증거로만 인정한다.

실행 시점은 [개발 계획 §1.1](../development/PHASE_PLAN.md#11-진화적-아키텍처-원칙-2026-12-08-사용자-승인)과 [인프라 확장 기준](./infrastructure.md#4-확장-기준)을 따른다. 이 결정은 장기 방향이며 새로운 서비스가 이미 구현·배포되었다는 의미가 아니다.

## 2. 저장·통신 결정

[공통 기술 계약](./contracts.md)을 적용한다. 위 DB 노드는 단일 PostgreSQL 인스턴스 내 market/app/identity/모드별 Database의 논리 표현이다. 모드별 local UoW에서 Workflow·주문·위험·outbox를 원자 커밋하고 DB 사이에는 versioned snapshot/reference와 at-least-once outbox/inbox를 사용한다. API는 OpenAPI 3.1, Workflow는 versioned JSON Schema, 이벤트는 Pydantic Envelope, scraper broker는 내부 FastAPI+mTLS, BFF 세션은 PostgreSQL, UI 복구는 Snapshot+Version이다.

조건의 유효 충족은 RefreshCoordinator를 통해 나머지 관련 조건의 데이터를 즉시 갱신 요청하고 committed snapshot 재평가로 이어진다. 주문 Executor 내부 Order Coordinator는 계좌/모드별 priority·매수/매도량·위험 예약을 관리한다. BACKTEST/DRY_RUN/PAPER_LOCAL/PAPER_BROKER/LIVE는 각각 격리된 실행 상태와 원장을 사용한다.

- 동기 요청: REST JSON(OpenAPI), MCP JSON-RPC; 조회·검증 및 단건 명령. 쓰기 작업은 DB 트랜잭션과 idempotency key, expected_version을 사용한다.
- 장기 작업: PostgreSQL jobs + lease/heartbeat, FOR UPDATE SKIP LOCKED 기반 claim; 요청 응답은 Job ID. 큐와 결과 원장을 DB로 일원화해 초기 Redis/Celery의 추가 복잡성을 피한다.
- 이벤트: 동일 트랜잭션의 outbox, durable 소비자 checkpoint/inbox. 소비는 at-least-once, 외부 주문은 exactly-once라고 주장하지 않는다. PostgreSQL NOTIFY나 Valkey는 깨우기/캐시용이며 유실돼도 DB polling으로 복구한다.
- 화면 실시간 상태: SSE + snapshot/version/cursor, 브라우저 재접속 시 snapshot 재조회. 시장 소스 WebSocket과 UI 전송을 분리.
- 내부 도메인: Python typed DTO, UTC aware datetime, Decimal 금액/수량, versioned JSON. 외부 소스별 값 정의 및 단위 강제.
- 저장: PostgreSQL 17 transactional truth, Parquet immutable 연구 스냅샷/허용된 원본 아카이브, DuckDB 로컬 분석. Valkey는 선택적 캐시이며 장애 시 주문 조건의 안전성을 훼손하지 않는다.

## 3. 프로젝트 구조 (제안)

```text
auto-axe/
  apps/
    web/                       # React SPA
    backend/
      pyproject.toml
      src/autoaxe/
        entrypoints/           # api, mcp, collector, scheduler, worker, engine, relay
        domain/                # market, indicator, groups, workflow, prediction, portfolio, trading
        application/           # use cases, authorization, UoW, ports
        adapters/              # providers, db, nhplug_read, API DTO
        infrastructure/        # event store, jobs, config, telemetry
      migrations/
      tests/
    executor/                  # 별도 패키지/이미지, SDK credential
  packages/
    contracts/                 # OpenAPI 3.1, workflow/event JSON Schema, generated TS types
  infra/
    compose/
    caddy/
    observability/
  tests/
    e2e/
    fixtures/                  # 합성 또는 이용 허용 자료
  docs/
    tech-stack/
    examples/                  # 기존 PoC 보존
  .github/workflows/
```

의존성 방향은 domain ← application ← adapters/entrypoints. 도메인에서 FastAPI·SQLAlchemy·MCP·브로커 SDK 직접 import 금지. executor에 공유할 것은 versioned order contract와 필수 검증 규칙만, 일반 서비스에 SDK 주문 credential이 들어가지 않게 한다. monorepo CI는 변경 경로 기반 실행.

## 4. 기술 결정 기록

| ADR | 선택 | 이유 / 보류 대안 |
|---|---|---|
| ADR-001 | Python 모듈러 모놀리스 + 별도 실행 프로세스; 증거 기반 점진적 서비스 분리 (§1.1, 2026-12-08 사용자 승인) | 핵심 API/BFF 유지, 기존 코드와 ML/NH 연동 재사용; 필요한 장애 격리·확장·보안 경계만 추출, 전면 microservices/K8s 오버헤드 배제 |
| ADR-002 | React + Vite + React Flow | 노드 편집기, 클라이언트 중심 대시보드; SSR/Next.js 및 자체 canvas 엔진 불필요 |
| ADR-003 | PostgreSQL 모드별 DB 원장 | 동일 모드 원자성·DB/Role 격리; cross-DB outbox/inbox; MongoDB·별도 TSDB 초기 제외 |
| ADR-004 | PostgreSQL durable queue/outbox | 상태·명령 원자성, 단순한 운영; Kafka/RabbitMQ/Temporal은 부하 증명 후 |
| ADR-005 | 자체 상태 머신 | 조건 유지·UNKNOWN·참조·영업일 리셋·결정론 replay; n8n/ComfyUI는 UX 참고이지 주문 엔진 아님 |
| ADR-006 | 별도 주문 Executor | 조회 MCP 제한과 실주문 권한 분리, fail closed |
| ADR-007 | 단일 통합 MCP + Keycloak/Caddy | 원격·로컬 지원, 표준 인증, 내부 권한 검증 |
| ADR-008 | CPU 연구 스택 및 Parquet | 작은 주간 표본·재현성 우선, GPU/분산 ML 미채택 |
| ADR-009 | Scrapling 수집 프레임워크 | 사용자 지정; 직접 Playwright scraper 교체, HTTP 우선 및 별도 격리 렌더링 |
| ADR-010 | Defense in Depth 및 외부 기본 차단 | Caddy/Keycloak + host firewall + scraper/Executor 격리, [보안](./security.md) |
| ADR-011 | [선택적 BFF 역할별 Connection Pool](./bff-connection-pool.md) (2026-12-14 사용자 승인) | Linux 연결 churn 94.19% 감소 및 p95 개선 근거; 직접 연결 기본 유지, CONNECT 철회 검증·유한 자원·lifecycle·rotation 선행; 외부 proxy와 Writer/Executor pooling 제외 |

확장 조건은 [인프라](./infrastructure.md) 및 [검증](./testing-roadmap.md) 참조. 새 ADR은 요구사항, 후보, 선택, 트레이드오프, 실측 근거, 롤백 경로를 기록한다.
