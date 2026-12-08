# Phase 2 R14 — 격리 장시간 안정성 시험

이 시험은 실제 경과 시간과 실제 PostgreSQL, 독립 Python Worker, Owner BFF/HTTP SSE를 사용한다. 공급자 입력은 합성 fixture이며 운영 DB, IdP, 브로커, 외부 공급자에는 연결하지 않는다. R11~R13의 다른 공급원/실제 mTLS/Chromium 검증을 대체하지 않는다.

## 실행

저장소 루트에서 기존 backend 테스트 virtualenv와 로컬 Docker Engine/Desktop, 이미 준비된 고정 digest PostgreSQL 17 이미지를 사용한다. 스크립트가 임의의 기존 DB를 받는 인터페이스는 없으며, 상속된 AUTOAXE 환경을 제거하고 자체 임시 DB/role/password를 만든다. DB/API는 127.0.0.1에만 바인딩한다. DB 컨테이너는 1 CPU, 768 MiB, 128 PID 한도와 전용 label을 갖고 기존 서비스나 볼륨을 재사용하지 않는다.

```powershell
# 단축 검증: 24시간 수용 시험이 아님
apps/backend/.venv/Scripts/python.exe apps/backend/tests/phase2_soak.py --run-id smoke-001 --seconds 75 --smoke
# 실제 24시간: 전원/절전 및 Docker 상태를 운영자가 유지해야 함
apps/backend/.venv/Scripts/python.exe apps/backend/tests/phase2_soak.py --run-id soak-001 --seconds 86400
```

run-id는 소문자/숫자/하이픈 1~40자이며 매번 고유해야 한다. 기존 R14 label 컨테이너가 있으면 새 실행은 거부된다. 결과 디렉터리는 Git에 포함하지 않는다. 장시간 시험은 커밋된 backend 코드로 시작하고 매 표본 및 Worker 재시작 전 코드 변경을 검사한다. 시험 중 backend 파일을 수정하지 않는다. 짧은 실행은 `--smoke`를 명시해야 하며 성공 상태가 `smoke_passed`로 분리된다. 실제 24시간은 `soak_passed`와 최소 경과/수집/표본 기준을 모두 충족할 때만 검증된 것으로 간주한다.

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
