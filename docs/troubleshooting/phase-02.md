# Phase 2 트러블슈팅

## TS-02-178 — idle-open SSE drain / REST disconnect / post-run evidence

- Linux disposable PG17 기존 plain Uvicorn에서 clients8 open/unread shutdown red95020 exit1: wait cancelled, tasks8/connections8/active8, 취소 후 0이 되어도 strict false. Windows 전용 아님. `DashboardDrainServer` pre-drain fence + authorized stream admission/idle wake/late invalidation 폐기 구현, timeout 불변. 첫 green 시도81518은 strict shutdown 자체 성공했으나 test의 total connections==8 가정 실패; idle REST keepalive를 active SSE cycle과 분리 계측. 39691 exit0, 양 arm entry17 connections/8 tasks/8 active SSE; wait/serve/lifespan 정상, EOF8/permit8/DB0/active0, fixture cleanup. 실제 write-block/packet partition/독립 Linux 자격/Windows 수리 아님. 83275 mypy narrowing failure는 state를 app 타입에서 먼저 취득하여 해결(29222 pass). [상세](../../.ai-context/phases/phase-02/2026-12-16-P2-R15-drain-postrun-evidence.md).
- REST 실제 H11 + scripted DB/loan red41033: disconnected identity 이후 불필요한 market stage 가능. 75341 green30(14 H11), 74062 scoped105 pass/3 integration deselect. Function-scoped bodyless GET watcher + between-loan check, active SQL owner 유지, 새 market loan만 차단. Direct-mode H11/실제 PG packet/disconnect/whole-request hard deadline 미검증. locked FastAPI0.165 기준, dependency version 변경 없음.
- DEFER post-run 기존 미지원 red71442, new offline binding/marker/hash/int exit validation. 44 planner pass45630, 관련76 pass57707. 합성 complete는 REVIEW_REQUIRED만, 독립 출처/운영 자격 증명 아님. 2026-12-16 사용자 Windows 고유 문제 운용 전 최종 테스트 이관; 기존 Windows TLS/shutdown/RSS 실패 보존, 플랫폼 중립 결함은 이관 아님. P2-DEFER-01..06 OPEN.

## TS-02-177 — isolation / strict shutdown / acceptance harness

- 2026-12-16 re-entry follow-up: exact functional `e2a832e` hosted [CI #211](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/49585000547) completed success; job152686433109 actual logs `test_broker_persistent_pin_fence.py ..`, `test_phase2_tls_rotation.py ..`, backend1340 pass/41 skip, full isolated Chromium scraper316 pass/2 skip. Sustained opt-in skipped. Corroborates scoped Linux TLS result; prior native Windows `IncompleteRead` cause/repair and local scraper57648 terminal remain unverified, no packet/long-run or qualified independent Linux acceptance. [Audit](../../.ai-context/phases/phase-02/2026-12-16-reentry-0130.md).

- Final3906 backend 1268 pass/1 fail/10 skip/102 deselected: unchanged persistent mTLS peer pin narrowing test, HTTP response body `IncompleteRead(0 bytes read, 53 more expected)`. Prior accepted scoped test evidence retained but current conflict open. No proven authorization bypass, no established link to earlier Winsock root cause; no retry-to-green/denial weakening. Scraper full result unverified, scoped tests and actual synthetic wire evidence only. Pinned runner lacks packet-control tools; true packet partition still required.
- New actual network-none Linux mTLS19696 exit0: unchanged broker, established/pending100 Continue old peer exact403/53bytes/close, retained peer same socket, DB0/errors0, strict shutdown0/0/[0]. Standalone `r15_linux_broker_pin_probe.py` shares extracted unchanged cert fixture; exact command in phase log. Does not repair Windows failure or certify current full regression/operating TLS.
- Uvicorn actual wait timeout을 내부에서 삼키고 정상 반환할 수 있어 기존 기능시험 pass와 정상 종료 구분 필요. Test-only strict wait/serve/listener/task/active count gate; controlled actual shutdown8 pass, 실제 internal-network PG17 Linux Direct/fixture Pool session31848 모두8→0/permits8/DB0/lifespan close. Cooperating peer only, 기존 Windows socket failure 재실행/해결 주장 없음.
- ABBA host per-arm 성공만으로 성능 실패도 exit0 가능(red9217); 기존 exact workload/pair thresholds 및 strict shutdown comparator, nonzero NOT_MET, numeric pass REVIEW_REQUIRED. Soak 마지막 원장 승격은 cleanup 이후로 이동, first clock failure sticky. 실제 독립 Linux/time/24h/packet partition gate 미충족.
- 고정 문서 generic browser context no-hop/WS/setup fence 및 brokered worker zone/security config red/green. 실제 Dynamic loopback trap0 및 Stealth callback 미검출 실패 보존; Stealth passive no upstream JS + exact original bytes로 changed-path actual trap0. 운영 gateway/TLS/DNS 또는 PizzINT egress 증거 아님. [실행 결과/제약](../../.ai-context/phases/phase-02/2026-12-16-P2-R15-isolation-shutdown-acceptance-harness.md).

## TS-02-176 — current source/adapter grant parity

- 미래 verified_at 및 공백/탭/줄바꿈 근거 허용이 write/read/SSE/inventory마다 달랐음. 실제 dashboard red15826 1 fail, green72551 1 pass. Official red57029 8 fail/1 pass→58410 13 pass, 실제 PG69312 1 pass; market red84469 8 fail/2 pass→18923 10 pass, 실제 PG93921 1 pass. 현재 DB 시각과 nonblank evidence 검사를 추가하되 PIT/권한 action/audience/version/원문 보존. SQL collation별 전체 Unicode 공백 검증 아님.
- 0024 SEIBro adapter evidence는 read 역할에 비공개: 0077 generated Boolean에만 SELECT 부여, raw evidence SELECT InsufficientPrivilege 확인. Actual populated 0076→0077 54202 1 pass18.39s, 이전 검수 row 동일/false 및 정상 fixture 복원, SSE resync/refresh와 inventory 검증. Fresh head33513 1 pass. 전체 backend1236 pass/static/schema pass; 운영 migration/새 provider/grant/host 설정 없음. [실행 및 판정](../../.ai-context/phases/phase-02/2026-12-16-P2-R15-current-grant-parity.md).

## TS-02-175 (2026-12-15) — source admission / reviewed ledger

- BLS legacy explicit CLI separate reservation bypassed scheduled leader/slot/circuit; missing POST wire SHA red77087. Shared poll report and immutable provenance, actual disposable PG65145 validates slot/quota/429/rotation/late result/PIT. Equity old health/failure overwrote stronger current state red30292 (2 fail); source-locked grant/circuit fence, related71 pass, actual PG68410 late429/rotation pass.
- Expiry malformed JSON and pinned bundle mismatch, future/blank grant permitted by insufficient predicates: strict parse, explicit read-only historical/current ledger compare, current DB verification evidence fence through storage/calendar/SSE. First full82219 2 failed from old fake returning datetime instead of new SQL boolean; corrected mock, targeted14 pass, final71136 1213 pass. Actual combined PG65145 2 pass, R07 PG/Chromium72392 1 pass74.09s with prior zero-task Uvicorn graceful timeout warning; native issue not re-diagnosed. Web99/build pass with existing chunk warning. [Detailed evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-ledger-admission.md). No provider IO, no actual rights/operating/independent Linux acceptance, Phase2 VALIDATION_PENDING.

## TS-02-174 (2026-12-15) — SSE memory attribution / native transport

- Weakref regression: 32 actual generator polls with synthetic authority, max2 SnapshotState alive, zero after close; 3 iterator tests and related23 nonintegration tests pass. New test-only MemoryProbe separates GC-reclaimable objects, logging/pytest capture, per-allocation file/line and post-client/server state; no clearing logs or suppressing failures.
- Actual disposable PG17 two-source/two-stream session90629 pass102.72s, 8 cycles64.015s, final permits8/DB0. After client close GC tracked SnapshotState/AuthorizedSnapshot0/0, server stop traced824634 B. Largest persistent site CPython Proactor read buffer393558 B, linecache151989 B, log capture also contributes. Actual native graceful timeout 0/0/[2] persists. No whole-process leak-free claim.
- Native Windows unchanged natural matrix300 cases: 298 pass, one Proactor peer FIN WinError10022, one separate Selector FIN notification timeout, all cleanup confirmed. CPython3.12.10 socket.shutdown error after protocol callback skips close/detach; injected Uvicorn test corroborates zero-task wait_closed timeout mechanism. Underlying Winsock trigger unproved; no host/stdlib/loop workaround or runtime modification. [Detailed evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-sse-resource-diagnostics.md). Phase2 VALIDATION_PENDING; P2-DEFER gates unchanged.

## TS-02-173 (2026-12-15) — integrated runtime correctness / teardown

- ECB/BOJ wire provenance/strict shape/unit/status/source filter; actual 62212 58 rows/HTTPS UI/SSE grant revoke/reapprove. Equity v1 date-only new finality unsafe, v2 exact original review+generation+grant binding, PG exact/changed/rotate 및 impacted R03 pass. Expiry checked same-contract conflict unsafe definitive classification/DTE: shared conflict fence, PG revision/PIT/revoke.
- Official/document/PizzINT late errors/success stale slot/circuit: reservation+grant/circuit prefetch/admission; real PG three process exit17 and recovery36936. SSE failed send/cancel omitted iterator close: red90064 2 fail, green93428 22 pass. Playwright standalone sync readiness20409 reproduces pending task/TargetClosedError without browser; async preparation9 pass39188. Distinct Windows Proactor10022/Uvicorn transport timeout cause not established.
- Sustained first41950 fixture expected not_due, real fail-closed busy duplicate; corrected to allow busy/not_due with forbidden callback, 2017 64s 8 cycles/two streams, DB authority fault/recovery pass, 8 permits/0 DB connections, shutdown 0 app conn/tasks but 3 asyncio transports, traced memory 189060→1541436 bytes; no leak-free claim. Broker established pin narrowed baseline37036 2 fail, current pin body pre/post recheck93161 2 pass; restart-only operational contract unchanged. [Detailed commands/actual raw evidence and remaining](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-integrated-runtime-pass.md).

## TS-02-172 (2026-12-15) — 실제 BLS 및 dedicated SEIBro 경계 결함

- BLS Results null/list AttributeError, malformed value/duplicate group/JSON 허용: strict shape/value/UTF8/JSON/identity encoding 검사로 fail closed. red91772 8 fail/4 pass, 94188 39 pass. 동일 receipt 105행 이전 page30이 CPI만 표시: 정확한 BLS 월간 키만 기간 내림차순 tie break, 기존 PIT/권한 유지. 실제 53124 105 저장/30 표시/철회·재연결 pass.
- SEIBro 예약 교체/만료/circuit 재검사 누락: launch 직전 및 stage/promotion 직전 exact slot/version/clock/current grant/circuit 검사. 실제 폐기 PG process exit17 및 다음 fixture slot 복구32197 pass. 즉시 취소/실제 provider/elapsed24h를 주장하지 않음.
- 최초 Ruff E501 및 mypy output annotation 오류 수정, full1154/Web99 pass. 독립 Linux blocker는 동일 boot/clock 재확인으로 유지. [원시 증거와 실행 절차](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-bls-seibro-evidence-pass.md).

## TS-02-171 — OIDC 실패 경계/MFA와 실제 browser WS 격리 (2026-12-15)

- OIDC red13349 12 fail(잘못된 토큰/nonce/state/JWKS 예외500 등); 입력 및 오류 정규화, 외부 교환 전 state commit, 62753 12 pass. 실제 IdP38516 준비 실패, 40599 wrong OTP까지 통과/정상 OTP 실패, fixture raw secret representation·준비 timeout 조정 후42211 모든 단계/cleanup pass. 실제 elapsed expiry/운영 IdP는 미검증. Browser 55869/6069 watchdog에서 동기 route.close pending, 정확한 내부 deadlock 원인은 미확정; 세 adapter sticky capture 거부/무연결/무fallback 및 teardown 재검사, unit77563 13 pass, 실제 격리45526 pass. BLS fixture CRLF와 expiry typing 오류 수정. Worker1 비의도 integration70830 중단, 해당 폐기 PG17만 5672 정리. [정확한 명령 및 실패/재검증](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-auth-isolation-actual-followup.md).

## TS-02-170 — 실제 Treasury browser, source inventory 및 Linux 증거 준비 (2026-12-15)

- 실제 Treasury XML→PG17→HTTPS Chromium 5 tenor/PIT/revoke 시험 통과61337, Uvicorn 종료 grace 초과 경고 보존(0 running tasks, 종료 성능 미인증). 신규 inventory 재실행1632의 synthetic fixture DB 시각 사용 시 host UTC future availability 거부(기존 guard 정상 작동, 시계 차이 원인 미확정); production guard 변경 없이 양쪽 시각보다 과거인 시험용 입력으로 수정 후45830 2 pass. 전체84253 1037 pass/1 fail(new loopback HTTPS response premature close), test-only HTTP/1.1 framing/Content-Length/buffering 수정 후 동일22992 1038 pass/10 skip/91 deselected. 실제 close 원인 미확정. 명시 CA/pin 교체 시험 및 Linux planner의 차단 판정은 운영 권한·시계·성능 통과 아님. [명령·오류·재검증·blocker](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-completion-evidence-pass.md).

## TS-02-167 — ECB 실제 본문 중복 navigation / BoE 공식 RSS 경로 (2026-12-15)

- ECB 실제 문서 제목 2개(324 undated menu, 521 dated body)로 기존 identity false. ECB만 날짜 없는 heading 제외, 정확한 인접 날짜 및 날짜 충돌/후속 금리 문맥 검사 유지; red3207, scoped88 pass69181, 실제 재검증7788 pass. BoE 이전 HTML 302는 이력 보존; 공식 RSS 안내의 News RSS 실제 50항목 중 2후보, canonical 본문 회의 종료 11/4와 발표11/5 구분. 고정 RSS/정확한 URL/summary·minutes 동일 명시 날짜로 구현; 실제 재검증57702 pass. Zero-padded 연도 validator 격차 red84212 후 기존 exact URL validator 재사용. 초기 MockTransport consumed stream 14 fail은 test ByteStream 수정 후110 pass, 초기 static F841/F821 test 위치 오류 수정 후 전체1001 pass. [증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-official-policy-followup.md).

## TS-02-168 — 정정 재확인·populated migration·Pool History 후속 (2026-12-15)

- 실제 격리 PG17 기존 0075 inbox4/cursor6 보존 및 0076 음성 제약, ECB 빈 feed/회전/URL 이탈·복귀/current grant, 새 BoE 본문/발행일/충돌/중복/오류 검증: 37662 1 pass87.60s, 최종90154 1 pass110.10s. Worker 소유 session 읽기 거부는 원 소유자에게 결과 회수, 테스트 재실행으로 우회하지 않음. History opt-in Pool 4271 1 pass53.34s. 권한/시간/성능 수용 기준은 불변. [증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-official-policy-followup.md).

## TS-02-169 — R15-A legacy capture/review clock guard 재발 (2026-12-15)

- 실제 폐기 PG17 legacy serial 37940 1 fail/2 pass: wrong capture ID 검수에서 기대 capture evidence 대신 source permission or capture time invalid. 해당 guard 최초 operand 미기록으로 시계 차이 원인 확정 불가. 테스트만 기존 DB now() 주입 및 미래 first_seen 거부 추가; 같은 3개 시험21677 모두 통과59.45s, Ruff 통과. 운영 clock/guard/PIT 불변; 이전 실패 보존, 절대 UTC/장시간 적격성 이관 유지. [상세](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-official-policy-followup.md).

## TS-02-165 — 실제 공식 문서 layout 및 보도자료 빈 feed (2026-12-15)

- Fed 공식 calendar 실제48 후보, 실제 statement 첫1500자 navigation으로 identity 실패. 유일한 정확한 standalone 제목/인접 명시 날짜/후속 rate marker로 수정, 실제 동일 두 번째 응답에서 old false/new true. Fed 두 raw SHA 차이, Last-Modified/length 동일로 의미 정정 증거 아님. ECB actual RSS15/0 정책 후보, 정상 nonempty RSS2의 무관 항목만 있을 때 empty tuple 허용, malformed/empty channel/인식한 유형과 URL 불일치는 차단; 실제 재검증 pass. BoE old302 /error/404.html, distinct official list200/163 anchors0 candidate, 실제 discovery blocked; 발행일→회의 종료일 추정 금지, endpoint 교체/리디렉션 추적 없음. NVIDIA RSS20→1 canonical body actual pass, 기존 parser 유지. [수치·해시·조건](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-audit-revisions.md). 실제 수집/저장 권리 미승인.

## TS-02-166 — 동일 URL 재확인 중복·cursor 및 fixture interval (2026-12-15)

- 기존 new-only scan은 동일 URL 정정을 재수집하지 않음. --recheck-revisions opt-in, current index 내 known URL 순환, 기존 source slot/circuit/current grant, migration0076 source-scoped full URL hash cursor, raw hash 동일 historical duplicate, 변경본 independent review_required만. 실패·revoke cursor/inbox 불변; A→B→A occurrence 별도 chronology는 아님. 실제 Fed raw bytes variation에도 의미 정정 추정 금지. 최초 확장 PG fixture 정확한 예약 delta=6h assert에서 6h+1µs 실패(별도 clock_timestamp SQL); test-only delta≥6h 및≤6h+100ms로 수정, 동일 전체 fixture session4243 1 pass91.93s, runtime cadence/guard/시간 기준 불변. 최초 in-progress Ruff E501 수정. [증거](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-source-audit-revisions.md). 시간/Pool 최종 이관6개 유지.

## TS-02-163 — 공식 문서 discovery/부분 실패 및 Phase2 잔여 UI (2026-12-15)

- 자동 신규 문서 발견은 고정 공식 index4개 및 정확한 URL/종류/명시 날짜·본문 근거, current grant의 양방향 중복/충돌, RSS2/DTD 금지, existing 6h reservation/permit/circuit/inbox만 사용. 잘못된 index/본문, HTTP429/403/redirect, revoke/rotation 시 저장/승격 차단. --discover one-shot 일부 실패 후 나머지 source 계속 검사하고 exit1, legacy explicit 동작 유지. 실제 PG17 합성 four-source 1/1, Fed/IR review/PIT 통과. 최신 unseen 문서 실패 시 같은 slot 우회 없음(뒤 후보 지연 가능), 실제 index layout/coverage 및 same-URL 자동 정정은 미검증/미구현. Initial Ruff I001/E501/B023 수정; ratio 제품/품질 fence, options pinned paging, available_at/proof 표시. Frontend test TS2353 ByRoleOptions exact→동일 이름 regex 수정 후 전체99/Chromium5 pass. [상세 로그](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-document-discovery.md).

## TS-02-164 — 기존 R15-B fixture capture/review 시각 도메인 차이 (2026-12-15)

- 기존 통합 serial session40219에서 R15-A/BOJ/SEC 3 pass, R15-B 1 fail: second_rid=approve(revised), document_store.py182 PermissionDenied source permission or capture time invalid. eligible grant absent OR candidate.first_seen_at>DB clock, 최초 operand 미기록으로 원인 소급 입증 불가. 기존 Windows host capture UTC와 PG PIT/session clock 불일치 가능성. 시험에 한해 기존 DB now()를 capture clock으로 주입, 실제 inbox/eligible grant/version/capture<=DB 진단(운영 검수 guard 그대로). 동일 R15-B session70969 1 pass41.93s. Host/DB bracket DB 앞섬0.750117..0.851627s(최초 가설과 반대 부호), eligible version2 및 DB-capture+0.229533..4.533774s. 시각 차이는 재시험에서 실제 측정했으나 최초 실패 원인이나 절대 UTC/장시간 안정성을 증명하지 않는다. 기존 실패 보존, runtime/host 시계 변경 없음, 이관6개 유지. [증거 및 명령](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-document-discovery.md).

## TS-02-162 — History 페이지 권한 오류 및 sparse 필터 처리 (2026-12-15)

- 기존 상세 화면은 최신200건만 가져와 기간을 필터링하여 과거 구간 누락. FR-006 서버 기간/품질/커서 조회 도입. 최신 PIT-visible revision 이전에 필터링하면 과거 유효 개정이 재등장하는 위험, 시각 기준만 고정하면 late commit 누출 위험 때문에 최신 revision 이후 filter와 committed series_version watermark를 결합. 품질은 Python 기존 display policy를 재사용하고 최대1000 후보 소비 기준 continuation(빈 페이지 포함). 초기 review에서 PermissionDenied가 ValueError 하위 클래스여서 신규 inner catch가 권한 거부를400으로 바꾸는 결함 확인: 명시 재전파 후 실제 PG17의 nonowner/revoke403, session401, rotation400 검증. 초기 Ruff E501 2건 SQL 줄 분리 수정. [상세](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-history-pagination.md). 실제 부하·시간 신뢰성/Pool 최적화는 이관 유지.

## TS-02-161 — 사용자 승인 시간 의존 검증 이관 (2026-12-15)

- TS-02-158~160의 WSL/Docker 시계 이상은 현재 개발 환경 제약으로 기록하고 원인 추가 추적 및 실제 성능·최적화는 다른 Linux 환경으로 이관한다. 나머지 Phase 2 개발·비시간 의존 검증 계속. [P2-DEFER-01~06 필수 체크리스트](../development/PHASE_02_DEFERRED_FINAL_VALIDATION.md)는 최종 개발 종료 전 반드시 실측/판정. 원래 실패 및 R14 단축 결과, runtime 안전장치/수용 기준, Pool NO-GO/default Direct 유지; 시간 환경 미적격/최종 성능 NOT MET. 별도 호스트/운영 권한 승인 아님.

## TS-02-160 — authorized timesyncd stop/start comparison fails (2026-12-15)

- User approved WSL Ubuntu timesyncd temporary stop/start only. Actual session7003 complete/exit0 (collection/restoration, not clock pass); A/B/A2 each90s mono−3.082/−2.551/−3.916%, max wall step1.225/1.543/1.569s. B inactive/dead/MainPID0/enabled, implicit Hyper-V Y, tick changes9676→10786us while inactive, Docker B common jump1.543221s matching within0.678us. Windows300s relative pass, all guest traces fail rolling and original limits. Active/running/enabled restored PID9466, host/AdGuard and existing containers unchanged. Stopping daemon alone insufficient, exact writer unknown. New offline reviewer/109 tests pass, no workload or min4. [Detailed evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-timesync-aba.md).

## TS-02-159 — shared WSL2 guest clock discipline anomaly (2026-12-15)

- Same kernel boot ID WSL/Docker, hyperv_clocksource_tsc_page, implicit time integration and guest timesyncd active. Read-only adjtimex tick9728us nominal10000, freq−21.90ppm. Earlier Windows hardware clock event+2054.598s not proved causal. New 90s numeric trace, Windows mono−0.006122%/wall max0.015739s, WSL−3.262801%/1.099088s, Docker−3.163983%/1.099087s. Matching guest steps at19:24:45 and19:25:19, BOOTTIME−MONO <3us net, variable nominal10s block rates. Strong shared adjusted-clock anomaly, time writer unproved, no AdGuard attribution. Trace process exit0 not qualification. 37 focused tests/Ruff pass; no host changes or Pool workload. [Evidence and proposed controlled next step](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guest-clock-discipline.md).

## TS-02-158 — CI #192 lexical false positive; inventory diagnostic stopped by guest time recurrence (2026-12-15)

- Exact local historical Gitleaks report comparison (83089) confirms captured 19-character text is ordinary slash-separated HBA, TLS and certificate terminology, not an API credential. Independent worker reviewed same prose and runtime literal absence. Original/rephrased stdin exits1/0 (5947); one document phrase changed, no scanner config, ignore, range, history or credential change. #192 failed history retained; #194 secret-scan pass different range.
- Test-only --inventory-profile actual33072 exit1 at seed clock check before app startup or workload. Relative monitor298 checks wall step1.310476s; WSL NTP offset+1.310475s then+1.336089s, no journal entries in queried interval; no proven time writer. Matched30s native Windows exit0 rate+0.001855%/step0.014241s; WSL exit1 rate−3.939795%/step1.348233s; Docker exit1 rate−3.927714%/step1.348237s. Shared guest anomaly, not evidence of Pool performance. No remediation without host authorization, no retry to green. Latest lazy stats gate and unit verification102 pass/Ruff; no valid actual inventory report, unchanged runtime/default Direct/NO-GO. [Detailed evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-inventory-clock.md).

## TS-02-157 — remote main CI secret scan failure reproduced (2026-12-15)

- CI #192 run 49499854280, secret-scan job 152387250328 step3, exit1 and one finding in 20-commit range; other three jobs green. Pinned local no-network read-only gitleaks scan same range reproduced generic-api-key in pool-rotation log line20 at 9fa68a97; only safe detector/location retained, no raw match. Actual secret vs false positive unresolved; do not suppress, rerun to green, publish pending source or rewrite history. PR #4 prior CI #193 passed separate context-only range, not main remediation. [Audit and exact commands/scope](../../.ai-context/phases/phase-02/2026-12-15-reentry-evening.md).

## TS-02-156 — guard batch mixed-load adoption screen NOT MET (2026-12-15)

- Test-only `--guard-profile` actual44375 exit0/all4 functional+relative clock pass, baseline/batch/batch/baseline all max4 same workload; each480REST/72commit/15 absent rollback/576SSE/240polls/8 permits/DB0, physical80. Guard median Snapshot gains53.14/50.19%, History38.32/37.96%, measured wait count p50/p95/max4→3, no raw minimum. Reader queue waits2005/1508/1695/2225ms. HTTP p95 Snapshot248.670/281.690/325.006/279.231ms(+13.28/+16.39%), History254.744/232.774/241.775/217.178ms(−8.62/+11.33%), both candidate pair screens fail. 3596 clock checks/max step0.042ms, no timed errors/bad returns; 99 focused tests/Ruff pass. Prior microdiagnostic equivalence retained; no proven causal mechanism for tail, no runtime adoption/threshold relaxation/host changes. Next unchanged-pool inventory/cadence/resource/tail diagnosis, original formal performance gate NOT MET/default direct/NO-GO/Phase2 VALIDATION_PENDING. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guard-profile.md).

## TS-02-155 — fixed SET LOCAL batch candidate equivalence / adoption deferred (2026-12-15)

- Test-only PG17 `r15_linux_guard_batch.py`: first28808 exit1 after10 checks due public schema denial on lock fixture, corrected fresh dedicated fixture schema/minimal grant only. Actual94956 exit0/20 checks, both roles 2 SET results/1s GUC/rollback4s/3s restore/IDLE/RR, invalid first/second22023, per-statement1s behavior, 57014/55P03 around1s (lock diagnostic statement3s), actual wait4→3, invalid second and CONNECT revoke both roles no yield/discard/new PID; exact batch response loss24B after INTRANS, own6.002s discard/no rescue/new PID, DB0/relay0. Same warm backend interleaved 2400 guard ops: Identity p50 764.2→644.901us/p95 1896.601→1415.201us, Reader1077.701→783.201us/p95 2712.901→1853.901us. Median absolute savings119/295us, no actual mixed-workload causal evidence, adoption deferred. 94 tests/Ruff pass, original source/host unchanged, fixtures removed. Loan-level, not complete HTTP/SSE/clock/native/packet qualification; combined6s generator cap tighter, no security/reset weakening. Next controlled max4 baseline-vs-candidate monitored fixed-work profile, then decide runtime patch; prior uninstrumented gate NOT MET/default direct/NO-GO/Phase2 VALIDATION_PENDING. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-guard-batch.md).

## TS-02-154 — fixed-work monitored stage diagnosis / driver wait cost (2026-12-15)

- Test-only `--balanced-profile` actual98200 exit0/all4 functional+clock pass, fixed480REST/72commit/15 absent rollback/576SSE/8 permits/DB0 each. Physical1512/80/80/1500, p95 Snapshot547.286/536.809/510.576/637.241ms, History504.258/419.641/588.761/710.204ms. Pairwise diagnostic p95 개선1.91/19.88%,16.78/17.10%, churn94.71/94.67%, clock4112 max step0.068ms. VM average CPU18.50/8.59/9.04/18.89%, runner cores0.778/0.441/0.462/0.779, no sustained VM saturation measured, cgroup/actual Windows/PG CPU unavailable. Market queue3010/3007ms, P2 slowest History checkout269.945/485.421ms vs P3 slowest History checkout0.115/493.619ms and guard/SQL/commit dominating. Quantiles not additive; multiple bottlenecks. Separate actual wait cost30229 exit0 1600 real/16000 synthetic, same-session both real6s, p50 wall+4.8us/mean CPU−0.081us, synthetic cap median+0.5us, large intrinsic cap cost unsupported; not zero overhead guarantee. 94 tests/Ruff pass; no runtime/host changes. Profiled numeric gates met but prior uninstrumented failure retained, next controlled fixed SET LOCAL batching verification before production change, no authority/reset/deadline weakening; default direct/Pool NO-GO/Phase2 VALIDATION_PENDING. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-balanced-profile-wait-cost.md).

## TS-02-153 — post-deadline monitored ABBA performance gate NOT MET (2026-12-15)

- Actual43943 exit0/all4 functional+relative clock pass, unchanged bench/monitor, driver3.3.9 binary. D/P/P/D physical1518/80/80/1420, p95 Snapshot513.060/800.806/692.360/1370.784ms, History402.071/664.271/635.096/1361.429ms; REST480/480/480/466, each72 commits/15 absent rollback/576 SSE/8 permits/DB0. Clock4332 samples/max step0.120ms/no fault. Pair1->2 connection reduction94.73% but p95 +56.08/+65.21% FAIL; pair4->3 descriptive p95 -49.49/-53.35% and reduction94.37% but unequal realized work, not matched acceptance. Direct writer/connect/seed variation and market queue waits4533/3919ms vs previous2157/1802ms; do not infer 6s deadline causality or average away failure. No timed pool bad return/connect error; existing blackhole remediation scoped pass retained. No runtime/host change, all fixtures removed. Next stage profiling with clock guard and equal workload, no security/reset/timeout weakening, longer load/image/CI/UTC/operating gates. Default direct/max4 experimental/NO-GO, Phase2 VALIDATION_PENDING. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-post-deadline-balanced.md).

## TS-02-152 — owned driver I/O deadline / autonomous established-flow recovery (2026-12-15)

- TS-02-151 baseline failure retained. Scoped `_PoolConnection.wait` pinned psycopg3.3.9 per generator6s cap/shorter caller, `_WaitTimeout` closes physical connection in owner thread then generator, sanitized error/no retry/reuse, explicit close_returns false and skip rollback/reset on already closed. Existing SQL/guard/authority/direct defaults unchanged. Min driver3.3.9 metadata only/offline lock check, Ruff/strict mypy187 files/native86 tests pass. Actual Linux23240 exit0: same established-flow ACKing relay drops11 client bytes SSE own terminal5.990s, competing5032.048s; History PG server abort5.008s/116 response bytes lost/own HTTP5036.003s, old flow/PID gone before restore, new PID/same app/pool, ledger4/401/DB0/permits8/relay0/no fallback/no rescue. Actual lease-check30558 exit0: COMMIT response/request loss committed yes/no6.011/6.005s; rollback response loss6.002s original primary/no commit; reset response loss6.006s commit preserved; body1/auto discard/new PID/DB0/no rescue. Not packet-level partition or whole HTTP deadline/automatic disconnect cancel/continuous UTC/native PG SLA. Original fixtures cleaned, host unchanged. Post-change monitored ABBA/long load/remaining regression/rebuilt image/CI/operating gate required; default false, Phase2 VALIDATION_PENDING/Pool NO-GO. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-io-deadline.md).

## TS-02-151 — established reader payload blackhole, autonomous response deadline NOT MET (2026-12-15)

- Test-only `r15_linux_pool_blackhole.py` session98237 host exit0 **diagnostic only**, autonomous_deadline_passed=false/explicit_rescue_required=true. ACKing relay retains established sockets (not packet-level blackhole); reader fixture tcp_user_timeout3000ms/keepalive2/1/2. SSE bidirectional mode dropped11 client bytes/0 reverse, same PID/two sockets/held lease, pending6.000305s; competing REST5032.023964s. Actual blocked History response loss PG statement_timeout log1/aborted state5.020382s, 116 response bytes dropped, HTTP pending7.001158s; no close/new accept. Reset explicitly rescues SSE terminal+EOF9.717ms/History5039.319ms then same pool new PID/fresh versions2/3/4, revoked401/direct writer healthy/ledger4/DB0/permits8/relay0/no fallback. 78 regression tests/Ruff pass; no host/runtime change, all fixtures removed. Finite lower bounds, not indefinite hang or SLA. TCP/SQL/acquire timeouts insufficient for missing app response; no claim true packet-level partition or direct comparison. Next owned client I/O deadline/hard discard/commit-unknown/no retry and safe cleanup, not abandoned sync thread. Re-test without external rescue before operating acceptance. Phase2 VALIDATION_PENDING/default direct/Pool NO-GO. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-established-blackhole.md).

## TS-02-150 — actual BFF password rotation / admission fence (2026-12-15)

- Test-only `r15_linux_pool_rotation.py` actual isolated PG17/Linux/locked wheel max1 per role, session21869 exit0 five cases. Password-only negative control: old login denied2/new login success2 yet old authenticated direct SQL2 and old pooled HTTP200 with same PIDs (expected limitation). Fixture gate rejects10 fresh requests503/no-store incl health, terminate4 exact old role PIDs, open SSE terminal/EOF2.012s, old pool closed/DB0, pending revoke rollback. Actual old and mixed credential startup fails5.016/5.032s, no state pool/DB0. New app/pool under closed fixture gate, distinct PIDs/stale DSN denied2/old login denied2; open after verification, REST/SSE fresh version3/exact ledger/outbox/dedup/revoked401/spare valid, final DB0/permits8/no fallback. 78 nonintegration tests/Ruff/format pass. Production must fence/drain/terminate BEFORE rotation; negative control intentionally opposite only in fixture. Actual ingress/secret delivery/multi-process/HBA/TLS/other role rotation not verified; no runtime/host changes. Original services preserved, all fixtures disposed. Phase2 VALIDATION_PENDING/default direct/Pool NO-GO. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-rotation.md).

## TS-02-149 — actual pooled PostgreSQL crash / backend / reader TCP recovery (2026-12-15)

- Test-only opt-in `r15_linux_pool_recovery.py`, pinned PG17/Linux/locked wheel/internal network, max1 per role (test only), host fixed owned-container crash/start protocol. Actual35270 exit0 five cases: active identity/market backend terminate57P01→503/0.106s then new PID/fresh200; same container SIGKILL137 not OOM, restart same mounts/cluster/new postmaster, committed VIX ledger intact/unfinished absent, revoked401 after recovery, same app/pool. SSE terminal1.377s after crash ACK, outage503~2.01s, SQL ready2.465s, fresh REST2.829s [503,503,200], library 10s reconnect budget expiration observed during outage. Reader reset SO_LINGER abort and startup drop cut existing and fault NEW startup (not established-flow blackhole), terminal2.018/2.019s, outage503~2.01s, restore0.311/3.032s; identity PID/postmaster unchanged/direct writer healthy/revoked401/new reader. Final ledger6/permits8/DB0/relay0/no exact DSN fallback. 78 nonintegration tests pass/Ruff/format/diff pass. All owned fixtures removed, AdGuard ON/host unchanged. No production defect proven, no continuous UTC or SLA. Next credential rotation fence, established-flow blackhole/client disconnect limits, longer monitored load/image/CI/operating gates; Phase2 VALIDATION_PENDING/default direct/Pool NO-GO. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-pool-recovery.md).

## TS-02-148 — actual PG cancellation and held-lease lifecycle close (2026-12-15)

- `r15_linux_pool_faults.py` opt-in isolated real PG17/Linux BFF pool (test max1 per role/queue1). Actual90384 exit0, six cases pass: observed-active identity server cancel57014/2.588ms, market libpq cancel_safe57014/3.361ms; INERROR→rollback/reset/clean same PID, committed session contamination cleared. Actual blocked Snapshot identity and History market cancel503/no-store then fresh200 (8.468/7.663ms); open SSE poll cancel terminal resync/EOF5.593ms, fresh version3/exact invalidation. Actual lifespan exit with two held roles and two observed queued loans: waiters/new borrowers PoolClosed, state None/post-exit ASGI503, retained SQL still works until return (library contract), then physical closure, uncommitted revoke rolled back and DB0/permits8/no exact DSN fallback. Close0.133s is not a bound on outstanding borrower lifetime nor immediate credential revocation. Exact VIX ledger/outbox/version3. 45 nonintegration tests pass and Ruff/format/diff pass; all owned fixtures removed. No runtime/host change; actual backend termination/restart/TCP/rotation/long run/continuous UTC and production gates remain. No client-disconnect cancellation guarantee. Phase2 VALIDATION_PENDING, default direct/Pool NO-GO. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-active-cancel-close.md).

## TS-02-147 — in-run clock guard and complete balanced diagnostic (2026-12-15)

- Test-only dedicated RAW/mono/UTC sampler ~0.1s, sticky fault, 5s gap/2s boundary, workload span/rates, watchdog cancel and indexed process+functional+clock report gate for balanced; no production timestamps/guard/reset change. 33 unit tests and Ruff/format pass, real Linux smoke603 checks/60.012s/18us pass, injected diagnostic−2s fails with cleanup; serialized replay64023 verified exit1/3 separate records, no OS clock mutation. Worker3 independent design/final static reviews, no critical issue, sync SQL cancellation limited. W32Time stopped but Cloudflare stripchart5 actual responses −43.547..−44.173ms, WSL NTP offset−68.448ms, Docker/Windows bounds only, absolute continuous UTC unverified. AdGuard ON. Monitored ABBA37354 host exit0/all4 pass, each480REST/72 commits/15 rollback absent/576 SSE/CONNECT-only503 EOF restore200/401/auto close8 DB0, physical1514/80/80/1518, Snapshot p95482.626/339.219/320.166/370.911ms, History434.537/328.232/283.191/367.686ms. Forward/reverse p95 improvements29.7/13.7%,24.5/23.0%, churn94.72/94.73%; proposed thresholds met in diagnostic, not throughput/SLA/production proof. 3935 checks max step0.046ms, no clock fault/future availability. Both prior failure and regression retained. All fixtures removed, same original services, no settings changed. Phase2 VALIDATION_PENDING, default direct, Pool NO-GO; next actual pool cancellation/restart/rotation/longer guarded load/rebuilt image/UTC qualification, not immediate batching. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-monitored-balanced.md).

## TS-02-146 — AdGuard re-enabled, matched 180s probes also pass (2026-12-15)

- User manually re-enabled AdGuard; verified service/driver Running before/after, W32Time Stopped, WSL NTP synced/timesyncd active/enabled, same hyperv clocksource. Same near-concurrent180s/181 sample probes all exit0: Windows14192 +0.000948%/0.015526s, WSL72244 +0.000004%/0.000001s, Docker90628 +0.000002%/0.000003s. OFF also all pass, ON does not reproduce anomaly; weakens deterministic AdGuard service hypothesis, no unique causal writer or permanent repair, driver still loaded both, morning actual service state unverified, absolute UTC unverified. Keep user-restored ON; no immediate third OFF necessary in absence of recurrence. Reuse worker2 wake failed, prime inspected/tested; no new workers. No host changes, no DB load, all original services/fixtures preserved/owned probe removed. Next capture recurrence, monitor during workload and verify independent UTC/stable environment before fresh ABBA; separate approval for time settings. Phase2 VALIDATION_PENDING, pool NO-GO. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-adguard-clock-on.md).

## TS-02-145 — user-disabled AdGuard, 180s relative-clock probes pass (2026-12-15)

- User manually disabled AdGuard; read-only state before/during/after: service Stopped, kernel `adgnetworkwfpdrv` Running, W32Time Stopped, Ubuntu timesyncd active/enabled NTP synced. Same existing clock probe near-concurrent180s/181 samples all exit0: Windows92356 +0.003243%/0.015627s, WSL89020 +0.000009%/0.000001s, Docker13837 +0.000006%/0.000013s. Relative pass only, absolute UTC unverified. Morning WSL/Docker +1.49%/0.502s fail, but morning contemporaneous AdGuard status not independently captured; earlier transient recovery and recurrence, time windows differ, driver loaded, no causal proof. Worker2 review complete, worker1 startup failed, prime completed state inspection. No host changes or DB benchmark; preserve services, all test containers removed. Recommend user-controlled OFF→ON→OFF matched180s comparison, hold time sync settings fixed, no driver mutation; absolute UTC and in-run clock monitor before fresh ABBA. Phase2 VALIDATION_PENDING, pool NO-GO. [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-adguard-clock-off.md).

## TS-02-144 — balanced Pool repeat blocked by recurrent guest clock anomaly (2026-12-15)

- Test-only `--balanced` actual25035 exit1; first3 direct/max4/max4 verified60s/480 REST/72 commits/576 SSE, authority deny/restore/401/lifespan8 permits DB0; physical1502/80/80, p95 Snapshot734.622/557.875/525.058ms and History622.409/457.155/531.312ms. Fourth direct incomplete (63 recorded commits,427 latency samples), two writer `ValueError: future availability` from actual ingestion; no final ledger or permit/DB assertions, outer fixtures cleaned. Candidate stamp=min(prior Python UTC, DB clock); later same application UTC precedes stamp under code semantics. No timestamp relaxation or retry. Initial10s relative screens pass; postfailure read-only W32Time Stopped/Manual query0x80070426, WSL timesyncd active/enabled NTP synced, Hyper-V clocksource, resolved clock change ~32s. 60s probes Windows pass−0.003031%/step0.015123s; WSL fail+1.490987%/0.501546s and Docker fail+1.490972%/0.501547s (limits0.5%/0.25s). Shared guest clock anomaly recurs, exact writer/magnitude at workload fault not proven; absolute UTC not verified. No host mutation, no repeated heavy workload, no production change. Ruff/format and18 existing clock tests pass. Need separately authorized bounded time-sync investigation or stable Linux, longer screening and in-run clock monitor before repeat; default direct, experimental max4, Pool NO-GO, Phase2 VALIDATION_PENDING. [ADR-011](../tech-stack/bff-connection-pool.md) · [Evidence](../../.ai-context/phases/phase-02/2026-12-15-P2-R15-balanced-pool.md).

## TS-02-143 — BFF pool stage profile, sizing and interrupted cleanup (2026-12-14~15)

- Actual Linux profile72822 exit0 direct/max4/max2 60s each,480 REST/72 commits/15 rollback absent/576 SSE deltas/CONNECT-only both roles503+EOF+restore200/401/auto close8 permits DB0. Physical1476/80/76, HTTP p95 Snapshot874.071/548.493/477.367ms, History835.087/493.118/545.895ms; getconn handler History p95 0/17.420/235.570ms, market queue56→224/wait2.359→20.101s; guard/reset separately measured. Same direct writer p95 943.441/409.220/411.810ms, temporal/instrumentation confounder; prior p95 regression preserved. max4 retained experimental default, no batching/security relaxation/enable. max4 raw replay truncated, selected aggregate saved; full direct/max2 retained. Scripted BaseException cleanup regression10745 8fail4pass; minimal close/discard, preserve primary, ambiguous commit no retry, reset failure503, single putconn fix; post-fix45 unit pass98645, actual PG+unit46 pass18305 75.38s; native shutdown active[1] warning persists, real cancellation/restart/rotation not verified. [ADR-011](../tech-stack/bff-connection-pool.md) · [evidence](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-pool-stage-profile.md). Phase2 VALIDATION_PENDING, default direct, no operating/host changes.

## TS-02-142 — official optional BFF pool implementation, authority gap fixed; latency gate open (2026-12-14)

- User-approved `psycopg-pool==3.3.4`, app lifespan independent identity/read pool, max4/role, explicit opt-in default false; per-lease current DB/role/CONNECT/LOGIN/expiry/datallowconn guard before RR, commit/rollback/DISCARD ALL, no fallback; only Snapshot/SSE/History. Native PG17 96437 2 pass79.46s incl CONNECT-only both roles/NOLOGIN/expiry/revoke/queue/dead reader/reset,503/401/terminal EOF/recovery,8 permits/DB0; native shutdown active[2] warning persists. Official Linux95873 exit0,72 commits/576 deltas/480 REST both, physical1516→80(−94.72%), actual CONNECT-only503/terminal EOF/restored200, auto lifespan close8/0. **p95 Snapshot478.317→530.921ms (+11.0%), History413.702→540.472ms (+30.6%): proposed no>10% regression fails**, no operational enable. Default direct regression780pass10skip87deselected, schema/lock/static/Compose checks pass. Existing image+verified locked wheel not new production build. No host/operating change, all fixtures cleaned. [ADR-011](../tech-stack/bff-connection-pool.md), [evidence](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-bff-pool-implementation.md). Phase2 VALIDATION_PENDING; optimize without weakening security, repeat Linux/rotation/restart/soak and actual deployment validation separately.

## TS-02-141 — Linux connection pool experiment and CONNECT revoke-only blocker (2026-12-14)

- Matched Linux PG17 disposable direct/prototype pool A/B final66753 exit0: 60s each8 SSE/8 REST/3 writers,72 commits/72 dedups/15 rollbacks absent,576 deltas/480 REST,8 permits/DB0 after close. Physical1514→88 (−94.19%), Snapshot p95 433.854→341.019ms, History386.589→261.486ms, fixed8 REST/s, peak sampled DB11→19 and16 retained before close. Actual revoke-only DB CONNECT fresh denial, retained SQL succeeds, owner snapshot direct503 vs pooled200; grant restored. Exit0 proves semantic gap, not production approval. Conditional GO for supported bounded BFF pool design, NO-GO enable until authority/rotation/fault/reset semantics verified; default direct retained. No dependency/runtime/host changes; fixtures cleaned. [Evidence](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-linux-pool-decision.md). Phase2 VALIDATION_PENDING.

## TS-02-140 — temporary default TCP range trial, restored (2026-12-14)

- User-approved active-only TCP v4/v6 49152–65535, nonexcluded975→16324, AdGuard/driver Running unchanged. Natural282/300 (17 FIN timeout +1 spontaneous10022), cleanup300/300. Bounded PG profile1 pass62.63s/76 acquisitions/16 HTTP200, one10022/shutdown[1]; identical sustained1 pass139.98s/61.20s workload/71 commits/568 exact SSE deltas/366 REST/8 permits/DB0, p95 snapshot2500/history1922ms, eleven10022/shutdown[11]. No WSA10048, no latency improvement claim or matched causal A/B. Overall exit1 due natural failures. Finally restored both original TCP1024–15000 at22:53:02, independent readback and before/after fields match at22:53:41; UDP/registry/persistent/protection unchanged, same existing Docker services, fixtures removed. No further host changes authorized. [Evidence](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-active-port-range-trial.md). Phase2 VALIDATION_PENDING.

## TS-02-139 — TCP port constraints and bounded connection profile (2026-12-14)

- Read-only Windows TCP v4/v6 1024–15000, registry MaxUserPort15000, excluded overlap13202/13977, nonexcluded775 vs candidate default16324/16384; system Tcpip4227 nine events last3d proves actual host endpoint reuse failures, not exact attribution or reservation owner. AdGuard Running, HNS/WinNAT/WSL active; no settings changed. New bounded Windows PG opt-in profile1 pass61.87s,76 successful acquisitions,2 SSE/2 REST/1 writer,4 commits,8 deltas/18 heartbeats, HTTP snapshot/history p95 216.23/171.88ms (n8),8 permits/DB0. IPv6 fixture TIME_WAIT20→70; no10048/503, but spontaneous10022 four and native graceful timeout0/0/[4]. Prior sustained failure preserved; no matched causal comparison. Recommend explicitly approved active-only default TCP range trial with exact rollback and unchanged protection, before full sustained rerun. [Evidence](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-windows-port-diagnosis.md). Phase2 VALIDATION_PENDING.

## TS-02-138 — user-disabled AdGuard comparison and Windows port constraint (2026-12-14)

- Service Stopped/procs0 but kernel `adgnetworkwfpdrv` Running. Same natural socket tests repeated300/300 (FIN60/60), no natural10022/timeout/callback failures, all handles/active counts clean, 0.822s clustered; no matched active300 control. Same real PG role-fault1 pass29.69s, shutdown0/0/[0]; sustained opt-in1 fail39.95s identity winsock10048→snapshot503, seed1260/12.36s, shutdown0/0/[0], no final load metrics. Read-only IPv4/IPv6 dynamic TCP1024–15000, nominal13977; IPv4 exclusion overlap13202 (94.46%), nonexcluded775, post-failure 344 unique nonexcluded TIME_WAIT ports. Separate plausible port allocation constraint, not proven exhaustion/cause/owner. No port/protection/runtime changes; all fixtures cleaned. Preserve failure and investigate before sustained retest. [Evidence](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-adguard-service-off-comparison.md). Phase2 VALIDATION_PENDING.

## TS-02-137 — Windows transport mechanism and sustained partition workload (2026-12-14)

- Session 104 owner direction: defer the established native Windows WSAEINVAL/Proactor shutdown diagnostic to pre-operation final testing, keeping Phase 2/R15 open. Run the existing Windows opt-in reproduction and record native FIN/transport cleanup, zero relevant DB sessions, and all permits returned before operational approval. The injected mechanism does not establish the cause of spontaneous stalls (including TS-03-102) or of unclassified PostgreSQL transaction timeouts; do not skip or relabel those on this evidence.

- Windows CPython3.12.10 injected WSAEINVAL10022 in actual accepted Uvicorn socket shutdown reproduces HTTP200, connections/tasks0, active1 and graceful timeout; cleanup restored and handle closed. Related upstream #160429 ConnectionError fix not proven to cover OSError10022. Natural loopback final9/10 plus injection pass; FIN timeout intermittent in both loops across runs, natural10022 not reproduced, no host/filter/root-cause claim. Explicit opt-in natural diagnostic retains failure; no production workaround. Sustained disposable PG17 six monthly partitions1260→1331 rows, 61.98s 8 SSE/8 REST/3 writers,71 commits/568 exact deltas/426 reads,15 rollbacks absent, all8 permits/zero DB sessions. HTTP p95 snapshot1921/history1891ms vs single warm history SQL execution3.001ms/26 shared hits; distinct scopes, no confirmed bottleneck. Recurring native shutdown counts0/0/[12]. Backend nonintegration750 pass, both new files Ruff/format pass. [Evidence and limits](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-windows-sustained-profile.md). Phase2 VALIDATION_PENDING.

## TS-02-136 — whole PG crash, TCP reader outage and Windows transport teardown (2026-12-14)

- Disposable same-container PG17 SIGKILL/restart: initial dynamic binding SQL readiness timeout, cause unconfirmed; explicit stable fixture binding final1 pass69.99s, SQL ready3.59s, exact committed ledger and rollback/revocation preservation, terminal503/fresh SSE/401. Reader-only real TCP relay faults: first relay closure hang, bounded run captured Win10022 `_ProactorBasePipeTransport._call_connection_lost` at socket.shutdown; isolated test relay Selector loop/thread (BFF native unchanged), correct latest-revision history assertion, final1 pass60.23s, reset/drop SSE terminal2.047/5.062s, REST503 and fresh recovery, unchanged PG postmaster. Both final runs8 slots/zero relevant DB sessions and recurring BFF shutdown wait `(0,0,[4])`. No root cause claimed for all previous warnings, no production workaround. Explicit opt-in2, ordinary CI skips. [Detailed record](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-pg-crash-network-recovery.md). Phase2 VALIDATION_PENDING.

## TS-02-135 — actual PG/Chromium mixed REST/SSE and authority recovery (2026-12-14)

- Real disposable PG17 + HTTPS Chromium seven-stage opt-in regression passed twice (37.15s/42.62s); actual held rev2 response and SSE rev3→fresh UI before15s fallback, hold rev4 and reader CONNECT revoke/terminate→terminal resync/503, late response cannot restore hidden record, independent rev5 commit during fault, new native SSE ready/fresh rev5, session revoke→401. Exact per-commit DB/outbox audits, all8 slots/zero runtime connections. Test-only child fixture CA trust scoped to new script, no runtime/security config edits. No Uvicorn timeout printed in these HTTPS runs; prior native HTTP shutdown warning still open. Full frontend chain56 + fixture E2E4 pass; default actual browser opt-in skip explicitly confirmed. [Detailed record](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-sse-browser-recovery.md). Phase2 VALIDATION_PENDING.

## TS-02-134 — bounded SSE transport and PostgreSQL role authority recovery (2026-12-14)

- Actual scoped PostgreSQL role-level CONNECT revoke/termination and restore; read/identity faults yield terminal metadata-only resync+EOF/503, fresh version after intervening commits, revoked session remains401. Full-app blocked send/fast peer/overflow and disconnect/cancel regressions, actual native H11 transport drain with test buffer and clean slot return. Prime integrated24/24; frontend56 and fixture E2E4 pass. Actual DB server-wide/network fault and sustained default TCP buffer saturation remain separate. PG tests repeat Uvicorn zero-task graceful shutdown warning while all relevant DB connections/slots recovered; test-only diagnostics inspect connection/task/asyncio active counts without modifying shutdown. [Detailed evidence](../../.ai-context/phases/phase-02/2026-12-14-P2-R15-sse-backpressure-recovery.md). No runtime fix claimed.
- Diagnostic re-run session21470 1 pass/34.85s, shutdown enter and timeout counts `(0,0,[3])` (Uvicorn connections, tasks, asyncio active transports), while synthetic TCP shutdown `(0,0,[0])` completes. Actual blocking stage is asyncio server.wait_closed with nonzero active count, not task or Uvicorn connection set wait; why transport count remains is unresolved. No leak claim or timeout workaround.

## TS-02-133 — eight-stream load latency and recurring Windows shutdown warning (2026-12-13)

- New bounded real PG17 eight-client/five-writer test: default600 and expanded6000 scalar rows, both pass (59.12s/177.88s), duplicate/rollback/version/review/8 capacity and final0 runtime DB connections/all8 permits. Expanded p95 serial snapshot218.29ms/history155.12ms, eight simultaneous idle942.04/785.96ms and writer-batch895.37/745.10ms. Descriptive full HTTP, small samples, not P7.4 SLA or production certification; profile concurrent request/connection/query costs in representative sustained workload. Both runs emit Uvicorn `Cancel 0 running task(s), timeout graceful shutdown exceeded` after cleanup assertions. No confirmed leak or established cause, no suppression. [Detailed evidence and reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-sse-load.md). Phase2 VALIDATION_PENDING.

## TS-02-132 — coalesced SSE invalidation lost during in-flight REST refresh (2026-12-13)

- Deterministic active React Query manual/official observers with slow v2 response and new v3 scalar/review signal reproduced old result v2 instead of v3 (session51918 1 fail/4 pass). Backend atomic mixed commit real PG17 socket two-client scenario passed; server metadata only, no extra refresh event necessary when scalar invalidation triggers both query families. Fix `authorized-live.ts` pending trailing refresh after current settles, bounded additional pass for joined existing active fetch, current auth/disposed/generation guard, clear pending on disconnect, retain cancelRefetch:false and existing coalescing/fallback. Final Vitest55/11, build/E2E4 pass; real PG SSE whole14 pass, no schema/security changes. New hosted CI pending. [Detailed evidence](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-sse-mixed-reconnect.md).

## TS-02-131 — hosted CI job timeout during isolated scraper regression (2026-12-13)

- Verified resolution on exact remote `2141dcf`: [#188](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/49112082474) all four jobs success; backend797/22 skipped/453.80s, scraper296/2 skipped/135.25s, executor3, NHPLUG six tools, frontend54/E2E4. CI normalization gate VERIFIED on this base (not blanket Phase2 acceptance).

- #187 exact `2f4891b` frontend/fixture-compose/secret-scan pass; contracts-backend backend797/22 skipped/634.49s, executor3, scraper static pass, Chromium build complete12:48:23Z, scraper progress48%12:50:22Z, cancelled12:50:23Z at 15min job budget, NHPLUG skipped. #182/184/186 same cancellation stage; #180 completed backend522.84s and scraper135.39s. Timing strongly supports job timeout, not confirmed scraper defect or known cancellation actor. Increase only contracts-backend job budget from15 to30min, unchanged security/test gates. Exact new hosted result pending; [details](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-ci-timeout.md). Phase2 VALIDATION_PENDING.

## TS-02-130 — frontend CI format check failure (2026-12-13)

- Repair follow-up 21:32 KST: five named scripts formatted with repository Prettier; independent original-blob formatter output exact 5/5, node syntax/diff check pass. Native full chain session37989 exit0, generated contracts unchanged, typecheck/lint/full format pass, Vitest54/11 files/23.31s, build10.79s, Playwright fixture4/4/16.4s. Vite bundle warnings and fixture preview strategy proxy ECONNREFUSED (no real backend) retained, not a failing assertion. No CI gate change. Hosted result on new commit must be checked separately. [Repair log](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-ci-normalization.md).

- Re-entry audit of exact remote `e431bea`: GitHub #181–185 actual frontend logs show `pnpm typecheck && pnpm lint && pnpm format:check && pnpm test && pnpm build` stops at Prettier exit1; no test/build/E2E result for those frontend jobs. #181/182 two files, #183 four, #184/185 five. Native Windows pnpm12.9.1 `pnpm format:check` session80513 exit1 independently reproduces current five `apps/web/tests/{market-real,r15-equity,r15-guidance,r15-oil-selection,r15-populated-scalar}.mjs`. Earlier local focused format/lint/build results are not a full current gate. Exact failure is formatting, not yet a runtime failure. No fix or retry during initial audit; next format only named scripts, review diff, full frontend chain/E2E and exact-commit hosted CI; keep CI and security gates intact. [Audit](../../.ai-context/phases/phase-02/2026-12-13-reentry-audit.md), [run #185](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/49107965678). Phase2 VALIDATION_PENDING.

## TS-02-129 — SEIBro receipt/adapter SSE omission and selector timeout (2026-12-13)

- Separate snapshot/revalidation receipt ledger and adapter grant revocation were not tracked by SSE. Add internal current storage/audience grant, PIT-visible counts and trading/adapter state, metadata-only refresh/resync. Preserve cadence, source grant/read/trading policy; no new schema. Initial browser exact nested select label timeout, add explicit accessible labels/rebuild. First1 fail/18 pass62.72s; final19 pass53.08s eight stages incl 15*50 exact rows and revalidation/one revised scope/revoke. Backend741/web54/build/mypy/lint/schema pass. [Reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-seibro-logical-browser.md).
- First run dashboard authority stage=market code=operational, SSE503, Win10022 Proactor and Uvicorn graceful timeout0 tasks observed. No such error reported final, child/thread exit passed, root causes remain open, no causality claimed. AdGuard Running unchanged,16 containers/58 images/0 dangling after. Entry local f26502f ahead5 remote6150a82; no credential bypass. Actual provider rights/operation, durable replay/concurrency/load/day-cycle/full24h remain.

## TS-02-128 — Binance options snapshot clock ordering and SSE omission (2026-12-13)

- First real fixture capture failed CHECK(available_at>=captured_at): host 11:45:51.092131Z, DB 11:45:50.829447Z, difference0.262684s. Store available_at=GREATEST(clock_timestamp(),captured_at), preserve source/receipt timestamps and existing PIT/constraint. +10s rollback-only test preserves receipt and fences earlier cutoff; second attempt read-helper correctly rejected runtime role, use SQL PIT predicate in rollback-only probe and separate read-only API test. No migration/clock alteration/role weakening. Add latest authorized snapshot ID/current grant SSE refresh/resync, no values in events. Final2 pass/33.11s eight stages, backend741/web54/build/lint/schema pass. [Reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-options-logical-browser.md).
- Final Uvicorn graceful timeout0 tasks persists; browser/thread exit passed, no reported HTTP503/10022/10054. System-wide clock/connection/shutdown root causes remain open. AdGuard Running unchanged,16 containers/58 images/0 dangling after. Entry local1e8c310 ahead4 remote6150a82; no credential bypass. Existing 50-row UI bound now explicit; full UI pagination and load/actual provider rights remain unverified.

## TS-02-127 — expiry ledger SSE omission and whitespace self-review (2026-12-13)

- Separate expiry claims/reviews and product calendar/reviews omitted from SSE. Track all four current-grant PIT counts and audience fingerprint, pending revision can suppress checked prior, metadata-only refresh/resync, no values/rights/schema change. Strip reviewer/submitter for self-review equality in both paths; verify denial on real roles. Show evidence scope/status/settlement basis/revision/review time in panel. First R07 run1 pass/58.15s all13 stages, backend741/web54/build/lint/schema pass. [Reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-expiry-logical-browser.md).
- Uvicorn graceful timeout0 tasks persists, actual browser/thread cleanup passed. No reported HTTP503/10022/10054, prior root cause unresolved. AdGuard Running unchanged,16 containers/58 images/0 dangling after. Entry local bbe0641 ahead3 remote6150a82, no credential bypass. Actual dated contracts/provider rights, long-history load remain.

## TS-02-126 — corporate guidance SSE omission and SEC fixture shared sleep (2026-12-13)

- Separate reviewed guidance ledger omitted from SSE. Add internal PIT-visible checked row counts/current audience permission fingerprint matching existing query_guidance, preserve SEC/IR grant rules, metadata-only refresh/resync. Run1 SEC HTTPS readiness failed before browser; existing official_documents.time.sleep monkeypatch changes shared time module and removes harness wait. Restrict patch to scan context, no production timeout change. IR7 stages passed first run. Final3 pass/59.06s 13 stages, backend741/25.96s. [Reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-guidance-logical-browser.md).
- Uvicorn graceful timeout with 0 tasks in both final integrations, browser child/thread join passed. No reported 503/10022/10054; previous root cause unresolved. AdGuard Running unchanged;16 containers/58 unique images/0 dangling after. Entry local e14037a ahead2 remote6150a82, no credential bypass. Long-history count query load and actual source/operating verification remain.

## TS-02-125 — official event ledger omitted from market SSE change detection (2026-12-13)

- Code audit found official event revisions outside market.observations not tracked by SSE. Add internal PIT-visible per-source revision counts and current audience permission fingerprint, existing metadata-only refresh/terminal auth resync. No values or new versions in SSE, no schema or grant policy changes. Actual R04/R05 first run3 pass/61.00s nine browser stages, backend741/26.19s pass, no new network/shutdown error reported. Long-history count-query load not measured; separate typed ledgers not covered. [Reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-official-logical-browser.md).
- AdGuard Running unchanged,16 containers/58 unique image IDs/0 dangling after. Previous intermittent shutdown/Win10022/10054/503 root causes open; no causal proof. Entry local44475ff ahead1 of remote6150a82, prior authentication issue current. No external source or phase-exit certification.

## TS-02-124 — missing typed manual read contract and browser harness navigation (2026-12-13)

- Catalog registered five typed manual IDs but CSV saved reported_value opaque string; no dedicated reviewed typed query. Implement strict discriminator/Decimal/date/family/URL validation, existing immutable review and private current-grant PIT read, five panels, review-only refresh; preserve official ledgers, deny trading/redistribution and legacy unstructured auto-promotion. New contract documented; no migration/deployment. Run1 1 fail/1 pass/40.82s at EMPTY, likely loading-versus-pagination assumption (initial error head truncated); wait actual card. Run2 1 fail/1 pass/23.13s duplicate navigation link strict mode; scope to nav and separate loading from empty. Final2 pass/59.31s eight stages. Full backend nonintegration741/web54, build/lint/schema/mypy/ruff pass. [Reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-typed-manual-browser.md).
- Run2 Win10022 Proactor connection_lost and Uvicorn graceful timeout, final shutdown timeout0 tasks persists, child/thread join pass; no final 503/10054/10022 reported. Cause not established. AdGuard Running unchanged; 16 containers/58 unique images/0 dangling after. Entry local ahead3, during work remote6150a82 matched local; no credential bypass. No actual provider verification or Phase2 exit.

## TS-02-123 — structured equity bulk replay and clean scoped browser execution (2026-12-13)

- 400 initial daily bars exceed 256 replay bound across DB before/after snapshots; assert replay_overflow. Browser commits/polls may split by symbol, so exact head invalidations or explicit overflow plus synchronized snapshot accepted; actual alternative not logged. Subsequent exact six versioned invalidations required. First run1 pass/56.03s; backend23/web7 pass. No production change/timeout or security weakening. [Scope and reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-equity-browser.md).
- No reported Uvicorn timeout, HTTP503 or Win10022/10054 in this execution; child/thread cleanup passed. Prior intermittent issues remain open. AdGuard Running/3 unchanged,16 containers/58 unique images/0 dangling after. Local ahead2 on entry, remote120bd90; previous authentication failure remains current. No actual provider, Linux or hosted CI proof.

## TS-02-122 — Treasury fixture grant resync versus ordinary invalidation (2026-12-13)

- First special-panel run1 failed/58.74s after revised display/PIT, because newly approved Treasury changed authorization fingerprint and SSE emitted terminal authorization_changed, not ordinary invalidate expected by harness. Move Treasury fixture grant before baseline; preserve later observation/health change and exact native invalidation checks, no production change or timeout relaxation. Final1 pass/53.43s eight stages including fallback/recovery and all five current-grant fences. [Reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-special-panels-browser.md).
- First run repeated WinError10022 Proactor teardown; final not reported; Uvicorn graceful timeout 0 tasks remains, process/thread exit assertions pass. AdGuard Running/3 unchanged; 16 containers/58 unique image IDs/0 dangling after. No causal attribution/operating validation. Prior FedWatch local ahead1 at entry, remote unchanged 120bd90; normal authentication required.

## TS-02-121 — native FedWatch v6 preclaim contract mismatch and integration fixture failures (2026-12-13)

- Run1 legitimate v6 empty fixed-target list rejected by worker's legacy probabilities_tab/fixed-target gate; reconcile only reviewed native exact five selectors/grouped view/NOW * header/session path/dynamic contract, old gates/egress/lease/permissions unchanged. New malformed variants rejected preclaim, worker14 pass. Run2 archive synthetic CSV missing one field, corrected to 11 and prevalidate actual bytes (not parser relaxation). Run3 status invoked on already used transaction, ActiveSqlTransaction; separate fresh connection per contract. Final run4 1 pass/84.46s exit0 all nine browser stages, scheduler1 pass/28.11s. [Reproduction and scope](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-fedwatch-browser.md).
- Child Playwright pending task/TargetClosedError, Uvicorn graceful timeout with 0 tasks persists; child and server exit assertions pass. Run3 WinError10022 on Proactor connection_lost, final not reported; root cause not established. AdGuard unchanged Running/3 matching processes; no actual provider request. 16 containers/58 unique images/0 dangling after. Previous VIX ahead1 superseded by verified clean local/remote 120bd90 at entry.

## TS-02-120 — VIX browser TTL refresh and intermittent shutdown diagnostic (2026-12-13)

- New VIX test first Ruff E501 for two long SQL strings; split adjacent literals, format/check/ESLint/Node syntax pass. VIX fixture actual UNKNOWN→STALE SSE refresh without ledger rewrite/version increment, eight stages and 1 pass/52.21s/exit0. 45s faulthandler stack dump during post-revoke history identity DB connection; eventual assertion success. Uvicorn graceful shutdown timeout with zero tasks remains, child/thread join passed. AdGuard Running/3 matching processes; no 503/10054 reported. No cause attribution or production clock/timeout changes.
- Shared harness oil regression1 pass/47.40s no shutdown warning reported, backend40/web16 pass; intermittent issue not proven resolved. 16 containers/58 unique image IDs/0 dangling after. Previous Git ahead2/authentication error no longer current: clean local/tracking/remote a7d9b10 at entry, intervening actor unknown. [Full scope and reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-vix-selection-browser.md).

## TS-02-119 — oil selection fixture cutoff and persistent shutdown warning (2026-12-13)

- Expanded oil fixture initially failed WTI recovered selection None (1 failed/18.99s). Hypothesis: host receipt ahead of disposable DB cutoff; exact failed-run offset unavailable. Use min(host, DB clock) for synthetic recovery receipt, not production time or TTL changes. Include point on assertion failure; API retest 1 pass/21.55s with offsets -0.246588/-0.239779s; browser 1 pass/39.29s with +0.124609/+0.170612s. No retry/removed assertion. Causal uncertainty retained. Both primary snapshots and raw series separated, legacy WS not selected.
- AdGuard Running/3 matching processes before/after, no settings change; no reported HTTP503/10054. Uvicorn `Cancel 0 running task(s), timeout graceful shutdown exceeded` persists, child/server join passed; actual graceful shutdown and cause open. 16 containers/58 unique images/0 dangling after. [Reproduction](../../.ai-context/phases/phase-02/2026-12-13-P2-R15-oil-selection-browser.md).
- Git push previously hung; noninteractive normal retry exit128 unable to prompt/read username. Remote unchanged; authenticate normally before pushing local commits, no bypass or force. Not a tested AdGuard causality.

## TS-02-118 — populated scalar browser pagination race, intermittent history 503 and shutdown diagnostic (2026-12-12/13)

- Run1 pagination test checked prematurely (100 vs104); wait for actual count and button, no product change. Run2 baseline passed. Run3 strengthened checks reached history reads, grouped requests returned HTTP503 for BINANCE_TAKER_VOLUME_XAGUSDT and Proactor WinError10054 logged; service Stopped, cause unproven. Add bounded stage/code history diagnostic (no exception text), test secret exclusion; sequential history requests with all assertions and no retry. Not a concurrent acceptance or verified network fix.
- Run4 3 passed/53.74s/exit0 (45s faulthandler dump before session revocation completed); Run5 after user exit of AdGuard, Stopped/0 matching processes, 3 passed/40.56s/exit0, no reported 503/10054. Both Uvicorn shutdown timeout with 0 running tasks; test child exit/thread join passed, not proof graceful shutdown clean. Docker resource counts unchanged in Run5. Preserve diagnostic, investigate separately; no weakening of production guards, no causal attribution to AdGuard, no active-filter comparison. [Reproduction and scope](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-populated-scalar-browser.md).

## TS-02-117 — AdGuard service stopped: scoped Windows transfer pass and interrupted optional browser suite (2026-12-12)

- User explicitly reported exiting AdGuard; read-only `Get-Service` showed `Adguard Service=Stopped`, while one `Adguard.BrowserExtensionHost.exe` process remained. Existing Windows Python3.12.10/pytest9.2.0, process-only Git OpenSSL3.5.9 PATH; no changes to host OS/filter/CA/security. DRAM actual pinned TLS + Toss exact-static-HTML local loopback tests were each executed in three independent processes: pairs `2/2 in 2.27s`, `2/2 in 1.71s`, `2/2 in 2.09s`, all exit0, total 6 successes/0 failures, only seven lxml deprecations per pair. Earlier active-filter curl56/HTML injection not reproduced. Does not certify active-filter, real provider, or unique causal actor.
- Optional `pytest apps/scraper/tests` with opt-in loopback progressed to at least 24%, produced a 25s faulthandler stack in Windows Playwright asyncio loop, subsequently progressed, then was manually interrupted due to optional browser-suite scope; exit1/no aggregate completion. This is **unverified**, not an observed failing test assertion or established AdGuard cause. No owned test process remained. Future full-suite diagnosis requires `-vv`, individual node isolation, finite bounds and no weakened TLS/review guards. [Exact command, evidence limits and next](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-D-adguard-stopped-validation.md). Phase2 VALIDATION_PENDING.

## TS-02-116 — R15-D user-disabled AdGuard loopback comparison (2026-12-12)

- User reported disabling AdGuard, same native Windows test/code, existing OpenSSL process PATH. Real DRAM pinned TLS/Toss exact fixture HTTP initial2/2.28s and five independent repeats all pass (12 executions,0 failures). Earlier curl56 and HTML injection/mismatch retained. Strong evidence of filtering contribution but no unique causality or active-filter certification. No assistant filter/OS changes, no external traffic; comparison complete, protection may be restored. No global disable or parser/TLS bypass requirement. [Detailed evidence](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-D-adguard-comparison.md).

## TS-02-115 — R15-D interrupted regression and native loopback integrity (2026-12-12)

- 738개 비통합 node ID 수집으로 이전 정체 의심 QQQ 구간 선정, 집중45 Windows/Linux 통과. 최신 전체738/20.75s exit0 (verbose/25s faulthandler/test-only PGCONNECT_TIMEOUT5). 정체 재현 안 됨, 정확한 원인 미확정. 이전 실패 삭제 또는 운영 연결 조건 변경 없음.
- DRAM OpenSSL PATH 명시/정적 Toss 원본 fixture exact bytes 진단 추가(고정 실패 메시지, 삽입 본문 출력하지 않음). Windows DRAM 일시 통과 후 curl56 재발, Toss curl56 및 200 body mismatch 재현. Linux 격리 실제2/20.14s 통과. 운영 파서/TLS/필터 설정 변경 없음. Windows native 재검증에는 별도 승인된 제한적 loopback 환경 비교 또는 변형 없는 Windows 환경이 필요; EC2는 별도. [기록](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-D-regression-followup.md).

## TS-02-114 — R15-D real loopback environment and NQ reference gap (2026-12-12)

- Windows opt-in DRAM/Toss loopback initially failed; process-only Git OpenSSL PATH fixed missing executable, then DRAM curl56 reset. Toss actual callback body differed from server and contained AdGuard injected scripts; parser correctly required rendering, no weakening of HTML/TLS guard. No proof DRAM same cause. Isolated existing Linux network-none image actual loopback2/3.30s pass. No system/filter changes. NQ reference-only gap implemented with independent disabled grant, migration0075, bounded exact HTTP, nominal bar quality and private/nontrading rule; focused10 and web54 pass, Linux smoke pass. Actual operating source/Windows/EC2 not certified. [Detail](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-D.md).
- NQ actual browser1/49.60s, Ruff402/schema pass; final Backend nonintegration rerun stalled near29% and was interrupted exit1. Prior pre-NQ738 result is not current full regression proof. Root cause unconfirmed; no test policy relaxation.

## TS-02-113 — R15-C snapshot/history authority and unverified Treasury bars (2026-12-12)

- Snapshot SQL에서 yfinance_equity_price의 독립 Owner-only/current permission fence 누락 발견(기존 관리자 권한 자체는 재배포 금지; 실제 유출 확인 아님). 공통 PRIVATE_MARKET_SOURCES 적용. Yahoo 1분봉이 valid로 기록될 수 있어 shared quality projection을 intake/history/snapshot에 적용: TTL300 이내 UNKNOWN, 초과 STALE, NO_DATA 유지. 기존 기록을 재작성하지 않음. History transaction cutoff와 read-only repeatable read 일관성 보강.
- Typed logical 지표가 scalar card로만 표시되던 문제: 19개 전용 패널 연결, NQ reference-only 명시, 실제 Chromium 전체104 DOM 검사. 최초 ESLint URLSearchParams no-undef 실패는 browser global 명시로 해결. Backend738 nonintegration, 신규2, Web54/build, HTTPS Chromium1 및 Linux domain smoke 통과. Browser shutdown Cancel 0 running task(s) 경고는 보존. [상세 및 범위](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-C.md).
- 17-item 회귀 묶음은 수분간 정체되어 중단(exit1), 시험 전용 컨테이너만 session label 확인 후 제거했다. 독립 실행(시험 프로세스 PGCONNECT_TIMEOUT5) collector1/31.14s, recovery1/77.19s exit0; recovery60s diagnostic dump 및 shutdown 경고 발생. 초기 정체 원인은 미확정이며 운영 설정 변경/시험 조건 완화 없음. Windows native 장시간 안정성 증거로 확대 해석하지 않는다.

## TS-02-112 — R15-B independent document/expiry scope and migration placeholder (2026-12-12)

- SEC-only accession 및 OCC-only option evidence를 새 IR/Cboe 출처로 오인하지 않도록 migration0073에 독립 identity/grant, capture-bound review와 product calendar를 추가했다. 최초 PG17 회귀4 실패는 exec_driver_sql의 LIKE percent placeholder 처리 때문으로 strpos 변경 후 통과. Binance Options migration0074와 별도 nominal expiry inventory, current permission/PIT 및 418/long Retry-After fence 추가. Related13, final options2, nonintegration737, web54/static/Linux domain smoke pass. 실제 공급원 호출/실계약/운영·EC2 미검증. [상세](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-B.md).

## TS-02-111 — R15-A official decision document scope and review linkage (2026-12-12)

- Existing official document inbox/review/cursor CHECK and event proof were BOJ/SEC-only; Fed/BoE/ECB daily observations must not masquerade as decisions. Extended by additive migration0072, exact source/date URL, source-fenced explicit capture + reviewed-plan scheduler, mandatory current-version capture ID/rendered hash + independent review and separate decision IDs. Legacy BOJ/SEC hash preserved. First Ruff import/E501 and mypy selected variable shadowing corrected (renamed due_plan). Final focused17 incl PG17/Owner/PIT/legacy and nonintegration735 pass, static pass; Linux image domain/plan smoke pass. Old WSL temp venv absent (exit127), no reinstalls; actual EC2 not tested. No new live source/operating access or automatic discovery claim. [Detailed record](../../.ai-context/phases/phase-02/2026-12-12-P2-R15-A.md).

## TS-02-110 — R15 최종 검수에서 명세 잔여 및 기록 분기 확인 (2026-12-12)

- 신규 로컬 회귀는 731 backend 비통합/54 web/3 실제 격리 R11–R13 integration 모두 통과. 새 런타임 실패가 아니라, R05 및 원문 FR-303/305/306 직접 결정문·공개/발효 증거 미완료, R06 IR 및 R07 계약/상품별 근거, R12 여섯 시계열 외 전체 UI/SSE 미완결을 검수에서 재확인. 승인 dummy-first/VIX/R14 단축 예외 이외 신규 면제 없음. Phase2 `VALIDATION_PENDING`, R15 검수 완료/exit 미충족. [전체 판정 및 후속 계획](../development/PHASE_02_FINAL_REVIEW_20261212.md). 원격 기록 2개가 local divergence로 누락되어 원격 원본 Git blob과 일치하도록 복원, 원격 안전 경고는 미해결이라 push/merge/우회 없음. [세션 기록](../../.ai-context/phases/phase-02/2026-12-12-P2-R15.md).

## TS-02-109 — R14 approved shortened retest passes (2026-12-11)

- Actual deadline23:00 KST, exit0/deadline_passed, elapsed4485.084158s monotonic/4485.084102s UTC,900 clock checks,897 cycles,75 samples/75 SSE, both controlled restarts,429 recovery, final620 originals/600 jobs and proofs/5 promotions, cleanup[]. All offline sample/ledger assertions pass; no previous time or DB fault reproduced in this run. Prior intermittent clock/Windows timeout causal mechanisms still unresolved; not full24h or actual EC2/production acceptance. [Final evidence](../../.ai-context/phases/phase-02/2026-12-11-P2-R14-formal-retest-result.md). R14 shortened scope verified, R15 next.

## TS-02-108 — Windows NTP synchronized; WSL guest time-service controlled comparison (2026-12-11)

- Started W32Time; original peer resync twice failed despite intermittent NTP response, switched to verified responsive time.cloudflare.com,0x8 (Manual retained); sync reported leap0/stratum4/error0. Absolute UTC accuracy not certified. WSL and Docker still failed after host synchronization (+1.71%/+1.73%, wall step~0.54s). Ubuntu24.04 systemd-timesyncd temporary stop with Hyper-V implicit sync active: both Linux90s probes pass; restored service active/enabled, both Linux60s probes also pass. Suggests competing time correction or transient recovery; no definitive causal isolation or lasting fix. No guest permanent changes. WSL monitored smoke75.53s passed/cleanup[], not formal acceptance. [Session and rollback](../../.ai-context/phases/phase-02/2026-12-11-P2-R14-clock-remediation.md).

## TS-02-107 — WSL/Docker time drift recurs; in-run early detection (2026-12-11)

- Previous apparent recovery not durable: fresh30s WSL2 mono/RAW +1.765420%, wall step0.541417s; Docker Linux +1.758882%, wall step0.555190s; native Windows +0.001357%, step0.014747s. Guest tick10073, freq17.545ppm,68 resolver clock-change events since14:00. W32Time stopped/manual, query fails0x80070426. Relative clocks only, causal actor and absolute UTC unresolved; Docker Desktop and WSL correlated, EC2 not measured. No OS edits. Added test-only monitor at completed-cycle boundaries with 60s rate comparison/0.5%, step0.25s, read span0.1s/gap90s; no weakening of old gates, no source or cadence changes. Both focused suites47 pass. Windows isolated smoke78.83s passed; injected wall step rejected with cleanup[] and no final_ledger. Actual Linux preflight failed; formal run withheld. [Session](../../.ai-context/phases/phase-02/2026-12-11-P2-R14-clock-monitor.md).

## TS-02-106 — Cross-platform clock screening; WSL rate recovered without intervention (2026-12-11)

- User requires EC2/Linux containers/Windows compatibility. Read-only standalone test probe chooses QPC or Linux RAW, retains UTC/monotonic contracts, distinguishes relative pass/fail/inconclusive from absolute UTC. Windows focused tests40, WSL11, Ruff checks pass. Actual Windows/WSL/isolated Linux container 30s and90s all pass; WSL90s rate error -0.000005%, tick10000, earlier 7% loss not reproduced. Windows W32Time stopped/manual; Hyper-V implicit timesync and guest timesyncd enabled; last resolver clock-change log01:00:46 KST. No system settings changed, causal writer and recurrence unresolved. EC2 actual host untested. No new R14 acceptance, no production change. [Detailed record](../../.ai-context/phases/phase-02/2026-12-11-P2-R14-portable-clock-preflight.md).

## TS-02-105 — R14 WSL time discipline drift reproduced independently (2026-12-11)

- Read-only Windows/WSL37 samples over179.887764s Windows QPC: WSL RAW179.761067s, MONOTONIC167.420302s, BOOTTIME167.420303s; guest rate correction reproducible without application workload. Independent61-sample guest query modes=0: tick9231–9471 (nominal10000, USER_HZ100), mono/raw0.935267; two realtime-minus-mono steps2.246/1.897s. Historical systemd-resolved336 clock changes; active guest timesyncd, Windows w32tm unsynchronized/Local CMOS. Evidence localizes current rate discrepancy to kernel clock discipline; responsible writer or original trigger not verified. No system edits. See [clock diagnosis](../../.ai-context/phases/phase-02/2026-12-11-P2-R14-clock-diagnosis.md). No gate relaxation or new formal trial.

## TS-02-104 — R14 formal elapsed-clock failure (2026-12-11)

- Approved midnight WSL2 run ended exit1 on `deadline monotonic gate`. Actual UTC elapsed9748.43s versus last recorded monotonic9095.86s; planned9747.12s. Across152 samples the difference grew nearly linearly. Both controlled restarts, 429 recovery and source counts exceeded required coverage; no timeout/resync recorded. Final ledger assignment was not reached. Post-run clock comparison does not prove root cause. Preserve dual-clock acceptance, investigate clock rates and discipline without system changes before any fresh approved run. [Result record](../../.ai-context/phases/phase-02/2026-12-11-P2-R14-formal-result.md).

## TS-02-103 — R14 WSL2 uninstrumented 960s control passes (2026-12-10)

- Existing isolated WSL2 checkout06b00531 and locked venv, same backend as previous WSL420s; both additional connection diagnostics disabled. `r14-linux-control-20261210` actual962.22s exit0 smoke_passed,192 cycles/64 successful SSE/64 samples, worker and DB restart1 each,429 recovery+6.373867s, ratio4/PizzINT4/Toss2, final144 originals/138 proofs/2 promotions, cleanup[]. Original session exit0 and durable status verified after stalled response; no rerun. No prior timeout or resync reproduced. REST/SSE mean54.91/56.10ms, sampled connections1/idle_tx0/locks0; not long-run proof. Existing16 containers/58 images retained, no test running. Sanitized evidence copied with matching SHA256. WSL is candidate for formal standard run, not causal OS proof: previous Windows failures remain, shared engine and differing runtime/client paths/harness revisions. No production changes, no formal elapsed acceptance, R15 unstarted. [Session](../../.ai-context/phases/phase-02/2026-12-10-P2-R14-linux-control.md).

## TS-02-102 — R14 WSL2 Linux client-path comparison (2026-12-10)

- Existing Ubuntu WSL2 NAT, same Docker Desktop engine/pinned PG17, separate clean Linux-filesystem checkout, locked isolated environment. WSL Python3.12.3/psycopg3.3.9/libpq180006 vs Windows3.12.10/3.3.9/180004. Direct mounted Windows checkout reports line-ending differences; do not normalize or reset it. Initial shell quoting failed, corrected with separate WSL commands. Linux diagnostics29 passed. No production code, OS/network or global environment change.
- Same backend and server-only420s options as Windows: WSL exit0 smoke_passed423.81s/84 cycles/28 SSE, both restarts,429 recovery+5.014133s, ratio2/PizzINT2/Toss1, final59 originals/56 proofs/1 promotion. Server tail received/authenticated/authorized/disconnected1169 each; recent93 events truncated to80. Windows prior422.67s also passed. WSL REST mean65.83ms/SSE70.80ms vs Windows225.46/212.54ms; not causal or controlled throughput proof (single runs, different client/runtime/network paths, shared Docker engine, log I/O). Prior Windows uninstrumented failures remain unresolved, no platform-cause claim. No uninstrumented960s Linux or formal acceptance yet. Safe evidence copied with matching hashes, no owned containers left; existing16 containers/58 images retained. [Session](../../.ai-context/phases/phase-02/2026-12-10-P2-R14-linux-comparison.md).

## TS-02-101 — R14 server-side connection evidence (2026-12-10)

- Prior uninstrumented960s failure at resources() and previous Worker failures remain unresolved. Test-only c851dce adds mutually exclusive smoke-only `--server-connection-evidence`: enable connection/disconnection logs only on the owned pinned fixture DB, no client wrapper, read bounded10000-line tail at failure before post-failure probes or at success, parse fixed timestamps/PIDs/connection stages/allowed roles and last10s up to80 events. No raw logs, credentials, addresses, SQL or unrestricted identities stored. First Ruff E501 on fixture strings corrected; focused29/Ruff/diff pass. No production behavior or timeout/retry/pool changes.
- Actual420s diagnostic on c851dce exit0 smoke_passed422.67s/83 cycles/28 successful SSE, worker1/DB1 restart, 429 recovery+5.095825s, ratio2/PizzINT2/Toss1, final61 originals/58 proofs/1 promotion, cleanup[]. Bounded server tail received/authenticated/authorized1169 each, disconnected1168; 80 recent events (20 each), no auth rejection captured. No timeout reproduced, log I/O may affect timing and restart schedule differs from960s; no root cause or full duration acceptance. Real separate PG17 parser validation: invalid fixture login received1/auth_rejected1; abandoned TCP received1 only; valid SELECT1 received/authenticated/authorized/disconnected1 each. Exit0/cleanup. This proves stage distinction, not causal diagnosis of prior failures. Existing16 containers/58 images retained, safe prune0B. [Session](../../.ai-context/phases/phase-02/2026-12-10-P2-R14-server-connection-evidence.md).

## TS-02-100 — R14 uninstrumented supervisor connection timeout and role-separated diagnostics (2026-12-09)

- Uninstrumented 960s control on89ac37e failed at last recorded18.49s/4 cycles, SSE2 successful but only1 completed sample: `ConnectionTimeout`, `soak:573`, `resources()` fixture-admin psycopg.connect after Docker stats, before queries. No SSE resync, no restart/final audit/cooldown recovery. Prior traced964.19s pass remains scoped; 78-cycle/worker restart not necessary for occurrence. Container running/OOM false/restart0/binding correct, TCP0ms, login63ms, internal accepting156ms, cleanup[]. Old helper's successful login used market runtime rather than failed fixture admin; no same-role recovery claim. Root cause unresolved.
- Real disposable concurrent diagnostic: 3 independent processes x300 fresh non-superuser login+SELECT1 with connect_timeout3/min start interval150ms, Docker stats24, fixed application_name and disposable PostgreSQL connection logging. All900 succeeded,900 distinct server authorization labels, actual50.02s, per-process max171/422/312ms, removed. No raw server log/credentials persisted. Combined R14 BFF/SSE/collector pattern not reproduced by this simple workload, no causal exclusion. Test-only8088626 fixes probe role distinction: supervisor primary fixture_admin, worker primary market_runtime, compare other known role, explicit labels, exact binding/running guard for both, preserve original failure. Focused26 tests and Ruff/diff pass. Real PG17 independent role validation, including intentionally invalid fixture-admin login with runtime success, passed. No production retry, pool, timeout, permissions or OS/network change. See [session](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-role-comparison.md) for subsequent smoke and publication evidence.

## TS-02-99 — R14 instrumented 960s cadence regression passes; timeout cause still open (2026-12-09)

- Opt-in smoke-only per-process connection timing and final psycopg selector wait direction/step/empty-wake evidence, allowlisted file/line; no DSN, SQL, descriptor or raw exception. 22 focused tests, Ruff/diff checks pass; no production changes. On e5b1e0c actual964.19s/189 cycles/63 successful SSE probes, worker and DB restarts1 each, 429 recovery+4.381936s, ratio4/PizzINT4/Toss2 and final121 originals/115 proofs/2 promotions; exit0 smoke_passed/cleanup[]. Worker1788/1788 connections succeeded, supervisor740/743 (3 expected readiness connection_lost on controlled startup/restart), leader189/189 min15/mean32.47/max172ms. No prior timeout or SSE resync reproduced. Trace may perturb timing; does not identify cause or prove fix. Windows Proactor WinError10022 and graceful shutdown warning (0 running tasks) observed despite clean exit; causal relation unknown. Default local PowerShell7 spawn ENOENT, recovered via explicit Windows PowerShell; no OS settings changed. Existing16 containers/58 images retained, dangling prune0B. Formal elapsed acceptance remains pending; no timeout/pool/retry change. [Session](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-connection-trace.md).

## TS-02-98 — R14 repeated leader connection timeout after 78 cycles (2026-12-09)

- Two independent 960s smoke attempts on 082d690 and 4cc4d9d failed at last recorded397.06s and388.17s, both after78 completed cycles/26 successful SSE probes/one Worker restart, before DB restart/Toss second900s call/final audit. Both ratio/PizzINT second300s calls passed interval checks. Exact `polling:167 detail=connection_timeout`, initial `psycopg.connect(dsn, autocommit=True)` before leader advisory lock/schedule/claim. Disposable DSN connect_timeout3. Failure is not SSE resync or verified data loss.
- New harness-only post-failure probe observes owned container state/binding, bounded loopback TCP and libpq login with same disposable DSN, internal pg_isready, no raw messages/credentials, no collection retry, preserves failure/cleanup. Mismatched binding prevents host calls. Initial real probe had unavailable internal result; old Docker exec with both streams disabled returned exit_code=None; quiet attached-stream probe fixed and real PG17 verified. Focused20 tests pass, Ruff/diff pass; code 4cc4d9d. Second actual failure probe: running=true, OOM=false, restarts0, binding unchanged, TCP0ms, libpq connected63ms, internal accepting250ms. Thus DB reachable immediately afterward from supervisor; cannot establish simultaneous condition in failed Worker, root cause remains open. Both failures same cycle count, not proof of port exhaustion or connection churn. Sampled connections1, idle/locks0; after-cleanup netstat not failure-time evidence. No timeout increase, pool, retry, network setting or production change. Targeted sequential connection churn diagnostic and all results in [session log](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-cadence-regression.md). R14 not passed; prior SSE repair remains scoped verified.
- Separate real disposable PG17 sequential diagnostic 1000 new non-superuser connections + SELECT 1, min interval80ms, connect_timeout3, actual81.24s/max connect141ms, all succeeded, cleanup removed. Simple sequential workload did not reproduce; concurrent collection/BFF/SSE and per-process behavior remain to be investigated, not disproved. Both 960s attempts remain failures. Safe dangling prune0B, 16 existing containers/58 images retained.

## TS-02-97 — Daily chart container resize and CI mobile overflow (2026-12-09)

- GitHub Actions #170 on cf4db99, frontend job147677289806, Playwright exit1 (3 passed/1 failed), `authorized-dashboard.spec.ts:107`: document scrollWidth1009 > mobile clientWidth390. Same source had previously passed #168. Local original test repeated five times passed; exact hosted timing/cause not established. Separate strengthened regression requires host width180px and SVG actual width to match after independent container shrink; pre-fix 5s timeout. DailyChart listens only to window resize, so container sizing can be stale. Fix scoped to daily chart host: ResizeObserver + disconnect/fallback, local overflow containment with confined tooltip. Test checks actual SVG width, not merely visibility; verifies restored size, 390px no document overflow, denied refresh purge. No global clipping, test skip or tolerance widening. Final local 54 Vitest/4 Chromium E2E, tsc/build/lint passed; hosted new revision pending. [Session](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-reentry-regression.md).

## TS-02-96 — R14 poll Worker operational failure (2026-12-09)

- 150s isolated smoke on cf4db99 failed at last recorded92.24s/15 cycles/6 successful SSE probes, one Worker restart, no DB restart/final audit; `worker failure stage=poll code=operational`. 429 recovery +0.383038s, cleanup[]. Last successful audit13 originals/11 proofs/1 promotion, no observed version_gap. Exact connection site/cause unknown; earlier Worker exit and ConnectionTimeout not proven same. Added harness-only allowlisted deepest project source alias:line and fixed DB error detail for worker/supervisor, rejects invalid envelopes; no raw DSN/error, production retry, pool, authority or PIT change. Ruff and 16 focused diagnostics tests passed. [Session](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-reentry-regression.md) records subsequent diagnostic run and remaining R14 gate.

## TS-02-95 — R14 reproducible false SSE version_gap (2026-12-09)

- Actual PG17+HTTP test reproduces committed VIX v4 with producer fixture clock +6s: snapshot head4 but value not yet PIT-visible; replay query excluded v4 identity and yielded version_gap. Before fix integration failed26.07s; after fix8 tests pass41.90s, same-v4 refresh after cutoff. Preserve PIT value guards and all actual gaps/auth checks, replay identities only. Historical midnight reason unknown; not proven identical. Safe stage/code/reason diagnostics now retained, worker error envelope on exit/broken pipe. Instrumented old replay diagnostic510s failed at392.31s after26 SSE probes on worker exit, stderr lost; no resync captured. Postfix smoke01 startup ConnectionTimeout, retry smoke02 pass76.75s/14 cycles/5 probes/12 originals/10 proofs, both restarts, cleanup[]. No arbitrary retry/pool or authority bypass. R14 duration gate remains pending. [Repair log](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-sse-repair.md).

## TS-02-94 — R14 midnight run unexpected SSE resync (2026-12-09)

- Actual shortened run failed Dec8 22:54:05 KST, last recorded424.22s/85 cycles/7 samples. Harness rejected SSE resync event name before reading reason payload, so reason among authorization_changed/version_reset/replay_overflow/version_gap/authority_unavailable is unknown. No visibility.jsonl; no restart reached, no planned grant change. Seven prior audits passed; final audit absent. WinError10022/shutdown warnings observed, causal relation unproven. Cleanup[]; all existing16 containers/58 images preserved and no R14 container/PID. No new test or production change on status check. Next capture reason + sanitized DB/authority/snapshot/replay evidence, reproduce and fix verified cause, retain fail-closed behavior and repeat only with agreed duration. [Result](../../.ai-context/phases/phase-02/2026-12-09-P2-R14-result.md).

## TS-02-93 — R14 run02 snapshot visibility and shortened deadline (2026-12-08)

- At reentry run02 had already failed after last recorded306.56s,61 cycles,5 probes, "snapshot missing committed value", cleanup[]. Ratio and PizzINT second collection coincided; offending series and cutoff not recorded, no confirmed root cause. Possible host/DB receipt-time skew vs PIT as_of. Test-only diagnostic records latest committed row series/version/available_at/ingested_at and actual as_of in visibility.jsonl; bounded retry only for evidenced positive <=5s visibility delay with identical version; fail on unexplained/missing/timeouts. No production changes, no bypass of PIT. User approved deadline Dec9 00:00 KST instead of 24h laptop test; dedicated deadline_passed, full24h deferred, no combined elapsed. [R14](../../.ai-context/phases/phase-02/2026-12-08-P2-R14.md).

## TS-02-92 — R14 first long-run retry clock audit (2026-12-08)

- Actual run01 failed "retry before durable cooldown" after last recorded21.75s, cleanup[]. Audit compared min(host UTC, DB UTC) with DB deadline after collection; invalid clock basis, exact original offset/admission not retained. Correct synthetic callback to record actual DB clock at admission and compare that with persisted DB deadline, retain margin in status. No production scheduling change or weakened cooldown. Smoke04 pass76.28s/14 cycles/5 samples, DB deadline13:31:12.460720Z and admission13:31:19.391750Z (+6.93103s); 11 observations,9 proofs, one DB and worker restart, cleanup[]. New full run separate time window. [R14](../../.ai-context/phases/phase-02/2026-12-08-P2-R14.md).

## TS-02-91 — R14 disposable DB restart and Windows SSE shutdown (2026-12-08)

- Initial smoke actual Docker restart changed auto-assigned loopback host port 8747→14440 while PostgreSQL log reported ready. Existing DSN pointed to previous port; ready timed out, exit1, cleanup successful. Root cause verified by docker inspect/logs, not an application data loss. Use explicit available loopback port, verify same binding after restart, bound ready timeout; create then start for owned-resource cleanup. Two subsequent short runs pass75.88s/76.69s, real DB restart ledger identical, Worker restarted, 429 actual cooldown recovered, five SSE probes and ten observations; no time acceleration. Worker reports actual Python PID to avoid venv launcher measurement. Initial Ruff closure/line length corrected. Windows Proactor WinError10022 and graceful shutdown timeout with 0 tasks appeared in failed and final smoke; final process exit0/cleanup[], no proven cause or long-run leak conclusion. [R14](../../.ai-context/phases/phase-02/2026-12-08-P2-R14.md).

## TS-02-90 — Recovery regression Windows TCP10048 (2026-12-08)

- Initial Ruff F401 two unused datetime imports in new helper, fixed; new real PG17 recovery1/86.64s then expanded1/87.19s passed. Related suite 11 passed/1 failed in206.59s: test_workflow_ingress_refresh.py:1068 psycopg OperationalError connection to disposable localhost port10553 Address already in use (WinError10048). Not an assertion failure. Read-only later diagnostic dynamic IPv4 ports1024+13977, TimeWait616; root cause not established. Rejected changing network settings or weakening assertions; isolated same test passed103.73s. All12 related tests have passing results across runs; combined suite not claimed green. Final backend680/70 deselected, static green. [R13](../../.ai-context/phases/phase-02/2026-12-08-P2-R13.md).

## TS-02-89 — Old pinned grant retry and collector health overwrite (2026-12-08)

- Audit: market_worker.run_one failure could finish/requeue based on an obsolete pinned permission and write collector_health even if record_failure discarded its circuit update; cancelled failure also wrote health. Under existing source lock compare actual registry version before finish, suppress stale retry and health/circuit writes, skip cancelled health/circuit. Current-grant failure and unpinned gate-denial behavior unchanged. No new schema or provider policy.
- Real disposable PG17/OS-process test: old paused 429 after new grant+fresh successful writer leaves exact healthy row and circuit intact; cancelled in-flight429 also suppressed; current429 durable retry survives restart. Separate real process kill and pg_terminate_backend rollback before commit, stale lease fencing, duplicate proof, PizzINT slot and Toss lease/quarantine/review recovery; real HTTP SSE reconnect v4→fresh REST v5→delta v6, duplicate no v7. Synthetic inputs, test-only short leases/due adjustment, no operating failure claim. [R13](../../.ai-context/phases/phase-02/2026-12-08-P2-R13.md).

## TS-02-88 — P2-R12 display correction and PizzINT fixture clock boundary (2026-12-08)

- User requested three display-only removals. Earlier registry assertion expecting DRAM warning failed; replace with user-approved absence and unchanged units/cadence. Actual browser run failed direct replay at PizzINT v1 (other five present), before UI assertions. Likely host/DB cutoff mismatch, exact offset not measured. Scope synthetic PizzINT receipt clock to min(actual host UTC, disposable DB clock) around test poll; production unchanged. Existing replay sort and exact gap check retained.
- Final domain8, frontend54, lint/build and actual six-series browser1/51.49s pass; verify UI labels absent, underlying DRAM unit flags/Toss null source timestamp retained, prior authority revoke regression preserved. No actual CNN grant revoked or Toss cadence change. [Follow-up](../../.ai-context/phases/phase-02/2026-12-08-P2-R12-display-correction.md).

## TS-02-87 — Native browser fixture diagnostics and shutdown warnings (2026-12-08)

- Initial browser assertion output was truncated to tail; retain first bounded error text and identify missing series/version, plus bounded CDP diagnostic. New standalone mjs lint did not recognize browser evaluate fetch; declare global fetch only there. Initial failing runs printed Windows Proactor WinError10022 during shutdown; final expanded browser passed, no OS/root cause conclusion. Full scraper295 passed/2 skipped exit0 but Playwright pending tasks/TargetClosedError and lxml warnings remain. Accidental repository-root Ruff reported42 out-of-scope legacy findings; scoped backend/scraper checks green, unrelated files untouched. [R12](../../.ai-context/phases/phase-02/2026-12-08-P2-R12.md).

## TS-02-86 — Cross-series replay canonical ordering (2026-12-08)

- Actual expanded native Chromium test received terminal version_gap instead of CNN v1, then fresh ready/heartbeat. Reproduced twice. Code audit identified locale-dependent PostgreSQL ordering compared to Python sorted expected IDs; US_FED... vs UST_2Y... can differ. Exact raw collation order not separately measured. Canonically sort bounded replay tuples before comparison; do not deduplicate or weaken gap/authority/cutoff fences.
- Actual disposable PG17 direct six-series replay assertion and real HTTPS/SSE/UI passed54.30s, existing SSE8 passed34.60s. No claim of sustained/all-source production acceptance. [R12](../../.ai-context/phases/phase-02/2026-12-08-P2-R12.md).

## TS-02-85 — DOUGHCON hidden by initial indicator pagination (2026-12-08)

- Real browser saw CNN update and PizzINT v1 but no DOUGHCON card. Actual catalog103 entries, DOUGHCON103rd, API default40 and client requests100. Home depended on general loaded pages. Independently request sentiment metadata and render one DOUGHCON card, protected value still gated by authorized snapshot. Added regression with first general page omitting DOUGHCON, general cursor remains. Actual three-source E2E passed37.71s, final expanded E2E passed54.30s, web54 and mocked Chromium4 pass. [R12](../../.ai-context/phases/phase-02/2026-12-08-P2-R12.md).

## TS-02-84 - Integrated collector fixture denial and format regression (2026-12-08)

- Ruff E501 SQL string length102 fixed by splitting literal. First actual shared PG17 test reached DRAM adapter denial, incorrectly expected None from claim; actual PermissionDenied is intended. Updated test expectation without relaxing adapter grant. Expanded MEXC/BOJ, parallel CNN scheduling, archive fallback and no-network sentinel.
- Final related PG17 3/96.93s and scraper/workflow regression 2/128.17s, nonintegration680/68 deselected, static and all-profile config5 green. All transport fixtures only; full simultaneous collector processes and operating integration pending. [R11](../../.ai-context/phases/phase-02/2026-12-08-P2-R11.md).

## TS-02-83 - Shared source circuit and grant-version fences across collectors (2026-12-08)

- Audit: generic record_failure omitted 418/nonfinite and could overwrite a longer deadline/current block; error writer used current rather than originating permission. Official poll and market stream coupled retry to permission version. Generic runner lacked circuit recheck at dispatch and commit. No measured new provider incident.
- Fix: source-serialized generic failure with pinned version, conservative 418 three-day floor (bounded), retain longer active retry and current-version block; fetch/storage pin and independent cooldown before I/O/storage; source lock order aligned in success/failure. Official rate poll and stream no longer bypass time fence on regrant. No schema or cadence change.
- Actual disposable PG17 shared test verifies 32 market observations/slots, BOJ document/rate shared cooldown, ban preserved against shorter error and regrant, stale failure cannot overwrite, in-flight result fails without new observation, independent CNN/Toss/DRAM/FedWatch scheduling and archive fallback. No live network. Existing source-specific regression green, remaining all-source runtime and recovery gates in R12-R15. [R11](../../.ai-context/phases/phase-02/2026-12-08-P2-R11.md).

## TS-02-82 - SSE aggregate version reversal vs replay (2026-12-08)

- Symptom from code audit: SnapshotGate ignores all versions <= current, so a lower stream version greater than original REST baseline after a newer stream version is silently discarded. Not a measured production incident.
- Fix: store per-aggregate REST baseline; ignore <= baseline and exact current duplicate, resync when baseline < incoming < current; preserve contiguous sequence, unknown/gap/overflow and aggregate separation. No global cursor. Focused Vitest new independent A/B test and existing gate cases pass, full web53. Real PG17 HTTP test confirms contiguous v2/v3 and source/session revocation; not a live provider stream.
- Remaining: real high-rate/slow-consumer and all-source operating checks. [R10](../../.ai-context/phases/phase-02/2026-12-08-P2-R10.md).

## TS-02-81 - SSE initial snapshot failure and authority-loss cache boundary (2026-12-08)

- Code audit: snapshot fetch failure could leave existing SSE connection alive/stale forever; heartbeat alone reset reconnect backoff. Invalidation could cancel ongoing snapshot. Terminal authorization resync cleared market caches via generic disconnect but previous auth=true remained until async recheck.
- Fix: failed sync disconnects and retries fresh ready/snapshot with existing bounded backoff, only synchronized heartbeat resets failures, coalesced invalidate cancelRefetch:false; terminal authorization_changed/authority_unavailable cancels old authority check and sets session false before cache purge/recheck. Existing generation fencing/limits preserved. No production backend or grant change.
- Regression: focused web8/2.64s, full web53, Chromium4/24.3s incl actual mounted private history disappears before delayed mock session check. Actual disposable PG17+loopback HTTP backend focused8/66.25s incl version replay/source revoke/reconnect/session revoke. Backend nonintegration680 and static green. Existing proxy ECONNREFUSED/large chunk/deprecation warnings remain. Full actual browser/DB/operating end-to-end not claimed. Git push dry-run exit128 authentication unchanged. [R10](../../.ai-context/phases/phase-02/2026-12-08-P2-R10.md).

## TS-02-80 - Committed context conflict markers after merge (2026-12-08)

- Symptom: main 66deba4 CONTEXT lines6,7,9 contain literal merge markers. Local/remote identical and clean, compare and local diff show only two context files changed since R09; R07-R09 code and TS-02-74-79 already published.
- Cause: committed markers verified; exact editing sequence unknown. Previous local-only and divergence status historical. No need for rebase or force push.
- Fix: remove three marker lines, preserve both sides, mark old handoff historical and insert current precedence. Initial connector write disconnected; remote remained unchanged, local normal Git fallback. [Audit](../../.ai-context/phases/phase-02/2026-12-08-postmerge-reentry-audit.md). Verify diff and remote readback; no new application tests. #162 later verified completed/success (all four jobs). Local commit 55388df created; normal push blocked by unavailable Git credentials (noninteractive exit128), remote unchanged. Phase2 VALIDATION_PENDING / Phase3 IN_PROGRESS.

## TS-02-79 — 경제지표 선택 키 정규화 및 브라우저/타입 회귀 (2026-12-08)

- HTML option without explicit value normalizes trailing whitespace; group ID no longer matched when selecting another source/unit. Reproduced by new Vitest, set explicit value; fix test getByLabelText and required link_status, earlier exact role selector/undefined key TS errors. Final 50 Vitest, tsc/ESLint/build and 3 Chromium tests pass. Fixture/strategy tests still emit localhost dry-run endpoint ECONNREFUSED (no backend attached), no real service proof; Vite chunk warning retained. [R09](../../.ai-context/phases/phase-02/2026-12-08-P2-R09.md).

## TS-02-78 — 시계열 결측 연결·기술지표 오버레이와 품질 근거 (2026-12-08)

- Previously dropped dated null observations and invalidated daily rows, risking bridged gaps; category axis implied equal time spacing and features only textual. Keep known invalidation gaps, time-scale UTC for observations, separate delayed reference scatter, use stored optional features without recomputation. Detail range filter explicitly capped at fetched200, read refresh/error gating and timestamps/unit. Browser mocked 403 hides history chart/table, mobile390 no document overflow. Unknown sessions, complete historical coverage, real backend/browser and global SSE revocation still open. [R09](../../.ai-context/phases/phase-02/2026-12-08-P2-R09.md).

## TS-02-77 — DRAM 단위 provenance 및 관련 공급원 회귀 검증 (2026-12-08)

- API unit previously lacked per-point unit basis; expose existing unit_basis/source_unit_verified, not new approval or unit conversion. USD/module user-configured, upstream unit independently unverified. Existing oil StreamFailure-only Chart and VIX 10s TTL regression pass, actual natural outage/live recovery and real-time VIX alternative still open. [R08](../../.ai-context/phases/phase-02/2026-12-08-P2-R08.md).

## TS-02-76 — FedWatch 수집 완료시각과 브로커 수신시각 혼동 (2026-12-08)

- Direct snapshot ordering formerly used receipt, including delayed reimports. Optional UTC captured_at from completed worker or pinned original, enforce receipt age <=24h and unchanged review/permission/hash fences; known capture order and archive day comparison, legacy absence explicitly unknown. Provider source_event_at remains null. PG17 scheduler regression and real pinned artifact replay pass. Initial heartbeat mock lacked details, fixed mock not production validation; uv absent and formatting corrected. No new CME request/operating write. [R08](../../.ai-context/phases/phase-02/2026-12-08-P2-R08.md).

## TS-02-75 — 상품별 거래일 DTE 근거 표기 및 UI 행 식별 (2026-12-08)

- API previously returned session count without associated reviewed calendar availability/evidence; evidence React key could collide across families. Add optional supporting calendar review time/reference only when exact product calendar supports non-null DTE, distinguish date-only ET countdown from intraday, include source/family in row key. Real disposable PG17 test confirms pending/triple/quadruple/conflict, calendar count mismatch, historical cutoff and current permission revocation. Related50, backend679, web45 pass; actual contract calendars still unverified. [R07](../../.ai-context/phases/phase-02/2026-12-08-P2-R07.md).

## TS-02-74 — 날짜형 결제일·확정 세션 불일치와 상품 캘린더 범위 (2026-12-08)

- ExpiryClaim checked settlement timestamp versus session but not standalone settlement_date; reject contradictory date-only evidence without inferring time. Align ProductSessionCalendar nonempty/count/coverage limits with importer. Preserve separate nominal expiry/last trade/processing and original evidence. Unit and isolated PG17 regression pass; no provider request or production permission changes. [R07](../../.ai-context/phases/phase-02/2026-12-08-P2-R07.md).

## TS-02-73 — SEC 수정 공시 및 공시별 가이던스 이력 식별 (2026-12-08)

- 8-K-only discovery and literal comma split missed 8-K/A or whitespace around Item2.02. Accept exact trimmed token, separate accession for each filing, preserve no automatic amendment supersession. UI shows accession and review availability, no claim of latest-current outlook. Synthetic PG17 first filing four rows plus amendment one row; earlier PIT unchanged, same-scope conflict rejected. Local related11, backend679, web45 pass. Actual SEC/IR source proof remains deferred. [R06](../../.ai-context/phases/phase-02/2026-12-08-P2-R06.md).

## TS-02-72 — SEC 수집 기록과 독립 검수 연결 및 시각 근거 (2026-12-08)

- Optional capture UUID validated against current-permission inbox, document key/URL/timestamp/rendered hash and original candidate hash at review/promotion. API exposes capture and review IDs, raw/rendered/candidate hashes and SEC acceptance only when parsed capture supports it. Distinguish SEC acceptance from issuer publication; legacy offline reviews retain old hashes and no invented capture evidence. Test rejects unknown capture, mismatched document hash and changed acceptance. No real provider request; full original raw HTTP chain replay and issuer IR acquisition still open. Initial new-test lint F401/UP012 fixed. [R06](../../.ai-context/phases/phase-02/2026-12-08-P2-R06.md).

## TS-02-71 — BOJ 목표금리 원본 검수 연결 및 개정 검증 (2026-12-08)

- BOJ promoted targets lacked direct review provenance and application persistence did not enforce independent review. Add exact current-grant review/candidate hash, rendered document SHA and optional reviewed effective date checks; preserve prior records, existing candidate hashes without explicit date, and separate target endpoints. PG17 denies missing review and forged rate with valid review ID; correction preserves old PIT and does not invent effective date. Initial new integration failed httpx.StreamConsumed because mock response used pre-consumed content; changed mock to ByteStream, not production raw capture. Final related27 pass, nonintegration679, frontend45. Actual BOJ candidate not reviewed in this session. [R05](../../.ai-context/phases/phase-02/2026-12-08-P2-R05.md).

## TS-02-70 — 정책 목표·실효금리와 관측일·결정일·발효일 혼동 (2026-12-08)

- FRED daily target endpoints, BoE/ECB daily observations and BOJ realized call rate must not infer decision/effective date. Exact source/unit classification, separate API date roles, optional BOJ reviewed effective date and UI labels. No inferred release time or rate midpoint. Synthetic PG17 and frontend tests passed; direct Fed/FOMC, BoE/MPC, ECB decision documents and actual effective/publication evidence still unverified. [R05](../../.ai-context/phases/phase-02/2026-12-08-P2-R05.md).

## TS-02-69 — 공식 경제지표 중복 반환 시 관측시각 불일치 및 과거 개정 역전 (2026-12-08)

- Duplicate semantic event returned new incoming observation timestamps although DB retained earlier revision; changed delayed observation could acquire a higher revision with regressed availability. Return stored original event on duplicate; reject regressing first_seen_at/available_at for changed observations, atomic batch rollback via existing official circuit. FRED realtime_start/end date-only context persisted separately in existing provenance, not content hash or inferred publication. New PG17 test covers 9 identities +6 revisions, repeated identical receipts, PIT before correction and rejected delayed correction. Existing rights policy preserved. Final focused53 pass, full nonintegration678, web45. Actual historical ALFRED data and operating DB unverified. [R04](../../.ai-context/phases/phase-02/2026-12-08-P2-R04.md).

## TS-02-68 — BLS 응답 부분 누락·중복 및 receipt clock 일관성 (2026-12-08)

- Previous BLS request accepted subset of requested series and allowed repeated/future period identities or absent value field; official_poll clock not forwarded to BLS receipt. Require all requested series, bounded unique valid periods, explicit value field, preserve "-" null; sample injected clock after response. BEA/Census reject future current-year periods. No provider call or permission weakening. Four new BLS invalid-batch regression cases, FRED date-window regression, existing Phase2 DB suite all pass. [R04](../../.ai-context/phases/phase-02/2026-12-08-P2-R04.md).

## TS-02-67 — 누적 거래량 차트의 원본 틱 시각 중복 및 결측 연결 (2026-12-08)

- Local 1Hz volume samples can share provider source_event_at; old generic line chart used source time for every sample, filtered nulls, and could misrepresent gaps. R03 uses received_at local sample time for cumulative volume, retains stale/reset/disconnected/no_data as null and connectNulls=false; valid/no_update values retained; regular quote invalidation likewise remains a gap. Not provider 1Hz or fabricated missing samples. Three ECharts option regressions pass, web total45; full browser/visual acceptance R09. [R03](../../.ai-context/phases/phase-02/2026-12-08-P2-R03.md).

## TS-02-66 — 무효화된 최신 일봉의 detail/snapshot 표시 및 이전 지표 재노출 (2026-12-08)

- Existing detail projected metadata into DailyBar without finality/invalidation guard and exposed scalar close; latest snapshot likewise exposed invalidated close; frontend selected features from last remaining valid bar, potentially reviving older snapshot. Shared displayable_daily validates confirmation/adjustment/session/OHLCV/close, masks invalidated detail and snapshot value, no rewrite of underlying observations. Frontend latest features anchored to latest row, no fallback after latest invalidation. PG17 test proves revision2 null and previous revision1 at earlier PIT cutoff; focused41/55.57s, full nonintegration673, web45; hosted new commit not yet run. Actual approval/finality, prior-input revision recomputation, generation continuity and UI acceptance remain separate. [R03](../../.ai-context/phases/phase-02/2026-12-08-P2-R03.md).

## TS-02-65 — 논리 지표 주기·검증 상태·시각 표기 계약 불일치 (2026-12-08)

- FedWatch registry 15m was a misleading cadence; actual broker min 6h and 4 starts/24h, 15m is job deadline. Treasury 4 tenor logical 1m interval was not 900s polling; TTL300 separate. VIX prior generic unverified text omitted 12/7 actual ~15min delay; DRAM USD/module configured not independently verified; NQ registered only. FedWatch card labeled broker received_at as collection time, misleading for replay. R02 corrected display/registry metadata, not runtime schedule, physical IDs, rights, TTL or original timestamps. No independently verified capture date added; directDay receipt-based comparison remains R08/R09 provenance item.
- Initial root-level pnpm exec prettier failed (command not found); package-scoped pnpm --dir apps/web exec prettier succeeded. Final backend nonintegration 673 passed, web 42 passed, typecheck/build, mypy178/schema/Ruff green. [R02 detailed evidence](../../.ai-context/phases/phase-02/2026-12-08-P2-R02.md). R02 hosted execution not yet claimed.

## TS-02-64 — 폐기한 Yahoo 원유 WS가 기존 선택 이력으로 재노출 (2026-12-08)

- Reproduction from current code: authorized_dashboard.read_snapshot accepted legacy WTI/BRENT_YAHOO_FUTURES_WS selected row with value and recent health (<=60s); indicator registry still exposed both old WS logical cards; web label could display old selected WS. Contradicted user-approved HTTP-only on genuine Binance disconnect. Removed selection branch, hide old logical cards, client maps legacy selected WS to null/unavailable. Preserve physical IDs, historical authorized data, source rights, Binance/History eligibility, raw hashes. No data migration or actual provider call.
- Verified disposable PG17 inserts legacy fixture observation and selection: historical detail readable, active selection null, primary recovery succeeds. Focused backend 43 passed/28.18s; UI regression shows unavailable and no stale WS quote, web total42 pass. Local verified, hosted R02 pending. [R02](../../.ai-context/phases/phase-02/2026-12-08-P2-R02.md).

- TS-02-63 subsequent hosted verification: [Actions #157](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/48008773895) on c53e211 completed SUCCESS, all 4 jobs success including both previously failing scraper paths; isolated Chromium 295 passed/2 skipped. Resolved and verified on repaired commit.

## TS-02-63 — FedWatch import container test collection fails (2026-12-08; UNRESOLVED)

- **후속 2026-12-08 (LOCAL VERIFIED / HOSTED PENDING):** Fixed test-only capture path discovery and added layout regression. Actual isolated Chromium image full 295 passed/2 skipped (raw capture absent), focused 3 passed/2 skipped, exit0. Source permissions/hash/age checks unchanged. Hosted full CI/compose still pending. [Repair evidence](../../.ai-context/phases/phase-02/2026-12-08-shared-ci-repair.md).

- **증상/실제 증거:** [Actions #153](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47866943683), [#154](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47872309465), [#155](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47996798664) isolated Chromium/fixture-compose fails at `tests/test_fedwatch_import.py:12`: `ROOT = Path(__file__).resolve().parents[3]`, `IndexError: 3` during pytest collection, exit2. Subsequent smoke steps skipped.
- **확인된 원인:** `/app/tests/test_fedwatch_import.py` does not have a fourth parent; host checkout depth assumed at import time. Not a live CME parser, site permission or browser data failure.
- **수정 계획/기각:** No code change in audit. Resolve optional local capture safely regardless of layout, skip only missing-capture-dependent tests while collecting independent broker tests. No raw provider capture upload, permission weakening or bypass of immutable proof/24h age gate.
- **재검증:** NOT RUN after fix (not implemented); isolated Chromium, fixture-compose, full hosted CI required. [Phase2 audit](../../.ai-context/phases/phase-02/2026-12-08-phase2-repository-audit.md).

## TS-02-62 — 실제 CME 수집물의 운영 DB 연결 부재·폐기형 PG17 통합 (2026-12-08)

- **사용자 목표:** 성공한 12/8 CME CN 8회의/48개 분포를 실제 운영 DB에 넣고 최신 정상 수집값으로 조회.
- **실측 운영 차단:** 호스트 `.env.phase2` 파일과 Market broker/read, App runtime DSN이 모두 없음. `scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive preflight` → `operational environment file missing` exit1, `fedwatch-status` exit1. 기존 `autoaxe-seibro-local-postgres-1` 중지 컨테이너는 운영 DB라는 근거가 없고 현재 시장 브로커 활성 증거도 없음. **운영 권한을 임의 생성하지 않았으므로 현재 실제 운영 DB 저장 0회**.
- **구현:** 이미 검증된 12/8 수집 JSON/audit/daily의 3 SHA256을 고정 검증하고 8회의·48bin·최근24h·미래회의를 통과해야 기존 mTLS의 승인 scheduled-job 1개만 claim→heartbeat→quarantine하는 `autoaxe_scraper.fedwatch_import` 단발 진입 제공. 자동 reviewer/auto promote/새 CME 요청 없음. `--preflight` 무쓰기·무네트워크, 잘못된 proof/만료/권한/예약 부재 fail-closed.
- **검증:** 실제 수집 파일을 사용한 폐기 PG17 운영형 E2E에서 mTLS·Quarantine→독립 리뷰→원장 승격→Owner 200·비Owner 403·익명 401, 중복 승격 차단까지 **1 passed/22.18s**, 추가 importer unit **4 passed**. 첫 E2E 초기 2개 테스트 코드 오류(읽기 전용 SET TRANSACTION 순서, `100` vs `100.0` 문자열 비교)는 각각 수정하고 재검증. 수집 원본 시각은 null 유지, broker 제출시각과 실제 브라우저 캡처시각을 혼동하지 않음.
- **남은 것:** 실운영 설정/권한/네트워크 검증과 독립 review, 실제 운영 시장 원장·Owner BFF 통합. 만료시 과거 스냅샷을 최신으로 위장하지 않고 신규 승인된 실수집 사용. [전체 로그 및 인계](../../.ai-context/phases/phase-02/2026-12-08-fedwatch-real-capture-db-integration.md).

## TS-02-61 — FedWatch CN 3회의 이후 탭 중단 → 신규 실사이트 8/8 성공 (2026-12-08)

- **이전 현상:** 2026-12-06 CN 직접 Chromium 실측 163 브라우저 요청, QuikStrike 표가 보였으나 3개 회의까지 처리 후 `SchemaChanged("FedWatch selected meeting did not update")`로 종료. 당시 12초였던 전환 검사와 화면 날짜 확인/회의 되돌리기 로직이 뒤이어 수정되었지만 실사이트 효과는 미검증이었다.
- **수정된 코드(실행 전 기존 커밋):** 화면에 실제 표시된 날짜로 선택 회의 일치를 검증, 30초 bounded wait, N−1 재선택→N 1회 재시도; 동적 회의 탭/표시 iframe, `Target Rate (bps)` 제목 검사, 수동 CDN/JS 요청 차단 없는 일반 Chromium. **이번 실행에 되돌리기 분기가 실제 사용됐는지는 관측되지 않아 단정하지 않음.**
- **현재 결과:** 2026-12-08 00:57:05 KST 사용자 승인 CN 1회 `scripts/fedwatch_live_capture.py --portal cn --execute` → **exit0, 8회의 완료, 171 requests, checkpoint complete**, EASE/확률 표 visible. 2026-12-09~2027-11-17 unique 8 dates, NOW 확률 합계 약100%, 48 독립 금리 구간/CSV 행. Git ignored local `.phase0-cache/fedwatch-cn-live-result.json`, `fedwatch-reference/daily/2026-12-07.json`, CSV 및 audit 저장. 단발 예산 1/4 사용 후 중단, KO 추가 시험 없음.
- **해석 제한:** optional 리소스/콘솔 오류 6개 등이 있었으나 추출은 성공. 성공 한 번으로 브라우저 공급자 접근권·실서비스 제한 egress·24h 지속성·운영 최종 검수는 입증되지 않는다. CME 원본 UI가 표시하는 *Data as of*는 별도 `source_event_at` 검증 전이므로 `null`, `manual_review_required`, auto trading false. 현재 브로커·Postgres·Owner API는 실제 CME 데이터로 재시험하지 않음. [실측/단발 예산/출력 SHA](../../.ai-context/phases/phase-02/2026-12-08-fedwatch-cn-live-once.md).

## TS-02-60 — Yahoo 원유 WS 수신 0→Binance 장애 시 Chart HTTP만 사용 (2026-12-08)

- **증상:** `CL=F`/`BZ=F` Yahoo WS를 앞선 동시 구독 35초, 독립 구독 55초에서 각 0 frames. 기존 `run_oil`은 Binance `StreamFailure` 후 Yahoo WS 구독/60초 대기 → 무응답 시 Chart HTTP로 분기하므로 보조 소스 전환이 불필요하게 지연될 수 있었다. 사용자가 **WS 폐지, Binance 실제 장애 시에만 Yahoo API** 명시 요청.
- **원인/판단:** 해당 WS가 영구적으로 미지원인지는 미확정. 하지만 이 서비스에서 보조 소스에 스트리밍이 불필요하고, 이미 존재하는 승인형 Chart API가 더 단순하여 운영 정책을 변경. Yahoo 제공자 사용권은 기술적 응답과 별도. WS 0 frames가 Binance 장애는 아니며 일반 무수신을 fallback trigger로 해석하지 않는다.
- **수정:** `oil_ws.py` Yahoo codec/stream 제거, `oil_fallback.py` Yahoo WS generator 및 `fallback` Stream 의존 제거. 엄격한 Binance `StreamFailure`에서만 Chart 진입, 기존 `source_id=yfinance` 양쪽 fetch/storage gate·evidence 일치 SHA256 contract·300초 예약/공유 회로·원본시각·`automated_trading_allowed=false` 유지. WS ID는 과거 데이터 및 스키마 호환을 위해 보존만. 진단용 원유 WS allowlist 제거.
- **검증:** 원유 단위 회귀 31건 통과(개별 WTI/Brent, 조용한/오류 primary 무호출, 실제 장애 시 Chart, 인증/취소/재연결/429 회로), 격리 PostgreSQL17→source 권한/원장/Owner 조회 API fixture **1 passed / 24.05s**. 실 Binance/실 Yahoo 결합 라이브 전환과 운영 배포는 **미실행**. [Phase 로그](../../.ai-context/phases/phase-02/2026-12-08-yahoo-oil-http-only.md). 아래 TS-02-59는 변경 전 실제 WS 원인 조사 이력이다.

## TS-02-59 — VIX 약 900초 source 지연·원유 Yahoo WS 프레임 0 (2026-12-07; 원유 WS 실행은 12-08 폐지)

- **당시 재현:** 미국 정규장 23:48:52–23:49:49 KST, 고정 `yfinance1.8.0` protobuf decoder와 프록시/우회/자동 재시도 없는 독립 WS 4개; 당시 `scripts/phase2_yahoo_ws_probe.py --allow-live-yahoo --symbols '^VIX' 'CL=F' 'BZ=F' 'NVDA' --seconds 55`. **2026-12-08부터는 원유 WS가 폐지되어 이 명령은 현재 허용되지 않음.** VIX 4 frames, 원본 시각 45초 진행, 원본→수신 901.234~902.360초. 원유 각각 정상 연결/구독 완료·0 frames, NVDA 대조 95 frames, 전체 오류 응답 없음.
- **확인된 원인:** Yahoo 공식 거래소별 데이터 안내는 **Cboe Indices = 15 min delayed, ICE Data Services**(https://help.yahoo.com/kb/finance/article-exchanges-data-delays-sln2310.html). 읽기 전용 `w32tm /stripchart`로 호스트 offset 약 +0.55초 관측; Windows Time Service 미시작이지만 900초의 원인은 아님. Yahoo WS 접속과 데이터의 실시간 제공은 별개. VIX 수신은 공급자 지연 정책에 일치하며 시각을 재기록/TTL 완화해 해결할 문제가 아니다.
- **원유 한계:** WS 연결·서브스크립션 요청 성공만으로 `CL=F`/`BZ=F` quote 지원을 확정할 수 없음. 개별 55초 0개와 앞선 5종 합동 35초 0개가 관측된 사실이며, 제공자 명시적 unsubscribe/unsupported 응답은 없었다. 공식 Yahoo 웹 delayed quote/Chart HTTP 지원은 WebSocket 지원 증거가 아니다. 단정적 “영구 미지원”이나 대체 인증/경로 우회 금지.
- **안전 경계:** VIX TTL10/원본 UTC timestamp/STALE/실거래 차단 유지. 유효 Yahoo oil WS 프레임 0이면 `quiet_bounded_session`, source selection 없음; 진짜 Binance primary transport fault 후에만, 독립 검수된 History 계약이 있을 때 Chart에 안전하게 분기. 해당 VIX 및 WTI/Brent 합성 회귀 3건 추가, focused **29 passed**. Windows asyncio Proactor shutdown 비치명 `WinError10022`는 별도 원인 미확인.
- **후속:** VIX 10초 정밀도가 필요하면 권한과 지연을 확인한 별도 실시간 공급원 필요. CL=F/BZ=F 라이브 WS를 운영 자동 fallback 성공으로 표시하지 않음. 장시간/다일 실측·운영 소스 권한·NTP 교정·인증 API까지는 별개. [2026-12-07 실제 후속 조사](../../.ai-context/phases/phase-02/2026-12-07-yahoo-vix-oil-ws-probe.md).

## TS-02-20261207 — Yahoo 프리마켓 WS 실측의 승인·시각 사전조건 미충족
- 사용자 지시: 2026-12-07 약 23:00 KST 프리마켓 실제 Yahoo WS 시험, 본장 재검증 후 통합. 이전 사용자 연기 지시를 시험 범위에서 변경.
- 확인: 현재 실행 환경에는 Yahoo 관련 별도 evidence/market-runtime DSN이 없고, Yahoo 자체의 자동 접근 허가 확인이 없다. Yahoo Terms의 사전 허가 의무와 기존 provider gate를 사용자 테스트 요청이나 이전 synthetic grant로 대체할 수 없다. `w32tm /query /status` → Windows Time Service 중지(0x80070426), 실제 offset은 미측정.
- 조치: 실제 WS/HTTP 연결 **시도하지 않음**; yfinance1.8.0/websockets16.1.1 및 관련 5파일 fixture 회귀 **75 passed/3.45s**. 네트워크 허용·시각/future-event guard를 완화하지 않음. 정규장 조건부 후속 점검 2026-12-07 23:35 KST 예약. 본장 시험에도 승인 증빙이 없다면 미시도 상태를 보고해야 한다.
- 원인/잔여: 직접 WS 서버 문제로 확인된 것은 없으며 현재 문제는 공급자 승인 요건 미충족. 실제 프리마켓 시세 유무/WS 수신률·지연·DB roundtrip은 모두 미검증. [세부 검증 로그](../../.ai-context/phases/phase-02/2026-12-07-yahoo-preopen.md).

[현재 Phase 2 운영 기록](../../.ai-context/phases/phase-02/2026-11-27-01.md)과 함께 읽는다. 사용자 2026-11-27 별도 상세 기록 요구에 따른 문서이다.

## TS-02-58 — Yahoo 실제 protobuf `market_hours` 타입 불일치·동일 시각 거래량 누락 (2026-12-07)

- **증상/환경:** 미국 정규장 `2026-12-07 23:35 KST`, yfinance1.8.0/WebSocket16.1.1, `listen_volume()`에서 실제 NVDA32·QLD19 메시지 디코딩은 성공했으나 기존 `EquitySampler.observe()`가 **51개 전부 거부**, 로컬 1Hz `no_data`. 별도 direct protobuf 64 frames는 매 종목 동일 원본 timestamp에도 다른 cumulative `day_volume` 값이 빈번하게 발생. 실제 정상 연결을 샘플러/DB 성공으로 오판하지 말 것.
- **확인된 원인:** 로컬 고정 SDK `yfinance.AsyncWebSocket._decode_message → MessageToDict(..., preserving_proto_field_name=True)`의 protobuf `market_hours`는 **정수**(`1`), `time`·`day_volume`은 **문자열**. 기존 `EquitySampler.observe()`의 `market_hours` string-only 검사가 이를 전부 거부. 별도로 `VolumeSampler.observe`의 `event_at <= previous.source_event_at`는 같은 timestamp에서 증가한 거래량마저 버림.
- **수정:** 유효한 비음수 정수 market-hours를 문자열 코드로 정규화하되 1의 의미를 추정해 `REGULAR`로 대체하지 않음. 같은 원본 timestamp+동일 market-hours의 **엄격 증가 누적 거래량만** 수용. 역순·중복·감소/변경 상태·미래 시각·bool/음수는 기존대로 거부. 공급자 갱신 빈도를 1Hz라 주장하지 않으며 운영 grant/HTTP/fallback 설정을 완화하지 않음.
- **실측/재검증:** 수정 후 제품 실제 `listen_volume → sample_stream` 18초, NVDA16 valid+2 no_data, QLD11 valid+5 stale+2 no_data. 합성 regression 77 passed, 최종 전체 backend 비통합 658 passed/60 deselected, Ruff/format374/mypy178/schema 성공. 별도 폐기 PG17 합성 6개 및 **실제 Yahoo WS 28개** 원장 저장, 각각 integration 1 passed. `^VIX` 원본 시각은 902초 오래된 stale, Yahoo WTI/Brent 0 frames. Windows asyncio Proactor shutdown callback `WinError 10022`는 수신 종료 뒤 비치명적으로 관찰됐으나 발생 원인 미확인; 이 결함 원인으로 단정하지 않음.
- **잔여/제외:** Windows NTP 오프셋 미측정, VIX/원유 실제 저장 E2E·오래된 Quote 원인·Provider 권한/약관·실계정/SIP·장시간 soak 미검증. 테스트용 PG grant는 임시 fixture로 법적 공급자 승인이나 운영 자격이 아니다. [Session 로그](../../.ai-context/phases/phase-02/2026-12-07-yahoo-ws-live.md).

이 문서에는 문제의 증상과 정확한 재현 절차·환경, 조사/증거, 확인된 원인과 가설, 기각한 해결책, 변경 파일·기술 계약, 실제 재검증 결과, 잔여 위험을 별도로 기록한다. 원본 로그 전체나 비밀정보는 저장하지 않는다.

## TS-02-01 — Scrapling Selector API mismatch
- 재현: Python 3.12.10, uv 0.13.10, Scrapling 0.5.1; uv run --project apps/scraper --locked pytest apps/scraper/tests -q. 초기 5 tests 중 2 failures.
- 원문 증상: AttributeError: 'Selectors' object has no attribute 'get_all'. Did you mean: 'getall'? (parsers.py:23).
- 확인된 원인: 실제 Scrapling 반환 타입의 getall() 메서드를 get_all()로 잘못 가정. 외부 DOM 변경 및 차단과 무관.
- 수정: parsers.py text()에서 getall() 사용. 권한/격리 정책 변경 없음.
- 기각: 브라우저·stealth·proxy 우회, selector 감지 우회는 해당 오류와 관계 없으므로 시행하지 않음.
- 잔여: 실제 사이트 DOM/스크래핑 권한 미확인. 수정 후 검증 결과는 Phase log에 기입.

## TS-02-02 — Windows zoneinfo 및 Decimal 집계 타입
- 증상: Scrapling 첫 오류 수정 후 timezone fixture에서 ZoneInfoNotFoundError: 'No time zone found with key Asia/Taipei'. Backend mypy에서 sum(Decimal list)의 반환값이 Decimal | float | None으로 추론되어 Feature 매개변수 타입 오류 1건. Ruff formatter 전 E501 긴 행 4건.
- 원인: Windows Python 3.12 시스템 tzdata 미제공; Python sum 기본 시작값 int 0; 포맷터 전 긴 문자열.
- 수정: apps/scraper/pyproject.toml에 tzdata>=2025.1 추가, scraper uv.lock에 2026.6 설치. indicator_math.py의 합계 시작값 Decimal(0) 지정, Ruff format을 사용하여 긴 인자 목록 분리.
- 기각: 시스템 시계 변경, timezone 생략, mypy strict 정책 완화, 스크래퍼 browser/stealth 우회는 해당 문제에 무관하므로 시행하지 않음.
- 검증: 격리 scraper 5 passed in 0.42s, 백엔드 재검증 진행 중. 실제 웹 사이트의 source timestamp 검증은 별도 미완료.

## TS-02-03 — Playwright selector ambiguity / synthetic SSE proxy
- 증상: 최초 Phase 2 Playwright 실행에서 getByText('123.45') strict mode failure. 대상 요소 두 개: 실제 Fixture 값과 설명문 문구. 또한 fixture SSE route가 없는 단독 Vite preview에서 localhost:8000 ECONNREFUSED proxy 오류. 사용자의 실제 데이터 결측과는 무관.
- 원인: 텍스트 selector가 유일하지 않았고 E2E가 SSE만 mock 처리하지 않음.
- 수정: .indicator-value에 범위를 제한한 locator 및 고정 SSE ready 이벤트 route fixture 추가. 실제 네트워크 대신 테스트 응답을 보낼 뿐 실제 연결 성공으로 주장하지 않음.
- 재검증: 수정된 pnpm test:e2e 결과를 Phase log에 기록.

## TS-02-04 — ECharts JSDOM layout/canvas 부재
- 증상: 새 합성 차트가 Vitest에서는 테스트 성공하지만 HTMLCanvasElement.getContext() not implemented 와 ECharts zero width/height warning 다수. Playwright 실제 브라우저와 JSDOM 동작 환경이 다름.
- 수정: SVG 렌더러를 사용하고, 실제 레이아웃 폭이 0인 테스트 환경에서는 ECharts 초기화를 생략하며 의미 있는 대체 텍스트/ARIA 표기를 유지. 브라우저에서는 크기가 확보되면 그린다.
- 재검증: 전체 UI unit + 실제 Playwright 재실행; synthetic chart 외 승인 없는 공급자 차트를 생성하지 않음.

## TS-02-05 — 중복 실행된 PostgreSQL 통합 테스트에서 교차 DB 연결 타임아웃
- 재현: Phase 2 최종 전체 `uv run --project apps/backend --locked pytest apps/backend/tests -q --tb=short`를 서로 다른 로컬 도구 세션으로 두 번 동시에 실행하고, 같은 Windows Docker 엔진에서 Phase2 Docker Compose 이미지를 빌드했다. 먼저 시작한 suite는 77 passed (추가 expiration test 전). 나중 suite는 78 passed / 1 failed / 2 warnings / 208.00s.
- 실패 원문: `test_db.py::test_database_role_matrix:72`의 `pytest.raises(psycopg.OperationalError, match="permission denied")` 조건 불일치. 실제 예외는 `connection timeout expired; host localhost port 3017 (::1 and 127.0.0.1)`. 테스트는 타 DB 접근 거부를 기대했으나 그 시점에 host mapped port 자체가 응답하지 않았다.
- 조사: 동일 소스/DB 권한 테스트가 별도 앞선 단독 테스트에서는 통과했으며 새 Phase 2 DDL은 특정 실행 모드 전체 CONNECT 권한을 허용하지 않는다. 두 독립 Testcontainers PG17 테스트/Compose 빌드를 한 Windows Docker 엔진에서 동시에 실행한 환경 부하가 잠재 원인이다. **현재까지 자원 경합은 가설**이며 PostgreSQL 접근 권한을 잘못 설정했다는 증거 없음.
- 기각: `permission denied` 대신 `timeout`도 성공으로 처리하게 검사 조건을 완화하면 보안 격리 테스트가 실제 DB 접근 거부를 검증하지 못한다. DB 역할 추가·권한 완화, 우회하지 않는다.
- 조치: 중복 suite가 종료됐음을 확인하고 Compose build/smoke 완료 후 실제 PG role matrix를 단독으로 재실행, 정확한 결과를 기록할 것. CI는 한 job의 단일 pytest 명령으로 병렬 실행하지 않는다.
- 검증 및 잔여: 재검증 결과를 Phase log에 기입. Docker Desktop 고부하의 지속 여부를 별도 모니터링, 신규 schema가 실제 CONNECT 권한에 미치는 영향도 조회 필요.
- 단독 재검증: 중복 전체 suite/Compose를 종료하고 `uv run --project apps/backend --locked pytest apps/backend/tests/test_db.py -q --tb=short`를 단일 프로세스로 실행: 1 passed, 1 preexisting deprecation warning in 30.92s. 기존 cross-DB 실제 `permission denied` 기대가 통과했고 DB role 정책 변경 없이 복구. 자원 경합의 직접 증명은 아니나 병렬/빌드 동시 실행 상황의 일시적 포트 타임아웃이라는 가설을 지지. CI에서는 single full suite, 테스트 조건 완화 없음.

## TS-02-06 — 읽기 전용 Scrapling 테스트 컨테이너 Pytest cache 경고
- 재현: `docker compose --env-file .env.phase0 -f infra/compose/dev.yaml --profile scraper-fixture run --rm --build scraper-fixture`; network_mode none/read_only=true의 /app 경로에 pytest cache 생성 실패. `PytestCacheWarning: could not create cache path /app/.pytest_cache/... [Errno 30] Read-only file system`. 테스트 결과 자체는 5 passed, 1 warning in 0.67s.
- 원인: pytest cacheprovider가 설치/소스 디렉터리에 cache를 기본 저장하려는 동작. 운영 환경 보안정책(read_only)은 정상 기능.
- 해결: apps/scraper/Dockerfile의 pytest 실행에 `-p no:cacheprovider`를 추가해 cache 플러그인만 사용하지 않음. 파일시스템 read_only를 해제하거나 불필요한 writable layer 추가하지 않음.
- 재검증: 로컬 재빌드/CI 결과는 Phase log에 기록. 네트워크 차단과 캐시 설정은 별개.
- 재검증 완료: `docker compose ... --profile scraper-fixture run --rm --build scraper-fixture` → `5 passed in 0.54s`, 캐시 경고 제거, `network_mode: none`·read_only 유지.

## TS-02-07 — ECharts 패키지 초기 번들 크기 경고
- 증상: 프런트엔드 첫 Vite build에서 ECharts를 메인 페이지에 정적 import하면 전체 초기 JS가 크게 증가. 이후 구성에서도 `Some chunks are larger than 500 kB after minification` 경고가 남음.
- 조사: `apps/web/src/dashboard.tsx`에서 `FixtureChart` 정적 import 시 초기 렌더 경로에 ECharts 전체 시각화 라이브러리가 포함됨. 실제 금융 데이터 없음에도 브라우저가 차트 코드를 초기 다운로드할 이유가 없음.
- 해결: `React.lazy(() => import('./fixture-chart'))` 및 Suspense로 선택적 합성 차트 코드 분리. 실제 build: 초기 index JS 312.23kB(gzip 98.80kB), 별도 fixture-chart JS 504.47kB(gzip 173.45kB). chart 미사용 화면에 메인 번들 강제 포함하지 않음.
- 재검증: Vite build 및 Playwright E2E 통과. 차트 chunk 자체는 500kB 경고 임계값보다 4.47kB 커서 **경고 미해결**. 나중 실제 차트 구현 시 필요한 ECharts 컴포넌트만 로드하는 최적화/예산측정 및 브라우저 성능 테스트 필요. 경고 한도만 올려 숨기는 방식은 기각.

## TS-02-08 — Vitest include 글로브가 SSE 테스트 누락
- 증상: `apps/web/src/live.test.ts`에 SnapshotGate 순서/replay/gap/reconnect 테스트 2개를 추가했지만 `pnpm test`가 계속 `src/App.test.tsx`의 테스트 2개만 실행함. 모든 테스트 통과라고 보고하면 실제 신규 SSE 계약 테스트를 놓치는 문제.
- 확인된 원인: `apps/web/vite.config.ts`의 Vitest 설정 `include: ["src/**/*.test.tsx"]`에서 `.test.ts` 확장자를 제외함.
- 해결: `include: ["src/**/*.test.tsx", "src/**/*.test.ts"]`를 명시. 테스트 코드를 .tsx로 위장하거나 실행되지 않는 채 성공 주장하지 않음.
- 재검증: 최초 설정 수정 직후 `pnpm format:check`가 vite.config.ts 포맷 경고로 exit1; `prettier --write vite.config.ts` 후 `pnpm typecheck/lint/format:check/test` 전부 exit0. `src/App.test.tsx` 2개와 `src/live.test.ts` 2개, **2 test files / 4 passed in 11.24s**. 기존 2 passed에서 SSE 2 tests가 실제 실행되도록 수정.

## TS-02-09 — GitHub Actions Linux strict mypy 설정 차이
- 발생: Phase 2 원격 `main` 커밋 `ae1770db60f7aa21dc8b9ecf7e8e93cf6644c77f`, Actions run 45925994668 (`contracts-backend` job 140267300158)에서 Ruff/format 통과 후 mypy 실패. 로컬에서는 `uv run --project apps/backend --locked mypy apps/backend/src`를 사용했으나 CI는 `uv run --project apps/backend --locked mypy --config-file apps/backend/pyproject.toml apps/backend/src`를 실행해 엄격한 함수 반환값/제네릭 타입 누락을 발견.
- 오류: `apps/backend/src/autoaxe/adapters/dashboard_api.py:122: Function is missing a return type annotation [no-untyped-def]`, `apps/backend/src/autoaxe/entrypoints/auth.py:122: Missing type arguments for generic type "dict" [type-arg]`.
- 원인: 명시적 mypy 설정 파일 적용 여부 차이. 런타임 문제가 아니라 새 소스 코드 두 함수의 타입 서명 누락. CI 설정을 완화하거나 검사를 건너뛰면 정적 회귀를 놓치므로 금지.
- 수정: SSE fixture async generator를 `AsyncIterator[str]`로, auth session JSON 반환을 `dict[str, Any]`로 명시. 실행·인증·수집 권한 및 운영 플래그에는 변화 없음.
- 재검증: 정확한 CI mypy 명령과 Ruff, 전체 테스트를 실행하고 결과/후속 원격 CI run은 Phase 2 세션 로그에 추가. CI가 완전히 통과할 때까지 Phase 2 hosted verification을 성공이라고 주장하지 않음.

## TS-02-10 — 문서 종료 커밋의 Gitleaks 보안 규칙 오탐
- 재현: 실제 개발 소스의 보안 스캔이 통과한 후 Phase 2 최종 CI 결과를 추가한 문서 세 파일을 staging, `git diff --cached --check` 성공. 이어서 기존 고정 Gitleaks v8.30.0의 `git --staged --redact=100 --no-banner --verbose`를 Docker network none / read-only mount로 실행하니 `generic-api-key` 규칙 1건, `.ai-context/phases/phase-02/2026-11-27-01.md`의 최종 상태 설명행을 지목하여 exit1.
- 조사: 해당 행에는 실제 비밀번호/토큰·값이 없으며, 공급자 서비스 구성과 인증 자료가 배포되지 않았다는 사실을 영문 구문으로 설명한 문장만 존재. 탐지기는 구성품 이름과 바로 이어지는 일반명사를 비밀값 후보로 분류한 것으로 판단. 스캐너의 출력은 `--redact=100`으로 가려 두었다.
- 조치: 기술적 의미를 유지하면서 문구를 `production identity and mutual-TLS configuration`으로 변경. Gitleaks 규칙 해제·allowlist 추가·스캔 건너뛰기는 하지 않음.
- 재검증: 수정 후 동일하게 stage, `git diff --cached --check`, pinned Gitleaks 재실행 결과를 Phase log에 기록. 실제 비밀정보 유출을 허용하는 예외는 없음.

## TS-02-11 — Phase 2 Fixture 검증과 실제 데이터 수집 간의 기능적 격차
- 증상/재현: 사용자가 “미완료 된 Phase 2를 마저 완료해 주세요”라고 요청. 이전 P2.1~P2.8 검증은 96 registry 중 1 synthetic/95 unverified null, Keycloak/mTLS 미설정, source별 실제 DOM 검증 없음, backend stream은 fixture heartbeat만, 주식/ETF·경제발표·산업·심리 파서는 offline fixture.
- 조사: docs/development/PHASE_PLAN.md §5, docs/development/PHASE_02_IMPLEMENTATION.md 및 기존 phase-02 log, 실제 소스 코드를 대조. 검증된 것은 합성 계약/기반이며 허가받은 실사이트 스크래퍼/운영 서비스의 완료 증거가 없음.
- 조치: BLS 공식 Public API v1 bounded one-shot adapter와 원본시각을 추측하지 않는 파서, 0005 DB 일별 quota(25회), 승인·권한 변경 fence, PIT append-only 수정 이력, current redistribution 확인 API, 인증된 시장 시계열 API 및 선 그래프 구현. 허가 없는 호출을 기능 개발 요청에서 자동 승인된 것으로 처리하지 않음.
- 검증: offline MockTransport 9, 실제 PostgreSQL 권한·PIT 테스트, backend/API 및 프런트 테스트·CI는 후속 Phase 기록에 원문 명령/결과 기입. 실제 provider 네트워크 호출 0회.
- 미해결: BLS 공식 API가 공개라고 저장/재배포 권한 자동 취득 아님. Keycloak/HTTPS/mTLS, 실측 소스 약관·DOM, 나머지 BEA/Census/시장 WS/SEC 가이던스/거래소 만기, durable SSE는 별도 운영 증거가 필요.

## TS-02-12 — PizzINT 홈페이지 HTML 수집 방식의 이용약관 불일치
- 조사: 2026-06-25 PizzINT 공개 약관의 API 접근 가능 조항과 published API 경로 밖의 웹 스크래핑 금지 조항 확인. 기존 HTML fixture의 data-source 셀렉터는 실제 홈페이지 DOM에 있는 것으로 검증되지 않았고, 해당 방식의 활성화는 약관 위반 위험.
- 결정: homepage HTML 스크래퍼는 승인할 수 없음. apps/scraper/src/autoaxe_scraper/policy.py에서 PizzINT api_only=true 지정, apps/backend/src/autoaxe/application/scrape_broker.py의 PizzINT job permission은 서버 측에서 무조건 차단. 공식 허용 API endpoint/응답/호출량/재배포 조항 검증 전 수집 OFF.
- 기각: CSS/브라우저 stealth/proxy를 통한 HTML 우회, 단순 홈페이지 공개·사용료 무료만으로 접근권한 인정, 임의 공식 API URL 추측 금지.
- 검증: 별도 API-only 차단 단위 테스트 및 오프라인 broker 계약 회귀. 실제 API 호출 없음. 공식 API 스펙이 확인되면 신규 등록 source_id 및 명시적 승인 후 별도 검증 필요.

## TS-02-13 — TLS 고정 HTTP 파서의 정적 검사 초기 오류
- 증상: 신규 apps/scraper/src/autoaxe_scraper/transport.py 도입 시 Ruff E501 (public_addresses signature >100), B023 (loop 내 lambda가 conn 변수 캡처), mypy `PinnedHTTPS has no attribute _context`.
- 원인: 길이 규칙, late-binding lambda 테스트 문제, http.client.HTTPSConnection 내부 private API를 타입 계약으로 가정.
- 수정: Ruff formatter로 서명 분리, loop 람다에 기본 인자 target=conn으로 정확한 연결 바인딩, ssl context를 자체 `_pinned_context` 명시 필드에 저장해 SNI 사용. SSL 인증검사·IP pinning/네트워크 격리 정책을 완화하지 않음.
- 검증: Ruff/mypy 5 modules 통과, 9 scraper tests 통과(공개 IP·RFC1918/metadata 및 혼합 DNS 거부, 302/과대응답/압축 거부, revoke fence). DNS·통신은 모의 구현을 사용, 실제 사이트 접근/브라우저 렌더링 검증이 아니다.

## TS-02-14 — Playwright 개발 Preview에 인증 API 서버가 없을 때 불필요한 Proxy 오류
- 증상: 신규 공식 경제지표 Panel의 세션 확인 요청으로 UI E2E에서 별도 API 서버를 띄우지 않았을 때 `/api/v1/auth/session` → `ECONNREFUSED 127.0.0.1:8000`. 기존 합성 화면 테스트는 통과했지만 콘솔에 연결 오류.
- 원인: 이전 테스트는 health/indicators/SSE만 mock 처리했으며 새 auth 요청을 누락. 운영 백엔드의 실제 인증 실패가 아니라 단독 Vite preview fixture 구성 차이.
- 수정: apps/web/tests/fixture.spec.ts에 예상 401 unauthenticated mock 응답을 추가. 401 이후 UI는 외부 공식 데이터를 표시하지 않는 기본 차단 상태를 유지.
- 검증: 최신 Playwright 재실행 결과는 Phase 후속 로그에 기입.

## TS-02-15 — GitHub Actions 문서 전용 커밋에서 Docker Registry 레이어 다운로드 연결 재설정
- 발생: 구현 커밋 7e68159 CI [45928981099](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/45928981099)는 backend/frontend/compose/secret-scan 4/4 success. 이를 기록한 후속 문서 전용 커밋 38abe804의 workflow [45929321203](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/45929321203) 중 fixture-compose가 Docker 이미지 다운로드 단계에서 실패.
- 실제 오류: `docker compose --env-file .env.phase0 -f infra/compose/dev.yaml up --build -d --wait` 실행 직후, 고정 postgres:17 이미지의 Docker Hub/CDN 레이어 요청에서 `failed to copy: httpReadSeeker: failed open: failed to do request ... read: connection reset by peer`. URI에 포함된 서명/쿼리 문자열 전문은 민감한 임시 접속자료일 수 있어 보존하지 않음.
- 조사: 동일 구현 SHA의 직전 CI에서 compose success, 문서 전용 변경은 코드/도커/의존성 변경 없음. 오류는 이미지 pull 중 외부 CDN TCP 연결 재설정. 애플리케이션 예외나 DB 마이그레이션 오류라고 볼 근거 없음. CDN/runner 순간 장애 가설(정확한 외부 원인은 미확인).
- 대응: application 코드 및 Docker 이미지 digest pin과 보안 검사 비활성화를 변경하지 않음. 별도 재실행/새 CI 검증에서 결과를 확인할 예정. 코드 정적 검사 성공만으로 실패한 compose CI를 통과로 바꿔 주장하지 않음.
- 상태: 후속 workflow의 실제 완료/재검증 결과는 최신 Phase2 session log를 참조.
- **재검증 완료:** GitHub workflow run 45929321203, 최초 시도 run_attempt=1은 Docker Hub 다운로드 연결 재설정으로 failure. 코드·이미지 pin·권한 정책 변경 없이 GitHub Actions의 rerun-failed-jobs만 수행했고 run_attempt=2는 **2026-11-27T02:39:47Z completed/success**, fixture-compose 포함 4개 jobs success. 근본 CDN 장애는 외부 원인 가설이며 소스 코드 장애는 관측되지 않음. 최초 failure 기록 보존.

## TS-02-16 — 개인·교육·비영리 사용 목적에 대한 재배포 권한 과잉 적용 및 PizzINT API 과잉 차단
- 사용자 정정: “이 프로젝트는 개인용 & 교육용이고, 영리 & 서비스 목적이 아니기 때문에 사이트들의 데이터 이용 조건에 위배되지 않습니다.” 개인적 교육용 조회·보관을 제3자 상업적 공개 서비스/재배포로 분류하지 말 것.
- 원인: 이전에는 비공개 사용자 세션으로 조회하는 `query_events`와 `authorized_observations`에서도 `allow_redistribution=true`를 항상 요구하여 개인적 열람이 과도하게 차단됨. PizzINT는 2026-11-22 연구 문서에서 `/api/dashboard-data` HTTP 200 JSON 계약을 확인했는데, 후속 코드에서 API-only 웹페이지 전체를 broker에서 무조건 차단한 과잉 제한도 존재.
- 근거: [BLS 개발자 약관](https://www.bls.gov/developers/termsOfService.htm) 데이터의 2차 이용·인용 요건, [DRAMeXchange 약관](https://www.dramexchange.com/About/TermsOfUse) 개인·비상업적 이용과 제3자 배포 제한, [PizzINT 약관](https://www.pizzint.watch/terms) 개인·교육 목적 및 합리적 API 호출 허용/공식 API 외 스크래핑 금지. 모든 공급자의 모든 자동수집이 비영리만으로 허용된다는 주장과 구별.
- 수정: `AUTOAXE_PRIVATE_EDUCATIONAL_MODE=true`와 `AUTOAXE_PRIVATE_EDUCATIONAL_OWNER_SUBJECT_REF`를 모두 설정하고 현재 세션의 OIDC 소유자와 정확히 일치할 때만 개인적인 열람과 제3자 재배포를 구분. Source registry의 개별 승인·fetch/storage·증거·버전, 세션 인증 및 기본 비활성 상태 그대로 유지. PizzINT 수집 주소는 등록된 `https://www.pizzint.watch/api/dashboard-data` API로 고정하고 DNS/TLS 공개 호스트/JSON 유형/용량 검증 helper 추가; 브로커는 관리자 API용 승인 시에만 큐를 허용하며 홈페이지 HTML 폴백 금지.
- 배제: 공개 서비스·다수 사용자·제3자 재배포의 일반 허가, 유료 자료·인증 회피, CAPTCHA/프록시 우회, HTTP 실패 시 HTML 스크래핑, 실제 자동매매 활성화는 이번 변경에 포함되지 않음.
- 검증: Mock JSON/403/302/과대응답 및 private-vs-redistribution/auth/permission-revoke DB 통합 테스트로 재검증. 실제 운영 사이트의 스케줄러·Keycloak/mTLS 배포/실데이터 축적을 수행했다는 뜻은 아님. 최신 실행 증거와 Git SHA는 최신 Phase2 후속 로그 참조.

## TS-02-17 — 사용자 고정 이용 목적을 불필요한 선택형 ‘개인·교육용 모드’로 구성
- 사용자 원문(2026-11-27): “개인·교육용 모드는 또 뭔소린가요... 개인·교육용 모드 표시 그런거는 보기 거추장스러우니 제거하고 \"영리적 목적의 사용을 금지합니다\" 한 문장 정도로 최하단에 작게 표시하는 수준으로 대체해 주세요.”
- 문제: 개인·교육·비영리 목적은 서비스 자체의 영구적 전제인데 기존 구현에서 `AUTOAXE_PRIVATE_EDUCATIONAL_MODE=true`와 `AUTOAXE_PRIVATE_EDUCATIONAL_OWNER_SUBJECT_REF`라는 두 개의 별도 설정으로 설명하여 사용자에게 불필요한 UX/기능 전환처럼 전달됨. 실제 웹 UI에 해당 토글은 존재하지 않았지만 공통 푸터도 장황한 개발 환경 설명이었음.
- 변경: 모든 라우트의 `App.tsx` 공통 최하단 `footer.site-footer`를 정확히 **“영리적 목적의 사용을 금지합니다”** 한 문장만 표시하도록 교체. `style.css`에서 10px·중앙 정렬·중립색, 장식용 테두리 제거. ‘모드’ 스위치·뱃지·별도 고지 섹션은 만들지 않음.
- 서버 설정 단순화: 두 변수 선택형 모드를 폐기. 단일 서버 환경변수 `AUTOAXE_OWNER_SUBJECT_REF`와 현재 인증 OIDC subject 정확한 일치로 개인 소유자 조회를 식별. 공급자별 승인·저장 권한과 세션/스코프, 제3자 재배포 분리, 익명 조회 차단은 그대로 유지. 신규 환경변수가 미설정이면 기존의 재배포 허가 검사로 안전하게 폴백. `private_use.py`를 `owner_access.py`로 교체.
- 실패 및 조치: 초기 strict mypy는 Optional subject/owner를 `hmac.compare_digest`에 그대로 전달하여 `AnyStr type-var` 오류 발생. 명시적 None/빈 문자열 가드 후 비교하도록 수정, 재검증.
- 검증/잔여: React 단위+Playwright에서 최하단 문구 존재/불필요한 기존 푸터 부재, backend PostgreSQL 인증·권한·허가 조회, Ruff/mypy/CI 검증. 전체 결과는 최신 `.ai-context/phases/phase-02/2026-11-27-04.md`에 기재. 환경 설정은 사용자에게 UI 모드로 노출하지 않으며 실공급자 호출/실거래 배포는 별도 차단 상태.
## TS-02-18 — PizzINT의 불필요한 수집 범위 제거
- 증상/사용자 지시: PizzINT의 DOUGHCON 단계만 필요하며 Google Maps 및 기타 데이터 수집 내용을 모두 제거하라는 2026-11-27 요청. 기존 HTML parser와 별도 수동 항목, 범용 JSON 반환 함수 및 관련 명세가 과도한 범위였다.
- 조사: 공개 GET /api/dashboard-data의 실제 HTTP 200 JSON에서 defcon_level(정수 1~5) 직접 제공 확인. DOUGHCON 산출 또는 다른 데이터 수집은 불필요. 실제 호출 두 번에서 응답 timestamp가 이전보다 이른 값으로도 반환되므로 신규 관측/갱신 보장으로 해석하지 않는다.
- 수정: 고정 공개 API 전용 fetch_pizzint_doughcon으로 교체. 단계/응답시각/최소 검증 정보만 반환; 다른 필드는 폐기. HTML parser/수동 시리즈 제거, broker 후보 allowlist와 ledger 값/metadata 검증, 자동 주문 금지. 실패 시 대체값 생성 없음. 활성 문서에서 구 수집 방식을 제거하고 역사적 기록은 보존.
- 재검증: scraper pytest 29 passed, strict mypy/Ruff 성공, 전용 어댑터 실제 공개 API 단발 조회 DOUGHCON 5 성공. 운영 스케줄/worker/mTLS는 기존 미배포. 자세한 backend/원격 검증 상태는 [최신 인계](../../.ai-context/phases/phase-02/2026-11-27-05.md) 참조.

## TS-02-19 — DOUGHCON 변경 커밋 원격 push 인증 실패 및 동일 tree 복구
- 환경/증상: Windows PowerShell에서 local commit `ffbd04a8fb97f05502eec2f929b7e65fc0ed4815` 생성·staged Gitleaks 성공 후, `GIT_TERMINAL_PROMPT=0` 및 `git -c credential.interactive=never push origin main` 실행이 exit 128로 실패. 오류는 "Cannot prompt because user interactivity has been disabled", "unable to get password from user".
- 원인: 비대화형 git push에서 필요한 인증 정보를 얻지 못함. 서버 브랜치 충돌·소스 코드 오류로 인한 실패는 아님. 인증 만료 등 세부 원인은 확인하지 않았으므로 단정하지 않는다.
- 해결: 인증된 GitHub connector로 기존 parent `7146970946b4058c09b2c9b662b17fb21d63bd94`의 tree를 바탕으로 변경 29개 파일을 생성. 전체 tree SHA `5e3b0582c3cef99c7d793600d23534e0e69b5b11`가 로컬 구현과 일치한 뒤 원격 commit `c2d90cccbd32765a7a2f111eca4618f64ab30082` 생성 및 expected parent 기반 non-force ref update. 이후 `git fetch origin main` 및 clean/tree 검증, CAS local update-ref로 정렬. 자격증명 저장/출력, 강제 push, 기존 데이터 삭제 없음.
- 재검증: 재개 시 local HEAD=origin/main, clean 상태 확인. [GitHub Actions 45942185124](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/45942185124) completed/success, 4/4 jobs. 인증 문제는 GitHub connector 경로로 해결했으며 로컬 git credential 자체를 수리한 것은 아니다. 동일 문제 재발 시 검증된 방식만 사용하고 원격 변경과 충돌하면 중단·재확인한다.

## TS-02-21 — 사용자 Conda와 프로젝트 Python 계약 불일치
- HongDev Python 3.10.20은 프로젝트 3.12 전용 요구와 호환하지 않는다. 공유 환경/잠금 파일을 변경하지 않고 `conda run --no-capture-output -n HongDev`에서 절대경로 uv 실행기로 각 project locked venv Python 3.12.10을 사용. 상대 uv 경로 실행 실패(9009), Windows cp949 콘솔 Ruff 출력 UnicodeEncodeError는 절대경로 및 PYTHONIOENCODING=utf-8로 수정. Python 버전/CONDA_DEFAULT_ENV 직접 확인.

## TS-02-22 — yfinance HTTP 내부 fallback/retry의 제한 위반 위험
- 잠금 SDK 1.8.0 HTTP 구현은 cookie strategy 변경 등으로 실패 후 추가 요청을 만들 수 있다. 외부 요청 각각을 permission/cooldown으로 보호할 수 있다는 증거가 없어 NVDA daily/fundamentals 실제 HTTP adapter는 SDK 생성 전 명시적으로 실패하도록 차단. ETF corporate metrics도 요청하지 않음. WS는 독립 수신/heartbeat 및 제한적 reconnect 경로로 구현. 새 regression은 HTTP 호출 금지 경계를 검사하며, 합성 일봉/feature 테스트를 실제 Yahoo 응답 검증으로 바꾸지 않는다.

## TS-02-23 — PostgreSQL snapshot 테스트에서 host/DB 시각 차이 가능성
- 초기 전체 backend 102 passed / 1 failed: VIX version=1인데 snapshot value=null. 별도 역사 조회는 23.45를 반환했다. snapshot의 transaction timestamp와 available/ingested cutoff는 보안/데이터 시간 계약이므로 제거하지 않음. Windows host와 Docker DB 시각 차이가 원인 후보이며 직접 계측된 확정 원인은 아님. test fixture timestamp를 min(host UTC, DB clock_timestamp)-2s/-1s로 설정. 동일 test_phase2_db.py 단독 재검증 1 passed/16 warnings/39.22s. 전체 재실행 결과는 session 08 참조.

## TS-02-24 — 프런트엔드 snapshot mock 및 정적 검사
- 새 authorized snapshot REST 경로의 mock을 추가하고 기존 공식 지표 테스트의 대기 시간을 5s로 조정(병렬 Docker 부하에서 1s timeout 발생). pnpm workspace filter에서 formatter 실행, backend schema 명령은 `python -m autoaxe.adapters.schema` 사용. Vitest 6 passed, Playwright 1 passed, typecheck/lint/build 성공. ECharts bundle 500kB 경고는 잔존.

## TS-02-25 — 공식 poll CLI strict mypy lambda 추론 오류
- Ruff 포맷 및 E501/B023 조치 뒤 전체 strict mypy에서 official_poll_cli.py:28 Cannot infer type of lambda. loop variable capture가 필요한 콜백을 `functools.partial(fetch_release, task, client)`로 바꿔 late binding과 추론 문제를 제거. 최종 strict mypy 60 files, Ruff check/format 83 files, schema check 성공. 전체 backend 회귀 104 passed/16 warnings/99.28s로 TS-02-23의 초기 실패도 재검증됨. 권한/실패 정책 및 CLI opt-in 유지.

## TS-02-20 — DOUGHCON 전용 스케줄러 검증 중 정적 검사 및 운영 테스트 정리
- 요구/환경: 2026-11-27 사용자 5분 상시 수집 및 운영 연결 구현. 일반 poller의 queued retry/catch-up을 그대로 적용하면 요청 간격을 보장하기 어려워 전용 DB 예약 기반 poller를 선택.
- 최초 검사 실패: Ruff E501 다섯 건(긴 source permission 조건, SQL ON CONFLICT, health 호출 및 BFF 테스트 assert). 동작 변경 없이 식/SQL/문장을 여러 줄로 나누고 Ruff formatter 적용. 이후 Ruff/mypy 52 source files/schema check 통과 및 전체 backend 88 passed.
- 실제 연결 검증: 신규 전용 Docker image와 기존 환경과 분리된 신규 PostgreSQL smoke stack, source permission을 해당 test DB에서만 승인. 실제 API one-shot `pizzint: stored`, 즉시 재실행 exit0/not_due, daemon up. DB에는 DOUGHCON 5, API timestamp 2026-11-27T04:14:22.373Z, metadata={} 1건만 존재, 5m cadence와 healthy 확인. provider timestamp는 DB 확인시각보다 오래되어 5분 polling != 데이터 갱신 빈도임을 확인. 실제 5분 경과 재호출은 수행하지 않고 isolated DB 시간을 가속한 통합 테스트로 검증.
- 정리 중 한 combined tool request는 safety filter에 의해 실행 전 차단. 실제 smoke worker가 계속 실행되는 것을 막기 위해 정확한 신규 컨테이너만 docker stop, 별도 읽기 전용 SQL 및 두 smoke project compose down으로 정상 종료했다. 기존 볼륨/다른 프로젝트는 유지, 새 검증 volume `autoaxe-pizzint-smoke-20261127_fixture-data`만 보존. 비밀정보 노출 없음.
- 남은 조건: 실제 production DSN/private network/IdP 설정 없음; 배포 구성을 구현하고 smoke에서 검증했으나 현재 상시 운영 중은 아니다. 429/401/403 정책은 유지하고 새로운 provider 접근 조건을 임의로 완화하지 않는다. [Phase2 후속 로그](../../.ai-context/phases/phase-02/2026-11-27-06.md)에서 최종 검증과 Git 상태 확인.
- 최종 검증: 구현 commit `57fc976d06ae6ea4b56f665ed703cd8ca1aa84c1`, [Actions 45944333126](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/45944333126) completed/success, 4/4 jobs. 전용 worker packaging 및 미승인 source 차단 smoke 성공. 사용자 재개 요청 시 clean local/remote main 일치와 실행 중인 autoaxe 컨테이너 없음 확인. 이전 인증 오류를 재발시키지 않기 위해 GitHub connector를 통한 동일 tree 검증/non-force update를 사용했으며 소스 재호출 없음.

## TS-02-26 — 스크래퍼 검수 통합 테스트의 host/DB 시간 경계
- 증상: 새 실제 PostgreSQL17 scheduler/review 통합 테스트의 최초 실행에서 `review time in future`로 실패. Windows host UTC와 Docker DB clock이 차이날 가능성을 조사. 정확한 clock offset은 확정하지 않음.
- 수정: 합성 fixture의 review 및 submit 시각을 양쪽 clock의 공통 cutoff에 맞춤. 운영 future-review 거부, 권한 버전, hash 검증 정책은 변경하지 않음. 검수 timestamps를 임의 허용하는 대안은 배제.
- 재검증: 단독 신규 PostgreSQL 통합 1 passed / 50.71s, mTLS 5 passed / 7.93s, scraper 45 passed / 0.44s. 운영 환경의 시간 동기화는 별도 검증 대상.

## TS-02-27 — Yahoo 일봉 확정·HTTP 접근의 사전 차단
- 문제: 종료된 날짜만으로 원본의 확정 일봉 여부를 보장할 수 없고, SDK 내부 HTTP fallback 및 승인된 endpoint 여부가 확인되지 않음. 기존 TS-02-22와 연관.
- 수정: 공개 2024~2026 거래소 calendar + 명시적 provider_final 조건, 범위 외 거부, 실제 HTTP 호출/DB 예약 이전 fail closed. QLD의 기업 재무비율은 null 유지. 공식 허가 및 원본 finality 증거를 임의 추론하지 않음.
- 검증: equity 14 tests, Ruff/mypy 통과. 실제 Yahoo 요청 없음. 이후 연도 calendar 및 실물 계약 필요.

## TS-02-28 — 단순 SSE invalidation에서 durable version replay로 전환
- 이전 구현은 2초 polling 후 변경 알림만 제공하여 다수의 중간 version을 구별하지 못함. 실제 ledger range 조회와 최대 256 version, 연속성 및 overflow/reset 검사 추가. 프런트 버퍼가 gap 뒤 남은 이벤트를 무시하지 않고 계속 처리할 위험도 제거. REST snapshot 권한/quality 계약 유지.
- BOJ 어댑터 추가 시 Ruff I001 import 순서 위반은 순서 수정으로 해결. 전체 정적 검사/회귀는 [session 09](../../.ai-context/phases/phase-02/2026-11-27-09.md) 참조. 운영 long soak와 실제 source 수집 검증은 미완료.

## TS-02-29 — 검수형 수동 자료의 fetch 권한 결합
- 수정: 수동 전용 typed 경로에 승인/free_only/storage/evidence/current version 및 기존 audience gate를 적용하고 generic broker fetch 조건은 유지. 실제 자동 수집을 허용하지 않고 수동 capture/검수/조회 가능. 신규 migration 0011/0012; DB role 및 PIT 테스트 추가.
- 운영 browser/DOM/거래소 원본 일정은 미검증. 저장 허가 자체를 코드로 임의 생성하지 않음.

## TS-02-30 — 신규 검수 API와 프런트 테스트 정적/시간 경계
- 초기 Ruff E501 및 mypy unused-ignore/union type, MEXC B023은 길이·Pydantic/타입 주석·loop closure 수정. Ruff 전체 108 files, strict mypy 74 source files 및 schema check 통과.
- 기존 authorized events/ratio 테스트에 새 패널 assertions를 한 번에 추가하여 5초 전체 제한에서 timeout 발생. 기존/신규 UI 검증을 독립 테스트로 분리하고 SEIBro empty response mock 명시. 재실행 Vitest 8 passed (기존 테스트 4.631s, 새 패널 테스트 2.005s). 실제 API/IdP/공급자 검증은 아님.
- 최종 통합 재검증과 잔여 사항은 [session 10](../../.ai-context/phases/phase-02/2026-11-27-10.md) 참조.

## TS-02-31 — 첫 전체 백엔드 실행의 두 통합 테스트 실패
- 증상: 177 passed/2 failed/19 warnings/327.53s. Phase1 scheduler 300초 경계에서 24/1 기대값 대신 0/0. SEIBro는 read-only typed snapshot 허용으로 바뀌는 중 실행되던 이전 검사에서 접근 거부를 기대하여 실패. 소스 변경 중 테스트 시작한 검증 절차 문제도 있음.
- 조치: 모든 작업자가 수정 종료한 뒤 최신 트리에서 `test_phase1_db.py`, `test_seibro_review.py`, `test_authorized_seibro.py` 단독 직렬 재실행. 기존 scheduler 권한/간격 및 테스트 기대값 변경 없음. SEIBro raw capture/review 접근 거부, typed 조회 허용, write 차단, storage-only/owner/version 및 PIT assertion 유지.
- 결과: 22 passed/2 warnings/75.96s. 실패 두 개 모두 재현되지 않았음. 기존 scheduler 실패의 정확한 근본 원인은 미확정이며, 최신 전체 suite 단일 실행 재검증은 필요. 결과를 합산해 전체 통과율로 과장하지 않음.

## TS-02-32 — 공식 원문 수집 및 명시 기간 연결의 계약 경계
- 증상: 기존 검수 CLI는 파일만 입력 가능하고 경제 일정의 SUMMARY/날짜-only 증거가 누락되어 actual과 동일 관측 기간을 검증할 수 없었음. SEC 공개 submissions 및 동일 filing EX-99.1 관계, BOJ 연도별 결정문 목록을 확인. PDF 및 실제 HTML grammar는 미검증.
- 조치: fixed-source opt-in capture, source별 durable reservation/권한 fence/circuit. HTML만 정규화하여 candidate 출력, PDF 자동 파싱/자동 review는 배제. ICS metadata는 기존 provenance JSON에 보존; 동일 source/metric/unit/명시 period 외 링크하지 않음. 복수 일정·GDP estimate는 ambiguous. FRED 유효일을 Fed 실제 발표시각으로 대체하지 않음.
- 초기 Ruff UP047/B023 및 작업자 mypy annotation 2건: Python 3.12 type parameter 문법, closure 기본인자 및 명시 타입 수정. backend Ruff/format 118 files, strict mypy 80 files 통과. 원문 mock 3 passed, 경제 관련 scoped 25 passed. live/provider 계약 검증과 구별.

## TS-02-33 — 동일 시각 시계열의 최신 행 정렬 불안정
- 최초 전체 backend 207 passed/1 failed/15 warnings/120.57s. `test_sessions_scraper_permissions_and_quarantine`에서 동일한 원본 시각의 VIX 24, 24.5 중 24가 먼저 조회되어 기대값 24.5와 불일치. `authorized_observations`의 SQL 최종 정렬이 partition_at 다음 무작위 UUID 순서였으므로 동일 시각에서 ingest 순서가 보장되지 않았음.
- 수정: 관측의 영속 `series_version`을 조회 CTE에 포함하고 partition_at이 동일할 때 `series_version DESC`를 UUID 앞에 적용. 일봉 날짜 정렬, 원본 시각/PIT, 권한 조건은 유지. 테스트는 첫 두 값의 순서 [24.5, 24]까지 확인.
- 재검증: 수정된 `test_phase2_db.py` 전체 통합 테스트 1 passed/20 warnings/20.81s. 신규 MEXC·official document·경제 일정 DB assertion도 도달 및 통과. 최종 전체 재실행 결과는 session 11 기록 참조.
- 최종 고정 트리 재실행: 208 passed / 20 warnings / 113.70s / exit 0. 최초 실패를 단독 결과와 합산하지 않고 전체 단일 실행으로 검증 완료.

## TS-02-34 — SSE heartbeat 관측·admission 수명 및 복구 경계
- 조사: comment heartbeat는 EventSource listener에서 수신 확인할 수 없고 기존 capacity 반환은 generator finally에만 있어 첫 본문 yield 전 종료를 포괄하지 못할 가능성이 있었다. 실제 기존 누수 발생은 재현하지 않았으므로 예방적 보강으로 기록. client는 연결별 watchdog/명시 backoff가 없었음.
- 변경: named heartbeat version/mode, ASGI response finally, disconnect sleep 이후 재검사, browser 15초 watchdog, 3~30초 reconnect, old stream 무시, cache purge, snapshot mode/schema/version 검증. 450회 가속 polling 및 8개 실제 로컬 HTTP socket + 9번째 503 + revoke/close/reopen 검증 7 passed. production soak 아님.
- 프런트 신규 Vitest 2개 초기 통과 후 TypeScript TS18048 (배열 index가 undefined 가능) 발생. 명시 guard 추가, 이후 typecheck/lint/Prettier/전체 Vitest 10 passed/build/Playwright 1 passed. ECharts 기존 505.25kB warning 유지.

## TS-02-35 — 공식 캘린더 및 Protobuf 계약의 근거 범위
- BEA 공식 ICS는 text/plain MIME으로 제공되는 경우가 있어 공식 링크 및 PRODID 확인 후 제한적으로 허용. HTML/다른 producer/중복 UID/naive time/redirect는 거부. Census/Fed HTML과 MEXC 공식 proto의 접근 실패를 임의 endpoint/field number 추정으로 우회하지 않음.
- Binance QQQ 상장/endpoint 공식 문서와 실제 regional availability/응답 권리는 다름. 독립 series+300초 예약, UNKNOWN, fixed GET 및 permission/circuit fence. 기존 source-level grant evidence가 QQQ를 포함해야 하며 상품별 기계 검증은 미구현. scoped 51 passed, BEA 관련 28 passed, PG17 통합 1 passed. [세션 12](../../.ai-context/phases/phase-02/2026-11-27-12.md) 참조.
- 최종 고정 트리 전체 backend 265 passed / 21 warnings / 116.58s / exit 0, 정적 검사 및 Compose 설정 통과. 공급자 실측 및 운영 부하 검증으로 확대 해석하지 않음.

## TS-02-36 — 공식 Protobuf 및 PDF 계약 확보
- MEXC 공식 Apache-2.0 스키마를 upstream commit과 descriptor SHA256으로 고정하고 실제 field definition 기반 디코더로 전환했다. Protobuf과 pypdf 직접 의존성을 lock에 포함했다. WS 모의 응답은 실제 공급자 WS가 아니다.
- BOJ 공개 PDF의 정책 결정 본문과 반대 의견 텍스트가 함께 존재함을 확인했다. native text 후보 추출과 독립 검수 inbox를 사용하며, 확인할 수 없는 문서는 승격하지 않는다.

## TS-02-37 — 브라우저 순위별 부분 금액 및 캘린더 권한 경계
- SEIBro rank 1/2에서는 다른 세 금액이 미표시되므로 null과 명시 coverage를 사용한다. rank 3/4 산술·provenance 제약, DB CHECK/FK, 4개 로컬 Chromium fixture 및 실제 PG17 검증 유지. 빈 실사이트 tbody는 실제 조회 결과 검증으로 간주하지 않는다.
- 최종 캘린더 footnote 수정 직후 Ruff format check 1개 실패는 slice 공백 정렬만 수정했다. 재검증 결과는 세션 13 기록 참조.
- 공식 proto 원본 3개의 EOF blank line은 byte-identical 보존을 위해 수정하지 않고 나머지 staged diff의 whitespace check를 통과했다. Gitleaks의 generic-api-key 1건은 UcenterFaceAuthNotify.proto의 공개 SHA-256 값으로 실제 파일 hash와 일치했다. `.gitleaks.toml`은 기본 규칙 전체를 유지하고 해당 manifest 경로와 정확한 checksum이 모두 일치하는 경우만 허용하며 재검사에서 no leaks found/exit 0을 확인했다.

## TS-02-38 — 휴장일 보정 후 다음 분기 선택
- 기존 프런트는 UTC 명목 셋째 금요일을 선택하므로 휴장으로 목요일에 앞당겨진 만기가 끝난 금요일에도 지난 분기를 조회할 수 있었다. 서버에서 America/New_York 기준 보정 세션을 계산해 다음 후보를 선택하도록 변경했다. 2027-06-18 02:00 UTC(ET 목요일)는 DTE 0, 04:00 UTC(ET 금요일)는 다음 9월 분기. 테스트로 검증.
- 검수 manifest의 다른 미래 연도 존재만으로 과거 조회 실패 가능성 제거: 현재 pin 검증 후 개별 연도 review date 적용. 공식 달력이 없는 후보는 null, 권한/실제 확정 상태는 변경하지 않음. 초기 통합 assertion E501은 중간 변수로 수정. 신규 단위 테스트 6 passed. 전체 검증은 Session 14 기록.
- strict mypy 최초 오류: ReviewedCalendar 변수와 ProductSessionCalendar | None 변수가 동일 이름이라 assignment/arg-type 두 건 발생. 주식시장 calendar를 equity_calendar로 분리하고 재검사하여 96 source files 통과. 데이터 계약 또는 타입 검사 완화 없음.

## TS-02-39 — 실제 공식 API 결측 및 CSV 계약
- BLS Public API v1 HTTP200 REQUEST_SUCCEEDED 3 series×34 rows에서 CPI/실업률 '-' 2개가 Decimal ConversionSyntax 유발. BLS 공식 https://www.bls.gov/bls/bls-handling-of-missing-data.htm 에서 2025 예산 중단에 따른 API 결측 표기 확인. BLS parser에 정확한 '-'만 null로 처리(0 보간 금지, 임의 malformed 값 거부). 회귀 및 실제 102건(100 numeric/2 null) PG 저장 확인.
- BoE HTTP200 HTML 반환: 기존 Bank-Rate.asp / html.x param은 CSV contract 아님. 공식 Help.asp의 _iadb-fromshowcolumns.asp/csv.x=yes/VPD=Y/VFD=N 적용, 실제 483건 저장. BOJ STRDCLUCON 미래 survey date 차단은 null placeholder 가능성: 문서상 missing null skip을 date guard 앞에 이동, 실제 numeric future reject 유지. 수정 후 37건 저장.
- 초기 smoke가 실패 task 포함 exit0으로 반환한 문제: 모든 task 상태 검사 및 실패 exit1, source당 grant 1회, count delta 기록. 두 번째 임시 DB smoke 9 tasks 모두 성공/exit0, source keys/원본 payload는 기록하지 않음.

## TS-02-40 — 실제 시장 상품 enum 및 시계 불일치
- QQQ exchangeInfo HTTP200 실제 contractType=TRADIFI_PERPETUAL, 기존 PERPETUAL expectation 변경. MEXC detail/country type2는 문서상 suspended-pair class, state0/futureType1 및 pair_type provenance 검증. 재실측 두 REST adapter 정상 UNKNOWN. Protobuf 101 binary tickerDetail 실제 수신. 시세를 지수/실거래 또는 활성 거래 세션으로 단정하지 않음.
- Binance WS spot 및 futures 6개 symbol의 실제 T가 수신보다 +1.020~1.173초 앞섬. w32tm 0x80070426 서비스 미기동. 읽기 전용 `w32tm /stripchart /computer:time.windows.com /dataonly /samples:3` +1.1912681/+1.1906111/+1.1857723s 확인, clock skew와 일치. source timestamp 위조/허용 범위 완화 금지. 관리자 동기화 후 한 번 재실측. Fixed WS redirect 거부와 recv 전후 grant fence, REST 25초 deadline.
- 실제 시장 DB 재실행: MEXC REST 1건 성공, WS 3건 저장 후 invalid_response, QQQ invalid_response 0건, Binance ratio는 shared circuit으로 실행하지 않음. 정확한 후속 오류 trigger는 미확정(시계 불일치로 단정 금지). exit1, no circuit bypass. [Session 15](../../.ai-context/phases/phase-02/2026-11-27-15.md) 상세.

## TS-02-41 — Yahoo 원본 검증과 WS 전환
- 동기화 후 w32tm offset 약 -0.31초, Leap 3 및 한 번 timeout. 미래 timestamp 검사를 유지한 실제 Binance 원유 17건 임시 PG 저장 성공.
- HTTP는 승인 manifest, VIX/원유 WS는 원본 권한과 계약 검증 필요. VIX 원본 TTL10 유지, UNKNOWN/STALE로 신호 차단. 원유 정상 primary와 fallback을 중복 연결하지 않고 별도 단위/상품 원장 유지. [Session 17](../../.ai-context/phases/phase-02/2026-11-28-17.md) 상세.

## TS-02-42 — 운영 DOM과 테스트 구조 구분, 재요청 제한
- 이전 generic worker가 fixture parser의 data-* 속성을 그대로 사용했다. 실제 공급자 DOM에서 확인한 속성이 아니므로 운영용 계약으로 간주할 수 없음. 독립 검수 manifest와 SHA256, source URL/permission version/expiry 일치 조건으로 운영 파서를 분리했다. Manifest가 없으면 broker claim 전 실패. 현재 실제 공급원 manifest 미생성.
- 기존 adapter_grant 및 SEIBro browser reservation에서 이전 permission_version의 Retry-After가 무시되는 문제 발견. 재승인 후에도 활성 cooldown 유지. 테스트는 격리 DB에서 시간 경과를 모의하고 실제 제한을 우회하지 않음.
- DRAM 공개 색인에서 Module Spot Price 표시 구조와 GMT+8 갱신 문구만 확인(오래된 crawl, 실제 실측 아님). CNN robots 제한/Naver 조회 불가/SEIBro TOP50 동등 API 미확인. [Session 18](../../.ai-context/phases/phase-02/2026-11-28-18.md) 참고.

## TS-02-43 — Toss 2년물의 동적 DOM 및 원본 시간 미확인
- 정적 HTML은 HTTP 200이어도 수익률을 포함하지 않으며 상단 애니메이션 숫자를 단순 추출하면 오인식할 수 있다. 정상 Chrome에서 미국 채권 목록과 2년물의 정확한 표시행을 확인했다. Playwright 역할/제목/레이블 및 행 형식 검증으로 10년물이나 전일 대비 변동률 선택을 차단한다.
- 원본 시세 시각은 확인되지 않아 수신시각으로 대체하지 않는다. 당시 Session21은 자동 거래 및 재배포를 차단했다. **Session23 사용자 정정:** 현재 거래 권한과 독립 검수 조건을 만족한 신규 Toss 관측값의 개인 자동매매 판단은 허용하며 재배포는 계속 금지한다. 960초 수집 receipt 상한은 원본 TTL이 아니다. 구 Naver 원장을 재라벨링하지 않고 새로운 Toss 시계열 및 별도 Treasury 일별 fallback을 사용한다.
- 임시 PG17 관련 49 tests 통과. 정상 페이지 DOM 조사와 운영형 요청 fence/컨테이너 실측은 구별한다. 권한 및 egress 검증, 운영 DB upgrade와 실제 주기 수집은 별도. [Session 21](../../.ai-context/phases/phase-02/2026-11-28-21.md).

## TS-02-44 — MEXC pong 응답 기한 회귀 및 CI 실패
- 증상: main 3f1587f1ed16b056143ddc5b9cfe4908e824f6ca [run 46037802004](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/46037802004) 및 74241667254a1620fc2efca0eac2c30355c90126 [run 46098260168](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/46098260168) 모두 contracts-backend의 `uv run --project apps/backend --locked pytest apps/backend/tests` exit1, 386 passed/1 failed/23 warnings. 각각 55.43s, 37.01s. job 140637541244 / 140834570286. 실패는 test_phase2_mexc_ws.py::test_missing_pong_times_out (line 232, DID NOT RAISE TimeoutError). 나머지 3 jobs 성공, standalone executor/scraper/SDK 후속 steps skipped.
- 조사: 테스트의 PING_SECONDS=0.01, PONG_TIMEOUT=0.02, FakeSocket([])는 recv에서 Future 대기, 1초 session. stream_tickers는 pending pong이 있어도 next_ping 도달 시 다시 ping하여 pong_due를 갱신한다. PING_SECONDS < PONG_TIMEOUT이면 이전 deadline이 연장될 수 있다. 정적 코드 확인 및 CI 로그가 일치하나 수정·재현 후 root cause 확정 필요. CI 실패를 Toss/CNN 자체의 결함으로 단정하지 않는다.
- 다음 재현: `uv run --project apps/backend --locked pytest apps/backend/tests/test_phase2_mexc_ws.py::test_missing_pong_times_out -q`. outstanding pong deadline을 보존하고 next_ping 및 wait 계산에서 busy-loop를 방지하는 후보 변경; 정상 pong, 지연 pong, market frames, permission fence, session bounds 재검증. timeout 완화, 테스트 삭제/skip, 단순 재실행으로 해결 선언 금지. 이후 전체 CI 4/4 확인.
- 이번 세션은 원격 감사/문서 기록만 수행. 코드 변경, 로컬 재현, 신규 pytest/외부 provider 호출 및 운영 배포 없음. 상태 OPEN. [Session 22](../../.ai-context/phases/phase-02/2026-11-28-22.md) 참조.

## TS-02-45 — SEIBro 다중 조회 시 이전 결과 오인 및 검증 시계 차이
- 기존 단발 수집은 동일 결과를 무조건 거부했고, 다중 조회 전환 시 헤더만 바뀌거나 숨은 셀이 나타나는 상황에서 이전 표를 새 데이터로 판단할 위험이 있다. Scrapling으로 보이는 셀만 파싱하고 조회 직전/이후 본문 비교, 실제 행 변경 및 두 번의 안정된 관측을 확인한다. 동일 결과는 기존 표시 행 전체 교체 및 조회 후 aria-busy 완료 주기가 모두 관측된 경우에만 인정한다. 실사이트의 해당 완료 신호는 미확인이다.
- 오프라인 Chromium fixture로 15개 scope/750행 성공, no-op/repaint/visibility-only 오인, 숨은 셀 노출, 잘못된 scope 거부 확인. 마지막 scraper 관련 29 tests passed.
- 임시 PG17 통합 테스트 중 Windows host clock과 DB container clock 차이로 synthetic capture 시각이 예약 구간 밖이라고 거부되는 오류 발생. 합성 테스트의 timestamp를 DB clock에서 얻도록 수정, 운영 검증 기준은 완화하지 않았다. 최종 backend scoped 31 tests passed, 2 기존 deprecation warnings. 실제 공급자/컨테이너 시계 동기화는 운영 선행조건이다.
- 실제 TOP50 조회·권한·egress·동일 결과 완료 marker 및 운영 주기 미검증. [Session 24](../../.ai-context/phases/phase-02/2026-11-28-24.md) 참고.

## TS-02-46 — Scrapling Dynamic API 버전 차이 및 로컬 HTTP 응답 변형
- 0.5.1 parser-only 설치에 fetchers extra가 없고 설치된 공개 API에서 DynamicSession/DynamicFetcher 제거 확인. 정상 브라우저 lifecycle을 사용하기 위해 호환 0.4.15와 browser 그룹 fetchers extra를 lock에 고정. StealthySession으로 대체하지 않음. Scrapling page_setup/page_action 예외가 내부에서 처리되므로 context fence는 fetch 이전에 설치하고 오류/결과 개수/status/URL을 별도 확인한다.
- Windows loopback 합성 HTTP 테스트에서 AdGuard script injection으로 원본 HTML이 변형되어 static 경로가 렌더링 필요로 분류됨. 후속 연결 reset도 관측. 호스트 보안 설정 변경 없이 격리 loopback 시험을 분리하고 CI에서 명시적으로 활성화. 최종 Windows 114+2 passed, Docker --network none 실제 Fetcher loopback 1 passed; browser image build 성공. 실제 provider/egress는 미검증. [Session 25](../../.ai-context/phases/phase-02/2026-11-28-25.md).

## TS-02-47 — SEIBro 실제 정수 표시값의 순매수 산술차 및 긴 기간 조회 응답 지연
- 사용자 요청 실제 검수: HTTP 200, UI 조작 후 50행 렌더링 확인. DOM 전체 innerText와 가시 열은 다르므로 숨은 합계 열을 사용하지 않는다. 1주 순매수 실제 50행의 원본−계산 delta −1/0/+1 USD는 각각 6/41/3행. 기존 strict net equality가 정상 표시값을 거부했다.
- 순매수 browser_capture에서만 정수 USD operands 및 delta ∈ {-1,0,1} 허용. 공급자 순매수 그대로 보존, 합계는 정확한 파생값, 소수·범위 초과·기타 기준·수동 입력은 strict. 0025 DB에서 명시 delta 및 derived provenance FK, 기존 행은 delta=0 유지. 원본 내부 반올림 방식은 미확인.
- 3개월 매수 실제 조회에서 10초 POST XHR timeout 발생, 30초로 조정 후 3개월 3종 실제 약 13초, 6개월 매수/매도 약 29초 성공. 6개월 순매수는 30초 초과. 최종 XHR/fetch POST만 최대 90초, UI freshness wait 105초, 최초 control wait 30초, fence fail-fast; 전체 deadline 및 budget, 0 retries, 0 redirects 유지. 최종 초기 이미지 GET socket hang up으로 추가 검수 중단. 실제 11/15 scope 550행 backend 검증 성공; 나머지 4종 및 단일 실제 전체 batch/운영 egress와 실제 자동 이용 권한 미검증.

## TS-02-48 — Scrapling Fetcher의 DNS 고정 연결 옵션 및 DRAM 후보 검수
- Scrapling 0.4.15 Fetcher.get/FetcherSession 공개 인자와 curl-cffi 0.17.0 Session.request는 요청별 CURLOPT_RESOLVE 옵션을 노출하지 않는다. 단순 HTTP 전환 시 기존 DNS pinning이 제거될 수 있어 FetcherSession의 새 내부 curl session 계약을 확인 후 검증된 단일 IP 및 TLS·no-proxy 옵션을 설정한다. 버전 고정, 내부 계약 변경 시 fail closed, 일반 fetcher만 사용.
- 네트워크 없는 Docker의 실제 loopback HTTPS 시험에서 IP pinning, TLS 호스트/CA 검증, 무proxy, redirect/429, 과대·압축 응답 차단 확인. 실사이트 및 운영 이용 권한 미검증. 첫 회귀 시험의 실패는 기존 DRAM 후보에 없는 automated_trading_allowed 필드를 기대한 새 테스트의 문제였으며 실제 manual_review_required/unit_verified 계약에 맞춰 정정했다. [Session27](../../.ai-context/phases/phase-02/2026-11-28-27.md).
## TS-02-49 — 통합 검증 중 Pong 및 DB/호스트 시간·출력 경계 (Session 28)

MEXC pending pong에 다음 ping이 기존 deadline을 덮어쓰지 않도록 수정, 관련 회귀 통과. 전체 pytest 최초 395 passed/2 failed: Phase1 revoke-test claim None(원인 확정하지 않음), Phase2 새 mock PIT row 미표시(시간 차 가능성, mock clock만 DB 기반으로 변경). 재검증 2 passed. 기존 실측 정책 및 운영 permission/cutoff 유지. 임시 dev stack API/Web restart 직후 호스트 HTTP reset 발생, 내부 API/프록시 모두 2 persisted rows 확인. 새 operational core 첫 테스트 env edge 변수 오기 수정 후 up exit0, 후속 ps stdout cp949 decoding으로 추가 HTTP 검증 미실행. config capture UTF-8 명시. 실제 운영 및 최종 전체 CI 증거로 확대하지 않는다. [Session 28](../../.ai-context/phases/phase-02/2026-11-28-28.md).
## TS-02-50 — FedWatch iframe 계약 및 합성 테스트 검증

## TS-02-51 — CME 직접 iframe 접근 거부 및 Linux sandbox 검수

## TS-02-52 — Chromium 사용자 namespace 및 브라우저 이미지 패키지 무결성

Session 31: Docker 기본 seccomp에서 unshare EPERM 재현. Playwright v1.62.0 profile에서 unshare 성공했으나 chroot 단계 실패; namespace-local chroot syscall 추가 후 기존 이미지 16/16, 신규 이미지 3개 브라우저 수집기 68/68 통과. Chromium namespace/BPF/TSYNC 활성 진단, Yama 항목 No. cap_drop ALL/no-new-privileges/sandbox 유지. Debian HTTPS 전환 후 hash mismatch 없이 새 이미지 성공(원인 미확정). 브라우저 전용 프로필/해시 및 browser-check 도입. 실제 provider 승인/DOM/egress 별도. [Session31](../../.ai-context/phases/phase-02/2026-11-28-31.md).
## TS-02-53 — seccomp 체크아웃 해시 및 CNN fixture 조회 시계

Session 32: 이전 Windows CRLF 작업본 hash와 Git LF blob hash가 달라 새 체크아웃에서 browser-check가 거부될 수 있었다. LF 정책/바이트 기준 digest 고정(규칙 변경 없음), 실제 17 profile/보안 설정 regression 3 passed 및 browser-check 성공. Backend 전체 최초 397 passed/1 failed: CNN revision2 저장 후 host cutoff 조회가 revision1을 반환. 합성 review time을 양쪽 clock 이하로, PIT cutoff를 DB clock으로 변경. 독립 PG17 및 수정 후 전체 backend 398 passed, 제품 권한·PIT 경계 변경 없음. [Session32](../../.ai-context/phases/phase-02/2026-11-28-32.md).
## TS-02-54 — 실제 FedWatch의 iframe 세션 URL 및 postback 구조

## TS-02-55 — FedWatch reviewed browser session/postback 후보

Session 35: 합성 302 route.fulfill 후 다음 URL route callback을 받지 못하고 timeout되는 것을 관측하여 HTTP redirect 계속 차단. CME v2 manifest에서 동일 iframe에 한정한 browser-initiated session GET 및 검수 링크 클릭에 따른 단일 form POST 지원. 합성 실 Chromium/Scrapling 전체 flow 통과;

## TS-02-56 — FedWatch 참고 저장소와 인계 불일치

2026-11-29: `CONTEXT.md`에 기록된 Session 38 로그와 CME 실검수 문서가 현재 체크아웃 및 추적 파일에 없다. `Get-Content` 파일 없음, `git ls-files` 마지막은 Session 37. 원인은 확인되지 않았으며 삭제 또는 복구를 추측하지 않는다. Session 37을 확인하고 현 상태를 [Session 39](../../.ai-context/phases/phase-02/2026-11-29-39.md)에 기록했다.


## TS-02-57 — 회의별 FedWatch 수집 및 archive provenance


Session 50: 실제 운영 Compose broker 생성 실패(exit1), Docker daemon CreateFile access denied. Python 3.12 Windows TemporaryDirectory의 private ACL 경로에서 발생; 별도 benign PowerShell bind probe 성공. 실제 운영 비밀 ACL 변경 대신 임시 합성 TLS/비활성 manifest만 Git 무시 .phase0-cache 고유 디렉터리로 옮김. 실제 PG17/API/Web/mTLS/두 scheduler/두 worker 이미지 통합 및 합성 429→archive→8회의 복구→서비스 재시작→receipt/BFF/SSE/폐기 exit0. 임시 컨테이너/네트워크/mount 삭제 확인. 실제 OIDC/HTTPS/공급자 검증은 별도. [Session 50](../../.ai-context/phases/phase-02/2026-11-29-50.md).

Session 48: 기존 Chromium 합성 TLS fixture와 실제 mTLS/PG17 테스트가 분리되어 있던 검증 경로를 opt-in worker subprocess로 연결. 429/Retry-After 1800, archive 저장, 정상 8회의 수집, 독립 검수 후 fallback 해제 및 두 BFF/receipt 검사 1 passed(99.73s). 첫 lint의 SQL line length 수정. 실제 공급자 호출/운영 승인 없음. [Session 48](../../.ai-context/phases/phase-02/2026-11-29-48.md).

Session 47: .env.phase2 없이 실제 archive worker/mTLS broker/임시 PG17/인증 BFF 통합 검증. 첫 실행에서 checked promotion 후 BFF HTTP 200/빈 data가 관측되었다. 테스트 host review 시각이 DB snapshot cutoff보다 미래일 가능성이 있어 양쪽 clock의 이른 값을 사용하고 제출 이후 유효한 시각까지 최대 10초 기다리도록 수정했다. DB 시계/제출 시각을 수정하지 않았으며 재실행 3 passed, 정확한 offset은 미측정. 운영 권한 및 실데이터 검증과 구분. [Session 47](../../.ai-context/phases/phase-02/2026-11-29-47.md).

Session 46: 마지막 primary 결과가 succeeded인 채 scheduler 중단으로 새 job이 생성되지 않으면 fallback이 억제되는 경계 수정. 기존 next_due_at 5분 초과 및 유효 활성 job 없음 시 장애로 판정하고 primary lock 하 unknown/scrape_scheduler_overdue 기록. 재시작/검수 대기 동안 유지, checked promotion 후 해제. 실제 임시 PG17 regression 통과. 실제 운영 설정 요청은 여전히 미완료. [Session 46](../../.ai-context/phases/phase-02/2026-11-29-46.md).

Session 45: no-shadow 표가 두 개여서 날짜 selector가 모호했던 문제는 Meeting Information의 6-column header 및 첫 날짜 셀 조건으로 유일하게 확인. 실제 8개 target과 함께 비활성 v6 예제에 반영. 사용자 관련 URL 값은 저장하지 않았다. 운영 preflight가 digest 형식만 검사하던 부분은 실제 manifest SHA-256, worker certificate DER pin, TLS 파일, 만료/미완성 계약 검사로 강화. 신규 읽기 전용 DB status는 checked 표기만 신뢰하지 않고 exact receipt와 실제 observation을 대조한다. 운영 설정은 여전히 없음; 실제 HTTPS mTLS 신뢰/egress/provider 권한 확인 별도. Git push dry-run은 비대화식 인증 불가로 실패. [Session 45](../../.ai-context/phases/phase-02/2026-11-29-45.md).

Session 44: 이전 root-only CDP/OOPIF 누락을 별도 browser-level flattened CDP 및 새 target 재귀 autoattach/pause로 해결한 v6 후보 구현. 첫 로컬 HTTPS 시험의 ConnectionReset은 TLS handshake를 accept loop에서 수행하던 fixture의 동시 연결 문제로 추정, handshake를 각 요청 thread로 이동 후 재검증; DOMContentLoaded 중복/누락 timeout은 commit 및 visible DOM wait로 변경. 실제 Chromium 합성 TLS chain/POST 및 잘못된 redirect/login/POST/429/숨은 API 차단 검증. 실제 live manifest, provider 권한, 독립 egress는 미검증. Loopback CDP endpoint 외부 공개 금지, CDP 자체를 네트워크 방화벽 대용으로 사용하지 않는다. [Session 44](../../.ai-context/phases/phase-02/2026-11-29-44.md).

Session 43: 마지막 primary job이 retry queued/leased/quarantined로 바뀌면 archive_needed가 false가 되는 문제를 latest terminal/expired outcome 기준으로 수정. 실패 후 recovery review pending health, primary 승격 시 archive heartbeat/new result 거부. 임시 PG17 및 실제 mTLS broker 합성 회귀 통과. 기존 CI 호스트 sandbox 오류 대응은 동일 보안 Docker profile을 사용하는 network-none 전체 scraper 시험으로 변경, 원격 CI 미검증. 별도 로컬 CDP 실험에서 초기 302 hop은 관측했지만 OOPIF subresource 보호 미확립 및 Playwright route/Target autoattach 병행 timeout 재현; v5 transport의 redirect 차단을 유지한다. 운영 preflight가 실제 .env.phase2 부재를 명확히 보고. [Session 43](../../.ai-context/phases/phase-02/2026-11-29-43.md).


