# ADR-011 — Phase 2 BFF Connection Pool 도입 (2026-12-14)

2026-12-15 후속: opt-in Pool 경로의 FR-006 paged History PIT/quality/time basis/late revision/권한·회수/커서 및 lifespan 종료를 격리 PG17에서 통과(1/1, 53.34s). 이는 기능 증거이며 성능·시계·운영 적격성 검증 아님. [세션](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-official-policy-followup.md). Direct 기본, Pool NO-GO 및 P2-DEFER-01..06 유지.

> 최신 일정 결정(2026-12-15 사용자 승인): 현 WSL/Docker 시간 신뢰성 문제와 R15 실제 성능/인벤토리/최적화 및 시간 의존 운영 검증은 [최종 필수 검증 P2-DEFER-01~06](../development/PHASE_02_DEFERRED_FINAL_VALIDATION.md)으로 이관한다. 성능 NOT MET/Pool NO-GO/Direct 기본, guard/reset/6s cap 및 수용 기준 불변. 현재 나머지 Phase 2 개발을 계속하며 종료 전 별도 Linux 실제 검증 필수.

## 1. 결정 및 배경

사용자는 2026-12-14 Linux 비교 검증 후 선택적 Connection Pool 도입 및 이유·제약·검증 결과의 상세 문서화를 승인했다. 적용 범위는 인증된 대시보드 Snapshot, SSE의 초기 Snapshot 및 주기적 Snapshot, Market History뿐이다. 직접 연결을 기본으로 유지하고, 독립적 보안·장애·성능 검증을 통과한 뒤 별도 승인으로만 운영 활성화한다. 거래 모드, 공급자 운영 권한, Phase 2 종료, EC2/LIVE, 외부 MCP 활성화의 승인이 아니다. Pool 라이브러리는 직접 구현한 실험용 큐가 아닌 공식 `psycopg_pool`을 선택한다.

기존 코드는 매 Snapshot/History 요청 및 SSE poll마다 app/identity DB와 market/read DB에 순서대로 새 PostgreSQL 연결을 수립한다. SSE 8개, 2초 poll, 처리 지연 제외 시 SSE만 명목상 초당 8번/분당 480번 신규 DB 연결을 수립한다. REST 및 writer는 별도다. 신규 연결은 TCP·libpq startup·DB 인증 비용이 있고, 연결 churn/TIME_WAIT는 OS 공통 위험이다. Windows의 좁은 동적 포트 범위와 실제 TCP/IP 4227/10048은 별도 개발 환경 문제였다. 사용자가 승인한 임시 Windows TCP 기본값 적용 시험 후 원래 범위로 복원됐으며, 넓은 범위에서도 WinError10022 및 FIN/Proactor 종료 문제가 발생했다. Pool을 Windows 종료 오류의 수정이나 OS 설정 변경으로 해석하지 않는다.

## 2. 실측 근거 및 대안 비교

2026-12-14 [동일 Linux PG17 격리 A/B](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-linux-pool-decision.md): 실제 Backend source/migrations, pinned local Linux image, disposable PG17, 동일 1,260 seed/6개 월별 파티션, SSE8/REST8/writer3, 각 60초. 역할별 최대8의 시험용 Pool, writer 직접 연결 유지, 두 arm 자동 prepared statement 비활성. 순서가 고정된 단일 비교이며 운영 EC2나 실제 `psycopg_pool` 제품 검증은 아니다.

| 지표 | Direct | 시험용 Pool | 판단 |
|---|---:|---:|---|
| 전체 신규 물리 연결 | 1514 | 88 | −94.19% |
| BFF identity + reader 연결 | 1442 | 16 | −98.89% |
| Writer 연결 | 72 | 72 | 변경 없음 |
| Snapshot p50 / p95 (ms) | 204.704 / 433.854 | 75.843 / 341.019 | p95 −21.40% |
| History p50 / p95 (ms) | 225.921 / 386.589 | 89.386 / 261.486 | p95 −32.36% |
| Identity 연결 획득 p95 (ms) | 43.716 | 0.057 | 재사용 효과 |
| Reader 연결 획득 p95 (ms) | 45.085 | 0.063 | 재사용 효과 |
| 관측 최대 DB 세션 | 11 | 19 | 유지 비용 증가 |
| Pool close 직전 유지 세션 | 0 | 16 | lifecycle 필요 |
| 고정 cadence REST | 480 / 8/s | 480 / 8/s | 최대 처리량 개선 미입증 |
| 커밋 / 중복 차단 / rollback | 72 / 72 / 15 | 72 / 72 / 15 | 원장 일치 |
| SSE invalidation | 576/576 | 576/576 | 버전 순서·누락 없음 |
| 종료 후 DB 세션 / SSE permit | 0 / 8 | 0 / 8 | scoped pass |
| 사용자 세션 폐기 | HTTP401 | HTTP401 | scoped pass |
| DB CONNECT revoke-only | HTTP503 | HTTP200 | prototype **보안 실패** |

p95 개선과 달리 최대 응답 시간은 일부 증가했다. 관측 최대 세션은 샘플링 결과로 실제 절대 peak가 아니다. DB 연결 획득/SQL/HTTP wall span은 서로 중첩될 수 있다. 8 SSE 현재 상한의 시험이며 SLA나 무제한 사용자 확장 근거가 아니다. 초기 baseline의 시험 bootstrap·SQL 순서 오류 및 재실행 기록도 원본 log에 보존한다.

대안: (A) 직접 연결은 단순하며 DB login/HBA/TLS가 매번 검사되고 idle 자원이 남지 않지만 높은 연결 churn/인증 비용이 발생한다. (B) BFF 내부 동기 `psycopg_pool`은 현재 threadpool 기반 DB 호출에 적합하고 추가 네트워크 서비스 없이 역할별 bounded 자원을 관리한다. (C) PgBouncer/외부 proxy는 추가 서비스/인증·transaction/session semantics·운영 비용이 발생하여 현재 개인·단일 owner 범위에서 필요성이 입증되지 않았다. (D) SSE polling interval 증가, 권한 cache, 전역 공유 DB 세션은 지연/권한 계약 변경 또는 isolation 위반이므로 이번 해결책에서 제외한다. 선택은 B이며 A를 안전한 기본 및 rollback으로 보존한다. C는 DB/replica 확대 후 별도 ADR 대상이다.

## 3. 필수 설계 계약

| 경계 | 결정 |
|---|---|
| Identity | `autoaxe_app` / `autoaxe_app_runtime`, 세션 조회·touch·인가, market과 별도 pool |
| Market Read | `autoaxe_market` / `autoaxe_market_read` (격리 개발·시험에서는 기존 `MARKET_DBS` allowlist의 `autoaxe_dev`/`autoaxe_test`와 각각의 `_read` role만), RR READ ONLY / SET LOCAL timeout 유지 |
| 제외 | writer/collector/scheduler/leader, login/logout 및 기타 BFF route, mode DB, migration, relay, scraper, Executor |
| 소유 | 앱 인스턴스/프로세스별 lifespan, DSN 별도 고정, import 시 연결 생성 금지, startup/shutdown 명시 |
| 자원 | 역할별 유한 min/max/queue/acquire timeout, worker 수 × 역할별 max의 총 DB budget, 관리자·수집기 reserve 별도 |
| 트랜잭션 | 한 lease에 한 요청의 짧은 DB 작업; identity 반환 후 market 대여; SSE sleep/yield 동안 점유 금지 |
| 권한 | 매 checkout DB/session/current role, CONNECT, LOGIN, 유효기간 검사, stale DSN/환경 불일치 거부; 기존 application session/grant/권한 조회 및 PIT 유지 |
| 반환 | commit/rollback, idle 복귀, DISCARD ALL 등 명시적 reset, prepared cache 일관성, 실패/끊긴 연결 폐기, 재대여 전 검증 |
| 오류 | PoolTimeout/queue/closed/authority 오류 HTTP503 (no-store); 기존 401/403 유지. SSE terminal authority_unavailable + EOF, 브라우저 stale 처리/재동기화 유지 |
| 회복 | 동일 transaction/mutation 자동 재시도 금지; 실제 복원 후 새 정상 요청; 권한 부재 시 direct fallback 금지 |
| 관측 | role별 checkout/physical/reuse/wait/hold/reset/queue/discard, HTTP n/p50/p95/max, DB idle/lock/idle-in-tx, SSE 버전·gap·회복; 비밀/DSN/세션 원문/SQL payload 금지 |

## 4. 권한 회수와 자격증명 회전

PostgreSQL `CONNECT` privilege는 startup에서 검사되며 기존 authenticated backend를 자동 종료하지 않는다. 기존 prototype에서 실제 REVOKE CONNECT 이후 새 연결은 거부됐지만 retained SQL은 계속 실행되고, valid owner의 pooled Snapshot은 HTTP200이었다. 따라서 기존 연결이 살아 있다는 사실만으로 정상 권한을 판단하지 않는다. 매 checkout에 live DB catalog 권한 검사를 수행하고, 성공 후 guard transaction을 종료한 다음 기존 read-only transaction을 설정한다. 사용자 세션/소스 권한 검증을 cache로 대체하지 않는다. SQL guard는 DB 권한 변경과 in-flight 요청의 경쟁을 완전히 직렬화하지 않으며 새 password/HBA/TLS reauthentication을 대체하지 못한다. `NOLOGIN`·valid-until 검사도 credential rotation의 충분조건이 아니다. 즉시 접근 철회가 필요한 운영 변경에서는 신규 요청 admission을 fence하고 기존 요청을 drain/terminate, 관련 role의 DB sessions를 독립 관리 권한으로 종료하고, secret/HBA/TLS rotation 후 새 앱 인스턴스/Pool을 구성하고 실제 새 login 및 권한·503/회복을 확인한다. 서비스 재시작/권한 변경은 별도 운영 승인 아래 수행한다. 이 절차가 불가능하거나 매 요청 신규 인증 자체가 보안 요구이면 direct를 유지한다. 이미 진행 중인 DB 요청에 대한 instantaneous revoke 보장은 주장하지 않는다.

## 5. 수용 기준 및 운영 활성화 게이트

- 기본 direct 회귀와 OpenAPI/DTO drift 없음; 역할별 DSN/환경·잘못된 설정·startup 미실행·pool close 검증.
- 실제 PG17의 양쪽 role CONNECT-only, NOLOGIN/만료, app session revoke, source 권한 변경, stale/권한 불일치, broken connection, restart/termination, reset/rollback, queue timeout/cancellation 및 정상 recovery를 검증. 401/403/503, no-store, SSE terminal/EOF, fresh REST·PIT·원장·버전·dedup·rollback 계약은 종전과 동일해야 한다. 보안 실패는 성능에 관계없이 활성화 금지.
- 동일 Linux workload를 정식 라이브러리와 guard/reset 포함하여 repeat direct/pool 비교. 현재 max2/4부터 검증하며 이전 max8 prototype는 비교 근거일 뿐 현재 설정 상한4를 초과하는 옵션이 아니다. 8로 확대는 별도 budget·설계 변경 승인 이후에만 검토한다. BFF 물리 연결 80% 이상 감소, p95/처리량 10% 초과 악화 없음, 동일 outage deadline, post-close permits8/DB0; 이 수치는 검증 제안이지 새 SLA나 기존 Phase gate의 대체가 아니다. queue saturation 및 장시간 soak도 별도 확인.
- 최종 배포 환경별 lockfile/image, security audit, connection budget, rollback 및 rotation 절차를 확인하고 운영 활성화 별도 승인. 기본 direct 설정으로 drain/새 프로세스 재기동해 rollback; schema/API 변경 없이 원복한다. 권한 오류 발생 시 자동으로 우회하거나 실패한 request를 retry하지 않는다.

공식 참조: [Psycopg Pool API](https://www.psycopg.org/psycopg3/docs/api/pool.html), [Connection pools](https://www.psycopg.org/psycopg3/docs/advanced/pool.html), [PostgreSQL 17 Privileges](https://www.postgresql.org/docs/17/ddl-priv.html). 실제 고정 버전·설정·검증 결과는 아래 구현 기록 및 Phase log에 추가하며, 라이브러리 최신 문서와 설치 버전 차이를 확인한다.

## 6. 구현 구성과 설정 (2026-12-14)

`psycopg-pool==3.3.4`를 backend `pyproject.toml` 및 `uv.lock`에 고정한다. 기존 psycopg3.3.9 및 그 외 버전은 lock diff에서 유지된다. Pool은 `autoaxe.infrastructure.bff_pool.BffPool`이며, FastAPI app lifespan 및 `app.state`에서 관리한다. import/create_app만으로 DB 연결하지 않는다. `authorized-bff.yaml`, `phase2-operational.yaml`의 API service에만 옵션을 전달하며 `phase2.env.example`은 false가 기본이다. 역할별 DSN은 pool 생성 시 고정되고 정확히 일치하지 않는 현재 DSN으로 빌릴 수 없다. 실제 SQL/DTO/schema/migration/URL/SSE 형식은 변경하지 않는다.

| 환경 변수 | 기본값 | 허용 범위 / 의미 |
|---|---:|---|
| `AUTOAXE_BFF_POOL_ENABLED` | `false` | 명시적 true/false, 기본 direct |
| `AUTOAXE_BFF_POOL_MIN_SIZE` | `1` | 정수 1–4, 역할별 최소 |
| `AUTOAXE_BFF_POOL_MAX_SIZE` | `4` | 정수 1–4, min ≤ max |
| `AUTOAXE_BFF_POOL_MAX_WAITING` | `8` | 정수 1–8, 역할별 대기열 상한 |
| `AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT` | `2` | 초, 0 초과 2 이하, checkout 대기 상한 |

최대4/역할이면 API process당 pool의 물리 DB connection budget은 8개다. 직접 연결로 남아 있는 다른 API·수집기·writer 및 별도 프로세스 자원을 추가로 계산해야 한다. 획득 timeout은 요청 전체/SQL/connection setup의 총 wall deadline과 동일하지 않다. DB connect timeout 3초, pool startup 및 close 각각 제한 시간, connection lifetime 300초(라이브러리 jitter 적용), idle60초, reconnect10초, 역할별 worker1을 사용한다. checkout guard의 별도 bounded SQL transaction을 rollback한 뒤 본 트랜잭션을 시작한다. 자동 prepared statements를 풀에서만 비활성화하여 DISCARD ALL과 충돌하지 않도록 하고, 정상/예외 경로에서 commit/rollback 및 reset을 수행한다. 실제 라이브러리의 자원 보충 동작은 실패한 업무 transaction을 재시도하는 것과 구별한다. 로그는 고정 역할명/오류 분류에 한정하고 secret/DSN/세션 원문을 저장하지 않는다. 상세 실행 및 롤백은 [운영 안내](../user-guide/PHASE2_OPERATIONS.md) 참조.

### 6.1 격리 시험 재현 방법

현재 테스트는 운영 DB를 사용하지 않는다. repository root에서 잠긴 backend 의존성을 동기화한 개발 환경(uv0.13.10/Python3.12)과 pinned PG17 fixture가 필요하다. 다음 명령은 PowerShell 예시이며 환경변수는 해당 시험 프로세스/세션에만 설정한다. Windows native 시험은 기존 동적 포트의 관측 여유가 부족하면 opt-in 실행도 건너뛸 수 있다. 이를 해결하려고 host 포트/보호 정책을 변경하지 않는다.

```powershell
uv sync --project apps/backend --locked --group collection-smoke
uv run --project apps/backend --locked pytest apps/backend/tests/test_r15_bff_pool.py -m "not integration" -q
try {
    $env:AUTOAXE_R15_BFF_POOL='1'
    uv run --project apps/backend --locked pytest apps/backend/tests/test_r15_bff_pool.py -q -s --tb=short
} finally {
    Remove-Item Env:AUTOAXE_R15_BFF_POOL -ErrorAction SilentlyContinue
}
```

Linux 공식 라이브러리 비교는 `apps/backend/tests/r15_linux_pool_benchmark.py --official`을 사용한다. 기존 로컬 Linux backend image와 pinned PG17 image가 이미 있어야 하며 자동 pull/build하지 않는다. 이전 image에 새 의존성이 없어서 locked wheel을 별도 ignored fixture 경로에 준비한다. 스크립트는 `uv.lock`의 정확한 version/size/SHA-256을 확인하고 read-only bind/PYTHONPATH로 제공하며 Linux container 안에서 패키지를 다운로드하지 않는다. 아래 download는 시험용 package만 PyPI에서 받는 명시적 단계이며 설치/운영 배포가 아니다.

```powershell
Push-Location apps/backend
try {
    .venv/Scripts/python.exe -m pip download --no-deps --only-binary=:all: --dest .venv/r15-pool-fixture psycopg-pool==3.3.4
    if ($LASTEXITCODE -ne 0) { throw 'Locked wheel staging failed' }
    $env:AUTOAXE_R15_LINUX_POOL='1'
    .venv/Scripts/python.exe tests/r15_linux_pool_benchmark.py --official
} finally {
    Remove-Item Env:AUTOAXE_R15_LINUX_POOL -ErrorAction SilentlyContinue
    Pop-Location
}
```

`--official`은 실제 `create_app`/ASGI lifespan과 BffPool을 사용한다. 옵션 없이 실행하는 이전 시험용 prototype 경로는 역사적 재현용이며 새 운영 보안 구현을 시험하는 것이 아니다. 내부 Docker network, fresh disposable DB, no published port/socket mount, 종료 시 해당 fixture만 정리한다. 원래 운영 서비스와 Docker/Windows 설정을 변경하지 않는다. 기존 image+read-only source/wheel 시험은 실제 신규 production image의 lock/build/audit/배포를 대체하지 않는다.

## 7. 정식 구현 실측 및 현재 활성화 판정 (2026-12-14)

실제 native PostgreSQL17 opt-in(96437)에서 역할별 max1/queue1/acquire1s, 동일 물리 PID 재사용, GUC/prepared/advisory reset, commit/rollback, RR readonly, queue saturation/회복, 양 role CONNECT-only, reader NOLOGIN, identity expired login, idle backend termination, app session revoke와 closed-pool 503을 통과했다. 권한 철회 시 SSE terminal resync+EOF 1.984–2.016s, 복원 뒤 새 커밋 버전 v3–v6 조회 3.516–4.359s(시험 fixture polling 포함), idle reader 강제 종료 후 v7 회복0.718s. 모든 SSE 슬롯8/DB sessions0. Windows Uvicorn shutdown timeout(active[2])은 남았으며 Pool이 Windows 종료 오류를 수정했다는 증거가 아니다. native test는 closed-pool 확인을 위해 먼저 수동 close했고, 아래 Linux 시험에서 최초 open 상태의 자동 lifespan close를 별도 확인했다. 작은 fixture이며 restart/rotation/장시간 운영은 미검증이다. 추가 no-DB 단위/경계29건과 기존 직접 연결 전체 비통합 회귀를 통과했다.

정식 라이브러리 A/B session95873 exit0: 동일 기존 Linux image/Python3.12.16/PG17, read-only 현행 source+locked `psycopg_pool` wheel, actual lifespan, direct 기본 prepare 동작 유지 vs 공식 max4/role pool(guard 및 DISCARD ALL 포함). 두 arm 각각 seed1,260/6개월, SSE8/REST8/writer3/60초, 72 commits,15 rollback 부재,576 exact invalidations,480 REST(8/s), PIT/원장/권한·역할 reset 계약 검증. Writer는 양 arm direct. 실제 Pool의 물리 연결 count는 공식 library get_stats, direct는 connect 계측. 시작 시 pool 연결 포함, fault probes는 timed counters 제외.

| 지표 | Direct | 공식 Pool | 판정 |
|---|---:|---:|---|
| 물리 DB 연결 시도(성공) | 1516 | 80 (identity4+read4+writer72) | −94.72% |
| BFF 물리 연결 | 1444 | 8 | −99.45% |
| Snapshot p50 / p95 / max ms | 177.840 / 478.317 / 596.411 | 168.364 / 530.921 / 884.052 | p95 +11.0% |
| History p50 / p95 / max ms | 176.711 / 413.702 / 503.776 | 178.516 / 540.472 / 873.815 | p95 +30.6% |
| REST count / nominal rate | 480 / 8/s | 480 / 8/s | 동일 |
| 관측 DB peak | 11 | 11 | 동일(601/608 samples) |
| CONNECT-only 양 role | HTTP503 / SSE terminal EOF | HTTP503 / SSE terminal EOF | 기존 보안 의미 유지 |
| app session revoke | 401 | 401 | 동일 |
| lifespan close 후 DB / SSE slots | 0 / 8 | 0 / 8 | 통과 |

각 API의 latency n240/arm. Pool 측 timed get_stats identity726 requests / queued38 / aggregate wait1263ms, market726 / queued57 / aggregate wait2953ms, 연결 오류·bad returns0, 양쪽 available4. Aggregate wait는 per-request p95가 아니다. 권한 fault probe에서 기존 raw SQL retained 가능·fresh connect 거부를 확인하고 실제 API는 503, SSE terminal, grant 복원 뒤200; fault 후 새 연결 보충 중 예상된 sanitized reconnect 실패/bad return이 있었고 timed 성능 수치와 분리한다. Pool은 lifespan close 직전 runtime sessions5 (fault 회복 뒤), 자동 close 후0. 이 결과는 재현된 단일 ordered A/B이며 host load/통계 변동, 기존 이미지 및 fixed cadence의 한계가 있다. 이전 prototype max8/no guard의 p95 개선과 동일한 성능을 주장하지 않는다.

**결론: 선택적 구현·보안 기능 검증은 완료했으나 운영 활성화는 NO-GO 유지.** 물리 연결 감소 기준 ≥80%는 충족했으나 실제 구현의 p95 10% 초과 악화 금지 제안을 Snapshot과 History 모두 충족하지 못했다. Pool max4의 queue·guard·reset round trip 비용의 상대적 기여는 아직 분리 측정하지 않았다. 보안 검사/초기화 완화나 queue 상한·DB 역할 확대 없이 guard/reset/acquire/SQL/ASGI 구간을 계측하고 max2/4의 반복 비교 및 부하·장시간 시험을 추가해야 한다. 실제 신규 production image build/공급망 audit, 전체 DB restart/network blackhole/cancellation, 권한/자격증명 회전·운영 rollback 및 hosted CI도 별도다. `ENABLED=false` 유지, 운영 서비스 변경 금지. Phase2 VALIDATION_PENDING. [상세 구현·시험 세션 기록](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-bff-pool-implementation.md).

## 8. 단계별 계측 및 Pool 크기 비교 후속 (2026-12-14~15)

기존 판정의 근거를 보존하면서 `r15_linux_pool_benchmark.py --profile` 및 `r15_linux_pool_profile.py`를 추가했다. 기존 `--official`/prototype 경로 유지. 동일 isolated Linux PG17, old local image + hash-verified locked wheel, 실제 app lifespan, direct→max4→max2 순차 비교(각 60초, seed1260/6개월, SSE8/REST8/writer3, min1/queue8/acquire2s). 계측은 client wall이며 SQL 서버 execution만 뜻하지 않는다. guard/reset 내부 명령은 업무 SQL/commit에서 제외하고, handler stage 합계와 ASGI→handler/스레드 배정 시간은 중복 관계를 명시한다. 단계별 p95 합산 금지. 운영 코드 변경 전 측정이며 test-only instrumentation/시간 순서/host 부하 차이 가능성 존재. 상세 [Phase 근거](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-pool-stage-profile.md).

| 측정 | Direct | Pool max4 | Pool max2 |
|---|---:|---:|---:|
| 물리 연결 시도 | 1476 | 80 | 76 |
| Snapshot HTTP p95 ms | 874.071 | 548.493 | 477.367 |
| History HTTP p95 ms | 835.087 | 493.118 | 545.895 |
| Snapshot handler p95 ms | 498.054 | 351.352 | 348.475 |
| History handler p95 ms | 456.336 | 297.297 | 404.837 |
| SSE poll handler p95 ms | 525.845 | 250.687 | 266.741 |
| 관측 최대 DB 세션 | 14 | 11 | 7 |
| Identity queue count / cumulative wait ms | 해당 없음 | 32/724; 1418 | 135/724; 6191 |
| Market queue count / cumulative wait ms | 해당 없음 | 56/724; 2359 | 224/724; 20101 |
| REST / commit / rollback / SSE delta | 480/72/15/576 | 동일 | 동일 |

| handler별 단계 합계 p95 (ms) | Snapshot direct/4/2 | History direct/4/2 |
|---|---|---|
| 신규 connect | 159.222 / 0 / 0 | 171.571 / 0 / 0 |
| getconn wall | 0 / 70.774 / 166.389 | 0 / 17.420 / 235.570 |
| live guard | 0 / 88.371 / 68.458 | 0 / 79.753 / 78.157 |
| 업무 SQL | 298.556 / 147.432 / 117.952 | 201.319 / 99.876 / 91.666 |
| commit | 78.236 / 39.562 / 29.920 | 96.616 / 36.066 / 31.453 |
| reset | 0 / 35.755 / 26.573 | 0 / 32.293 / 27.354 |
| thread submit→start (handler 밖) | 29.546 / 21.584 / 18.188 | 41.643 / 28.639 / 14.234 |

session72822 exit0, 각 arm 기존 data/permission/PIT/ledger/SSE 및 CONNECT-only 양 role503/terminal EOF/restore200, app-session revoke401, 자동 lifespan close 후8 permits/DB0 통과. 측정 중 오류/샘플 상한 초과 없음. max4의 tool replay 원본 일부 truncation, 선택된 live aggregate 보존(역할별 상세 일부 누락); direct/max2 full aggregate와 분리하고 Phase 로그의 hash에 기록. 이번 직접 연결 p95는 앞선 478.317/413.702ms 대비 크게 증가했으며 같은 writer direct handler p95도943.441/409.220/411.810ms로 차이가 커 단일 순차 실행의 개선율을 순수 효과로 간주하지 않는다. 이전 p95 gate 실패를 지우지 않는다. **현재 실험 기본 max4 유지, 운영 NO-GO 유지**: max2 물리 연결은4개 더 감소하나 특히 Market Read 대기시간 증가. History/SSE tail과 queue 균형을 위해 max4가 합리적이며 이번 Snapshot p95만 보고 max2를 선택하지 않는다. 반복/순서 균형 및 부하 조건 통제 필요. Guard 두 SET LOCAL의 안전한 simple-query batching 후보는 별도 PG17 검증 전 미채택. DISCARD ALL/권한/락/cache/timeout 완화 금지.

### 8.1 연결 중단·정리 안전성 보완

독립 scripted control-flow fault injection에서 `BaseException`이 guard/reset 중 발생하면 열린 INTRANS 또는 초기화 미완료 IDLE/autocommit 연결이 반환될 수 있고, cleanup 예외가 원래 권한 오류/취소를 가리는 결함을 확인했다(8 fail/4 pass). 실제 PG 네트워크 취소 재현은 아니다. 비교 완료 후 guard/rollback/reset 중단 시 폐기, 원래 오류 보존, commit 결과 불명 시 폐기·재시도 금지, 일반 reset failure503, exactly-once pool 반환을 구현했다. 정상 SQL/권한/Pool 설정은 그대로다. 신규16 fault tests 및 기존29 단위 tests45 pass, post-fix native PG17 전체46 pass75.38s, 양 역할 CONNECT/LOGIN/expiry, queue/reset/복원/401/503 및8/0 재검증. Native shutdown active[1] timeout은 남았고 실제 transport cancellation/held lease close/rotation/full DB restart는 별도. 성능 수치는 수정 전 정상 경로의 측정이며 수정 후 성능 재검증 완료로 해석하지 않는다.

## 9. 교차 순서 반복 비교 및 시계 이상 재발 (2026-12-15)

기존 host runner에 `--balanced`를 추가하여 수정 후 실제 공식 BffPool의 Direct→max4→max4→Direct 순서를 실행했다. §6.1과 같은 격리 이미지 및 wheel/부하/권한 조건, 단계별 profiler 미적용, fresh DB마다 독립 번호와 시작/종료 코드 기록. 기존 모드 유지. **실제 session25035 전체 exit1, 첫3 arm만 기능 검증 통과.**

| 지표 | Direct1 | Pool2 max4 | Pool3 max4 | Direct4 (실패/부분) |
|---|---:|---:|---:|---:|
| 물리 DB 연결(Writer 포함) | 1502 | 80 | 80 | 1312 partial attempts |
| Snapshot HTTP p95 ms | 734.622 | 557.875 | 525.058 | 825.157 (n215) |
| History HTTP p95 ms | 622.409 | 457.155 | 531.312 | 725.792 (n212) |
| REST / commits / SSE deltas | 480/72/576 | 480/72/576 | 480/72/576 | 427/63/미확정 |
| 종료 permits / DB | 8/0 | 8/0 | 8/0 | 미검증 |

완료된 arm의 각 API n240, 양 role CONNECT-only 실제503/terminal EOF/복원200, session revoke401 및 원장/PIT/reset/lifespan 검증은 통과. 1→2의 물리 연결94.67% 감소 및 p95 개선 관측에도 불구하고 4번째 arm에서 두 writer가 실제 `future availability`로 중단되어 두 번째 정상 비교쌍이 없다. 실패 arm의 partial p95를 평균하거나 prior p95 gate 실패를 지우지 않는다. 실행 중 시계 계측을 하지 않아 완료된 arm의 지연 수치도 시계 변동에서 자유롭다고 보장할 수 없다.

후속 read-only60초 probe에서 Windows 상대 시계 pass, WSL/Docker 동시 계열 rate+1.49% 및 wall step0.502초 fail. W32Time 현재 Stopped, WSL NTP active/Hyper-V sync 및 주기적 clock-change 기록은 구체적 clock writer 확정이 아니다. 10초 사전 probe로 주기적 이상을 탐지하지 못했다. 운영 timestamp/품질 검사/timeout/guard/reset 변경 금지. 재시험 전 최소60초(권장120초) 각 실제 환경 상대 시계 검사와 host UTC 동기화 확인, 기존 R14 독립 RAW/UTC/monotonic 시험 중 monitor의 test-only 적용을 먼저 검토한다. 환경 시간 설정 조정은 별도 승인과 복구 계획 필요. 실패 환경에서 동일 부하 반복 금지. **Pool NO-GO, default direct, 실험 max4 유지**. [세부 증거 및 실패 로그](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-balanced-pool.md).

## 10. 시계 감시 적용 ABBA 진단 완료 (2026-12-15)

AdGuard 서비스 OFF/ON에서 각각 180초 상대 시계 진단 모두 통과, ON에서 문제 재현되지 않아 활성 유지. Windows Time Stopped 상태에서 기존 NTP peer read-only 조회 5개 응답 약−44ms, WSL NTP 정상 보고, Docker-Windows timestamp bracket 확인. 독립적인 지속 절대 UTC 보증은 아님. `--balanced`는 기존 app/DB/guard/reset/60초 workload 그대로 두고 각 arm에 전용 약0.1초 RAW/mono/UTC sampler, sticky first fault, 5초 sample gap/2초 async boundary, 실제 workload span/rate 검사, watchdog 및 indexed final report를 추가한다. 프로세스 성공·기능 성공·시계 성공이 모두 있어야 다음 arm으로 진행한다. 다른 기존 모드는 유지. 33 tests 및 실제 Linux normal/injected smoke 통과(오류 주입은 기대 실패/정리 확인). 별도 runtime 변경 없음.

| 지표 | Direct1 | Pool2 max4 | Pool3 max4 | Direct4 |
|---|---:|---:|---:|---:|
| 물리 연결(Writer 포함) | 1514 | 80 | 80 | 1518 |
| Snapshot p95 ms | 482.626 | 339.219 | 320.166 | 370.911 |
| History p95 ms | 434.537 | 328.232 | 283.191 | 367.686 |
| REST/commits/SSE | 480/72/576 | 480/72/576 | 480/72/576 | 480/72/576 |
| clock checks / max step ms | 1018/0.046 | 971/0.017 | 973/0.005 | 973/0.003 |
| 종료 permits/DB | 8/0 | 8/0 | 8/0 | 8/0 |

실제 session37354 전체 exit0, all4 clock/functional pass. 순·역 짝 비교 p95 Snapshot −29.714/−13.681%, History −24.464/−22.980%, 물리 연결 −94.716/−94.730%. 이번 제한된 진단에서 제안 성능 기준 충족. 고정 8 REST/s, 표본 동시 DB peak9/11/11/9, writer 및 direct 변동 존재; throughput/SLA/통계적 인과/실제 운영 수용 증거로 확대하지 않는다. 기존 실패·회귀 이력 보존. 시계 진단은 지속 절대 UTC나 subthreshold/표본 사이의 이상을 보증하지 않으며 동기 SQL/to_thread 취소는 즉시 완료되지 않을 수 있다. **max4 실험 유지, default direct, 운영 NO-GO**. 현 증거로 guard batching은 즉시 필요하지 않아 보류; 실제 PG cancellation/held lease close, restart/TCP fault, rotation, 더 긴 monitored workload, rebuilt image/CI/보안·운영 검증 우선. [세부 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-monitored-balanced.md).

## 11. 실제 SQL 취소 및 대여 중인 연결의 lifespan 종료 (2026-12-15)

`r15_linux_pool_faults.py`의 명시적 opt-in 격리 PG17/Linux 시험 session90384 전체 exit0. 실제 역할별 max1/queue1(시험만), 별도 제어 세션에서 실행 중인 PID/lock blocker를 확인한 후 신호를 보낸다. Identity server `pg_cancel_backend`와 reader client `cancel_safe` 모두 QueryCanceled SQLSTATE57014/INERROR 이후 rollback 및 DISCARD ALL, 같은 PID의 정상 재대여 확인. 실패 전 커밋된 session GUC/PREPARE/advisory lock 오염까지 제거되고 실패 트랜잭션의 session revoke는 롤백되었다. 실제 Snapshot/History 취소는 HTTP503/no-store 및 새 요청200, 열린 SSE poll 취소는 terminal resync/EOF와 fresh version3/정확한 invalidation으로 복구. 실제 lifespan 종료 중 양 역할 대여 및 대기 각1: app.state 해제, 대기/신규 PoolClosed, 기존 대여는 반환 전까지 실행 가능, 반환 시 물리 close, rollback, 후속 ASGI503/no direct fallback. 종료 후 DB0/permits8/ledger3. **Pool close는 대여 중인 backend의 즉시 강제 종료 또는 HTTP disconnect의 SQL 취소가 아니다.** 인증정보 변경은 별도 admission fence/drain/DB terminate 및 새 인증이 필요하다. 45 기존 비통합 테스트 통과, 운영 코드 변경 없음. 실제 backend termination, 전체 PG restart/TCP 장애, credential rotation, 장시간/이미지/UTC/운영 검증은 남음. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-active-cancel-close.md).

## 12. PostgreSQL 강제 종료 및 Reader TCP 장애 복구 (2026-12-15)

`r15_linux_pool_recovery.py`의 격리 실제 Linux/PG17 시험 session35270 전체 exit0/5 cases pass. 역할별 max1/queue1은 결정적 PID/대기 관측을 위한 시험 설정이다. 실행 중인 identity 및 reader SQL의 정확한 blocker/PID를 확인 후 `pg_terminate_backend`로 종료: 57P01/HTTP503/폐기 및 새 PID로 복구. Host만 소유한 PG 컨테이너를 SIGKILL(exit137, non-OOM)하고 동일 ID/mount/cluster로 재시작했다. 기존 앱/Pool 유지, 미완료 VIX version3은 롤백되고 committed ledger 및 폐기 세션 유지, fresh version3 및 정확한 SSE delta 확인. SSE terminal/EOF 1.377s(종료 확인부터), HTTP503 약2.01s, restart command부터 SQL ready2.465s 및 fresh REST2.829s[503,503,200]. 라이브러리 identity reconnect10s 소진 이후에도 새 요청에서 복구됐다. 실패한 업무의 자동 retry가 아니다.

Market Read 전용 릴레이 reset(SO_LINGER abort, 패킷 capture 없음) 및 drop(기존 연결 cut 후 신규 startup bytes blackhole)에서 reader만 교체되고 identity PID/서버 시작 시각/직접 writer 동작 유지. SSE terminal2.018/2.019s, REST 및 신규 stream503 약2.01–2.02s, 복구0.311/3.032s. 최종 ledger6/outbox/dedup, 폐기 세션401, no fallback, DB0/permits8/relay0. **이미 연결된 TCP 흐름의 양방향 silent blackhole은 이 시험 범위가 아니다.** connect_timeout/DB statement_timeout만으로 클라이언트 네트워크 응답 대기를 제한한다고 가정하지 않는다. 78 비통합 테스트 통과, 운영 코드 변경 없음. 실제 credential rotation, established-flow blackhole/transport disconnect, 장시간/이미지/UTC/보안/운영 검증 별도. default direct/max4 experimental/operating NO-GO 유지. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-recovery.md).

## 13. 실제 BFF 역할 비밀번호 회전 검증 (2026-12-15)

격리 PG17/Linux `r15_linux_pool_rotation.py` session21869 전체 exit0/5 cases pass. 비밀번호만 변경한 의도적 부정 대조군에서는 두 역할의 기존 비밀번호로 신규 인증이 거부되고 새 비밀번호 인증이 성공했으나, 기존 direct/pooled DB session은 살아 있어 HTTP200이 유지됐다. 이는 catalog guard가 매 요청 fresh authentication이 아니라는 §4의 제약을 실측으로 확인한 것이다. 이 순서는 운영 절차가 아니다. 시험 전용 ingress gate로 신규 HTTP 요청10개503, 기존 role PID4개 terminate, 열린 SSE terminal resync/EOF2.012s, 기존 pool close/DB0, 미완료 session revoke rollback 확인. 구 credential 및 신 identity/구 reader 혼합 설정의 actual lifespan startup은 각각5.016/5.032s 실패했고 부분 pool/session도 남지 않았다. 새 credential app/pool은 시험 gate 닫힌 상태에서 구성하여 stale DSN/구 login 거부와 새 PID를 확인 후 개방; REST/SSE exact VIX version3/ledger/outbox/dedup, 폐기 세션401/rollback한 spare 세션 정상, DB0/permits8/no fallback. 78 비통합 테스트/Ruff 통과. 운영에서는 실제 ingress 신규 admission 차단→기존 work drain/잔여 role backend terminate→안전한 credential 변경→구 login 거부 및 새 login 확인→새 app/pool 검증→admission 복구 순서로 진행한다. 실패 시 차단 유지. 실제 ingress/다중 worker secret 배포 및 HBA/TLS/다른 역할 회전은 미검증, 두 시험용 ALTER ROLE은 autocommit(원자적 다중 역할 변경 아님). established-flow silent blackhole/장시간/이미지/UTC/운영 검증은 별도이며 default direct/operating NO-GO 유지. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-rotation.md).

## 14. 기존 연결의 payload blackhole — 자체 응답 deadline 미충족 (2026-12-15)

격리 실제 PG17/Linux `r15_linux_pool_blackhole.py` session98237 전체 exit0은 진단 완료이며 장애 수용 PASS가 아니다. ACKing relay가 기존 소켓을 열린 상태로 유지하고 payload를 폐기한다(실제 packet-level partition 아님). Reader 시험 DSN tcp_user_timeout3000ms/keepalive2/1/2에도 SSE both mode에서 client bytes11 drop/같은 PID/held lease 및 6.000초 pending, 별도 대기 요청5032.024초. 실제 blocked History에서는 server statement_timeout 5초 정상 작동(log1/aborted state5.020초), response116 bytes drop 후 HTTP7.001초 pending. 외부 reset으로만 SSE terminal/EOF9.717ms 및 History5039.319ms, same pool/new PID/fresh versions2–4, ledger4/outbox/dedup/401/DB0/permits8/relay0/no fallback 확인. 양 관측은 유한 하한이며 영구 hang 또는 SLA가 아니다. 78 비통합 테스트/Ruff 통과, 운영 코드/호스트 변경 없음. **자체 client I/O deadline 미충족은 운영 활성화 차단 조건이다.** Acquire/statement/TCP timeout을 동일한 end-to-end deadline으로 간주하지 않는다. 다음은 소유된 nonblocking I/O deadline, hard discard, commit uncertainty/no retry 및 rollback/reset/close/slot accounting 설계·검증이다. 실행 중 sync thread/lease를 단순 asyncio timeout으로 버리지 않는다. 외부 rescue 없이 같은 fault를 재검증하기 전 GO 금지. Direct 동일 취약성 여부 별도, max4/장시간/이미지/CI/UTC/기존 운영 gates 유지. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-established-blackhole.md).

## 15. 소유된 driver I/O deadline 및 기존 연결 장애 자체 복구 (2026-12-15)

§14의 실패 이력은 보존한다. Pool 전용 `_PoolConnection.wait`는 locked psycopg3.3.9의 nonblocking wait(timeout)을 이용하여 generator wait당 6초(명시된 더 짧은 timeout 우선)로 제한한다. 기존 5초 History SQL 제한보다 여유를 둔 선택이며 전체 요청 SLA가 아니다. `_WaitTimeout`은 같은 소유 스레드에서 물리 close(close_returns=false) 및 generator close, 고정된 OperationalError를 반환하고 indeterminate connection을 reset/reuse/retry하지 않는다. 이미 닫힌 loan은 rollback/reset 생략 후 정확히 한번 반환; 일반 server QueryCanceled는 기존 rollback/reset 유지. 최소 driver3.3.9 명시 및 offline lock/check 통과, 실제 package version 변경 없음. Direct/기타 route, 기존 server/authority/queue 설정 유지. Signal interrupt의 driver cancel/drain, DNS/connection setup/lock/CPU/전체 request, HTTP disconnect, 서버 자체 작업의 즉시 종료를 보증하지 않는다. private `_WaitTimeout` 계약은 driver 업그레이드 시 재검증한다.

실제 Linux PG17 session23240 autonomous_deadline_passed=true/host exit0: ACKing relay의 기존 flow만 payload loss(새 연결은 forward), SSE terminal5.990초/대기 Snapshot5032.048초, blocked History 서버 aborted5.008초 및 응답116B 유실 후 자체5036.003초. 외부 rescue 없이 기존 flow/PID 폐기, 새 PID/같은 Pool/fresh version4/ledger/401/DB0/permits8/no fallback 확인. 실제 identity loan `--lease-checks`30558의 COMMIT response/request loss는 각각 DB commit 있음/없음(6.011/6.005초), rollback response loss6.002초 primary 보존/미커밋, reset response loss6.006초 commit 보존. 각 업무 본문1회/새 PID/DB0/no rescue. Commit acknowledgement 미수신 시 rollback 성공으로 추정하거나 동일 업무를 재시도하지 않는다. 기존 실제 SQL cancel/lifespan6/6 재검증96764 통과(57014 정상 reset/same PID, 8 permits/DB0). Native86 tests/strict mypy187/Ruff 통과. ACKing relay 범위의 자체 deadline 결함은 개선됐으나 post-change ABBA/장시간 max4/실제 Windows PG 및 기타 장애 회귀/packet-level partition/전체 요청 budget/운영 이미지·CI·UTC 검증은 남음. **default false/운영 NO-GO 유지**. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-io-deadline.md).

## 16. Driver deadline 변경 후 monitored ABBA 성능 수용 미충족 (2026-12-15)

Actual43943 전체 exit0, 기존 bench/monitor 동일, pinned driver3.3.9 binary, D/P/P/D physical1518/80/80/1420, Snapshot p95 513.060/800.806/692.360/1370.784ms, History402.071/664.271/635.096/1361.429ms. 각72 commit/15 rollback absence/576 SSE/권한 회수·복원/8 permits/DB0, relative clock4332 checks/max step0.120ms all4 pass. REST480/480/480/466, 마지막 Direct 목표14회 미달(실패 HTTP14개라는 의미 아님). 정순94.73% 연결 감소에도 p95 +56.08/+65.21% >10% FAIL; 역순 p95 -49.49/-53.35% 및94.37% 연결 감소는 서로 다른 realized REST 수 때문에 수용 가능한 비교쌍 아님. 정상 workload connection_errors/returns_bad 없음. Direct writer p95 391.896→915.627ms 및 연결/seed 변동, pool market wait4533/3919ms(이전2157/1802ms) 관측. 인과 미확정, deadline 보호 제거 또는 guard/reset/권한/PIT 완화 금지. 이전 양호 ABBA 및 과거 실패 보존. **성능 gate NOT MET**; 다음 시계 감시 stage profiling, 동일 realized workload 및 scheduler/DB contention/driver overhead 분리, 근거 기반 최적화 후 비계측 ABBA. 장시간 max4/실제 운영 image·CI·UTC·보안 및 다른 운영 게이트 남음. default direct/max4 experimental/NO-GO. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-post-deadline-balanced.md).

## 17. 고정 작업량 stage profile 및 driver wait 비용 분리 (2026-12-15)

별도 test-only `--balanced-profile` D/P/P/D는 동일 기존 monitor, fixed30 REST pairs/client/24 writes/series, 실제 elapsed/cadence 및 strict counts, 단계별 exclusive wall/handler CPU/slow-tail vectors/nested driver waits, 1s Linux VM+runner+PG occupancy 계측. Actual98200 exit0/all4 pass, 각480 REST/72commit/15 absent rollback/576SSE/8 permits/DB0, physical1512/80/80/1500, Snapshot p95 547.286/536.809/510.576/637.241ms, History504.258/419.641/588.761/710.204ms, elapsed60.465/60.449/60.476/60.689s, 4112 clock samples/max step0.068ms. 정·역 p95 개선1.91/19.88% 및16.78/17.10%, physical 감소94.71/94.67%; 진단 수치는 양호하지만 추가 계측과 fixed count(실제 SSE poll232/240/236/226), 이전 비계측 성능 gate NOT MET 면제 불가. VM CPU18.50/8.59/9.04/18.89%, runner cores0.778/0.441/0.462/0.779, cgroup 미제공/Windows·PG CPU 미계측; 지속 VM saturation 미관측이 prior contention 부재의 증거는 아님.

Pool2/3 market wait3010/3007ms. P2 가장 느린 History handler485.421ms 중 checkout269.945ms, P3 가장 느린 History493.619ms 중 checkout0.115ms/guard155.896/SQL151.281/commit111.571/reset52.303ms. Guard/reset 비용 실측, queue와 DB/commit 지연이 복합적; p95 합산 금지, wait count Snapshot38/History33(기존 summary의 count metric은 ms 필드명을 재사용, 단위 count). 별도 실제 `r15_linux_wait_cost.py`30229 exit0: real SELECT1 1600회, base explicit6s vs wrapper6s 동일 session/교차 blocks, p50 wall155.699/160.499us, p95 437.299/430.100us, mean CPU137.439625/137.358875us; synthetic ready socket 16000회 deadline median+0.5us. 큰 intrinsic wrapper 비용을 지지하지 않으나 인과/zero overhead 보증 아님. 94 비통합 tests/Ruff pass, runtime/host 불변. 다음 실제 PG에서 고정 두 SET LOCAL batch 후보의 timeout/rollback/guard/deadline 동등성 먼저 검증하고 별도 단계 비용 비교 후 production 변경 결정. 권한/guard/reset/6s cap 제거 금지. **기존 formal 성능 gate NOT MET/default direct/max4 experimental/운영 NO-GO**. 장시간/이미지/CI/UTC/실제 운영 gates 남음. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-balanced-profile-wait-cost.md).

## 18. 고정 SET LOCAL batch 후보 동등성 검증 및 채택 보류 (2026-12-15)

Test-only `r15_linux_guard_batch.py`에서 pinned psycopg3.3.9 simple Query (`prepare=False,binary=False`, no params)로 두 고정 SET LOCAL만 일괄 처리. 전체 결과 오류 검사, 동일 authority SELECT/별도 rollback/reset/discard/6s 유지(두 SET의 combined generator cap은 더 엄격). 최초28808 public schema 접근 거부로 lock fixture 중단, 전용 disposable schema 최소 권한으로 수정. Actual94956 exit0/20 checks, 양 role 두 SET 결과/1s GUC/rollback restores4s/3s/RR/22023/57014/55P03(잠금 구분용 fixture statement3s). 실제 full guard driver wait4→3(패킷 수 아님), invalid second/양 role CONNECT-only revoke no yield/discard/new PID. Exact batch response drop24B/INTRANS 후 자체6.002s 오류 폐기/no rescue/new PID, DB0/relay0. Loan 수준이며 전체 HTTP/SSE, native PG/packet-level 장애 또는 운영 인증 아님.

동일 warm backend 교차8블록/role, total2400 guard ops. Identity A/B p50 764.200/644.901us, p95 1896.601/1415.201us; reader p50 1077.701/783.201us, p95 2712.901/1853.901us. p50 감소15.61/27.33%, 절대119/295us, 모든 paired median 유리하나 일부 변동 및 미미한 절대 효과, 실제 혼합 부하 미측정. 운영 반영 보류, 기존 6s cap/guard/reset 유지. 다음 test-only 동일 max4 baseline-vs-candidate monitored fixed-work ABBA 및 stage/queue/HTTP 효과 비교 후 채택 판단, 이후 필요 시 production patch와 비계측 정식 ABBA/회귀 검증. 94 tests/Ruff 통과, runtime/host 불변. **기존 formal 성능 gate NOT MET/default direct/max4 experimental/운영 NO-GO**. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guard-batch.md).

## 19. Guard-only 혼합부하 ABBA — 후보 채택 기준 미충족 (2026-12-15)

Test-only `--guard-profile` actual44375 전체 exit0, A/B/B/A 모두 actual min1/max4/queue8/acquire2/6s, 기존 candidate_guard만 B에 가역적 적용, AST/동일 catalog/rollback/close, fixed-work/relative clock/strict variant gate. 각480 REST/72commit/15 absent rollback/576 SSE/240 poll/8 permits/DB0/physical80. 사전 screen: 각 REST handler guard median >=10% 및 >=1ms 절감, guard/HTTP p95 및 throughput 회귀 <=10%, 두 pair 모두 충족. Guard p50 Snapshot22.675/10.625/12.747/25.592ms, History26.010/16.043/17.507/28.218ms, 정·역 53.14/50.19%,38.32/37.96% 개선. 역할별 wait count p50/p95/max4→3(단위 count, raw min 없음), reader cumulative wait2005/1508/1695/2225ms, HTTP median 모두 개선. 하지만 HTTP p95 Snapshot248.670/281.690/325.006/279.231ms(+13.28/+16.39%), History254.744/232.774/241.775/217.178ms(−8.62/+11.33%)로 양 pair screen FAIL. Throughput 거의 동일, clock3596/max step0.042ms, no timed pool errors/bad returns, 99 tests/Ruff 통과. Tail 인과 미확정, 후보 운영 반영 금지/기존 guard·reset·6s 유지. 후보만 재시험하여 green 추구 금지. 다음 unchanged-pool inventory/cadence/resource/tail 진단 후 원래 비계측 matched performance/장시간/실제 운영 gates. **기존 formal gate NOT MET/default direct/max4 experimental/운영 NO-GO**. [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guard-profile.md).

## 20. Unchanged min1 inventory diagnosis and recurrent guest clock (2026-12-15)

Historical pooled arms all expand role1 to4, but counters do not establish when; queue is not the sole tail cause. Test-only single min1/max4 `--inventory-profile` adds sampled PG session counts, library counters and early/late HTTP cohorts. First sampled count4/role is not readiness, sustained availability or causality. Actual run33072 exited1 during seed on relative wall step1.310476s before workload or valid inventory report. Follow-up 30s native Windows pass, WSL and Docker fail with approximately -3.94% monotonic rate and 1.348s wall step. No proven time writer. Refined lazy stats polling and verification after review, final102 focused tests pass; refined mode actual validation pending. No min_size or runtime change, no retry to green. Default Direct, Pool NO-GO, formal performance gate NOT MET. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-inventory-clock.md).
