# Phase 2 최종 검수 — P2-R15 (2026-12-12 KST)

> 2026-12-16 R15 후속: 사용자 Windows 고유 문제 운용 전 최종시험 이관 승인(원본 실패 보존/근본원인 미확정). Linux idle-open SSE 실제 red95020 후 app-scoped drain 구현, 최종83333 Direct/fixture Pool × idle/cooperating 양 조건 모두 실제 PG17 strict wait/serve/lifespan, entry8 active streams, 반환 permits8/DB0/active0, idle EOF8, concurrent REST8. PID1 module isolated health/stop58370 pass(새 이미지 rebuild 아님). Snapshot/History bodyless disconnect after identity fence, 실제 H11 scripted DB14 case 포함30 pass; 실제 packet/whole-request/active SQL cancel 아님. Post-run evidence binding44 planner pass/76 related, offline only REVIEW_REQUIRED. 최종 selected backend1316 pass/10 skip/103 deselected/2 warnings(Windows 역사 실패1 명시 제외, nonintegration), Ruff/mypy/schema pass. 기존 운영/rights/독립 Linux/장시간/24h/packet gates 및 R15 OPEN/VALIDATION_PENDING/Direct default/Pool NO-GO/LIVE OFF 불변. [상세](../../.ai-context/phases/phase-02/2026-12-16-P2-R15-drain-postrun-evidence.md).

> 2026-12-16 재인수 검수: 실제 원격/로컬 일치 `484894c`, 기능 `e2a832e` 이후 문서만 변경. 기능 CI [#211](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/49585000547) 및 문서 CI [#212](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/49585870016) 4 jobs 성공. #211 원본 Linux backend1340 pass/41 skip/29 warnings(양 persistent pin 및 TLS rotation tests 실행 통과, sustained opt-in skip), 전체 isolated Chromium scraper316 pass/2 skip/114 warnings. Local Windows3906 실패 및 local scraper57648 terminal 미확인 유지; Hosted Linux 회귀 성공은 Windows 수리/독립 Linux 자격/장시간/운영 수용이 아님. R15 OPEN/Phase2 VALIDATION_PENDING/Direct 기본/Pool NO-GO/LIVE OFF, DEFER 6개 유지. [재인수 상세](../../.ai-context/phases/phase-02/2026-12-16-reentry-0130.md).

> 2026-12-16 최종 회귀 판정: backend 1268 pass/1 fail/10 skip/102 deselected (3906); 기존 established mTLS pin-narrowing 응답 본문 `IncompleteRead(0 bytes read, 53 more expected)` 실패 보존. 권한 우회나 Windows 원인 입증 아님. 정적/schema 및 Web99/build pass, scraper scoped119/1 skip/config7 pass, 전체 scraper 종료 결과 미확인. 전체 회귀 성공 또는 Phase2 수용으로 기록하지 않는다.

> 2026-12-16 P2.5/8 및 Linux harness 후속: 고정 문서 browser context/no-hop route/WS/setup fence, Stealth passive original bytes, brokered worker zone/config 검증. 실제 network-none synthetic origin 범위, 운영 TLS/DNS/egress 아님. Strict Uvicorn shutdown gate, standalone PG17 internal Linux Direct 및 fixture Pool SSE8 active→0/permit8/DB0/lifespan close actual pass. ABBA equal-work + 양 비교쌍 gates, soak sticky clock/setup-cleanup strict resource gate 보강. 독립 Linux/24h/packet-level/운영/실제 source 권리 별도, P2-DEFER-01..06 OPEN, R15 OPEN/VALIDATION_PENDING/Direct default/Pool NO-GO. [상세](../../.ai-context/phases/phase-02/2026-12-16-P2-R15-isolation-shutdown-acceptance-harness.md).

> 추가 source/adapter current-grant parity: P2.1–8 관련 수집·검수·읽기·SSE·inventory에 미래 verified_at/공백 근거 차단 일치. 0077 SEIBro adapter generated boolean만 read 역할에 노출, 기존 원문 접근 금지 유지. 실제 PG 신규 head 및 populated 0076→0077, 이전 PIT/정상 grant 복원, 원문 SELECT 거부, SSE resync/refresh 통과. Backend1236/10 skip/102 deselected, Ruff/mypy/schema pass. 실제 공급원/운영/독립 Linux 이관6개는 별도; Phase2 VALIDATION_PENDING, R15 OPEN. [구체 범위·실패·검증](../../.ai-context/phases/phase-02/2026-12-16-P2-R15-current-grant-parity.md).

> 2026-12-15 source/ledger admission 후속: P2.2 late equity health/failure grant/circuit fence, P2.3 BLS CLI/scheduler 공통 leader/slot/quota/circuit 및 POST 원본 SHA, P2.4 strict JSON/독립 pinned bundle historical+current 원장 비교, P2.4/7/8 미래 검증·공백 근거 차단 저장/조회/calendar/SSE 일치. 실제 폐기 PG17 synthetic 3/3, 영향 R07 HTTPS Chromium 13단계 1/1(종료 timeout 경고 보존), backend1213/10 skip/99 deselected, Web99/build/Ruff/mypy/schema pass. P2.1/5 기존 격리 증거 유지, 실제 운영 게이트 미충족. P2.6 기존 수집기 fence 보존, 실제 원문/권리/운영 복구 별도. 전체 실제 source/UI/SSE/장시간/독립 Linux P2-DEFER-01..06 미충족. R15 OPEN/Phase2 VALIDATION_PENDING/Direct 기본/Pool NO-GO/LIVE OFF. [상세 실행·실패·판정](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-ledger-admission.md).

> 2026-12-15 SSE resource follow-up: 32-poll weakref lifecycle max2/zero on close, related23 nonintegration tests pass. Actual disposable PG17 two-source/two-SSE recovery pass102.72s/8 cycles64.015s/permits8/DB0, Snapshot objects zero after client close GC. Native Uvicorn timeout 0/0/[2], retained Proactor read-buffer allocations393558 B, linecache151989 B, log capture growth; native loopback repeat298/300 with spontaneous Proactor WinError10022 and distinct Selector FIN timeout, all cleanup. Verified shutdown-error skip-close/detach mechanism, underlying Winsock trigger not established. No production workaround, no leak-free/long-run/operating acceptance claim; Phase2 VALIDATION_PENDING/R15 OPEN/Direct default/Pool NO-GO, P2-DEFER-01..06 unchanged. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-sse-resource-diagnostics.md).

> 2026-12-15 통합 runtime 후속: [실제 증거/명령/실패/회귀/Git](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-integrated-runtime-pass.md). P2.3/7/8 ECB DFR30 + BOJ 실효금리28 실제 API→PG17/PIT→HTTPS Chromium/SSE, 원본 SHA 및 수집 권한 버전; 실제 발표/발효/vintage 미증명, 합성 정정 별도. P2.2 날짜-only v1 신규 확정 금지, v2 원본 봉+조정세대+검수/권한 binding, 실제 폐기 PG 및 R03 회귀. P2.4 동일 계약 reviewed conflict시 PENDING/UNKNOWN 및 DTE 억제, 실제 폐기 PG 정정/PIT/revoke. P2.6 official/document/PizzINT late slot/circuit fencing 및 세 process exit/recovery. P2.8 SSE generator 정리, 64s two-source/two-stream+DB fault recovery pass, Playwright fixture 준비 teardown 원인 수정; Windows transport timeout/메모리 증가 미해결. P2.1/5 실제 loopback established TLS pin narrowing fence, 운영 IdP/edge/egress/회전 승인 미충족. P2-DEFER-01~06 유지. R15 OPEN/Phase2 VALIDATION_PENDING/Direct default/Pool NO-GO/LIVE OFF, 신규 Phase3 금지.

> 2026-12-15 추가 실제 검수: [BLS/SEIBro/증거 CLI 패스](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-bls-seibro-evidence-pass.md). P2.3/7/8 실제 BLS 105개 PG17→PIT/API→HTTPS Chromium/SSE 갱신·철회·재연결 PASS, 이전 CPI 원문과 336.040 일치(과거 최초 가용·정정·확정 증명 아님). P2.6 SEIBro 실제 폐기 PG17 예약 복구/철회/회로/다음 fixture slot PASS(실제 공급원·24h 아님). P2.2/4 원본·검수 자료 SHA 고정 offline CLI 추가, 실제 승인 데이터/계약 근거 미충족. P2.1/5 기존 범위 유지, 운영 IdP/edge/gateway 승인 미충족. Backend1154 pass, 신규 actual integration2 별도 pass, Web99/build pass. WSL/Docker 동일 boot/clock 재확인, P2-DEFER-01~06 OPEN. R15 OPEN/Phase2 VALIDATION_PENDING, Pool NO-GO/Direct 기본, LIVE OFF.

**2026-12-15 실제 인증·격리 후속 (최신):** 실제 격리 Keycloak MFA/실패 state 단회 사용/세션 만료·SSE 회수·SSO 재접근 차단 42211 exit0; OIDC 입력/예외/transaction 보완. 실제 SEIBro Linux 격리/sandbox/redirect/WS 차단 45526 exit0; 세 browser adapter WS callback hang 수정. BLS 실제 날짜 고정 CPI archive identity(2 GET 동일 SHA), 권리/PIT/승격 별도; exact contract 교차 증거 preflight 추가, 실제 정산 미증명. Backend1087 pass/10 skip/91 deselected, schema/Ruff/mypy 통과. 실제 운영 IdP/edge/egress/공급권·전체 UI/장시간 및 독립 Linux6개는 OPEN; R15 OPEN/Phase2 VALIDATION_PENDING/Pool NO-GO/Direct 기본/LIVE OFF. [P2.1–8 조건별 판정/실행 명령/실패/원본 증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-auth-isolation-actual-followup.md). 이 수용은 격리 scope에 한정하며 운영 인증 완료가 아니다.

**2026-12-15 실제 완료 조건 후속 (최신):** Treasury 실제 공개 XML 한 번→다섯 만기→격리 PG17→HTTPS Chromium UI/History/PIT→native SSE source/session revoke 통과(1/1, 69.07s, 종료 경고 보존). 루프백 CA/pin 교체 및 명시 CA/redirect 격리2 pass, 기존 FedWatch 원본3개 해시/8회의/48구간 오프라인 검증18 pass, 신규 read-only source inventory 및 Linux 증거 플래너16 pass. [전체 P2.1–8 증거·잔여 조건 및 Git](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-completion-evidence-pass.md). 기존 BoE/ECB/정정/migration/Pool History 결과 보존. 개별 권리/확정봉·실제 계약/정산·운영 IdP/edge/egress 및 qualified Linux 6개 실행은 미충족; R15 OPEN / Phase2 VALIDATION_PENDING / Pool NO-GO / Direct 기본. 현 증거는 실제 운영 전체 수용 판정이 아니다.

**2026-12-15 추가 실제 응답/격리 검수 (최신):** BoE 기존 HTML 탐색 차단은 공식 News RSS 및 본문 명시 회의 종료일 경로로 해결(실제 RSS 2후보, 11/4 회의 vs 11/5 공개); ECB 실제 본문 undated navigation 중복 제목 수정 및 동일 표본 재검증 통과. 기존 Fed/NVIDIA 표본 증거 유지. 실제 populated migration 0075→0076, 4-source 재확인/권한/충돌/회전, Pool History 격리 PG17 통과; 전체 비통합1001 pass/10 skip/90 deselected, Ruff454/mypy190/schema 통과. 아래 이전 BoE BLOCKED/ECB body 미실측/Pool History 미검증은 해당 당시 상태로 보존. [구체 증거·실패·재검증](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-official-policy-followup.md). 실제 공급원 권리·운영 수집/승격, 개별 만기 계약/정산, IdP/edge/격리 네트워크/실제 UI·SSE 및 Linux 이관6개 미충족은 별도. R15 formal OPEN / Phase2 VALIDATION_PENDING / Pool NO-GO / Direct 기본 유지.

**2026-12-15 실제 source 감사 최신 판정:** [source/revision 세션](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-audit-revisions.md). Fed 실제 index48 및 body identity 수정 후 실제 pass; ECB 실제 RSS15/정책0 → strict valid-empty 수정 후 pass(실제 body 미실측); NVIDIA 실제 RSS20/실적1/body pass; BoE 실제 기존302 및 별도 공식 list200/정적 canonical 링크0, 자동 탐색 BLOCKED. 9 read-only public GET, 권리/저장/운영 승인 아님. 선택적 --recheck-revisions, migration0076, 4-source 실제 폐기 PG17 synthetic A→B→B→A/round-robin/revoke/오류/검수 경계 1/1; Backend952/10 skip/89 deselected, static453/mypy190/schema, Web99/5 fixture Chromium. 기존 scoped UI/History/명시 URL 유지. 현재 목록 밖/동일 hash 재게시 chronology/전체 정정 coverage 미지원; 실제 공급원 원문 및 권리, BoE official machine-readable 날짜 계약, 실제 ECB 결정문, 날짜 고정된 CME/OCC/Cboe 계약 근거 별도. R15 OPEN/Phase2 VALIDATION_PENDING, Pool NO-GO/default Direct, 시간 이관6개 유지. 기존 하단 행은 이전 당시 상태로 보존.

| 최신 전체 요구 대조 | 이번 추가 증거 / 별도 미충족 |
|---|---|
| P2.1 인증/SEC | 기존 격리 기능 유지; 실제 IdP/edge/TLS/secret/운영 revoke/복구 별도 |
| P2.2 주식/ETF | 기존 기능·합성 증거 유지; 실제 정규장 NVDA/QLD transport Phase3, 실제 원본/권리 별도 |
| P2.3 경제/정책 | Fed/BoE/ECB 실제 표본 판별 통과, ECB 정상 빈 RSS 허용; 실제 발표/발효/vintage/권리·독립 review/rolling feed coverage 별도 |
| P2.4 일정/가이던스/만기 | NVIDIA 실제 표본 + 4 source recheck 합성, 기존 review/expiry 계약; 실제 날짜별 SSF/AM/PM/settlement 및 권리 검수 별도 |
| P2.5 격리 scraper | 기존 mTLS/lease/nonce/권한 증거 유지, 실제 network zone/egress/DNS/TLS 별도 |
| P2.6 산업/심리 | 기존 source별 실제/합성/검수 범위 유지, 미확인 실제 DOM/권리/운영 별도 |
| P2.7 대시보드 | 이전 History/ratio/options 등 유지, 기존 Web99/fixture5 회귀 및 신규 Pool History PG17 기능 통과; 실제 공급원 데이터 저장/전체 UI 종단 승인 별도 |
| P2.8 SSE | 기존 current grant/reconnect/gap/refresh 유지, 장시간/부하/실제 플랫폼 P2-DEFER 및 운영 gate |

이번 확인된 구현 격차와 합성 회귀의 통과만 인정; 실제 공급원/운영 및 별도 Linux 이관 검증을 합쳐 완료로 간주하지 않는다. 104logical/91physical(합성 포함)/90 nonfixture physical/24 dedicated logical 기존 범위 보존. 최종 회귀 및 publication 정확한 증거는 세션 기록.

**2026-12-15 최신 후속 — 공식 문서 자동 탐색·잔여 UI:** FR-211/303/305/306 네 공식 index opt-in, 기존 explicit/BOJ/SEC 및 독립 review/PIT 유지. 실제 격리 PG17 합성 통합1/1, 기존 관련 통합4개 최초3 pass/1 fail(R15-B 시각/권한 guard), 시험용 DB clock 통일 후 같은 R15-B 1/1 pass; 최초 원인은 소급 미입증. P2.7 상품별 비율·상세 독립 switch, Binance Options snapshot-pinned page, 정책 evidence/available_at 표시 보완. Backend940 pass/10 skip/89 deselected, static/schema, Web99/15 files/build/fixture Chromium5/5. 실제 provider index/layout·권리·정정 자동 추적·전체 운영/플랫폼 검증은 별도, R15 formal OPEN/Phase2 VALIDATION_PENDING/Pool NO-GO/Direct default. [상세 세션](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-document-discovery.md).

### 최신 P2.1~P2.8 대조 (2026-12-15)

| 항목 | 현재 개발·격리 검증 범위 | 미충족 / 별도 검증 |
|---|---|---|
| P2.1 / FR-001~007·SEC | 기존 session/role/auth/권한 gate 및 UI shell, fixture 회귀 유지 | 실제 운영 IdP/edge/TLS/secret/revoke/복구 |
| P2.2 / FR-201~211 | 기존 volume·fundamentals·확정봉 feature 및 populated fixture, IR 자동 탐색 추가 | 실제 정규장 NVDA/QLD transport Phase3, 원본 재무·확정봉/거래 캘린더·IR 공개 근거/권리 |
| P2.3 / FR-107/301~306 | 기존 Nasdaq/경제/정책 계열, Fed·BoE·ECB 자동 탐색+BOJ/SEC 회귀, 명시 결정문 독립 검수/PIT | 실제 index/layout 및 결정·발효·공개 독립 검수, source permission·actual/vintage; dummy-first 기존 예외만 |
| P2.4 / FR-211/307~310 | IR exact RSS capture/review, SEC filing 기존, 4-family/검수 expiry·Options inventory 및 page | 실제 issuer/거래소·계약별 session/last trade/settlement/SSF 등 정확한 원문·권리; same-URL 자동 정정 없음(명시 재수집 유지) |
| P2.5 / SEC-03/04/07 | 기존 mTLS broker/worker, lease/nonce/권한·quarantine 격리 증거 유지 | 실제 네트워크 zone/egress/DNS/TLS/배포 운영 및 회전 |
| P2.6 / FR-210/401~404 | 기존 15-scope SEIBro, CNN exact JSON, DRAM/PizzINT/Toss 범위의 실제 이력/fixture/replay 유지 | 실제 미확인 원본·단위·권한·운영 복구 범위; 새 권한 없음 |
| P2.7 / FR-006/108 | catalog 전체 검색/정렬/탭 즐겨찾기, History 서버 PIT page, 이번 제품별 ratio·상세 독립4종, Options snapshot page 및 정책 proof, 99 Vitest/5 fixture Chromium | 실제 전체 source 조합/운영·장시간 UI, 지원 외 집계기간/전체 데이터 보장 없음 |
| P2.8 / SEC-07 | 기존 SSE ready/snapshot/version/reconnect/revoke/REST fallback scoped proof, 현 frontend 회귀 | 장시간/부하/backpressure/실제 플랫폼, 새로운 경로의 통합 운영 |

**판정:** 이번 개발 격차 보완 및 회귀 범위 VERIFIED; 전체 Phase2 acceptance는 VALIDATION_PENDING. 104 logical/91 physical(합성1 포함), 90/90 nonfixture physical 및24/24 dedicated logical은 기존 scoped synthetic proof, 실제 활성 source 수가 아님. 기존 R14 단축 범위 유지. 시간/Pool/장시간은 P2-DEFER-01~06으로 최종 개발 종료 전 별도 Linux 필수 검증; 다른 source/SEC/FR 및 운영 승인 게이트는 면제되지 않는다. 원격 반영과 exact hosted CI 별도.

**2026-12-15 FR-006/P2.7 History 후속:** latest PIT revision 뒤 기간·품질·keyset, 고정 series watermark, 현재 권한/순서/legacy 보존, 실제 PG17 fixed synthetic1105 rows+revision/authority 1/1, backend870/Web87/Chromium fixture5/5/static/schema/build pass. 기존 History 서버조회 개발 격차 해당 범위 보완. [상세](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-history-pagination.md). 실제 source/operating/Pool·시계 성능 검증은 별도, R15 OPEN/Phase2 VALIDATION_PENDING.

**2026-12-15 P2.7 후속:** 지표 탐색 전체 metadata 검색·정렬 및 탭 메모리 즐겨찾기 구현, 기존 cursor/권한 계약 유지. Backend842 pass, web70/70, fixture Chromium5/5, static/schema/build pass. 실제 DB/공급원/시간 의존 검증 미실시. [상세](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-deferred-catalog.md). History 기간·품질·페이지 서버 조회 잔여; Phase2 VALIDATION_PENDING.

**2026-12-15 최신 범위 판정:** 2026-12-15 사용자 결정: 현재 WSL/Docker 시간 신뢰성 조사 및 이에 의존하는 R15 성능·최적화/운영 검증을 별도 Linux 환경으로 이관한다. 현재 개발에서는 환경 시간 오차를 감안하고 나머지 Phase 2 구현·비시간 의존 검증을 계속한다. [P2-DEFER-01~06 필수 종료 체크리스트](PHASE_02_DEFERRED_FINAL_VALIDATION.md)를 Phase 7 운영 검증에 포함하고 전체 개발 종료 전 반드시 실제 검증한다. 시계/성능/운영 실패를 PASS로 바꾸거나 UTC/PIT/권한/guard/timeout 등 runtime 안전장치를 완화하지 않는다. Phase 2 VALIDATION_PENDING/R15 formal OPEN/Pool NO-GO, Direct 기본 유지. 기존 R14 단축 결과 보존, 24h 별도; 기타 기능·SEC·source gate는 면제하지 않는다. 아래 날짜별 매트릭스와 실제 실패 이력은 보존한다.

**SEIBro logical 후속(2026-12-13):** 별도 snapshot/검증 receipt/PIT counts와 grant·adapter·trading state SSE refresh/resync, US15 범위·수집/가용시각·접근성 표시. 실제 PG17/HTTPS Chromium, synthetic daily launch, 19/19(53.08s exit0), 8 stages, 15*50=750 rows, null/derived/rounding/revalidate/revision/PIT/권한. 첫 selector 실패 및 market503/Win10022/종료 경고 기록, 최종 미보고이나 원인 미확정. Backend741/web54/build/mypy/lint/schema pass. Original19/19 + manual5/5=24/24 scoped logical, physical90/90 유지. 실제 공급원/운영/장기 부하 인증 아님. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-seibro-logical-browser.md). Phase2 VALIDATION_PENDING 유지.

**Binance options logical 후속(2026-12-13):** 최신 PIT snapshot ID/current grant SSE 감지, 실제 host/DB 시계 차이0.262684s 저장 제약 오류 수정(available_at=max(DB clock,captured_at), 원본 시각 보존), 원본/계약 hash·가용시각 UI. PG17/HTTPS Chromium2/2(33.11s exit0), 8 stages; 최초 저장 실패/후속 read-role fixture 실패 기록, 최종 Uvicorn 종료 경고 남음. Backend741/web54/build/mypy/lint/schema pass. 기존 UI50건 한도 명시, UI 전체 페이지/대량 부하 미검증. 합성 원본, 실제 공급원·권한 인증 아님. Original18/19, manual5/5 별개, physical90/90 유지. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-options-logical-browser.md). Phase2 VALIDATION_PENDING 유지.

**Expiry logical 후속(2026-12-13):** 별도 만기 근거/상품 달력 제출·검수 원장 SSE 감지 추가, 현재 grant/audience 유지; 공백 자기검수 차단 및 화면에 결제 기준/근거/개정·검수 표시. 실제 PG17/HTTPS Chromium R07 1/1(58.15s exit0), 13 stages, 네 논리 링크/UNKNOWN·triple·quadruple/미검수 개정·DTE·상충/권한 및 PIT 확인. Backend741/web54/build/mypy/lint/schema pass. Uvicorn 종료 경고 잔여. 합성 OCC/CME 계약·세션이며 실제 SSF/원문/운영 권한 인증 아님. Original17/19, manual5/5 별개, physical90/90 유지. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-expiry-logical-browser.md). Phase2 VALIDATION_PENDING 유지.

**Corporate guidance logical 후속(2026-12-13):** 별도 guidance 원장 SSE 변경 감지 추가(checked PIT count/current grant fingerprint; SEC 기존 이력 예외/IR current grant 유지). SEC/IR synthetic HTTP/review/PG17/HTTPS Chromium 2 integration+1 unit 3/3(59.06s exit0), 13 stages, GAAP/adjusted/원문·capture/hash/접수·발표·검수 시각/PIT·권한 확인. 최초 shared time.sleep fixture readiness 실패 수정, 최종 Uvicorn 종료 경고 남음. Backend 비통합741, mypy/Ruff/ESLint/schema pass. Original13/19, manual5/5 별개, physical90/90 유지. 실제 공급원/운영 인증 아님. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-guidance-logical-browser.md). Phase2 VALIDATION_PENDING 유지.

**Official logical panel 후속(2026-12-13):** 원 공식 이벤트 원장 변경 미감지 보완(current audience grant fingerprint/PIT-visible revision count, SSE refresh/resync). 실제 PG17/HTTPS Chromium R04/R05 2 integration+1 unit, 3/3(61.00s exit0), 9 stages, 공식12 logical catalog/공유 화면/기간별 차트/개정·PIT·권한 확인. backend 비통합741, mypy/Ruff/ESLint/schema pass. 별도 guidance/expiry/options/SEIBro 원장 및 장기 부하 미검증. original12/19, 신규 manual5/5 별개, physical90/90 유지. 실제 공급원/운영 인증 아님. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-official-logical-browser.md). Phase2 VALIDATION_PENDING 유지.

**Typed manual 후속(2026-12-13):** 기존 5 typed 항목 generic 문자열/전용 조회 미구현 보완. Strict JSON CSV/immutable review/current-grant owner-only PIT API/5 panel/SSE refresh, official actual/guidance/expiry 분리, 비거래 및 권한 회수. 실제 격리 PG17/HTTPS Chromium 통합2/2(59.31s exit0, 8단계), backend 비통합741/web54, build/lint/mypy/contract pass. 두 harness 실패·Uvicorn 종료 경고 및 이전 Win10022 보존. 누적 scoped90/90 physical; original19 typed logical + 신규5(중복 physical), 전용 계약 감사/동시성·운영 검증 잔여. 실제 공급원/권한 인증 아님. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-typed-manual-browser.md). Phase2 VALIDATION_PENDING 유지.

**Structured equity 후속(2026-12-13):** 기존 R03 isolated worker/API + PG17/HTTPS Chromium/SSE 보강1/1(56.03s exit0), NVDA/QLD OHLCV·재무·정규장 가격 6 physical, 400 adjusted bars/3 HTTP fixture/cache zero-fetch/QLD null/6 detail chart/PIT/invalidations/권한 회전·회수. DB bulk replay_overflow, 브라우저 delta 또는 overflow 허용 계약(실제 분기 미기록). backend23/web7 통과. AdGuard 활성, 이번 종료/연결 오류 미보고이나 기존 원인 미해결. 실제 정규장 가격 transport Phase3. 누적 scoped85/90, 잔여5 typed manual/19 overlapping typed logical. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-equity-browser.md). Phase2 VALIDATION_PENDING 유지.

**Reviewed/special panel 후속(2026-12-13):** 기존 mTLS/PG17/HTTPS Chromium/SSE fixture 보강 1/1(53.43s exit0), CNN/PizzINT/DRAM2/Toss 5 physical, CNN17 graph/PIT, DOUGHCON 300s/비거래, DRAM 단위 provenance, Toss/공식 Treasury 일별 fallback/복구(합성 health 전환), current permission/nonowner/session 차단. 최초 Treasury grant resync를 invalidate로 잘못 기대한 시험 실패 및 Win10022, Uvicorn 종료 경고 기록. AdGuard 활성 유지, 운영 코드 변경 없음. 누적 scoped79/90, 잔여11 physical/19 overlapping typed logical. 실제 공급원/운영 인증 아님. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-special-panels-browser.md). Phase2 VALIDATION_PENDING 유지.

**FedWatch direct/archive 후속(2026-12-13):** 현행 v6 동적 탭 계약과 구형 worker preclaim 검사 불일치 수정(필수 native 계약 엄격 확인, 보안/권한 유지). 스크래퍼14/14, scheduler1/1, 실제 CN 합성 TLS/mTLS/PG17/HTTPS Chromium/SSE 통합1/1(84.46s exit0). 직접/Archive 2 physical, 8회의 분포/Archive 개정/PIT/검수 전 차단/429 fallback/직접 복구/권한 회수 검증. 초기 계약/CSV/시험 트랜잭션 실패 및 child Playwright·Uvicorn 종료 경고, 이전 run Win10022 기록. 누적 scoped74/90, 잔여16 physical/19 overlapping typed logical. AdGuard 활성; 실제 공급원/운영 권한 인증 아님. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-fedwatch-browser.md). Phase2 VALIDATION_PENDING 유지.

**VIX selection/TTL 후속(2026-12-13):** AdGuard 실행 상태의 실제 PG17/HTTPS Chromium/SSE fixture 1/1(52.21s, exit0), VIX legacy·Yahoo WS Protobuf·History Chart 3 physical, 휴장 cache/이전 WS 차단/902s 지연 STALE/최근 UNKNOWN→10s TTL STALE 품질만 갱신/권한 회수·PIT·비거래. 원유 공유 harness 재시험1/1(47.40s), 관련 backend40/web16 통과. 45s diagnostic dump와 VIX Uvicorn 종료 경고 보존, 원인 미확정. 누적 scoped72/90, 잔여18 physical/19 overlapping typed logical. 실제 시세/공급원 권한/동시성·운영 수용 아님. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-vix-selection-browser.md). Phase2 VALIDATION_PENDING 유지.

**원유 selection/retired history 후속(2026-12-13):** 활성 AdGuard(서비스 Running/3 프로세스) 상태의 격리 PG17/HTTPS Chromium/SSE fixture 시험 통과(1/1,39.29s, exit0), API/replay 1/1(21.55s), 관련 단위40/40. WTI/Brent raw trade·retired WS·HTTP fallback 6개 physical과 별도 snapshot 복구2(기존 scalar 중복), PIT·권한·429·UI 선택/회수 검증. 최초 WTI selection None 원인 미확정 및 Uvicorn shutdown 경고 보존. 69/90 scoped physical, 21 special/19 overlapping typed logical 잔여; 실제 공급원/운영/동시성 전체 수용 아님. [상세](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-oil-selection-browser.md). Phase2 VALIDATION_PENDING 유지.

**R15 populated scalar 보강 통합(2026-12-13):** AdGuard 종료 확인(서비스 Stopped, 관련 프로세스 0) 후 실제 PG17/HTTPS Chromium 시험 3/3 통과(40.56s, exit0), 이전 보강 순차 시험도 3/3(53.74s). 63/90 nonfixture physical 및 19/31 physical sources의 합성 저장·개정·DOM 품질·SSE·PIT·권한 회수 검증; 104 catalog DOM과 구별. 27 special physical/19 overlapping typed logical, 공급원별 실제 수집/권한, concurrent/replay/reconnect 및 운영 게이트는 잔여. 이전 grouped history 503/Win10054 원인 미확정, 이번 미재현; Uvicorn graceful shutdown timeout(0 tasks) 남음, 종료 assert 통과. [세부 기록](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-populated-scalar-browser.md). R15 전체 및 Phase2 VALIDATION_PENDING 유지.

**AdGuard 서비스 종료 후 Windows 재검증(2026-12-12):** 사용자 종료 보고 후 실제 서비스 `Stopped`를 확인하고 DRAM pinned TLS/Toss 원본 HTML 로컬 전송 검증을 각 3회 독립 실행(합계 6/6 통과, 실패0)했다. 기존 BrowserExtensionHost 잔존 및 필터 활성 상태·실제 공급원 검증 미완료. 선택적 스크래퍼 전체 회귀는 Playwright 25초 진단 구간 이후 사용자가 요청한 전송 범위 밖의 장시간 대기를 중단해 exit1/최종 총계 없음; 전체 suite 합격이나 실패 assert로 판정하지 않는다. [세부 증거](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-D-adguard-stopped-validation.md). Phase2 `VALIDATION_PENDING` 유지, 이전 증거·남은 기능/운영 게이트 보존.

**R15-D Windows 비교 후속(2026-12-12):** 사용자가 AdGuard 비활성화 후 재검증을 요청했다. 동일 코드에서 실제 DRAM TLS/Toss HTTP·원본 무결성 시험 최초2개 및 독립 반복5쌍(총12회 통과/실패0)으로 Windows native loopback 호환성을 해당 시험 조건에서 검증했다. 기존 활성 필터 상태 실패는 이력 보존; 필터 간섭의 강한 정황이나 모든 오류의 유일 원인 확정 또는 보호 활성 상태 운영 인증은 아니다. [상세](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-D-adguard-comparison.md). 실제 공급원/EC2/전체 populated UI/SSE 및 원격 발행 gate와 Phase2 VALIDATION_PENDING 유지.

**R15-D 회귀 후속(2026-12-12):** NQ 포함 최신 Backend 비통합738/20.75s, QQQ 집중45 Windows 및 Linux, Linux 실제 DRAM/Toss2 통과. 최초 정체 재현 실패, 정확한 원인은 미확정. Windows 실제 TLS/HTTP는 DRAM 간헐 curl56 및 Toss curl56/HTML 무결성 실패가 재현되어 미수용. 시험 진단만 보강했고 운영 코드/보안설정은 변경하지 않았다. [상세](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-D-regression-followup.md). Phase2 수용/실제 공급원·EC2·전체 populated SSE 등 기존 gate 유지.

**R15-D 후속 판정(2026-12-12):** [최종 검수 및 NQ/전송 후속 기록](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-D.md). NQ 지연 비교 수집 경로 migration0075/독립 비활성 소스/격리 PG 검증을 추가했으므로 이전 reference-only 표기는 역사적 상태다. 논리104/물리91(합성 포함). Windows Toss 실제 loopback 수신본의 AdGuard 스크립트 삽입 확인, DRAM OpenSSL 경로 해결 후 curl56 reset 잔존; Linux network-none actual loopback 2개 통과. 실제 EC2, Windows 직접 전송, A/B 실제 공급원/공개·발효/계약 근거, 전체 관측값 UI/SSE, 원격 발행은 미검증. NVDA/QLD 정규장 price transport는 Phase3 요구사항으로 중복 계산하지 않는다. R15-D 증거 검수 완료, R15 수용/Phase2 exit는 VALIDATION_PENDING. 기존 예외만 유지하며 운영 활성화 또는 LIVE 승인 없음.

**R15-C 후속(2026-12-12):** Owner/current-grant 정규장 주가 조회 fence, Yahoo 국채 미확정 1분봉 품질(900s/300s 유지), 19개 전용 패널 및 NQ reference-only 표시를 구현했다. 104 logical catalog DOM, 89 nonfixture physical/30 source 권한 및 빈 조회, Yahoo 국채4 fixture ledger/invalidation, 기존6 populated SSE, Backend738/Web54/HTTPS Chromium1/Linux domain smoke 통과. 최초17-item 회귀 묶음 중단 기록 보존, 독립 collector/recovery 각1 통과(시험 프로세스 PGCONNECT_TIMEOUT5), 실제 원인 미확정. [상세 및 공급원별 매트릭스](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-C.md). 실제 공급원 권한/원본·전체 populated UI/SSE·EC2는 미검증; R15-D 판단 전 Phase2 VALIDATION_PENDING 유지.

**R15-B 후속(2026-12-12):** FR-211 NVIDIA IR 직접 capture/검수/독립 문서 identity, FR-307–310 Cboe 독립 수동 계약·세션 근거, 별도 Binance Options nominal UTC expiry snapshot/Owner UI/API 및 migrations0073/0074를 구현했다. Backend737 비통합, 관련13 격리 PG17 시험, 추가 ban2, web54 및 정적 검증, Linux domain smoke 통과. 실제 공급원 이용 허가/원문 수집·공개시각/실제 활성 계약·정산·SSF 및 전체 공급원 UI/SSE는 미완료. 아래 B 미구현 표기는 초기 검수 이력이며 현재 fixture-scoped 구현 검증 범위와 구분한다. [후속 기록](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-B.md). R15-C/D 및 운영 gate 별도, exit VALIDATION_PENDING 유지.

**R15-A 후속(2026-12-12):** Fed/BoE/ECB의 명시적 공식 문서 intake 및 검수한 URL/date 목록 기반 durable scheduler, 독립 capture-bound review/promotion, 결정문별 event identity/PIT 및 migration0072를 구현하여 격리 검증했다. Backend 735 nonintegration 및 관련17 테스트 통과, Linux 이미지 domain/plan smoke 통과. 실제 원문 자동 발견·공급원 수집 및 독립 공개/발효 근거는 남았으며, 새 운영 승인은 없다. 아래의 A 미구현 판정은 초기 검수 이력으로 유지하되 현재는 구현/fixture verified 범위로 읽는다. [후속 기록](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-A.md). 다음 R15-B/C/D와 운영 gate를 별도 유지한다.

## 1. 판정 및 범위

**R15 검수 수행 완료 / Phase 2 exit: `VALIDATION_PENDING`.** R01–R14는 각 승인된 세션 범위 내 검증 완료(14/15), R15는 최종 증거 대조를 완료했으나 종료 게이트가 열려 있다. 15개 세션을 모두 검토했다는 사실과 모든 요구사항 완료는 다르다. R14의 승인 단축 시험은 다시 반복할 필요가 없다. 원래 [Phase 계획 §5](PHASE_PLAN.md), [기능 명세](../function/specification.md), [SEC](../tech-stack/security.md), [contracts §6–8](../tech-stack/contracts.md)를 그대로 적용한다. 본 검수는 최신 로컬 `98b459bd9e3172e1661972f897c09d416438f697`에서 수행했으며, 실제 운영·공급원 이용 허가·LIVE 승인과 구분한다. [R15 세션 기록](../../.ai-context/phases/phase-02/2026-12-12-P2-R15.md), [R01 상세 공급원 매트릭스](../../.ai-context/phases/phase-02/2026-12-08-P2-R01.md), [이전 현황](PHASE_02_STATUS_20261206.md). 공급원별 과거 실측은 해당 날짜와 범위에 한정한다.

## 2. P2.1–P2.8 및 계약 검수

| 항목 | 검증 근거 | 판정 / 남은 범위 |
|---|---|---|
| P2.1 / SEC-01/02/03/05 / §6 | 11/29 Session51 폐기형 Keycloak/Caddy HTTPS, OIDC/PKCE/opaque session, 권한·폐기, R10/R12 Owner HTTP/SSE | 격리 범위 검증; 실제 IdP, TLS, secrets rotation, 운영 zone 및 배포 별도 |
| P2.2 / FR-201–209 | 12/7 Yahoo volume 실측 28건, R03 400 fixture bars/PG17, PIT·invalidated/warmup, R09 UI | 부분; 실제 승인형 가격/재무/확정봉 및 원본 시각·세션 완결성 미검증. 합성/실시간 구분 유지 |
| P2.3 / FR-107,301–306 | MEXC REST+Protobuf, Binance QQQ, R04/R05 공식 macro/정책금리 검수 | 부분; Fed/FOMC·BoE/MPC·ECB 직접 결정문 수집과 실제 공개/발효 증거 통합 미완료. 네 소스 dummy 예외와 구별 |
| P2.4 / FR-211,307–310 | R06 SEC 후보/독립 검수/승격, R07 만기/휴장 보정·PIT·4상품군 YES/NO/UNKNOWN | 부분; SEC dummy 허용, 회사 IR 직접 경로 및 수정 공시의 완결성, 실제 거래소별 계약/세션 근거 미확보. Cboe 독립 importer 미구현 기록. 예상 일정은 확정 만기와 분리 |
| P2.5 / SEC-04/07 / §7 | 별도 scraper, mTLS broker, schema/size/nonce/lease/fencing, permission/revoke, reviewed DOM, R11/R12/R13 | 격리 검증; 실제 운영 egress/DNS/redirect/subresource/격리/인증서 교체 및 운영 비밀 차단 별도 |
| P2.6 / FR-111,210,401–404, FedWatch | R08, R11/R12/R14 및 아래 per-source | 범위 내 검증; DRAM 단위, 실제 자동 운영 및 공급원 grant는 별도 |
| P2.7 / FR-006 및 지표 정의 | 90 physical/103 logical 등록, R09/R12, fresh 54 Vitest 및 build | fixture 범위; 모든 등록 지표가 실제 데이터의 browser E2E를 통과한 것으로 주장하지 않음 |
| P2.8 / §8 / SEC-01/02/07 | R10 version/SSE/revoke/resync, R12 six-series browser, R13 recovery, R14 단축 75 SSE | 범위 내 검증; 다중 소스 동시·slow-consumer/backpressure/실운영 장기 부하 별도 |

## 3. FR 및 소스별 증거 매트릭스

`L1` fixture/contract, `L2` 실원본 수신, `L3` 격리 PG17/API(real, replay, fixture 명시), `L4` 통합 UI/SSE, `L5` 실제 운영·권한/지속성. R01의 상세 링크와 R02–R14의 후속 증거를 합쳐 분류한다. 미수집·STALE·UNKNOWN·미승인 상태는 정상 실시간 데이터로 치환하지 않는다.

| FR | 범위 / 기존 실제 증거 | 검수 판정 및 잔여 |
|---|---|---|
| 001–003 | registry, source/adapter grants, manual/reviewed paths, R02/R06/R11/R13 | L1/L3-fixture 정책 경계 검증; 모든 소스 실권한/운영 수집 별도 |
| 004–005 | 단위/통화/상품/UTC, TTL, correction, unknown, dedup, circuit R02–R08/R11/R13 | L3-fixture; 원본 단위/시각 미확인에 null/비거래 유지, DRAM 등 예외 |
| 006–007 | Owner API, snapshot, history, confirmed bars/PIT features R03/R09/R10/R12 | L3-fixture + 일부 L4, 전체 공급원 화면 및 실제 데이터 이력 미완결 |
| 101 | BTC Binance Spot 12/5 WS/REST gap recovery, 44→95, gap/dup0 | L3-real 당시 검증; 운영 및 전 공급원 L4 별도 |
| 102–104 | XAU/XAG/COPPER perps 12/5 PG/API67, gap recovery10 | L3-real; trade/snapshot/현물 구분 유지 |
| 105–106 | CL/BZ Binance 실수신, Yahoo Chart HTTP-only R02/R08 | Binance L3-real, fallback L3-fixture, 과거 Chart 수신; 실제 StreamFailure→Yahoo→복구 미검증. retired Yahoo WS 이력 전용 |
| 107 | MEXC NAS100 REST+Protobuf/PG/API/restart 12/6, QQQ REST 별도, NQ reference | L3-real 일부; session/live_verified 미확인, QQQ WS 14 frames 진단만, NQ collector 미구현 reference only |
| 108 | 6 symbols ×4 ratios, 12/5 24 HTTP200,48 observations, 일부 taker stale; R14 반복 fixture | L3-real/L3-fixture, 5분 주기/TTL600 유지 |
| 109 | Yahoo VIX 원본 지연 901.234–902.360s, closed-session history | L2/L3-real 지연 예외, TTL10·STALE/UNKNOWN·비거래. 실시간 대체 무승인 도입 금지 |
| 110 | 공식 Treasury 5종 ×3일 =15 저장, Yahoo 3M/5Y/10Y/30Y | Treasury L3-real, Yahoo intraday L1/과거 PoC; 일별 데이터를 장중값으로 대체 금지, 해당 경로 실제 검증 부족 |
| 111 | Toss 2Y 실제 값 12/5, mTLS review replay, R14 fixture, Treasury daily fallback | L2/L3-replay/L3-fixture, 900s cadence·receipt960s·원본 timestamp null 및 current grant 유지 |
| 201 | Yahoo NVDA/QLD volume 28 observations 12/7 | L3-real, 로컬 1Hz는 SIP/공급원 1Hz 보증 아님; 주가 별도 권한/원본 |
| 202–205 | trailingPE/forwardPE/PBR/ROE, R03 | L1/L3-fixture, ETF null, 실제 승인 재무 및 PIT 근거 미완결 |
| 206–209 | SMA/EMA/HIGH/LOW, R03 400 bars, R09 chart | L3-fixture, warmup/finality/adjustment/PIT; 실제 원본 확정봉 및 구간 검증 미완결 |
| 210 | SEIBro TOP50 15 scopes/750 rows 12/4–5 | L3-real, 승인된 거래 판단 조건/일1회/전체 시장 아님; all-source L4 및 운영 gate 별도 |
| 211 | R06 synthetic SEC 8-K/8-K/A, Exhibit99.1, 5 guidance rows | L3-fixture; 승인된 SEC dummy 예외, 직접 issuer IR 및 실제 공개/정정 완결성 미검증. 원본 변경 없이 reviewed promotion |
| 301 | Session15 BLS313+BEA169+Census152+retail15+FOMC16=665 calendar rows, R04 | L3-real 날짜 근거, 정확한 발표 vintage 별도 |
| 302 | BLS102(100 numeric/2 null), BEA GDP/PCE+Census retail | BLS L3-real, BEA/Census L3-fixture 승인 예외; 실제 release/revision/vintage 미확인 |
| 303 | FRED DFEDTARL/U, FOMC calendar; R05 rate role | L3-fixture FRED 승인 예외; FOMC 직접 결정문/공개·발효 증거 미완료(예외에 포함되지 않음) |
| 304 | BOJ effective37, policy PDF candidate quarantine1, R05 | effective L3-real, 결정문 L2/fixture, 실제 독립 검수 및 발효/공개 근거 미완결 |
| 305 | BoE IUDBEDR official CSV483; R05 | L3-real 관측일; MPC 직접 결정문 및 결정/발효 검증 미완료 |
| 306 | ECB DFR official SDMX30; R05 | L3-real 관측일; 공식 결정문 및 결정/발효 검증 미완료 |
| 307–310 | R07 projected quarterly expiry/holiday correction, reviewed 4-family YES/NO/UNKNOWN, DTE/PIT | L3-fixture; 예상 일정 승인 유지. 실제 OCC/CME/Cboe/Binance Options 계약·상품별 세션 및 SSF 근거 별도, Cboe importer 미구현 기록; UNKNOWN은 실제 확정으로 표시 금지 |
| 401–402 | DRAM 2개 실제 row/update GMT+8, reviewed replay, R08/R12 | L2/L3-replay/L4-fixture; USD/module 사용자 설정, 독립 단위 증거 미확보, 비거래 |
| 403 | CNN exact graphdata DynamicFetcher 12/4 HTTP200,1 observation/2524 graph; R12 | L3-real/L4-fixture; 승인된 fallback/실패/권한 조건 유지 |
| 404 | PizzINT actual JSON, DOUGHCON1–5 only, R12/R14 | L3-real/L4-fixture, 300s·비거래·대체값 금지 |
| 추가 FedWatch | CN 12/8 8/8 meetings,48 bins; pinned actual replay→mTLS/PG/Owner; archive 별도 | L2/L3-replay, archive L3-real/L4-fixture; CN only, >=6h/4 starts rolling24h, original time null/비거래; 운영 및 all-source L4 미검증 |

## 4. 승인 예외와 신규 면제 금지

| 구분 | 결정 |
|---|---|
| BEA/Census/FRED/SEC | Session28(2026-11-28) 사용자 승인 dummy-first. 실제 API 미준비를 이번 통합 개발 완료 선행조건에서 제외. 실제 운영/실측/키·연락처 승인으로 확장하지 않음 |
| VIX | 실제 Yahoo 약15분 지연. 10초 TTL 및 비거래·STALE 유지. 대체 실시간 소스 임의 도입 없음 |
| R14 | 2026-12-11 23시 승인 단축 formal `deadline_passed`,4485.084158s/900 checks/75 SSE. R14 승인 범위 VERIFIED. 24h `soak_passed`는 미통과, day-cycle/leak/실운영은 추후 운영 게이트 |
| 사용자 확정 수집 정책 | CN FedWatch only/별도 archive, Yahoo oil Chart HTTP only on actual StreamFailure, Toss 900s, PizzINT 300s/DOUGHCON only, CNN exact JSON, 개인·교육·비영리, 5 execution modes/LIVE OFF 유지 |
| 명세 잔여 기능 | FR-303/305/306 direct decision collectors, FR-211 issuer IR, FR-307–310 actual product evidence/importer, FR-110/202–209 data path proof 및 전 지표 통합 표시/계약 검증을 새로 면제하지 않음. 외부 권한 미확인 시 fail closed, 승인 범위 내 fixture/독립 검수 경로 검증부터 수행 |

## 5. 보안·기술 계약 및 운영 플랫폼

| 항목 | 검증 범위 / 남은 게이트 |
|---|---|
| SEC-01/02/05, §6 | 실제 폐기형 IdP/Caddy/HTTPS 이력, Owner 및 auth/revoke/PIT tests, secure/session boundaries. 운영 realm, secret/backup/cert rotation, MFA 실제 운영 미검증 |
| SEC-03/04, §7 | 격리 browser/worker/broker, allowlist, nonce/lease/revoke, tests and hosted isolation evidence. 실제 네트워크 zone/egress/DNS/host secret isolation 및 운영 TLS 별도; 신규 egress 허가 없음 |
| SEC-07, §8 | provenance/hash/permission version, stale/null/review, canonical replay/PIT, R11/R12/R13, R14. 거래·모델 artifact/주문 차단 전체 수용은 후속 Phase 별도 |
| SEC-08/09 | lock, static, hosted secret scan 이력, disposable recovery 및 R14. 현 로컬 commit hosted CI, 공급망/backup/PITR/운영 DoS 등 전체 Phase7 검증은 별도 |
| Windows native | fresh Backend/Frontend/PG17/browser tests; previous clock and DB connection failures preserved, clock screen/QPC and short smoke passed. 장시간 native 운영 검증 별도 |
| Linux container/WSL2 | real disposable PG17 and browser/worker, prior container RAW screen, WSL focused tests47, formal R14 shortened pass. Docker Desktop Linux와 일반 Linux/EC2 동일시 금지; 절대 UTC·재발·24h 미검증 |
| EC2 | time sync/service ownership, host/container separate verification designed; 실제 인스턴스 접근/배포/clock/egress/load 검증 없음 |

SEC-06/10, broker orders/MCP exposure, live execution are later-phase gates, not accepted here. No architecture extraction justified from the shortened R14. Do not alter authoritative UTC/monotonic, cadence, PIT, permission, source quality, or existing execution modes to force acceptance.

## 6. 이번 신규 검증 (로컬 실제 실행)

| 검사 | 결과 |
|---|---|
| Backend nonintegration `pytest apps/backend/tests -m 'not integration' -q --tb=short` | 731 passed,70 deselected,2 warnings,54.35s, exit0 |
| Backend Ruff check/format, mypy, schema | all pass,389 formatted files,179 sources, schema checked |
| Web Vitest/lint/build | 54 passed/11 files,19.82s; eslint, tsc, Vite build11.11s success; >500kB warning retained |
| R11/R12/R13 fresh opt-in disposable integration | `test_phase2_market_browser.py`, `test_phase2_collectors_integrated_db.py`, `test_phase2_recovery_db.py`, all3 passed/2 warnings/170.34s exit0. Existing test-owned synthetic source grants, real PG17/mTLS/HTTPS/Chromium and process recovery. No provider call or operating DB |
| Offline catalog/registry | 90 physical,103 logical (logical IDs unique, physical key=id, required metadata fields nonempty); 42 logical/31 physical source IDs, not active provider count |
| Hosted CI | latest #177 exact remote751c6e4 successful; not CI of latest local tests. #176 cancelled, #175 passed. No new hosted pipeline requested |
| R14 previous result | actual pinned d3d0e65, status/exit/ledger/samples and SHA evidence verified previous session; no repeat run |

No full 70-integration suite, fresh scraper suite or fresh production/provider call in this review. Historical scoped results retain their exact dates. No runtime source modifications; production files/infra/packages/workflows match remote main at entry. Git divergence and missing context copies are described in session record; no push or bypass of earlier safety warning. All test resources cleaned; pre-existing 16 containers/58 images preserved.

## 7. Phase exit checklist and executable next steps

| Gate | Decision |
|---|---|
| R01–R14 scoped development/verification | complete (14/15 acceptance sessions); R14 shortened exception only |
| R15 evidence/exception matrix | review completed, exit pending |
| All required functionality/indicator display and cross-source verification | remaining; registry presence and selected L4 not equivalent to all-source completion |
| Fixture/auth/reconnect and scoped §6–8, SEC-04/07 | verified within recorded isolated scope; check gaps on new paths; production separate |
| Explicit source exceptions and fail-closed policy | preserved; no new waiver or production activation |
| Local/remote publication and exact local CI | pending; existing remote safety warning, no bypass |

Recommended finite follow-up sequence (proposal, not user approval or completed implementation):
1. **R15-A / P2.3:** Fed/FOMC, BoE/MPC, ECB official decision document intake/review/revision/publication-effective date mapping and independent fixture/PG/Owner API/PIT tests. BOJ independent reviewed proof where approved; FRED actual API remains approved deferred. Do not invent official document timestamps.
2. **R15-B / P2.4:** verify issuer IR path and actual contract/expiry evidence ingestion gaps (Cboe independent importer/other contract families) against source policy, retain SEC fixture-first and projected vs verified DTE. No unauthorized provider access; use fixture/reviewed evidence and keep missing source explicit.
3. **R15-C / P2.2/P2.7/P2.8:** close remaining per-indicator display/source E2E and failure/UNKNOWN matrix for equity price/fundamentals/bars, Yahoo intraday Treasury and oil failover, SEIBro, macro, ratios and remaining sources. Reuse real historical proofs, fixture current blocked source paths, distinguish all-source UI coverage from live source authorization. Do not re-fetch already proven sources unnecessarily.
4. **R15-D:** re-run relevant regression/acceptance, final evidence matrix and non-destructive Git reconciliation/publish only through permitted authorized route; unresolved publication warning cannot be bypassed. Reassess Phase2 exit without weakening original plan. Phase3 remains historical Session93; Session94 continuation only after gate review. 24h, actual EC2/production identities, egress, provider rights, absolute UTC and operational acceptance remain distinct.

**Final decision: Phase 2 `VALIDATION_PENDING`; R15 review finished, R15 acceptance not yet verified.** No claim of 100% Phase completion or LIVE approval.
