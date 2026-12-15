# Phase 2 R14 — 격리 장시간 안정성 시험

> 2026-12-15 사용자 결정: 현 WSL/Docker 시계 문제와 실제 시간 의존 검증은 다른 적격 Linux에서 [P2-DEFER-01~06](../development/PHASE_02_DEFERRED_FINAL_VALIDATION.md)으로 최종 개발 종료 전 반드시 실행한다. 기존 승인 단축 R14는 유지하고 full 24h 및 운영 게이트는 미검증. 시험 코드 및 시계/정리 기준을 완화하지 않는다.

이 시험은 실제 경과 시간과 실제 PostgreSQL, 독립 Python Worker, Owner BFF/HTTP SSE를 사용한다. 공급자 입력은 합성 fixture이며 운영 DB, IdP, 브로커, 외부 공급자에는 연결하지 않는다. R11~R13의 다른 공급원/실제 mTLS/Chromium 검증을 대체하지 않는다.

## 실행

저장소 루트에서 기존 backend 테스트 virtualenv와 로컬 Docker Engine/Desktop, 이미 준비된 고정 digest PostgreSQL 17 이미지를 사용한다. 스크립트가 임의의 기존 DB를 받는 인터페이스는 없으며, 상속된 AUTOAXE 환경을 제거하고 자체 임시 DB/role/password를 만든다. DB/API는 127.0.0.1에만 바인딩한다. DB 컨테이너는 1 CPU, 768 MiB, 128 PID 한도와 전용 label을 갖고 기존 서비스나 볼륨을 재사용하지 않는다.

```powershell
# 단축 검증: 24시간 수용 시험이 아님
apps/backend/.venv/Scripts/python.exe apps/backend/tests/phase2_soak.py --run-id smoke-001 --seconds 75 --smoke
# 실제 24시간: 전원/절전 및 Docker 상태를 운영자가 유지해야 함
apps/backend/.venv/Scripts/python.exe apps/backend/tests/phase2_soak.py --run-id soak-001 --seconds 86400
# 사용자 승인 단축 수용 시험: timezone 포함 절대 종료 시각
apps/backend/.venv/Scripts/python.exe apps/backend/tests/phase2_soak.py --run-id deadline-001 --until 2026-12-09T00:00:00+09:00
```

run-id는 소문자/숫자/하이픈 1~40자이며 매번 고유해야 한다. 기존 R14 label 컨테이너가 있으면 새 실행은 거부된다. 결과 디렉터리는 Git에 포함하지 않는다. 장시간 시험은 커밋된 backend 코드로 시작하고 매 표본 및 Worker 재시작 전 코드 변경을 검사한다. 시험 중 backend 파일을 수정하지 않는다. 짧은 실행은 `--smoke`를 명시해야 하며 성공 상태가 `smoke_passed`로 분리된다. 실제 24시간은 `soak_passed`와 최소 경과/수집/표본 기준을 모두 충족할 때만 검증된 것으로 간주한다.

## 플랫폼 공통 시계 사전 진단 (2026-12-11)

사용자 요구에 따라 Windows 네이티브, Linux 컨테이너(Docker Desktop/일반 Linux 포함), EC2 Linux를 모두 고려한다. R14의 UTC/monotonic 이중 수용 기준과 생산 코드의 시계 의미는 그대로 유지한다. 장시간 시험 전 아래 독립 진단을 운영자 관리 범위 안에서 실시한다. 이는 gross drift를 찾는 별도 진단이지 정식 수용 시험, 실제 호스트 UTC 동기화 검증 또는 배포 권한이 아니다.

```powershell
# Windows native / 기존 Python 환경
apps/backend/.venv/Scripts/python.exe apps/backend/tests/phase2_clock_preflight.py --seconds 120
```

```bash
# Linux host (WSL2 또는 승인된 EC2 Linux 포함), Python 3.12
python3 apps/backend/tests/phase2_clock_preflight.py --seconds 120
```

컨테이너는 승인·고정된 기존 backend 이미지와 읽기 전용으로 전달한 진단 스크립트를 사용한다. 이미지 기본 사용자, `--network none --read-only --cap-drop ALL --security-opt no-new-privileges`, 시험 전용 고유 이름/label/자원 제한 및 종료 정리를 유지한다. Docker socket, 운영 환경변수, 운영 볼륨, 비밀, `CAP_SYS_TIME`, privileged 실행이나 이미지 다운로드를 요구하지 않는다. Docker Desktop은 Windows host와 WSL guest/컨테이너를 구별해 각각 확인한다. EC2는 실제 인스턴스의 호스트 및 그 위 컨테이너를 구별하며 로컬 테스트 통과를 EC2 실측으로 간주하지 않는다.

진단은 Windows Python 3.12의 `perf_counter_ns`(QPC), Linux의 `CLOCK_MONOTONIC_RAW`와 기존 `monotonic_ns`/UTC를 비교한다. 10~300초의 표본 횟수, gross rate 오차 0.5%, 인접 표본 wall-minus-monotonic 변화 0.25초, 표본 간 기준 시계 간격 최대 5초 및 읽기 span 최대 0.1초를 고정 진단 기준으로 둔다. 이는 장시간 정확도 보증이나 허용 운영 clock skew가 아니다. exit 0 `relative_clock_passed`, exit 1 `relative_clock_failed`, exit 2 `inconclusive`; 절대 UTC 검증은 항상 별도이다. 결과가 실패/불확실하거나 시계 변경이 발견되면 새 장시간 시험을 시작하지 말고 원인을 확인한다. 성공도 기존 R14/SEC/PIT/수집 주기 gate를 대체하지 않는다. 새 formal 시험은 기존 승인 절차와 고정된 시험 코드에 따른다.

Windows는 `Get-Service W32Time` 및 `w32tm /query /status`, WSL2/Linux 호스트는 `timedatectl`, `chronyc tracking`/`chronyc sources -v`(chrony 사용 시), `adjtimex --print`(설치된 경우) 및 읽기 전용 clocksource 조회를 운영자가 확인한다. EC2 Linux의 시간 원천은 AWS의 [Amazon Time Sync Service](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configure-ec2-ntp.html) 등 해당 AMI의 검증된 호스트 설정을 사용한다. 컨테이너 내부의 독립 NTP/시간 수정으로 호스트 문제를 우회하지 않는다. 시계 보정 설정, WSL/서비스 재시작·정지, 시스템 동기화 변경은 별도 영향 검토 및 승인 후 수행한다. 실제 대상의 절대 UTC 정확도, DB와 공급원 타임스탬프 및 장시간 안정성은 별도로 검증한다.

### R14 실행 중 시계 이상 탐지 (2026-12-11)

시험 Runner는 fixture setup 시작, DB ready/provisioned, workload start, 완료된 cycle 경계, 최종 검수, cleanup 완료에서 기존 `SoakClockMonitor`로 감독 프로세스의 QPC(Windows)/RAW(Linux), monotonic 및 UTC를 비교한다. 60초 이상 비교 구간의 상대 rate 오차 0.5% 초과, 인접 표본의 UTC-minus-monotonic 변화 0.25초 초과, 시계 역행, 읽기 span 0.1초 초과, 기준 간격 90초 초과 또는 독립 기준 읽기 불가 시 실패 및 cleanup을 수행한다. 최초 실패의 `clock_monitor`와 stage는 이후 정상 표본으로 덮지 않는다. 독립 기준 시계는 진단 전용이며 수집/timeout/수용 시간을 대체하지 않는다. 기존 elapsed/UTC, cadence, SSE/PIT 및 원장 조건 유지. `pre_acceptance_ledger`, `acceptance_monotonic_seconds`, `acceptance_utc_seconds`, `pre_cleanup_outcome`은 중간 증거이다. Uvicorn actual wait 완료/serve thread 종료/force_exit 없음/잔여 연결·task 없음/노출된 active transport0, permit8/DB runtime0을 폐기 PG 제거 전에 확인하고 cleanup과 마지막 clock check가 모두 성공한 경우에만 `final_ledger`와 최종 pass status를 기록한다. 실패 시 `cleanup_errors` 및 `shutdown_evidence`를 확인한다. 종료 코드0의 stopped/deadline/smoke는 24h soak_passed가 아니다. 새 전체 24h 시험 미실행, [상세](../../.ai-context/phases/phase-02/2026-12-16-P2-R15-isolation-shutdown-acceptance-harness.md).

이 모니터는 감독 프로세스가 실행되는 환경의 시계를 검사하는 것이며 다른 호스트/DB 컨테이너의 절대 UTC까지 보증하지 않는다. WSL2/Docker Desktop의 동기화 장애가 재발한 경우 Windows native 상대 시계 통과만으로 Linux 컨테이너가 포함된 formal 시험을 시작하지 않는다. 각 관련 환경의 사전 진단과 실제 호스트의 시간 동기화 상태를 별도로 확인한다. 진단 목적의 짧은 격리 smoke는 정식 시험과 별개이며 운영 승인이나 환경 이상 해소를 의미하지 않는다.

## 시험 범위 및 수용 조건

| 항목 | 경로/조건 |
|---|---|
| 일반 Poll | FIXTURE_PRICE 5초 fixture, Binance BTC 계정비율 300초 fixture. 중복 candidate를 실제 job/ledger에 제출; 동일 버전 중복 금지 |
| PizzINT | 전용 poll_once, 300초 실제 DB 예약 간격, DOUGHCON만 |
| Toss | 900초 실제 broker schedule/claim/complete, 별도 관리자 role의 합성 결과 검토·승격 및 중복 승격 방지. 실제 mTLS transport/DOM fetch는 이 시험 범위 아님 |
| 장애 | FIXTURE_PRICE에 429/Retry-After 10초 한 번 주입, 실제 시계로 복구. 1/3 지점 Worker 재시작, 2/3 지점 실제 DB 컨테이너 재시작, 원장 전후 일치. R13과 달리 완료된 cycle 경계의 재시작 |
| BFF/SSE | 비로그인 401, Owner session/REST version 및 값, loopback HTTP ready/heartbeat, 반복 연결 종료. 10시간마다 합성 Owner 재인증으로 기존 12시간 세션 제한 유지; 실제 OIDC login이나 HTTPS/브라우저 시험 아님 |
| 원장 | 관측값·source event·workflow event·outbox 수와 연속 버전 일치, 성공 job/proof 수 일치, scrape result/review/promotion 수 일치. 실패한 fixture 호출 한 건을 제외한 호출 수와 최종 관측값 수 일치 |
| 계측 | 약 60초마다 DB 용량/connection/idle transaction/lock waiter, Docker DB CPU 누적/메모리, 실제 Python Worker/감독 프로세스 CPU/RSS, REST 응답/SSE ready 시간. 표본 중 DB connection ≤20, idle transaction/lock waiter 0 |
| 실제 시간 | 최소 86400초 monotonic 및 UTC 경과, cycle gap 및 UTC 시각 불연속 ≤90초, 최소 1400표본, 300초 수집 각각 ≥270회, 900초 ≥90회, 장애 복구 및 cleanup 성공. 단축 실행에는 장시간 최소 횟수 조건 미적용 |

위 수치는 한정된 fixture 시험의 판정 기준이며 실제 모든 공급원이나 운영 SLO/HA를 보증하지 않는다. 메모리·CPU·응답 시간은 장시간 표본 추세로 분석하며 단일 짧은 측정만으로 누수 없음이나 추가 서비스 분리 필요를 확정하지 않는다. 원장 손실/중복, 시간 불연속, 실패, 미완료 또는 강제 중단은 장시간 합격으로 처리하지 않는다.

## 사용자 승인 단축 종료 시각 (2026-12-08)

이번 R14는 노트북 연속 실행 부담을 줄이기 위해 2026-12-09 00:00 KST 종료로 변경한다. `--until`은 timezone 포함 절대 시각이며 초기 DB/API 준비 후 실제 남은 시간이 최소 3600초인 경우에만 본시험을 시작한다. 수집 중에는 실제 시계와 monotonic 연속성, 기존 수집 주기/권한/원장/429/Worker 및 DB 재시작/cleanup 기준을 유지한다. 종료 시각 이후 새 cycle은 시작하지 않으며 진행 중인 bounded cycle 및 최종 audit/cleanup은 종료 시각 직후 끝날 수 있다. 시계 변경이나 강제 종료는 합격으로 처리하지 않는다.

단축 본시험의 표본/공급원별 최소 호출 횟수는 준비 이후 계획 시간에 대해 floor(0.9 × 계획 초 / 각 주기 초)로 시작 시 확정하고 status에 기록한다. 최종 결과 `deadline_passed`는 단축 범위만 의미하며 `soak_passed`(24h 이상)와 다르다. 24시간 누수·일주기·운영 소스 검증은 추후 운영 검증 gate로 이관한다. 실패/중단된 이전 실행의 시간을 합산하지 않는다.

2026-12-11 승인된 23:00 KST 종료 재시험은 실제 4485.084158초 monotonic/4485.084102초 UTC, 75 표본 및 SSE, 양쪽 재시작, 최종 원장과 900회 시계 비교를 충족하여 `deadline_passed`/exit0으로 종료되었다. 단축 범위 R14 검증 완료이며 R15 최종 증거 검수가 남았다. 앞선 실패 이력 및 실제24시간/운영 환경 검증 gate는 유지한다. [결과 및 자원 추세](../../.ai-context/phases/phase-02/2026-12-11-P2-R14-formal-retest-result.md).

Snapshot 값이 누락된 경우 최신 실제 원장의 available_at/ingested_at이 snapshot as_of보다 늦다는 명시적 근거를 visibility.jsonl에 남긴 경우에만 최대 5초간 재조회한다. 버전 불일치, 근거 없는 누락 또는 재조회 실패는 실패 처리한다. PIT guard, 운영 코드, 생산 시각 및 수집 주기는 변경하지 않는다. 장시간 검증 결과에서 이런 지연 횟수/원인을 별도로 검토한다.

## 상태 확인 및 정리

```powershell
Get-Content .phase2-soak/soak-001/status.json
Get-Content .phase2-soak/soak-001/samples.jsonl -Tail 5
docker ps -a --filter label=autoaxe.disposable=phase2-r14
# 안전하게 중단 요청: 다음 cycle에서 자체 cleanup
New-Item -ItemType File .phase2-soak/soak-001/STOP -Force
```

`status.json`은 현재 상태/실제 elapsed/횟수/commit/정리 결과, `samples.jsonl`은 시계열 계측을 제공한다. 시험은 정상 종료/실패/STOP에 자체 Worker, API, 시험 DB와 익명 볼륨만 정리한다. Supervisor가 강제 종료되면 상태가 `running`으로 남을 수 있으므로 실제 PID와 마지막 표본 시각을 확인한다. 더 이상 해당 supervisor가 실행 중이지 않은 것이 확인된 경우에만 해당 run-id label과 container ID를 대조하여 남은 시험 컨테이너를 수동 정리한다. 전체 컨테이너/볼륨 삭제나 `docker image prune -a`를 실행하지 않는다.

종료 후 R15 검토 전 실제 상태, 표본 누락/추세, 최소 호출 간격, 최종 원장과 실패 이력을 읽고 Phase log에 secret-free 요약을 남긴다. 실측 결과는 [진화적 아키텍처 기준](../tech-stack/architecture.md#11-진화적-아키텍처와-서비스-분리-기준)의 병목·장애 전파 판단에 활용하되 결과 없이 서비스 추출을 결정하지 않는다.

2026-12-09 SSE 수정: 커밋된 head의 replay identity와 PIT-visible 값을 분리한다(contracts §8). resync 발생 시 status.json에 allowlist 기반 sse_resync_reason을 저장하고 실패 처리한다. Backend 로그는 DB stage/SQLSTATE 또는 인식된 Winsock 코드와 HTTP 상태, replay count를 기록한다. Worker 실패는 정해진 stage/code만 pipe로 전달하고 비밀 원문을 남기지 않는다. 기존 자정 시험의 정확한 resync 원인은 미확정이며 별도 진단의 worker exit/초기 연결 시간 초과도 남아 있다. 새 시험은 사용자 승인 시간에만 실행한다.

2026-12-09 재진단: Worker의 generic operational 오류 재발로 기존 stage/code에 고정 allowlist의 프로젝트 파일 별칭:줄번호(site)와 연결 오류 분류(detail)를 추가했다. 부모의 DB 오류에도 database_failure_site/detail을 남긴다. 원본 예외·절대 경로·DSN·SQL 인자를 저장하지 않으며 상세 분류는 원인 확정이 아니다. 실패는 기존과 같이 시험 중단 및 정리, 자동 재시도 없음. `--smoke`의 성공은 정식 경과시간 gate와 구분한다. [재검증 기록](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-reentry-regression.md).

2026-12-09 반복 수집 검증: 960초 smoke 두 건 모두 78개 사이클 직후 polling leader 신규 연결 timeout으로 실패했다. 실패 직후 `connection_failure_probe`는 시험 전용 컨테이너 실행/OOM/재시작/정확한 loopback 바인딩, TCP 연결(2초 제한), 동일한 임시 DSN 로그인(3초 제한), 내부 pg_isready(2초 제한) 결과와 시간만 기록한다. 바인딩 불일치 시 호스트 연결 금지, 원문 및 비밀 저장 금지. 사후 probe가 성공해도 원래 실패를 지우지 않으며, 생산 코드나 수집 주기 변경 없음. [상세 기록](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-cadence-regression.md).
2026-12-09 연결 정밀 계측: `--smoke --trace-connections` 옵션은 격리 시험의 Worker 및 감독 프로세스별 `connections-*.jsonl`에 호출 식별자/줄 번호, 연결 순번, 경과 시간, psycopg 연결 generator의 마지막 대기 방향/step/empty wake 및 결과 분류만 기록한다. DSN, SQL, socket descriptor, 원문 오류는 기록하지 않는다. 일반 운영 코드 및 연결 정책 불변; formal duration gate에는 trace 옵션을 사용하지 않는다. 960초 계측 시험은 실제964.19초 smoke_passed, 189 cycles/63 SSE, 두 restart, 300초 반복4회/900초 반복2회, 최종 원장121 originals/115 proofs/2 promotions를 확인했다. 이전 timeout은 재현되지 않았으며 근본 원인은 미확정이다. [상세 기록](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-connection-trace.md).

2026-12-09 역할별 연결 진단: 비계측 960초 대조 시험은 감독 프로세스의 `resources()` 관리자 연결에서 실패했다. `host_postgres_role` 및 `host_postgres_comparison`으로 실제 검사한 임시 관리자/수집 역할의 결과를 구분한다. Worker 오류는 수집 역할을 우선, 직접 감독 프로세스 DB 오류는 관리자 역할을 우선하며 다른 알려진 임시 역할을 비교한다. 감독 프로세스의 모든 오류가 관리자 역할에서 발생했다는 뜻은 아니다. 두 검사 모두 기존 정확한 loopback 바인딩 및 실행 상태 guard, 3초 제한을 유지하며 원래 실패를 성공으로 전환하지 않는다. 원본 오류·DSN·비밀정보 저장 금지. [상세 기록](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-role-comparison.md).

2026-12-10 서버 측 연결 진단: `--smoke --server-connection-evidence`는 `--trace-connections`와 동시에 사용하지 않는다. 시험 전용 PostgreSQL의 연결/종료 로그를 켜고 실패 시 사후 연결 검사 이전 또는 정상 종료 직전에 최대10000개 로그 줄을 읽어 허용된 단계·역할·UTC·PID와 최근10초 최대80개 이벤트만 `status.json`에 남긴다. 원문·SQL·비밀정보는 별도 저장하지 않는다. 로그 수집 범위 및 최근 이벤트 절단 여부에 유의하며 개별 클라이언트 연결과의 일대일 대응으로 해석하지 않는다. 실제420초 진단은422.67초 smoke_passed, 수신/인증/인가 각각1169건이었으나 이전 timeout 원인은 미확정이다. 정식 경과시간 시험과 구분한다. [상세 기록](../../.ai-context/phases/phase-02/2026-12-10-P2-R14-server-connection-evidence.md).

2026-12-10 WSL2 비교: 기존 Ubuntu의 Linux 파일시스템에 별도 Git checkout과 `uv sync --locked --group dev` 가상환경을 구성하고 기존 로컬 Docker Engine 및 고정 PG17 이미지를 사용한다. Windows checkout을 WSL에서 직접 정규화하거나 운영 네트워크 설정을 변경하지 않는다. 동일 backend/420초 서버 계측 시험은 Windows422.67초, WSL423.81초 모두 smoke_passed; WSL은 연결 수신/인증/인가/종료 각1169건. 공유 Docker Engine, Python/libpq 패치 및 클라이언트 경로 차이가 있으므로 OS 원인 확정이나 독립 Linux 운영 검증은 아니다. WSL의 비계측960초 및 정식 경과시간 gate는 별도 검증이다. [상세 기록](../../.ai-context/phases/phase-02/2026-12-10-P2-R14-linux-comparison.md).

2026-12-10 WSL2 비계측 대조: 기존 격리 checkout/가상환경에서 `--seconds 960 --smoke`만 사용(추가 연결 계측 없음), 실제962.22초 smoke_passed/exit0,192 cycles/64 SSE, 양쪽 재시작, 300초/900초 반복 호출, 최종144 originals/138 proofs/2 promotions, cleanup[] 확인. 이전 Windows 실패 원인은 미확정이며 정식 수용 시험은 미완료다. WSL을 정식 시험 후보로 사용하되 종료 시각을 새로 승인받아 기존 `--until` 최소3600초 또는 실제24시간 기준을 그대로 적용한다. [상세 기록](../../.ai-context/phases/phase-02/2026-12-10-P2-R14-linux-control.md).
