# 최종 개발 종료 전 필수 검증 — Phase 2 시간 신뢰성 이관 (2026-12-15)

> 2026-12-16 후속: `--balanced`는 네 arm의 정확한 기존 work/clock/authority/cleanup 및 양 matched pair churn≥80%, p95 악화≤10%, 처리량≥90%를 자동 확인하고 실패 nonzero, 수치 충족도 REVIEW_REQUIRED만 출력한다. R15 strict shutdown은 Uvicorn wait 취소/timeout·force_exit·잔여 task/connection/활성 transport를 별도 판정한다. DEFER-04 plan에 독립 internal-network PG17 smoke 및 strict sustained pytest 명령/파일 hash 추가. 실제 Docker Desktop Linux Direct/fixture Pool 각각 SSE8 active→0, permit8/DB0 및 lifespan close 통과; independent Linux/장시간/packet partition/운영 수용 아님. DEFER-05는 기존 24h·cadence·시계 임계값 불변, setup→cleanup first failure 보존과 strict 종료/자원 회수/최종 원장 승격 조건 추가. DEFER-01..06 OPEN/DEFERRED. [상세](../../.ai-context/phases/phase-02/2026-12-16-P2-R15-isolation-shutdown-acceptance-harness.md).

> 2026-12-15 integrated runtime pass: 독립 환경 변화 근거 없음, 이전 동일 boot ID/clocksource 증거 유지(동일 비교/planner 반복 안 함). 폐기 PG 64초 두 공급원 8회/두 SSE 및 실제 DB 장애·복구 PASS이나 Windows transport active3/shutdown timeout 및 증가한 traced Python memory 관찰; clock/Pool 성능/장시간 무누수/24h 합격 아님. P2-DEFER-01..06 OPEN/DEFERRED, 기존 명령/원시 증거/성공 기준 불변. [상세](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-integrated-runtime-pass.md).

> 2026-12-15 후속 실제 read-only 확인(session49435): Ubuntu WSL과 로컬 pinned Docker Desktop container의 kernel 5.15.167.4-microsoft-standard-WSL2, boot ID SHA256 f5f3fc2be2ee78b876867159dbfe1bee6622852a6ff6448d0d322aa96165e13e, clocksource hyperv_clocksource_tsc_page 모두 동일. 별도 승인 Linux 없음. 독립성 미충족이므로 기존 P2-DEFER-01~06 전부 OPEN/DEFERRED, 아래 실제 실행 명령·원시 증거·성공 기준 그대로. 새 BLS/SEIBro 검증은 폐기 환경의 기능 검증이며 시간 신뢰성/성능/24h 합격 아님. [증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-bls-seibro-evidence-pass.md).

> 2026-12-15 실제 환경 재확인: Windows Docker/WSL만 확인, 별도 승인 독립 Linux 없음. 실제 Keycloak MFA/PG17/SSE 및 browser sandbox 격리 컨테이너 시험은 각 기능 scope 통과이며 clock/boot/UTC 독립성, Pool 성능, packet partition/장시간/24h 수용 증거가 아니다. P2-DEFER-01..06 전부 기존 OPEN/DEFERRED, 계획 및 임계값 유지. [후속 근거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-auth-isolation-actual-followup.md).

> 2026-12-15 후속: 현재 Windows/WSL/Docker 외 별도 승인 Linux 접근 근거 없음. 새 오프라인 `apps/backend/tests/r15_linux_acceptance_plan.py`는 환경/boot hash/RAW/clean HEAD/lock/harness/검증 wheel과 고정 파일 증거를 묶고 기존 6개 gate 명령을 출력한다. 현재 Windows 실행 exit2 BLOCKED, 16개 시험 통과. 승인된 대상에서 checkout 및 의존성을 준비한 뒤 저장소 루트에서 `apps/backend/.venv/bin/python apps/backend/tests/r15_linux_acceptance_plan.py --run-id p2-final-001`로 binding/필수 파일을 확인하고, 독립 증거를 Git 외부에 보존한 뒤 `--evidence-dir <검토용 디렉터리>` 추가. 완전한 번들도 exit3 REVIEW_REQUIRED이며 실행 권한·절대 UTC·수용 통과를 선언하지 않는다. 기존 300초/rolling/독립 UTC 기준과 실패 기록 유지. [상세](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-completion-evidence-pass.md).

## 1. 사용자 확정 결정과 효력

사용자 원문: “일단 시간 신뢰성 문제는 향후 다른 리눅스 환경에서 테스트 및 최적화로 밀어두고, 나머지 Phase 2를 진행하도록 합시다. 시간 오차 문제는 개발 과정에는 감안 및 무시 후, 개발 최종 종료 전 반드시 테스트 할 사항으로 문서에 기록해 주세요.”

**최신 결정:** 현재 Windows/WSL2/Docker Desktop 시계 이상 원인 추적·호스트 설정 조정·시간에 의존하는 성능 측정/최적화는 더 이상 나머지 Phase 2 개발의 선행조건이 아니다. 별도의 적격 Linux 환경에서 최종 개발 종료 전에 재검증하고 필요한 최적화를 완료한다. [Phase 실행 계획](PHASE_PLAN.md) §1/§5/§10/§12에 적용한다. 새로운 전역 Phase를 만들지 않는다. Phase 7 운영 검증에서 이 항목을 우선 수행하며, 전체 개발 종료 선언 및 관련 운영 활성화 전에 아래 필수 게이트를 모두 판정한다. 해당 환경·예산·접근·운영 승인까지 부여된 것은 아니다.

- 현재 환경 시계 이상은 개발 환경 제약으로 감안한다. 명세 구현, 고정 시각·합성 fixture를 사용하는 결정론적 단위/계약/UI 시험, 정적 검사, 정상적으로 수행 가능한 비시간 의존 통합 시험을 계속한다. 시간이 원인으로 의심되는 실패는 실제 오류와 근거를 보존하고 미판정/이관으로 표시한다. 시간 오류와 무관한 실패는 계속 수정한다. 실패를 PASS로 바꾸거나 실제 UTC를 임의 수정하거나 시간 제약을 제거하는 승인이 아니다.
- 운영 코드의 UTC/PIT/available_at/품질/TTL/권한/시간 제한/멱등성, R15 sticky in-run clock monitor, 기존 허용 기준, guard/reset/driver wait cap6s는 그대로 둔다. 공식 성능/soak/운영 시험은 비적격 시계에서 실행하거나 통과 처리하지 않는다. 타이밍 단위 시험의 기존 명시적 fake clock은 사용 가능하나 새로운 production bypass나 전역 skip/xfail은 금지한다.
- Phase 2는 현재 VALIDATION_PENDING, R15 review 및 A/B/C/D와 기록된 fixture 경로는 scoped verified, R15 formal exit OPEN. 시간 의존 부분의 진행 상태는 DEFERRED (일정 이관 표시, 검증 상태는 BLOCKED/IMPLEMENTED_UNVERIFIED). 최종 성능 판정 NOT MET, 운영 Pool NO-GO, 기본 Direct(AUTOAXE_BFF_POOL_ENABLED=false). 미완료 기능·보안·소스 권한/검수·출시 gate는 이관 대상이 아니라 별도 충족 사항이다. Phase 2 개발 진척과 운영/최종 검증 완료를 구분하여 후속 Phase의 개발 계획을 수립한다. 이 지시는 현재 다른 Phase의 착수 또는 외부 공급자·EC2·LIVE 승인이 아니다.

## 2. 이관 근거 및 보존할 실패

- [실제 시간 이상 진단](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guest-clock-discipline.md), [inventory clock failure](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-inventory-clock.md), [승인된 NTP A/B/A 및 원상복구](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-timesync-aba.md). A/B/A WSL MONO−3.082/−2.551/−3.916%, wall step1.225/1.543/1.569s, Docker B 동일 jump within0.678us. Windows300s 상대 pass, 독립 절대 UTC 미검증. 시계 변경 주체 미확정, NTP 중지 단독 해결 실패, 서비스 active/enabled 복구. 기존 AdGuard ON/Windows Time Stopped 유지. WSL 재설치·호스트 설정·tracefs/kernel 수정·Docker 중단을 개발 중 계속 시도하지 않는다.
- [공식 post-deadline ABBA 실패](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-post-deadline-balanced.md): 동일 정순 work에서 p95 Snapshot +56.08%, History +65.21%; 역순 Direct466 vs Pool480으로 비교 불수용. 물리 churn 감소만으로 성능 통과 아님. [Guard batch 후보](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guard-profile.md) 역시 혼합 HTTP p95 screen 실패, 미채택. 해당 결과는 시계 이관으로 삭제/면제/재판정하지 않는다. R14 단축 승인 결과 deadline_passed4485.084158s/900 checks/75 SSE는 기존 범위에서 유효하며 24h soak_passed가 아니다.
- 모든 원본 로그·실패/제약·코드/테스트 및 권한 계약을 그대로 보존한다. Windows native, Windows-hosted Linux container/WSL2, 별도 Linux 호스트, 실제 EC2/운영 환경은 서로 다른 검증 범위이다.

## 3. 최종 종료 차단 체크리스트

아래 ID는 Phase 2 이관 작업 추적용이다. 완료 체크는 실제 대상 커밋·실행 환경·명령·증거·exit code·결과·잔여 위험으로만 한다. 2026-12-15 현재 모두 OPEN/DEFERRED, 미실행. 현재 새 호스트 접근·비용·설정 변경은 승인되지 않음.

| ID | 필수 검증/최적화 | 수용 증거와 미충족 처리 |
|---|---|---|
| P2-DEFER-01 | 별도 Linux 환경 자격 검증 | 사용자 승인된 독립 Linux, 배포 대상과 차이·CPU/RAM/distro/kernel/clocksource/NTP/이미지 digest/lock 기록. 호스트·컨테이너·DB 절대 UTC 동기화 및 독립 기준 대비 정확도/신선도 검증; 보정 주체/상태 기록. 다중 동기화 주기를 포함하는 300초 사전 시험(필요 시 사전 정의한 연속 300초 구간 추가; 기존 phase2_clock_preflight.py CLI 10–300초), 기존 MONOTONIC/UTC 양쪽 abs rate≤0.5%, abs step≤0.25s, reference gap≤5s, read span≤100ms; complete samples, backwards/invalid 없음, 원본 기준과 rolling 비교. 실제 seed부터 cleanup까지 sticky clock monitor. 이상 시 중단 및 실패 보존, retry-to-green 금지. 상대 통과만으로 절대 UTC나 운영을 인증하지 않음. |
| P2-DEFER-02 | R15 동일 Pool 인벤토리·병목 재진단 | 수정된 test-only --inventory-profile로 min1/max4, 기존 guard/reset/timeout/고정 작업량, 시작~종료 단계와 warm/steady inventory/queue/tail/DB 자원 측정. 실제 현행 계측 모드 아직 Linux 미실행. 결과로 필요성이 입증될 때만 min4 prewarm 등 같은 max4 통제 비교·후속 최적화. 보안/계약 완화, 실패 후보 무근거 재도입, 임계값 변경 금지. |
| P2-DEFER-03 | R15 공식 성능 반복 비교 | 잠긴 현행 runtime, 계측 없는 --balanced D/P/P/D 동일 실제 작업량, 각 arm REST480(Snapshot240+History240)/commit72/15 rollback absence/SSE576 등 기존 기준, 양 비교쌍 BFF 물리 연결 churn≥80% 감소 및 p95/처리량 악화≤10%, 동일 장애 deadline·권한/PIT/원장/정리(8 permits/DB0)·clock/report 모두 확인. 불일치/중단/성능 실패는 NOT MET 유지. Profile 결과나 한쪽 비교만으로 승인 금지. 최적화가 필요하면 원인 근거→ADR→기능/보안/성능 재검증; 최종 활성화 불충족 시 Direct 유지, 사용자에게 별도 명시 판정. |
| P2-DEFER-04 | 장시간·부하·장애·플랫폼 재검증 | 현재 driver/locked build에서 실제 PG17, CPU/RAM/DB sessions/locks/queue/tail/retention/SSE/backpressure/reconnect/ledger/cleanup·day-cycle, 미검증 packet-level partition, HTTP-disconnect/whole-request 경계와 운영 ingress fence/credential rotation/HBA/TLS 등 적용 범위. 장시간 부하·실제 새 이미지/CI·운영 환경과 권한/SEC를 별도로 확인; 이미 검증된 ACKing relay는 packet-level 증거가 아님. Windows native/실제 target Linux/EC2는 해당 범위별 판정. |
| P2-DEFER-05 | 원래 24h soak 및 실제 시간 의존 기능 검증 | [PHASE2_SOAK](../user-guide/PHASE2_SOAK.md) 기존 full 24h 기준 그대로: monotonic 및 UTC≥86400s, ≥1400 표본, 각각 300초 수집≥270회/900초≥90회, cycle gap 및 UTC 불연속≤90s, DB connection≤20/idle transaction·lock waiter0, 기존 더 엄격한 in-run clock monitor·429/worker 및 DB 재시작·ledger/회복·정리 등 원문 기준 모두 충족; 시장 시각·cadence/TTL/staleness/PIT/future timestamp 및 장기 운영·복구를 재검증. 기존 승인된 R14 단축을 불필요하게 반복하지 않음. 실제 공급원·원문·재배포/자동매매 권리 및 별도 승인 없이는 합성으로만 수행하고 실제 운영 범위 미검증 표시. |
| P2-DEFER-06 | 최종 통합 판정/종료 차단 해제 | 전체 개발 종료 전에 위 증거와 기존 FR/SEC/계약/권한/이미지/CI/운영 위험 매트릭스를 갱신하고 미충족/미실행을 보고. 기본 Direct 유지 여부·Pool 활성화는 근거와 별도 승인으로 결정. 미충족 항목이 있으면 최종 검증 완료 선언 금지. LIVE는 항상 별도 승인 및 모든 관련 게이트 충족 필요. |

## 4. 현재 개발의 다음 작업

Phase 2의 최신 [수용 매트릭스](PHASE_02_FINAL_REVIEW_20261212.md) 상단 후속 기록 및 R15 로그를 우선한다. A/B/C/D와 104 logical/91 physical(합성1 포함)/90 nonfixture physical/24 dedicated logical(중복 포함)의 scoped 합성 검증을 반복하여 진척률로 부풀리지 않는다. 다음은 시간과 독립적인 실제 코드·테스트에서 확인된 개발 격차를 보완한다. 탐색/상세 화면, 계약·원본/품질·권한·PIT·오류 상태·접근성 및 회귀를 우선한다. 기간/품질 이력 API는 latest visible revision 선택 이후 필터링, 권한 재검사, bounded cursor, 원본 시각/세션/수신 시각 구분을 지켜야 한다. 공식 결정문/IR 자동 발견 등은 확인된 source 계약과 권한 없이는 임의 endpoint나 수집을 도입하지 않는다. BEA/Census/FRED/SEC 기존 dummy-first 예외만, NVDA/QLD regular-session 실제 가격 transport는 Phase 3에서 검증한다.

[ADR-011](../tech-stack/bff-connection-pool.md), [운영 안내](../user-guide/PHASE2_OPERATIONS.md), [검증 로드맵](../tech-stack/testing-roadmap.md), [CONTEXT](../../.ai-context/CONTEXT.md)에서 이 이관 기록을 추적한다. 이후 모든 Phase handoff에서 미해결 P2-DEFER-01~06을 보존하고 전체 개발 종료 전 반드시 확인한다.
