# Phase 2 운영 환경 통합

## R15 dashboard drain / 최종 검증 evidence intake (2026-12-16)

- API 이미지 CMD는 `python -m autoaxe.entrypoints.api_server`(기존 bind 0.0.0.0:8000)이며, 단일 Uvicorn process의 shutdown 시작 시 authorized dashboard SSE 신규 admission을 차단하고 기존 poll을 EOF로 종료한다. 일반 ASGI module import/별도 raw Uvicorn 실행은 이 server hook을 제공하지 않으므로 운영 이미지 경로와 구분. 브라우저는 기존 재접속/REST snapshot 계약 유지. 기존 auth/DB/PIT/cadence/timeout 변경 없음. 전체 ingress fence/rotation/운영 배포는 여전히 별도 승인 필요.
- Snapshot/Market History bodyless GET의 관측된 연결 종료는 identity loan 정리 후 다음 market 작업을 생략한다. 이미 시작된 DB query/lease는 동일 worker가 정리하고, SSE 및 다른 REST 요청에는 별도 watcher를 설치하지 않는다. locked FastAPI0.165의 function-scoped dependency 사용; 임의 unlocked downgrade 지원을 주장하지 않는다. 이 동작은 whole-request 제한이나 즉시 SQL cancel이 아님.
- 폐기 Linux PG17 기능 검증: backend workdir의 opt-in `AUTOAXE_R15_LINUX_SSE_SHUTDOWN=1`, `tests/r15_linux_sse_shutdown.py`(cooperating) 또는 `--idle-peer`(응답을 닫지 않고 server 완료까지 읽지 않는 8 SSE). 같은 verified wheel/pinned image, internal network/no published PG, 운영 비밀/공급원 호출 금지. Strict shutdown wait/serve/listener/task/transport, lifespan, permits8/DB0과 idle EOF8 검증. 실제 packet DROP/완전 write block/독립 Linux 시계/24h 증거 아님.
- 최종 승인된 독립 Linux에서 `apps/backend/.venv/bin/python apps/backend/tests/r15_linux_acceptance_plan.py --run-id <unique-run-id> --evidence-dir <preflight-dir> --post-run-dir <separate-post-run-dir>`는 offline-only 검수. 최초 실행 출력의 binding, `post_run_requirements`, preflight manifest의 run_id와 원본 digest, 정확한 command/exit/원본 artifact hash/soak files를 보존. 완전한 bundle도 REVIEW_REQUIRED(3), 실패 BLOCKED(2). 임계값/실행 승인/운영 수용 자동 변경 없음. [이관 및 절차](../development/PHASE_02_DEFERRED_FINAL_VALIDATION.md).

## R15 integrated runtime (2026-12-15)

- BLS v1 단독 `official_cli --execute-approved --series ...`도 scheduled `bls_actual`과 같은 source leader, durable 3600초 slot, 25회/일 quota, current grant 및 circuit/retry/late-result 검사를 통과해야 한다. 명시 subset도 하나의 공유 slot을 소비한다. busy/not_due/blocked/failed는 exit1, 별도 POST로 우회하지 않는다. identity-encoded 실제 응답 bytes의 SHA256을 새 semantic revision과 capture permission version에 기록; 기존 동일 의미 revision의 최초 원본 증거/receipt/PIT 유지, 과거 해시 소급 채움 금지. 운영 grant·실제 데이터 사용 권한 별도.
- Yahoo equity late error/close/permission 실패 상태는 source lock에서 현재 pinned grant 및 circuit 재확인 후만 collector health를 갱신한다. stale grant 또는 이미 열린 강한 circuit의 상태는 덮어쓰지 않는다. 초기 미승인 시 unpinned health 쓰기 금지; 기존 local-only 계산의 storage gate, source cadence 및 실제 수집 권한 불변.

- 만기 독립 검수 자료 대조: 기존 `expiry_evidence_audit --evidence-file ... --evidence-sha256 ...`는 기본 오프라인 그대로. 독립 고정한 완전 bundle과 승인된 로컬 read-only DSN (`AUTOAXE_MARKET_READ_DSN`, market read role)이 있는 경우에만 `--compare-ledger` 추가. DB repeatable-read read-only에서 bundle cutoff 및 현재 DB cutoff의 같은 source/family/exact contract의 검수된 visible record 집합과 상품별 calendar 전체 typed metadata를 비교. `ledger_match:true`는 해당 범위의 원장 일치만 의미하며 원본 진위, 실제 권리, 전체 거래소 범위, 승인/승격은 증명하지 않는다. 미완비 exit3, hash/role/권한/미래 cutoff/개정/달력 불일치 exit1. 원본·DSN은 출력/commit 금지. `expiry_cli submit/submit-calendar`는 중복 JSON 키·nonfinite·잘못된 UTF-8·type coercion을 DB 연결 전 거부. 독립 reviewer와 현재 grant 그대로.

- ECB/BOJ actual opt-in: 공식 통계 재사용·출처 표시·API 접근 조건 재검토 후 필요한 경우만, apps/backend에서 process-local AUTOAXE_R15_RATES_LIVE=1, `.venv/Scripts/python.exe -m pytest tests/test_official_rates_live_integrated.py -m integration -q -s --tb=short -o faulthandler_timeout=180 -p no:cacheprovider`; finally 제거/exit 보존. 실제 2 GET, raw SHA·receipt·unit/grant/PIT/UI/SSE, synthetic correction separate. 실제 운영 승인 아님.
- Equity v2 transport는 기존 digest pinned env 유지, final_sessions 각 날짜의 evidence_ref/original_bar_sha256/adjustment_generation exact review 입력. v1은 새 finality 없음. [스키마·원본/권한/실패 검증](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-equity-runtime-finality-binding.md); 기존 offline audit→runtime 저장→PIT/API 확인, 실제 권리 없이 호출 금지. 만기 exact same-contract checked conflict는 PENDING/DTE 차단, 보완 원본/독립 검수 후 append revision.
- 폐기 환경: `.venv/Scripts/python.exe -m pytest tests/test_poll_late_circuit_recovery_db.py tests/test_expiry_runtime_conflicts.py tests/test_equity_finality_binding.py -m integration -q -s --tb=short -p no:cacheprovider`. SSE 지속 부하 process-local AUTOAXE_R15_SUSTAINED_RECOVERY=1, 기존 test_r15_sse_db_recovery.py; 임시 slot advance only, 실제 provider cadence/clock/24h 아님. 8 permits/0 DB sessions, Windows transport/task/memory evidence separately. mTLS 기존 restart rotation 유지; loopback current pin check는 in-process narrowing 방어, 운영 hot reload 기능 아님.
- [통합 로그](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-integrated-runtime-pass.md) 및 기존 independent Linux 명령/threshold 유지; 인증·edge·egress·secret rotation 운영 승인 별도.

## R15 후속 실제 자료 검증 절차 (2026-12-15)

승인된 원본·독립 검수 자료가 확보된 후 저장소 루트에서 실행한다. 아래 offline 도구는 권리 부여/운영 승격/공급원 호출을 하지 않는다.

- 확정봉: `apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.equity_bar_audit --chart-file '<private-original-chart.json>' --evidence-file '<private-reviewed-manifest.json>' --evidence-sha256 '<independently-pinned-manifest-sha256>' --cutoff '<offset-aware-audit-cutoff>'`. [manifest/실패 기준](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-equity-bar-evidence.md). 실제 승인 계약/digest, 원본, 확정 세션/조정 세대/receipt 독립 검수 필요. 과거 종가 시각으로 가용성 소급 금지.
- 만기: `apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.expiry_evidence_audit --evidence-file '<private-reviewed-bundle.json>' --evidence-sha256 '<independently-pinned-lowercase-sha256>'`. [bundle/exit 기준](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-expiry-evidence-offline-cli.md). exit0 자료 내부 일관성·완비, 3 미완비, 1 불일치/오류, 2 usage. 실제 거래소 계약/최종 거래/정산/세션 근거와 권리는 별도.
- BLS 실제 opt-in 통합: apps/backend에서 process-local AUTOAXE_TEST_BLS_LIVE=1, `.venv/Scripts/python.exe -m pytest tests/test_bls_live_archive_comparison.py -m integration -q -s --tb=short -o faulthandler_timeout=120 -p no:cacheprovider`; finally 환경값 제거. 현재 약관/할당량/실행 권한 확인 후 필요한 경우만, public v1 fixed POST1, 임시 PG/Chromium만. 원본 hash/receipt/값 비교/철회/cleanup 증거 필요. 운영 권한 아님.
- SEIBro 신규 복구 검증: apps/backend에서 `.venv/Scripts/python.exe -m pytest tests/test_seibro_reservation_recovery_db.py -m integration -q -s --tb=short -p no:cacheprovider`. 폐기 PG17 fixture만, 실제 사이트 요청 없음. 예약 commit 후 process exit17, slot 보존, stale/revoked/circuit 실패, 다음 fixture slot 결과15개 및 cleanup 확인. 실제 연속24h와 운영 장애 복구는 별도.

[통합 로그](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-bls-seibro-evidence-pass.md)의 P2.1~8 잔여 입력 및 [독립 Linux 절차](../development/PHASE_02_DEFERRED_FINAL_VALIDATION.md)를 함께 적용. 운영 자격증명·trust store·LIVE·Pool 기본 변경 금지.

## 실제 인증/격리 검증 후속 (2026-12-15)

- 개발 환경 전용: apps/backend에서 process-local AUTOAXE_R15_OIDC_MFA=1, `.venv/Scripts/python.exe tests/r15_oidc_mfa_disposable.py`. 저장소 루트에서 AUTOAXE_P2_ISOLATION_FIXTURE=1, `apps/backend/.venv/Scripts/python.exe -B scripts/phase2_scraper_isolation.py`. 각 변수는 finally 제거 및 exit code 보존. 잠긴 로컬 이미지/lock wheel, 폐기 network/PG/IdP/browser, 운영 endpoint/credentials 불필요; exit0 및 CLEANED/scoped_pass/cleanup 확인. 실제 운영 IdP/edge/egress 및 독립 Linux 적격성 별도.
- 권리 있는 원문을 보존한 경우에만 `python -m autoaxe.entrypoints.bls_cpi_archive_audit --archive-file <file> --source-url <exact archive URL> --received-at <independent receipt ISO UTC>` (backend venv). identity 확인용, 역사적 PIT/권리/승격 아님. 만기 자료는 기존 ReviewedExpiry/ProductSessionCalendar 입력과 as_of로 expiry_cross_document.audit_contract_evidence 실행, 불일치/누락 시 보완; complete도 원본·권리 인증 아님.
- [실제 실행, 수용/실패 및 필요한 운영 입력](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-auth-isolation-actual-followup.md). LIVE/Pool/운영 설정은 변경하지 않는다.

## R15 잔여 검증 준비 (2026-12-15)

- 기존 승인된 운영 read DSN이 있는 경우에 한해 backend 환경에서 `python -m autoaxe.entrypoints.phase2_source_readiness --inspect-db` 실행. registry grant/version 및 현재 nonnull head의 PIT·mapping 일치 범위만 읽으며, 값/DSN/권리 증빙 본문을 출력하지 않는다. opt-in 또는 DSN 없으면 exit2, DB 연결 없음. 결과는 inventory_only이며 권리·완료 승인 아님. typed/event ledger 및 실제 운영 검증 별도.
- 기존 보존 CN FedWatch 자료는 저장소 루트에서 `apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.fedwatch_capture_audit --capture-dir .phase0-cache`로 역사적 일치 여부만 확인한다. 재수집·재삽입·grant·live replay 없음.
- 독립 Linux six-gate 명령/증거 바인딩은 [최종 검증 명세](../development/PHASE_02_DEFERRED_FINAL_VALIDATION.md) 참고. 현 환경에서 타이밍 부하를 시작하지 않는다. [이번 실제 검증 및 미충족 조건](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-completion-evidence-pass.md).

> 최신 일정 결정(2026-12-15): 현 WSL/Docker 시계 및 시간 의존 성능·최적화는 [최종 개발 종료 전 필수 Linux 검증](../development/PHASE_02_DEFERRED_FINAL_VALIDATION.md)으로 이관(사용자 승인). 나머지 개발 진행 가능, 운영 검증 통과 또는 시간/PIT 보호 완화가 아니다. Pool NO-GO/default false 및 모든 운영 권한 gate 유지.

## 선택적 BFF Connection Pool (2026-12-14)

사용자가 도입을 승인한 목적은 Linux 실제 격리 시험에서 확인한 반복 신규 TCP/DB 연결 비용과 자원 소비 감소이다. 앞선 시험용 A/B의 물리 연결 1,514→88회(−94.19%), Snapshot p95 −21.4%, History p95 −32.4%는 유망하지만 Pool의 DB CONNECT revoke-only 결함도 확인했다. 공식 라이브러리를 통한 제한적 구현과 독립 검증은 [ADR-011](../tech-stack/bff-connection-pool.md)을 따른다. Windows 포트 설정을 수정하거나 AdGuard를 비활성화하는 기능은 아니다.

### 설정과 활성화 범위

현재 운영 기본은 direct(`AUTOAXE_BFF_POOL_ENABLED=false`)이다. `docs/examples/phase2.env.example`의 새 값은 별도 승인된 검증 환경에서만 변경하며 실제 `.env.phase2`의 DSN/비밀은 기존 승인된 경로로 유지한다. `authorized-bff.yaml` 및 `phase2-operational.yaml`은 API에만 해당 환경변수를 전달한다. `autoaxe_app_runtime`과 `autoaxe_market_read`의 각각 독립된 pool을 사용하며 writer/collector/Executor/login/logout에는 적용하지 않는다.

현재 판정은 운영 활성화 NO-GO이다. 앞선 Linux A/B에서 물리 연결 1,516→80, CONNECT-only 보호·자동 close 통과에도 p95 Snapshot +11.0%, History +30.6%로 제안한 성능 회귀 기준을 충족하지 못한 이력이 있다. 후속 monitored ABBA 진단의 성능 기준은 충족(아래), 그러나 공식 라이브러리의 안전한 기능 구현과 제한된 성능 진단/운영 활성화 검증은 구별한다. 실제 재빌드·장시간 부하·회전/장애 검증도 별도이며, 이 상태에서 운영 설정을 true로 변경하지 않는다.

2026-12-15 교차 반복 시험 `r15_linux_pool_benchmark.py --balanced`는 첫 세 arm의 기능 검증을 통과했지만 마지막 Direct의 `future availability` 오류로 전체 실패했다. 후속 상대 시계 60초 검사에서 Windows 통과, WSL/Docker 실패(+1.49% 상대 속도, 약0.502초 시각 불연속). [ADR-011 §9](../tech-stack/bff-connection-pool.md#9-교차-순서-반복-비교-및-시계-이상-재발-2026-12-15)의 진단 및 다음 조건을 적용한다. 시계가 불안정한 환경에서 성능 시험을 재실행하거나 운영 데이터의 시간 검사를 완화하지 않는다. 시간 설정 조정은 별도 승인, baseline 및 rollback이 필요하며, 독립 시계와 실제 UTC 동기화 검증 후 in-run monitor를 갖춘 재시험이 필요하다. 기존 R14 단축 승인 범위와 24시간 운영 gate는 변경하지 않는다.

2026-12-15 후속 AdGuard ON, independent NTP point-in-time 확인 및 test-only in-run guard를 적용한 `--balanced` 진단은 session37354 전체 exit0, 모든 arm 기능+시계 통과(3935 checks/max step0.046ms), 물리 연결1514/80/80/1518 및 양 비교쌍 p95 개선으로 제안 성능 기준 충족. `R15_POOL_CLOCK`와 `R15_POOL_RESULT`가 모두 정상이고 전체 host exit0 및 fixture 제거까지 확인해야 수용 가능하다. 지속 절대 UTC/실제 운영 환경/더 긴 부하/rotation 등 검증 미완료이므로 운영 설정 false 유지. [ADR-011 §10](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-monitored-balanced.md).

2026-12-15 실제 PG17 SQL cancel 및 held lease shutdown 진단 6/6 통과. Server/libpq cancel 후 rollback/reset/정상 재대여, 실제 REST503→200 및 SSE terminal resync/EOF→fresh version3 확인. Lifespan close가 대기/신규 대여를 거부하더라도 이미 빌린 DB 연결은 반환할 때까지 사용 가능하므로 운영 중 즉시 권한 차단이나 credential rotation의 충분조건으로 취급하지 않는다. 별도 admission fence/drain/terminate/새 인증 필요. 실제 backend termination/restart/TCP/rotation 및 장시간/운영 gate 미완료. [ADR-011 §11](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-active-cancel-close.md).

2026-12-15 실제 Pool PG/TCP 장애 진단 5/5 통과. 기존 app/pool의 양 역할 active backend terminate→503/new PID 및 동일 PG container SIGKILL/restart→committed ledger 보존/미완료 제거/폐기 세션 유지와 fresh REST/SSE 확인. Market Read 전용 reset/new startup drop 중 identity/direct writer 정상, 복원 후 reader 새 PID, DB0/permits8/relay0/no fallback. 단 기존 TCP 연결 유지 상태의 packet blackhole 및 HTTP disconnect cancellation/credential rotation/장시간·운영 이미지/UTC 검증은 별도이며 기본 false 유지. [ADR-011 §12](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-recovery.md).

2026-12-15 실제 BFF password rotation fixture 진단 5/5 통과. 비밀번호 변경만으로 기존 인증된 DB 세션/Pool 접근이 끊기지 않음(신규 구 password 거부에도 기존 pooled HTTP200)을 확인했다. 운영 절차는 실제 ingress admission 차단→기존 요청 drain/잔여 DB backend terminate→credential 안전 변경→구/신 login 확인→새 app/pool 및 권한/원장 검증→admission 재개이며 실패 시 차단을 유지한다. 시험에서는 의도적 password-only 대조군 후 gate503/4 old sessions terminate/old pool close/rollback, all-old·mixed startup fail-clean, new pool/fresh REST·SSE/ledger3/revoked401/DB0/permits8 검증. 실제 운영 ingress/다중 프로세스 및 secret 전달/HBA/TLS/다른 DB role 회전은 미검증이며 설정 false 유지. [ADR-011 §13](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-rotation.md).

2026-12-15 기존 연결 payload blackhole fixture에서 자체 응답 deadline 미충족 확인. 진단 exit0이지만 autonomous_deadline_passed=false: 기존 SSE6초 이상/History7초 이상 pending, acquire timeout 및 실제 PG statement timeout은 정상 작동하나 응답 전달이 유실된다. ACKing relay payload loss이며 packet-level 단절 증거는 아니다. 명시적 reset 후 복구/정리만 검증됐다. 운영에서는 acquisition/statement/TCP timeout만으로 대여된 연결의 응답을 보장한다고 판단하지 않는다. 소유된 client I/O deadline 및 hard discard/실행 중 작업 안전 정리, commit uncertainty/no retry 설계와 외부 rescue 없는 재검증 전 Pool 설정 false 유지. [ADR-011 §14](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-established-blackhole.md).

후속 Pool driver wait당6초 cap(locked psycopg3.3.9) 및 같은 thread에서 물리 discard 보완 이후 실제 Linux established-flow ACKing relay 시험 session23240 전체 exit0/자체 SSE terminal5.990s·History5036.003s/no rescue, 동일 Pool 새 PID/DB0/permits8. 실제 transaction `--lease-checks`30558 4/4 및 ordinary cancel/lifespan96764 6/6 통과. COMMIT acknowledgement 유실은 결과 불명이며 이미 커밋될 수 있으므로 동일 업무 자동 retry 금지; reset 오류도 이전 commit을 되돌리지 않는다. per-wait cap은 전체 HTTP/서버 작업/HTTP disconnect/Direct의 응답 보장이 아니다. 새로운 runtime 기준 성능 ABBA/장시간/actual native PG/운영 이미지/CI/UTC 및 다른 운영 게이트 남음, 운영 설정 false 유지. [ADR-011 §15](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-io-deadline.md).

후속 actual monitored ABBA43943 전체 exit0/all4 기능 및 상대 시계 통과이나 **성능 기준 미충족**. D/P/P/D physical1518/80/80/1420, 정순 p95 Snapshot +56.08%, History +65.21%로 실패. 역순 p95 개선은 Direct466 REST vs Pool480으로 동일 부하 비교 수용 불가. 변동의 원인을 I/O deadline으로 단정하지 않으며 기존 장애 대응을 제거하지 않는다. 다음 stage profiling/동일 realized work/원인 분석, 장시간·이미지·CI·UTC 등 남음. 운영 설정 false 유지. [ADR-011 §16](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-post-deadline-balanced.md).

후속 `--balanced-profile`98200 고정 작업량 4/4 및 시계 검사 통과, 각480 REST/72 commit/576 SSE, p95 양 비교쌍 개선과 physical94.7% 감소/VM CPU 감소 관측. 가장 느린 History의 checkout270ms 또는 guard/SQL/commit 복합 지연 확인. 별도 wait-cost30229에서 실제 양쪽6s cap 유지/real1600/synthetic16000, 큰 자체 deadline 비용 근거 없음. 이는 계측 진단이며 기존 비계측 성능 gate 실패를 면제하지 않는다. 실제 ingress/운영 검증 미완료, Guard/Reset/6s cap 유지, 다음 고정 SET LOCAL batch 안전성/성능 검증 후 판단. 운영 설정 false 유지. [ADR-011 §17](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-balanced-profile-wait-cost.md).

후속 fixed SET LOCAL batch test-only 후보 actual94956 20/20, 권한/rollback/timeout/폐기/6s batch response loss 동등 범위 검증, wait4→3 및 warm guard p50 119/295us 절감. 실제 혼합부하 개선 미확정으로 운영 반영 보류, 기존 guard/reset/6s cap 유지. 다음 동일 max4 baseline-vs-candidate 진단 후 결정; 이전 성능 gate 실패 및 운영 설정 false 유지. [ADR-011 §18](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guard-batch.md).

후속 동일 max4 `--guard-profile`44375 all4 기능·상대 시계 통과, guard 중앙값 38–53% 개선/reader queue 대기 감소에도 HTTP Snapshot p95 +13.28/+16.39%, 역순 History+11.33%로 양 pair 후보 채택 screen 실패. 후보는 test-only 보존, 기존 운영 guard/reset/6s 및 false 유지. 이전 formal 성능 gate 실패 면제 불가. [ADR-011 §19](../tech-stack/bff-connection-pool.md) · [상세 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guard-profile.md).

2026-12-14~15 후속 profile은 direct/max4/max2 세 arm 모두 통과했으나 직접 연결/동일 writer 경로의 성능 편차가 커 앞선 회귀 판정을 면제하지 않는다. max2의 Market Read 대기열 증가를 근거로 실험 기본 max4를 유지하고 실제 운영은 false 유지. 중단된 guard/reset 연결 폐기·원래 오류 보존·commit 결과 불명 시 재시도 금지 보완 후 실제 PG17/단위46 pass 및 기본 direct 전체 비통합796 pass. 기존 Windows 종료 경고와 실제 DB 취소/회전/장시간/재빌드 검증은 남아 있다. [ADR-011 §8](../tech-stack/bff-connection-pool.md).

```dotenv
# 기본값: 직접 연결 유지. true는 독립 검수 및 별도 활성화 승인 뒤에만.
AUTOAXE_BFF_POOL_ENABLED=false
AUTOAXE_BFF_POOL_MIN_SIZE=1
AUTOAXE_BFF_POOL_MAX_SIZE=4
AUTOAXE_BFF_POOL_MAX_WAITING=8
AUTOAXE_BFF_POOL_ACQUIRE_TIMEOUT=2
```

최소/최대 1–4 및 min ≤ max, 대기열 1–8, 획득 timeout >0 및 ≤2초. API 프로세스 하나의 pool 최대8개 DB 세션 외에도 다른 direct route, worker, collector, 운영 관리자/복구 자원을 확보해야 한다. env 변경은 실행 중 pool을 동적으로 바꾸는 방법이 아니므로 승인된 유지보수에서 해당 API의 admission 차단/요청 drain/새 프로세스 시작이 필요하다. startup 실패·권한 불일치·pool 고갈은 우회 없이 실패해야 한다. 헬스 endpoint HTTP200만으로 인증된 DB 경로 정상이라고 간주하지 않는다. compose 파일 검사 시 `config --quiet`만 사용하여 실제 DSN을 출력하지 않는다.

### 검증 및 장애 대응

1. 격리 PG17 및 실제 ASGI lifespan을 가진 API에서 기본 direct 및 opt-in 기능을 각각 시험한다. fixture 전용 DSN/role로만 revoke/terminate/NOLOGIN/expiry를 시험하고 운영 자격증명에는 수행하지 않는다. 실제 원장·세션·SSE 값/버전의 검증과 no-store/401/403/503, terminal `authority_unavailable`/EOF 및 fresh REST recovery를 확인한다. 절대 실제 운영 DB에서 disposable bootstrap을 실행하지 않는다.
2. PoolTimeout/대기열 포화, startup/close, 역할/DSN 불일치, SQL/네트워크 오류를 구분하되 DSN·secret·session 원문·raw SQL을 로그에 남기지 않는다. 권한 회수/DB authority 부재 시 protected data는 503 또는 기존 계약의 401/403으로 차단하고 기존 stream은 종료한다. 단순 Pool 재시도/직접 연결 fallback으로 우회하지 않는다. 운영 상태와 원인 해결을 확인한 후 새 정상 요청을 허용한다.
3. Connection Pool은 기존 연결의 DB CONNECT/LOGIN을 재검사하지만 신규 password/HBA/TLS 인증을 대신하지 못한다. 자격증명/접근 정책을 회전하기 전 새 API admission을 차단하고 stream/request를 drain하거나 종료한다. 별도 승인된 DB 관리자 경계에서 해당 역할의 기존 backend session을 확인·종료하고 새 credential/HBA/TLS 및 역할 권한을 적용한 뒤 새 API process/pool을 시작한다. 실제 새 연결, 권한 재검사, stale 연결 부재, 401/403/503/정상 복구와 session count를 확인한 후 트래픽을 재개한다. 이 절차나 즉시 철회 요구를 충족할 수 없으면 direct를 사용한다. 이미 수행 중인 요청의 순간적 취소는 SQL guard만으로 보장되지 않는다.
4. 실제 배포 활성화 전 정식 라이브러리 포함 Linux 반복 부하/장애/장시간 시험, lock/image 보안 검수 및 운영 회전/복원 검증을 마친다. 사용자의 운영 활성화 승인을 별도로 받는다. 본 구현이 Phase 2 전체 종료, provider/EC2/LIVE 또는 거래 권한을 뜻하지 않는다.

### 롤백

운영 적용 이후 이상이 발견되는 경우 신규 API 요청을 차단하고 기존 stream 및 작업을 drain한다. 승인된 운영 절차로 `AUTOAXE_BFF_POOL_ENABLED=false`를 설정한 새 API 프로세스를 시작하기 전에 기존 pool 종료/DB session 반환을 확인한다. 정상 인증·조회·SSE 재접속을 확인한 뒤 트래픽을 재개한다. 기존 direct 경로는 기본 설정에서 그대로 보존되며 schema migration/원장 변경은 필요 없다. DB role/권한 오류 시 자동 direct fallback은 금지다. 보안 정책 또는 운영 권한 검사가 불가능하면 양 경로 모두 fail-closed 상태를 유지한다.

### R15-D Windows 필터 비교 후속 (2026-12-12)

사용자가 AdGuard를 비활성화했다고 보고한 시험 조건에서 동일 Windows 실제 DRAM/Toss loopback 시험을 6쌍(12회) 모두 통과했다. 기존 활성 필터 상태의 연결 재설정 및 HTML 변형 이력은 보존한다. 이는 해당 시험 조건에서의 호환성 검증이며 보호 기능을 상시 비활성화할 운영 요구사항이 아니다. 시험 종료 후 보호 기능 복원을 권장하며 실제 운영 필터 호환성 및 공급원/EC2 검증은 별도다. TLS/파서 제한을 완화하지 않는다.

### R15-D 회귀 시험 후속 (2026-12-12)

최신 NQ 포함 Windows 비통합 738개는 `pytest apps/backend/tests -m "not integration" -vv --tb=short -o faulthandler_timeout=25 --durations=10`로 통과했다. 시험 프로세스의 PGCONNECT_TIMEOUT=5는 진단용이며 운영 설정이 아니다. 이전 정체 원인은 미확정이다. DRAM/Toss 실제 loopback 시험은 `AUTOAXE_TEST_LOOPBACK_HTTP=1` 및 시험 프로세스 PATH의 OpenSSL, 변형 없는 로컬 HTTP/TLS가 필요하다. Windows에서 curl56 및 HTML 무결성 오류가 간헐적으로 재현되었다. 운영 필터/CA/보안 정책을 임의 변경하지 않는다. 독립적으로 검수된 Windows 환경 또는 명시적으로 승인된 제한적 loopback 비교가 필요하며, Windows host의 Linux 컨테이너 개발 검증은 native Windows 수집 검증과 별개다. EC2 실제 운영 검증 역시 별도다.

## R15-D NQ 지연 비교 및 loopback 환경 (2026-12-12)

Migration0075는 독립 미승인 yfinance_nq를 추가한다. 별도 해당 소스의 승인 및 정확한 Chart HTTP 계약(기존 digest-pinned manifest, 실제 NQ 요청 권한 근거)이 있어야 `python -m autoaxe.entrypoints.market_poll_cli --scope yahoo-nq --execute-approved` (선택적 --daemon)를 실행할 수 있다. 기본 운영 활성화는 없다. 300초 수집 주기/TTL, 1분봉 USD/index_point, 미확정 UNKNOWN/STALE/NO_DATA, 계약월·롤 미확인, Owner 전용·비거래·재배포 금지. MEXC 또는 QQQ 가격 대체가 아니다. Windows/Linux/EC2 동일 계약; 실제 EC2와 공급원 접근 미검증.

실제 전송 loopback 시험은 unmodified HTTP/TLS 환경과 OpenSSL이 필요하다. Windows에서 기존 Git OpenSSL을 시험 프로세스 PATH에 제공했으나 DRAM curl56 reset 발생; Toss 수신 HTML에 AdGuard 스크립트 삽입 확인. 보안 설정을 끄거나 파서를 우회하지 않는다. 네트워크 차단 Linux 격리 컨테이너의 실제 loopback 2시험은 통과. Windows 직접 실행 환경은 별도 검증한다.

## R15-C 전체 지표 조회 및 국채 품질 (2026-12-12)

- 전체 지표 탐색에서 경제 발표/정책금리, 기업 가이던스, 미국 계약·위칭, Binance Options, SEIBro는 전용 인증 패널로 이동한다. 단일 수치로 표현하지 않으며, NQ 지연 비교는 수집 미구현 참고용 등록이다. 104개 논리 지표의 표시가 104개 공급원 활성화를 뜻하지 않는다.
- Yahoo 국채 3M/5Y/10Y/30Y는 기존 900s poll/300s TTL을 유지한다. 1분봉 시작 라벨은 verified quote time이 아니므로 TTL 이내 UNKNOWN, 이후 STALE, 결측 NO_DATA로 표시한다. 공식 미 재무부 일별 par yield 및 Toss 2Y 경로와 구분한다. 기존 ledger는 변경하지 않는다. 실제 Yahoo HTTP 계약 승인 없이 수집하지 않는다.
- 정규장 주가의 Owner-only 및 현재 permission version 제한은 history/snapshot 모두 적용한다. 이전 권한 버전의 주가가 다시 승인된 것처럼 표시되지 않는다. 권한 회전 이후 새로 검증된 값이 없으면 no_data; 거래용 가격 또는 실제 공급원 수집을 보장하지 않는다.
- Windows native/폐기형 PG17/HTTPS Chromium과 Linux read-only domain smoke 검증이며 실제 EC2/운영 egress 및 all-populated browser/SSE는 별도다. [R15-C](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-C.md).

## 기업 IR·거래소별 만기 근거 (R15-B, 2026-12-12)

> 2026-12-15 후속: 아래의 자동 신규 URL 발견 미구현 기록은 당시 상태이다. 네 공급원의 고정 index 기반 자동 탐색 및 격리 합성 검증이 추가되었다. 실제 source/egress/권리·원문 공개/발효 검수는 여전히 별도이다. 아래 통합 자동 탐색 절차를 우선한다.

Migration0073/0074는 별도 미승인·비활성 nvda_ir, cboe_expiry, binance_options 출처를 추가한다. 기존 SEC/OCC/Cboe VIX/Binance spot/futures 승인으로 대체하지 않는다. 실제 운영 migration, 공급원 이용권한, egress 및 운영자 독립 검수는 별도 승인·검증 후에만 실행한다. Windows venv와 Linux/EC2 backend 환경에서 동일 CLI를 사용하며 관리자 DSN을 수집 서비스에 전달하지 않는다.

- NVIDIA: `python -m autoaxe.entrypoints.document_fetch_cli --execute-approved capture-ir <공식_실적발표_URL>` 또는 `python -m autoaxe.entrypoints.document_scheduler_cli --execute-approved --sources nvda_ir --ir-plan <검수한_JSON_URL_배열> --daemon`. 계획 최대64KiB/32개 공식 URL, 6h durable reservation, 시작 시 읽기 및 명시적 변경·재시작. 신규 URL/수정 자동 발견은 미구현. 독립 관리자는 inbox를 확인하고 `document_review_cli prepare-ir <capture_id> <검수값_JSON> [--issued-at <확인된_UTC>]`, inspect/approve/promote 절차를 수행한다. 원문 공개시각 미확인은 null, SEC accession/접수시각을 만들어 넣지 않는다.
- Cboe: 기존 `expiry_cli --permission-version <현재버전> submit/review/submit-calendar/review-calendar`의 독립 Cboe 근거를 이용한다. 실제 계약·상품군·거래소·세션을 검수한 데이터만 허용하며 하나의 거래소 자료로 미국 전체 옵션 부재(NO)를 단정하지 않는다. 실제 거래일 캘린더 부재 시 trading DTE는 null, 충돌 근거는 미확정이다. 상품 명세만으로 특정 날짜의 실제 계약 존재를 단정하지 않는다.
- Binance Options: `python -m autoaxe.entrypoints.binance_options_cli --execute-approved`는 명시적 1회 수집으로 public exchangeInfo만 요청한다. 별도 승인 및 6h source slot, 4MB/10000 계약 상한, no proxy/redirect, 원본/정규화 hash, PIT, 418 및 비정상 장기 Retry-After 차단을 유지한다. 강제 해제/우회 금지. Owner API /api/v1/dashboard/binance-options-expirations 및 독립 패널(페이지당 최대50건, underlying filter, 서버 기준시각·스냅샷 ID·content hash 고정 페이지 이동, 최신 조회로 초기화)은 스냅샷에 기록된 nominal UTC expiry만 표시한다. 실시간 거래 여부, 마지막 거래일·결제일 또는 미국 witching 근거가 아니다.

이번 검증은 합성 HTTP/검수값 및 폐기형 실제 PG17, Windows 및 Linux domain smoke에 한정한다. 실제 공급원 요청/권한, 전체 거래소·상품 계약과 SSF 및 운영 EC2는 검증하지 않았다. [R15-B 상세](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-B.md).

## 중앙은행 결정문 승인형 직접 수집·검수 (R15-A, 2026-12-12)

`0072_policy_decision_sources` 이후 Fed/BoE/ECB는 기존 BOJ/SEC의 문서 inbox, source leader, durable reservation, permission version, independent review 및 PIT 저장 구조를 사용한다. 기존 일별 FRED/BoE/ECB 관측값과 별도 이벤트이다. 실제 운영 DB migration·소스 승인·egress는 운영자가 별도 검증하며 이번 작업에서 실행하지 않았다. 명시적으로 검수된 공식 URL만 사용하고 proxy/redirect 비허용, 4MB 원본·1MB 렌더링·기존 전송 deadline을 유지한다. 결정일은 URL 날짜 및 독립 원문 확인으로 검증하되 BoE 월별 URL은 일자를 입증하지 못한다. Fed 발표문과 별도 implementation note, BoE 회의 종료일과 공개일, ECB 기존 금리 유지와 신규 발효일을 혼동하지 않는다. 원문 미확인 공개·발효시점은 null로 둔다. HTML 텍스트 후보는 자동 금리 파싱/승격을 하지 않고 `review_required`로 저장한다.

네트워크 접근과 운영 DB 권한이 별도로 승인되고 migration이 완료된 경우에만, 운영자 환경에서 `python -m autoaxe.entrypoints.document_fetch_cli --execute-approved capture-policy fed <공식_결정문_URL> --decision-date YYYY-MM-DD`를 사용한다. `boe`/`ecb`도 동일하다. 명시 수집은 정정된 원본 재수집에도 사용 가능하며 동일 원본/권한 버전은 inbox 중복 저장되지 않는다. 신규 결정문 source별 최소 21600초 예약은 기존 6h 공식 금리 수집과 동일한 보수적 진단/운영 기본값으로 선정했으며, 기존 BOJ 3600초·SEC 900초를 변경하지 않는다. 실제 공급원 제한이 더 엄격하면 그 제한을 우선 적용한다.

선택적인 반복 수집은 운영자가 이미 공개되었음을 확인한 공식 URL과 실제 결정일만 넣은 64KiB 이하 JSON 배열(소스별 최대32개)을 읽기 전용으로 제공한다. 각 원소는 `source`, `decision_date`, `url` 세 키만 허용하며, 동일 날짜/URL 중복은 거부한다. `python -m autoaxe.entrypoints.document_scheduler_cli --execute-approved --sources fed boe ecb --policy-plan <읽기전용_JSON> --daemon`은 각 source의 영속 예약마다 최신 미수집 1건만 처리하고, 현재 permission의 동일 날짜/URL을 다시 요청하지 않는다. 미래 날짜는 건너뛰며 새 URL 자동 발견·문서 수정 자동 탐지는 미구현이다. 목록은 실행 시작 시 읽으며 갱신은 별도 검수 및 재시작으로 수행한다. Windows native에서는 해당 Python venv, Linux/EC2는 해당 venv 또는 기존 approved `official-documents` container에서 동일 CLI를 사용한다. 컨테이너는 계획 파일만 read-only bind하고 관리자 DSN/운영 비밀을 추가로 주입하지 않는다. 기존 Compose 기본값 `--help` 유지, 자동 활성화 금지.

독립 관리자(기존 `AUTOAXE_DOCUMENT_REVIEW_ADMIN_DSN`, collector에 제공 금지)는 `document_review_cli inbox-list`, `inbox-export <capture_id> --text`로 원본 렌더링/메타데이터를 확인하고, 실제 원본 및 정정 여부를 별도로 검수한다. `python -m autoaxe.entrypoints.document_review_cli prepare-policy <capture_id> --low <검수값> --high <검수값> [--issued-at <UTC ISO timestamp>] [--effective-date YYYY-MM-DD]`로 후보 JSON을 생성한다. BoE/ECB는 low=high, Fed는 범위 양쪽을 명시한다. 생성은 승인 아님; 기존 `inspect`로 후보 hash, `approve`로 reviewer/evidence/hash의 독립 승인, runtime `promote <review_id>`로 별도 게시한다. 동일/잘못된 capture, 현재 권한 변경, 검수 미완료, 변조된 후보는 차단한다. 실제 원문 확인 없이 예시 값 또는 수집시각을 결정·공개·발효값으로 입력하지 않는다. API에는 기존 `rate_date_role`, `policy_review_id`, `policy_document_sha256` 등 필드를 재사용한다.

이번 R15-A 당시 검증은 합성 HTTP→실제 폐기 PG17→독립 review→Owner API/PIT까지였다. 아래 후속 자동 탐색 증거를 함께 읽되 실제 중앙은행 문서 수집·독립 검수와 EC2 운영 실측은 별도이며 FRED/SEC 등 기존 dummy-first 예외와 R14 단축 수용을 유지한다.

### 공식 정책/IR 통합 자동 탐색 (2026-12-15)

실제 해당 source의 무료 fetch/storage 권한, 현행 index/media/layout, HTTPS egress 및 운영 DB가 독립 승인된 경우에만 다음 **예시**를 실행한다. 현재 개발 작업에서 운영 명령을 실행하거나 source grant를 추가하지 않았다.

```sh
python -m autoaxe.entrypoints.document_scheduler_cli --execute-approved --sources fed boe ecb nvda_ir --discover fed boe ecb nvda_ir
```

반복 실행은 별도 운영 승인 후 `--daemon`을 추가한다. --discover는 --sources의 부분집합이어야 한다. 선택되지 않은 fed/boe/ecb는 기존 검수 plan이 필요하고 plan의 source 집합이 정확히 일치해야 한다. nvda_ir는 --discover 또는 --ir-plan 중 하나. BOJ/SEC는 기존 경로와 cadence를 유지하며 --discover 인자는 사용하지 않는다. CLI에서 임의 index URL을 받지 않고, Compose 기본 --help와 기존 운영 profile의 BOJ 명령은 바꾸지 않는다.

| source | 정확한 공식 index | 후보 범위 |
|---|---|---|
| fed | https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm | 기존 monetaryYYYYMMDDa.htm 결정 성명 |
| boe | https://www.bankofengland.co.uk/rss/news | RSS 월별 MPC 제목·canonical URL, 한 번의 본문 요청으로 명시적 회의 종료일 확인(공개일과 분리) |
| ecb | https://www.ecb.europa.eu/rss/press.html | RSS 2.0의 Monetary policy decisions와 기존 ecb.mp 날짜/해시/영문 HTML |
| nvda_ir | https://nvidianews.nvidia.com/cats/press_release.xml | RSS 2.0의 NVIDIA 분기 실적 제목 및 정확히 일치하는 canonical URL |

각 source의 기존 6시간 영속 예약/leader/permit/circuit 안에서 최대 index 1회와 문서 1회만 요청한다. 프록시/리디렉션 금지, 기존 전송 크기/시간/media 제약 유지; RSS는 UTF-8 XML만 파싱하고 DTD/ENTITY 금지. 정확한 문서 URL 및 제목/날짜/본문 문맥의 보수적 검사를 통과한 원문만 review_required inbox에 저장한다. 목록의 제목·날짜는 실제 공개·발효·회계 전망 기간이나 금융 수치를 입증하지 않는다. 기존 독립 관리자 prepare/inspect/approve/promote와 current grant/PIT/해시를 유지하고 수집기는 승인된 금융값을 직접 게시하지 않는다.

기본 자동 탐색은 동일 current grant의 기존 결정일/URL 또는 issuer URL key를 재수집하지 않는다. 같은 결정일에 다른 URL 또는 같은 URL에 다른 결정일이 나오면 자동 탐색을 거부한다. 새 grant에서 재확인하며 기존 grant를 재사용하지 않는다. 선택적으로 migration0076 적용 후 `--discover ... --recheck-revisions`를 함께 지정하면 신규 후보가 없을 때 현재 목록의 기존 URL을 slot당 하나씩 순환 재확인한다. 동일 raw hash(역사 hash 포함)는 중복, 새로운 hash는 immutable review_required capture. 검수 전 공개 값은 유지하고 정정 확인·승격은 기존 독립 절차로 수행한다. 실패 시 cursor 전진 및 capture 없음, 동일 slot 우회 없음. 목록에서 사라진 URL/신규 지속/실패로 인한 재확인 지연, 동일 hash 재게시 시각의 별도 표현 미지원, 동적 HTML hash 차이의 잡음 가능성을 고려하여 기존 명시 capture-policy/capture-ir 및 독립 검수를 유지한다.

2026-12-15 공개 endpoint 읽기 전용 감사: Fed index48 후보/본문의 긴 navigation 수정 후 identity 통과; ECB RSS15 항목 중 정책0개, 정상 빈 후보와 malformed 구분; NVIDIA RSS20 항목/실적1개와 해당 body identity 통과. BoE 기존 목록 HTTP302 오류 경로, 별도 공식 list HTTP200이나 정적 canonical 결정문 링크0개, 실제 자동 탐색 BLOCKED. BoE 회의 종료일과 공개일은 별개이며 날짜가 불충분하면 중단. 별도 링크/동적 source 계약 및 실제 날짜 근거 검증 전 endpoint 변경·리디렉션 추적 금지. 빈 ECB/IR 목록은 실제 결정/공시 부재 증명 아님. 공개 응답 검증은 자동 수집·원문 저장/재배포·자동매매 권리나 운영 egress 검증이 아니다. [상세 및 공급원별 조건](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-audit-revisions.md).

같은 날 후속: BoE 공식 `/rss` 목록에서 News RSS를 확인했고 실제 RSS50개 중 월별 결정문2개 및 11월 canonical 본문을 별도 검증했다. 본문 회의 종료일 11/4, 공개일 11/5로 다르므로 자동 탐색에서 pubDate나 월별 URL로 결정일을 만들지 않는다. 위 표의 새 RSS는 기존 오류 경로의 redirect를 따라간 것이 아니라 공식 링크/본문을 독립 확인한 뒤 변경한 고정 index이다. 기존 명시 plan/one-shot, 현재 grant·독립 검수·PIT·6h 예약 및 index≤1/body≤1 유지. 알려진 URL은 기본 scan에서 body 없이 skip, --recheck-revisions에서만 기존 key의 body date/hash를 확인하고 충돌은 중단한다. 정상 unrelated-only feed의 빈 결과는 실제 공시 부재 증거가 아니다. ECB 10/29 실제 본문은 undated navigation 중복 제목 때문에 최초 실패했으나 날짜 적격 제목 단일성 보완 후 실제 표본 재검증 통과했다. 자동 금융값 승격·실제 공개/발효시각 추정·운영 수집 승인은 없음. [후속 기록](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-official-policy-followup.md).

--discover가 포함된 one-shot은 하나라도 처리 불가/미도래이면 다른 source를 계속 검사한 후 exit1, 모두 검사 성공 시 exit0(새 문서 없음 포함). daemon은 기존 주기로 계속 확인하며 미도래/오류에 따른 durable slot/circuit을 우회하지 않는다. 기존 explicit-only CLI 종료 동작은 유지. [기술 계약](../tech-stack/contracts.md) 및 [후속 검증](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-document-discovery.md) 참조.

**FedWatch 직접 수집은 중국어 공식 포털 `https://www.cmegroup.cn/fed-watch/` 전용**이다. 한국어 포털 옵션과 자동 전환은 제거됐으며 운영 DOM 계약/egress 검증은 중국어 URL과 현재 허가된 QuikStrike iframe만 수용한다. 기존 `AUTOAXE_FEDWATCH_EGRESS_VERIFIED`와 `AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED` 두 검증 플래그는 안전을 위해 모두 유지하며, 운영 검증 없이 단순 활성화하지 않는다. 별도 `fedwatch-archive` 대체 소스는 유지한다.

### CME FedWatch 기존 실수집 8회의를 운영형 브로커로 반입 (2026-12-08)

**현재 결과:** 2026-12-08 00:57 KST 직접 CN 수집한 Git 무시 JSON 8회의·48개 결과를 변경하지 않고, **폐기형 PG17에서 기존 mTLS 브로커→quarantine→독립 review→promotion→원장→Owner API까지 통과**. 운영 DB 연결 설정/운영 권한은 현재 호스트에 없으므로 **운영 DB에는 아직 미저장**. 운영 성공으로 오인하지 않는다. [세부 결과](../../.ai-context/phases/phase-02/2026-12-08-fedwatch-real-capture-db-integration.md).

```powershell
# 로컬에서 SHA256·8회의·24시간 유효성 검증만 (외부 네트워크 / DB 접근 없음)
apps/scraper/.venv/Scripts/python.exe -m autoaxe_scraper.fedwatch_import --preflight --capture-dir .phase0-cache

# SHA 고정된 실제 수집물 → 폐기 PostgreSQL17, 브로커 mTLS·독립 검수·Owner 조회
$env:AUTOAXE_TEST_FEDWATCH_CAPTURE_IMPORT='1'
try {
    apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_fedwatch_real_capture_disposable.py -q -m integration -s
} finally {
    Remove-Item Env:AUTOAXE_TEST_FEDWATCH_CAPTURE_IMPORT -ErrorAction SilentlyContinue
}
```

**운영 반영 시 안전한 순서:** 먼저 운영 인프라의 승인된 `.env.phase2`, 별도 restricted egress, 인증서·mTLS, 실제 source fetch/storage 허가 및 FedWatch adapter grant를 독립적으로 검증한다. `python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive preflight`와 `fedwatch-status`를 통과해야 한다. **이미 채취한 동일 스냅샷**을 다시 CME에 요청하지 않고 반입하려면, 그 스냅샷을 인증된 worker의 읽기 전용 경로에 제공하고 아래의 단발 프로그램을 worker 사설 네트워크·mTLS 자격 범위에서 실행한다. 이 프로그램은 기존에 **정상 예약된 FedWatch scheduled job 하나만** claim/heartbeat하고, 복사·변형 없는 SHA 고정 후보를 `quarantined`로 보낸다. 예약·provider 허가·mTLS·기준 날짜가 하나라도 미충족이면 중단한다. 이 반입도 보수적으로 FedWatch 24h 시작 예산 1회를 소모하므로 중복 수집 워커와 겹치지 않게 운영한다.

```powershell
# 실제 운영 인프라/독립 권한이 준비되고 비밀키가 worker 보안 경계 안에 있을 때만
python -m autoaxe_scraper.fedwatch_import --execute --capture-dir <읽기전용_수집파일_디렉터리> --confirm-capture-sha256 239897b68c62d121b453dec0ff1358e9172c6629fc725f94710f4e63f2d2d85a
```

출력된 `staged_job_id`는 **관측값이 아님**. 별도 권한을 가진 reviewer가 원본 audit, 8회의/48행, 원본 수집시각과 결과 hash를 독립 확인하고 `ops.scrape_reviews`에 적법한 `checked` 결정을 기록해야 하며, 그 후에만 운영 `python -m autoaxe.entrypoints.scrape_scheduler_cli promote <staged_job_id>`를 사용한다. `fedwatch-status`의 `latest_checked_receipt.integrity_verified=true`, 시장 관측 1건 및 Owner 읽기 전용 API가 확인돼야 완료로 판정한다. 불완전/기간 만료/미승인 결과는 승격하지 않는다. **`received_at`은 재반입 시각이며 원본 스크래핑 완료시각은 별도 audit에 남는다**. 일반 신규 운영 수집은 별도의 기존 `fedwatch-worker` 경로를 계속 사용한다. 사용자 목적은 개인·교육·비영리; 거래·재배포 금지.

2026-11-28 Session 28. 운영 배포 구성과 격리 검증은 실제 서비스 활성화와 다르다. Phase 2는 읽기 전용 지표 조회 단계로 LIVE 주문 및 외부 MCP는 비활성이다. BEA, Census, FRED, SEC는 사용자 요청에 따라 테스트에서만 합성 응답을 사용하고 운영 수집 대상에서 제외한다.

### Yahoo NVDA/QLD 일회용 WS→DB 시험 (2026-12-07 추가)

로컬 정규장에서 Yahoo streamer protobuf 직접 수신, 수정된 `EquitySampler`와 `run_volume`을 통한 **폐기형 PostgreSQL 17** 원장 적재까지 검증. 실원본 저장은 시험용 컨테이너 수명 동안만 보존되며, 아래의 *합성 임시 DB grant*는 Yahoo 자체 사용권의 근거 또는 운영 source approval이 아니다. `.env.phase2`, 운영 DB, 영구 스케줄러, 주문/브로커 설정 변경 없음. [상세 실측 결과](../../.ai-context/phases/phase-02/2026-12-07-yahoo-ws-live.md).

```powershell
# 기본 모의 WS → 실제 폐기 PG17, 외부 Yahoo 호출 없음
apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_yahoo_equity_disposable_db.py -q -m integration -s --tb=short

# 별도 명시적 실제 WS 시험 승인과 이용 조건·정규장·원본 시각 점검 후에만
$env:AUTOAXE_TEST_YAHOO_WS_LIVE = '1'
try {
  apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_yahoo_equity_disposable_db.py -q -m integration -s --tb=short
} finally {
  Remove-Item Env:AUTOAXE_TEST_YAHOO_WS_LIVE -ErrorAction SilentlyContinue
}
```

해당 검증은 실제 운영 Owner API, VIX/원유 보조 시세, Yahoo 상시 접속·접근 허가, SIP 지연이나 DB 장기 보존을 확인하지 않는다. 테스트 종료 시 Docker 서비스/이미지(실행·중지 및 다른 프로젝트 포함)를 조사하고 필요한 자원은 보존한다.

### Yahoo VIX·원유 독립 WebSocket 진단 (2026-12-07)

명시적으로 허용된 개발 단발 시험에서만 실행한다. 이 스크립트는 **WebSocket 연결·원본 timestamp의 시차·실제 프레임 수를 기록**할 뿐, 데이터베이스에 시세를 저장하지 않으며 자동 재시도·HTTP fallback·거래를 수행하지 않는다. 허용 종목 및 최대 60초 상한이 있다.

```powershell
apps/backend/.venv/Scripts/python.exe scripts/phase2_yahoo_ws_probe.py --allow-live-yahoo --symbols '^VIX' 'CL=F' 'BZ=F' 'NVDA' --seconds 55
```

2026-12-07 정규장 결과: VIX 4프레임/약 901~902초 지연(공식 Yahoo Cboe Indices 15분 지연에 일치), 원유 두 종목 각각 독립 구독에서도 0프레임, NVDA 대조군 95프레임. 따라서 VIX 10초 TTL을 만족했다고 보고하거나 WTI/Brent Yahoo WS 가격이 수집됐다고 표시하지 않는다. [증거와 설정 제한](../../.ai-context/phases/phase-02/2026-12-07-yahoo-vix-oil-ws-probe.md).

## 구성 및 준비


1. `docs/examples/phase2.env.example`을 루트 `.env.phase2`에 복사한다. 실제 비밀번호/키/DSN/인증서는 Git에 저장하지 않는다. 세부 발급 절차는 [PROVIDER_SETUP](PROVIDER_SETUP.md) 참조.
2. `AUTOAXE_APP_RUNTIME_DSN`은 `autoaxe_app_runtime`, `AUTOAXE_MARKET_READ_DSN`은 `autoaxe_market_read`, 수집용 DSN은 `autoaxe_market_runtime` 권한의 기존 DB로 설정한다. 사전 provision된 owner의 issuer|subject와 `indicators:read` scope가 필요하다.
3. 정확한 HTTPS issuer, public origin, client ID/redirect URI(`.../api/v1/auth/callback`), 필요 시 client secret, 32-byte base64url session key를 설정한다. 키는 `python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"`로 로컬 생성 가능하다. 실제 OIDC 로그인/HTTPS 인증서 검증은 별도 수행한다.
4. app/market은 internal network로, identity/edge 및 provider egress는 서로 구별된 네트워크로 구성한다. Docker 네트워크 이름이나 internal 속성만으로 목적지 allowlist가 보장되지 않으므로 실제 호스트 방화벽, TLS/DNS/redirect 및 격리 테스트를 수행해야 한다. 외부 공개 port 또는 Docker socket을 worker에 추가하지 않는다. broker와 worker의 mTLS 파일 및 지문, Yahoo/DRAM reviewed manifest와 SHA-256, VIX 근거 등 해당 profile에 필요한 실제 증빙은 독립 검수 후 준비한다.

## 실행

루트에서 실행한다. `config`는 비밀이 포함된 확장 Compose를 출력하지 않고 구조만 확인한다. `up`은 기존 인프라의 실제 존재, runtime 설정 및 읽기 전용 DB/owner preflight를 요구한다. 프로필은 네트워크 및 운영 설정 검토 후 필요한 것만 명시한다.

```powershell
Copy-Item docs/examples/phase2.env.example .env.phase2
python scripts/phase2_ops.py config
# 브라우저 수집기를 사용할 호스트에서 실행 (실제 공급자 접속 없음)
python scripts/phase2_ops.py browser-check
# 실제 설정이 완료된 경우에만
python scripts/phase2_ops.py up --confirm-existing-infra
python scripts/phase2_ops.py --profile official --profile pizzint config
python scripts/phase2_ops.py --profile official --profile pizzint up --confirm-existing-infra --confirm-egress
python scripts/phase2_ops.py --profile official --profile pizzint ps
python scripts/phase2_ops.py --profile official --profile pizzint logs
python scripts/phase2_ops.py --profile official --profile pizzint down
```

`--profile`은 반복 가능. 운영 중인 모든 profile을 포함해 상태 조회/종료한다. `down -v`는 운영에서 사용하지 않는다. `up` 성공과 collector의 데이터 수신 성공은 다르다. 권한 미확인/수집 실패/TTL 초과는 정상 데이터로 치환하지 않는다.


| 프로필 | 역할 |
|---|---|
| 기본 | API/BFF + Web, 기존 DB와 연결 |
| official | BLS/Fed 일정, ECB/BoE/BOJ 및 BOJ 문서; BEA/Census/FRED/SEC 제외 |
| mexc / binance-qqq | MEXC REST/WS, Binance QQQ REST |
| ratios / yahoo-treasury / treasury-fallback | 기존 5분 ratio, Yahoo 900초 국채 4종, 미 재무부 2Y 일별 원본 조회 및 source 선택 |
| treasury-official | 미 재무부 3M/2Y/5Y/10Y/30Y 공식 일별 par yield, 3,600초 확인 주기; 5종은 같은 월별 XML 응답 공유, 2Y source 선택 포함. 기존 2Y 전용 treasury-fallback과 중복 기동 불필요 |
| binance-spot / binance-metals / oil | BTC 현물, 금·은·구리, WTI/Brent 전용 스트림 + Yahoo 보조 History |
| vix / equity-volume / equity-daily | VIX WS + History Chart 휴장 fallback, 10초 TTL, 주식 거래량, OHLCV/지표 |
| pizzint | DOUGHCON 전용 기존 300초 수집 |
| cnn / dram / toss | 격리 worker, private mTLS broker, 영속 scheduler |
| fedwatch | 직접 수집과 조건부 GitHub CSV 대체 수집을 함께 실행 |
| fedwatch-archive | 대체 수집만 독립 실행, 최소 1시간 간격 |

VIX `vix`: [하이브리드 검증 보고서](../indicator-collection/VIX_HYBRID_20261206.md). 0066 마이그레이션으로 History 전용 시계열을 등록한다. Cboe 2026/2027 캘린더와 America/New_York 기준 휴장/개장 제어, 60초 무수신, REST 최소 300초, 휴장 종가 캐시 및 원본 시각 보존. 독립 Quote Summary는 401 재현으로 제외. `AUTOAXE_VIX_EVIDENCE`와 동일한 검수 근거의 chart-only manifest 및 SHA-256 (`AUTOAXE_VIX_HTTP_CONTRACT`, `AUTOAXE_VIX_HTTP_CONTRACT_SHA256`)이 필요하다. [비활성 예제](../examples/vix-history.contract.example.json). 실제 주말 REST→DB→인증 API와 재시작 검증 완료, 장중 WS 가격 수신 및 실제 운영 권한/EC2 네트워크 미검증. 두 경로는 자동거래 금지.





운영 환경이 준비되면 다음 순서로 상태와 실제 수집을 분리 검증한다. `fedwatch` profile에는 `fedwatch-archive` 서비스가 포함된다. 대체 수집은 직접 수집 실패/사용 불가 시에만 예약되며 `data/fedwatch_history.csv`를 우선 사용한다. 두 출처 모두 기존 DB 검수·승격 절차를 따르므로 수집 성공만으로 대시보드에 새 값이 게시되지는 않는다. 모든 명령은 기존 운영 DB만 대상으로 하며 예제 값으로 실행하지 않는다.

```powershell
python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive preflight
python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive fedwatch-status --confirm-existing-infra
# 제한 egress 및 운영 환경 점검 후 실행
python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive up --confirm-existing-infra --confirm-egress
python scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive fedwatch-status --confirm-existing-infra
```


SEIBro는 기존 신뢰 호스트의 backend 환경에서 별도 실행한다. Docker socket을 컨테이너에 노출하지 않는 설계이다. 전용 이미지 빌드/네트워크/승인 후 `python -m autoaxe.entrypoints.seibro_review_cli run-daily --execute-approved --egress-verified` (backend venv, `AUTOAXE_MARKET_RUNTIME_DSN`, `AUTOAXE_SEIBRO_RESTRICTED_EGRESS_NETWORK` 및 기존 이미지/Compose 설정 필요). 운영 예약·15 scope 원자적 승격을 유지한다. 기존 [Compose 안내](../../infra/compose/README.md) 및 SEIBro 문서를 참조한다. BTC 현물은 최근 1,000개 raw trade ID 복구 우선, 범위 부족 시 `api.binance.com/api/v3/historicalTrades` 최대 10페이지/10,000 ID. 전송 장애 재접속 최대 3회. 공급자 HTTP 오류 뒤에는 호스트 전환하지 않으며 복구 실패 시 중단한다. aggTrades 대체 없음. 금속 복구는 기존 10 페이지/10,000 ID 제한. 무제한 재접속하지 않는다. [Spot Linux 실시간 적재·재기동 검증](../indicator-collection/BINANCE_SPOT_LIVE_DB_20261205.md).

EC2 Spot 운영: 호스트 chrony/NTP 동기화, 3개 Binance 공개 호스트의 443 egress, private DB/TLS 및 runtime role, 30초 종료 유예와 체크포인트/health/TTL 감시를 확인한다. `restart: "no"`는 복구 불가·공급자 거부 상태의 무한 재기동을 막기 위해 유지한다. 운영 인스턴스와 DB의 실제 검증은 별도 수행한다.

금·은·구리 `binance-metals`: 전송 장애 최대 3회 재연결, 정확한 aggregate ID 10페이지/10,000개 복구, HTTP 오류·미복구 gap은 중단. Linux 종료 유예 30초, `restart: "no"` 유지. EC2에서는 호스트 시간 동기화 및 `fstream.binance.com`/`fapi.binance.com` 443 egress, 계약별 체크포인트 및 health/TTL을 감시한다. [실제 Linux DB/재기동 검증](../indicator-collection/BINANCE_METALS_LIVE_DB_20261205.md).

Binance `ratios`: BTC 및 금·은·구리·WTI·Brent 영구선물의 4종 공개 REST 통계, 총 24개 시계열. 300초 cadence, 600초 TTL, `fapi.binance.com:443` egress. 공식 동일 통계 WS는 확인되지 않았다. 실제 Linux/PG17 48개 관측값과 인증 API 검증 성공; Taker 6종은 실제 원본 지연으로 stale 판정되어 기존 TTL을 유지했다. [실제 Linux DB 검증](../indicator-collection/BINANCE_RATIOS_LIVE_DB_20261205.md). EC2 호스트 시간 동기화, source-wide cooldown, 개별 health/TTL 감시 및 실제 운영 DB 검증이 필요하다.

원유 `oil`: `CLUSDT`/`BZUSDT`의 독립 Binance aggTrade WebSocket에서 가격 스냅샷만 적재한다. 전체 체결 ID 연속 복구는 하지 않으며 기존 trade ledger와 분리한다. 60초 bounded session/영속 예약, 10초 TTL, Linux 종료 유예 30초. 원본 시각 TTL 초과 또는 unhealthy 상태의 primary는 dashboard 선택에서 제외한다. EC2 egress는 `fstream.binance.com:443`, 호스트 시간 동기화, private DB/TLS, 공급원 circuit 및 개별 health/선택 상태 감시 필요. 실제 Linux/PG17 재기동과 13개 실제 관측값, 마지막 2개 REST 대조 및 인증 API 통과. Yahoo fallback은 별도 승인 및 검수 대상이다. [실측 검증](../indicator-collection/BINANCE_OIL_LIVE_DB_20261205.md).

Yahoo 보조 원유 (2026-12-08 정책): [Chart HTTP-only 명세](../indicator-collection/YAHOO_OIL_HYBRID_20261206.md). 개별 Binance 실제 연결 장애 시에만 Yahoo `query2.finance.yahoo.com` Chart API를 호출한다. 장중/휴장 모두 WS 사용 안 함. HTTP 간 최소 300초 durable 예약, 재연결 중 60초마다 Binance 우선 탐색, 승인 동일 근거의 `AUTOAXE_YAHOO_OIL_EVIDENCE` 및 digest-pinned `AUTOAXE_YAHOO_OIL_HTTP_CONTRACT`/`AUTOAXE_YAHOO_OIL_HTTP_CONTRACT_SHA256` 필수. USD/bbl과 Binance USDT 상품을 혼합하지 않고 `STALE/UNKNOWN` 및 자동거래 금지 유지. 과거 Yahoo WS series는 이력만 보존한다.

DRAM `dram`: 실제 공개 Module Spot Price의 두 DDR5 행을 reviewed DOM으로 파싱하여 Linux scheduler/mTLS worker/PG17 격리 저장 및 독립 검수 승격, 인증 API까지 확인했다. 사용자 지정 USD/module (currency USD, mapping version 2), 원본 단위 미확인 provenance 보존, 86400초 점검 및 원본 GMT+8 시각 유지. [USD 적용 보고서](../indicator-collection/DRAM_USD_PROMOTION_20261206.md), [비활성 selector 예제](../examples/dram-dom.contract.example.json). 기존 DB는 0065 마이그레이션과 mapping version 2 adapter grant 재검수가 필요하며 운영 권한·manifest·제한 egress·실제 DB 승인 조건은 유지한다. 자동거래는 허용하지 않는다.

## 검수 및 남은 단계

### 실제 Keycloak/Caddy 인증 통합 (Session 51)

```powershell
uv run --project apps/backend --locked python scripts/phase2_core_smoke.py --oidc
uv run --project apps/backend --locked python scripts/phase2_core_smoke.py --oidc --fedwatch
```

첫 명령은 실제 Keycloak 26.4.7과 Caddy 2.10.2 고정 digest 이미지, 임시 PG17, 임시 CA/HTTPS 인증서와 realm/client/user를 구성한다. 실제 OIDC code/PKCE, JWT issuer/audience/nonce/서명 검증, Secure 쿠키, 상태 재사용 차단, CSRF/Origin 및 로그아웃을 검증한다. 두 번째 명령은 같은 실제 인증 세션과 FedWatch 운영 Compose 시험을 결합한다. 로컬 시험에서는 외부 DNS/공개 포트/호스트 CA 등록이 필요 없으며 공급자 응답은 합성이다. Keycloak은 disposable dev mode(내부 HTTP listener도 존재)로, 운영 배포용 realm/계정/DB/TLS 설정이 아니다.

백엔드는 기본 공개 CA 신뢰 정책을 유지한다. 사설 IdP CA가 필요한 경우 신뢰된 CA PEM 파일을 API 컨테이너에 읽기 전용으로 마운트하고 컨테이너 내부 경로를 `AUTOAXE_OIDC_CA_FILE`로 지정할 수 있다. 명시적인 Compose override가 필요하며, fixture 스크립트는 자동 생성한다. TLS 검증 생략이나 전역 프록시/CA 환경 변수 상속은 허용하지 않는다. 공개 도메인·운영 인증서 발급/갱신·실제 사용자 등록·공급자 egress 및 실데이터 검증/soak는 여전히 별도이다.

### FedWatch 실제 운영 Compose 격리 통합 (Session 50)

Docker가 실행 중이고 backend 잠금 의존성이 설치되어 있으면 다음 명령으로 별도 .env.phase2나 수동 인증서 생성 없이 전체 운영 프로필을 검증한다.

```powershell
uv run --project apps/backend --locked python scripts/phase2_core_smoke.py --fedwatch
```


Windows의 Docker Desktop은 Python의 보호된 임시 디렉터리 bind를 거부할 수 있어 합성 시험용 단기 TLS 키/인증서와 비활성 manifest만 고유한 Git 무시 경로 .phase0-cache 아래에 만든다. 기존 운영 인증서 ACL은 변경하지 않는다. 실제 DB 비밀번호·session은 private temp에 두며 종료 시 임시 컨테이너, 네트워크, mount 디렉터리를 정리한다. 빌드 이미지/cache는 남을 수 있다.

이는 운영 구성 통합 검증이며 외부 공급자 실제 호출, 실제 Keycloak OIDC 로그인, 공개 HTTPS edge 또는 장시간 운영 배포를 대신하지 않는다. 실운영은 앞의 별도 환경 설정 및 보안 점검 절차를 따른다.

FedWatch 로컬 통합 검증(Session 47)은 운영용 .env.phase2, OIDC 서버, 실제 API 키 없이 자동 실행할 수 있다. Docker 실행 및 backend collection-smoke 의존성만 필요하다.

```powershell
uv run --project apps/backend --locked --group collection-smoke pytest apps/backend/tests/test_scrape_broker_mtls.py -q
```

임시 PostgreSQL 17, CA 및 mTLS 인증서, broker를 생성하고 실제 archive worker가 8개 회의의 합성 CSV/JSON을 파싱하여 quarantine/검수/승격/인증 BFF 조회/세션 폐기를 수행한다. 종료 시 임시 DB 및 broker를 정리한다. 공급자 실제 자동 호출이나 실운영 구성, OIDC 로그인을 대신하지 않으며 운영 설정 파일을 만들거나 수정하지 않는다.

Session 48: 두 실제 worker의 장애→복구 전체 경로도 로컬 opt-in으로 실행 가능하다. Windows에서 scraper browser 의존성 및 pinned Chromium이 준비된 경우:

```powershell
uv sync --project apps/scraper --locked --group browser
uv run --project apps/scraper --locked --group browser playwright install chromium
$env:AUTOAXE_TEST_FEDWATCH_BROWSER_PYTHON = (Resolve-Path apps/scraper/.venv/Scripts/python.exe).Path
uv run --project apps/backend --locked --group collection-smoke pytest apps/backend/tests/test_scrape_broker_mtls.py -q -k True
Remove-Item Env:AUTOAXE_TEST_FEDWATCH_BROWSER_PYTHON
```


- 네 지연 공급자의 MockTransport 및 임시 PG17 검증은 `apps/backend/tests/test_phase2_db.py` 등에서 수행한다. 가짜 키/값/권한은 실제 운영에 복사하지 않는다. 실제 API 키 준비는 이번 통합 개발의 필수 선행 조건에서 제외한다.
- `dev.yaml`에서 fixture collector→PostgreSQL→API→Web proxy를 기동하고 재시작 후 영속 레코드 확인. 실제 운영 Compose의 core도 별도의 내부 네트워크/임시 DB에서 기동했다. 실제 운영 OIDC/HTTPS/egress, 모든 profile 실제 실행 및 24~48h soak는 아직 확인하지 않았다.
- Session 33: `python scripts/phase2_core_smoke.py`로 별도 임시 PG17/내부 네트워크/운영 core HTTP 및 SSE 시험을 반복할 수 있다. ready, heartbeat, 재접속, 열린 연결 권한 폐기 resync, 후속 REST/SSE 401을 검증하며 종료 후 임시 자원을 정리한다. 실제 공급자 수집, OIDC 로그인, 실데이터 replay 부하 및 장시간 안정성을 대체하지 않는다. 운영 설정이나 공급자 키는 필요하지 않다.
- HTTP/WS 상태, 저장/검수/원본 시각, SSE reconnect 및 권한 폐기, DB/컨테이너 재시작, 지연/메모리/CPU/장시간 수집을 확인한다. 실패 원인과 재검증 증거를 세션 문서에 남긴다.
