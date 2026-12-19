# Phase 3 트러블슈팅

## Session 297 — hosted CI 30-minute job budget

- [#424](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/50505886722) and [#425](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/50506568087) both had three green jobs, then `contracts-backend` was cancelled at ~30m12s runner time (~30m15s including cleanup). Backend/Executor and the Chromium image build passed; browser pytest did not report a result and NHPLUG was skipped. The same Chromium stage took ~4m03s on successful #423; the affected runners reached it with roughly three minutes left. The exact workflow had a 30-minute total job limit and no concurrency cancellation rule. This supports exhaustion of the aggregate budget, not a failed scraper assertion; no cancellation actor is identified.
- Changed only the hosted job limit to 45 minutes. The four check names, steps, test clocks, sandbox and permissions are unchanged. Do not rerun old SHAs to validate the fix. Require all four checks, including successful Chromium and NHPLUG steps, on the new SHA. See [Session 297](../../.ai-context/phases/phase-03/2026-12-20-297.md).

## TS-03-102 — Session 103 native loopback regression stall

- The first selected native Windows wide suite stopped making progress after 1,032 test completions; collection order points to the unchanged `test_r15_sse_backpressure.py::test_loopback_socket_backpressure_and_abrupt_disconnect`. The test file, SSE runtime and Windows socket configuration were not changed. No assertion, stack traceback, or exact failed stage emitted during that first run; stop only the identified diagnostic process, not an application service.
- Isolated unchanged test with existing TCP diagnostics, `-vv -s --tb=short -o faulthandler_timeout=20`, passed 1/1 in 1.65s: actual drain batch 2, max buffer 1169, connections/tasks dropped to zero and all 8 permits returned, asyncio active count [0] through teardown. This does not establish the first stall's cause. Earlier native [TS-02-134 and TS-02-137](phase-02.md) are relevant history, not a proven same cause, and the earlier PostgreSQL timing issues are unrelated evidence.
- Re-run the same selected native tests with stack-only diagnostics, no changed test deadlines or newly skipped items. [Session 103 results](../../.ai-context/phases/phase-03/2026-12-16-103.md) distinguishes the incomplete first run, isolated reproduction and retry outcome.

## TS-03-101 — Session 103 Mixed Refresh cutoff reason

- At the exact DRY_RUN database deadline with a simultaneously complete-but-discontinuous market vector, the Mixed runtime first decided deadline and then overwrote it with input_discontinuity. Focused baseline: 1 failed (2.94s suite), while the before-deadline gap and uncertain Stop controls already passed. Market snapshot time and database deadline are distinct.
- Keep an existing deadline reason sticky after the normal deadline check or the witness merge's rollback. Do not authorize the candidate, write partial witness/evaluation rows, or change the before-deadline input-gap and Stop rules. Historical flags/results stay unchanged.
- [Session 103 evidence, private PG scope, and remaining limits](../../.ai-context/phases/phase-03/2026-12-16-103.md). Separate from historical reader/writer timeout investigations and not a provider, deployment or LIVE approval.

## TS-03-100 — Session 102 due Mixed Clock and pinned child continuity

- Before fix, at a real child-latch deadline and fresh contiguous replacement after the old Group TTL, automatic ordinary evaluation correctly waited for Clock, but the ensuing hard Clock invalidated unrelated state too. Reproduced on the real committed entry with a disposable PG17 and a sealed ordinal-4 checkpoint (1 fail/18.01s); unit reproduction 1 fail/2.05s.
- A blanket non-hard Clock would also retain unsafe pre-gap time for bare Wait and activation-gated child paths. New v1 proof is restricted to a genuine latch deadline in the current invocation tree and guards each active Wait; activation paths, hard gaps, pending Refresh and Action remain fail closed. The proof never adopts market values, preserves old serialized history, and is independently checked against immutable originals on exact replay and bounded checkpoint restore.
- [Session 102 runnable reproduction, verification and limits](../../.ai-context/phases/phase-03/2026-12-16-102.md). Old 10s reader/5s writer timing incidents remain separate; no operating rollout, provider, or LIVE approval.

## TS-03-99 — Session 101 due Group Clock and unrelated latch state

- Reproduced in disposable PG17: when a short latch became due at exactly 11 seconds and fresh contiguous Group originals were available, the old Group Clock issued a hard input invalidation and also erased an unrelated latch's retained hit. The Session 100 quiet rule correctly could not skip a real deadline, but the fallback conflated the deadline with input invalidation.
- The managed single-Group lane can now record versioned proof for this narrow case. It checks the exact prior ready frame and captured original refs; the Clock does not evaluate the replacement. A later poll may idle while those exact refs are still current and there is no new deadline/pending Refresh; inconclusive input, pending, or a second due transition before a new ready frame retain the conservative path. Immutable historical hard flags and checkpoints are not rewritten.
- [Session 101 commands, timing and compatibility](../../.ai-context/phases/phase-03/2026-12-16-101.md). This is not a fix for older 10s reader/5s writer timing incidents or authorization for rollout with pre-Session 101 binaries; there is no provider or LIVE status change.

## TS-03-98 — Session 100 Clock ordering / Group Refresh original-age fence

- Clock-first bug: time-only managed path interpreted elapsed old Group TTL as full invalidation even though a complete, newly available, contiguous, immutable replacement was ready. It could clear genuine latch evidence before ordinary evaluation. RED Mixed scripted case 1 fail/11 pass; actual PG17 Group anchored comparison also returned clocked instead of idle. An existing due or hard Clock continues to emit its original frame; no marker/schema/hash reinterpretation.
- Group Refresh selector accepted prior originals aged past TTL if successive evaluation timestamps were close. Unit case prior original t=0, prior evaluation t=8, candidate source t=5 and evaluation t=11 reproduced trigger keys despite the original's expiry; exact t=10 remains allowed. Use the previous original timestamp and policy/source TTL as a separate gate. Actual Group pending generation remains hard during Clock, then rejects once by parent mismatch; not real transport or order dispatch.
- [Session 100 verification and limits](../../.ai-context/phases/phase-03/2026-12-16-100.md). Historical TS-03-70/96/97 transaction timeout observations are not fixed by this change. No Clock-first market replay acceptance beyond the bounded case, no cross-session policy rollover or LIVE approval.

## TS-03-97 — Session 99 committed append continuity

- Single-Group manual API: a fresh quote was accepted after an unobserved source-version jump within TTL, and the crossing evaluator reused pre-gap memory from a reference checkpoint. Root cause: the append code computed the structural gap but serialized the existing discontinuity marker only in automatic mode. Actual disposable PostgreSQL 17 authenticated fixture reproduced TRUE instead of UNKNOWN (1 failure, 31.34s). Persist the existing flag for new ready manual frames as well; replay of old stored flags does not change. Same test passed (1 pass, 44.44s), with anchor at frame 2, untouched prior hashes, deterministic GET and duplicate POST, and legitimate fresh reactivation.
- Automatic Mixed: a fresh contiguous frame after old Group TTL set the full-clear flag. That incorrectly erased the original latch reference despite unchanged TRUE. Split structural/global-clear classification from the strict Refresh/action-admission check in the no-pending-generation path. Regression RED had one actual marker failure and three spy-entry failures for hard gaps; the old downstream guards already prevented writes, so those spy failures do not demonstrate incorrectly admitted actions. GREEN with related tests: 24 pass (43.12s). Existing witness, pending Refresh, Clock and recorded hard flags retain strict behavior. No timeouts, skips, or historical hashes changed.
- Not a root-cause fix for TS-03-96 or TS-03-94; see [Session 99](../../.ai-context/phases/phase-03/2026-12-16-99.md). New Mixed case uses scripted storage with real sequence/evaluator/checkpoint code; it does not prove new Mixed live-source/Clock-first or cross-session operating behavior.


- 넓은 PG17 회귀에서 별도 읽기 타임아웃: 수동 Mixed의 과거 프레임 복원 중 권한 조회에 10초 reader transaction 만료가 표면화(1 fail, 105.50s). 새 자동 분류를 실행하기 전이며 Session 98의 Refresh writer 5초와 다름. TS-03-70에도 유사한 기존 reader 사례가 기록돼 있음. 제한·단언을 그대로 둔 단독 계측 재시험은 1 pass(364.47s); 첫 실패의 느린 구간이나 플랫폼 원인은 미확정. Clock/Draft는 별도 2 pass. 자세한 위치·진단·수치는 Session 99 로그 참조.

## TS-03-96 — Session98 absolute/business expiry, committed source gap, imported closure

- 기존 LatchConfig 절대/영업일 만료 입력 불가(red67001 6 fail), green39837 32 pass 및23265 10 pass. 새 optional 필드 None 생략, 기존 승인 해시 보존, 검수된 달력·주기 상한·고정 절대 cutoff·미완료 달성·지연 clock/repeat/Stop 검증. UI red76699 후 schema Graph-Input/Output 분리로 tsc 실패, generated Graph-Output 사용 및 브라우저 설정/내보내기/Undo 검증; 기존 계약 수동 수정 없음.
- committed group 이전 원본 age를 새 평가 시각 대신 새 원본 시각으로 판단하여 TTL+1 crossing/Wait가 TRUE(red9968 3 fail). 초기 global clear는 genuine latch last_ref와 rearm 훼손(red60205 2 fail). Source-local discontinuity 및 기존 latch barrier로 수정, 직접·중첩 Wait, exact TTL, stale TRUE 반복과 실제 FALSE→TRUE 검증(green12162 21 pass). Explicit incomplete/correction/declared invalidation은 기존 fail-closed 유지. 원본 receipt 변경 금지, 과거 재평가 mismatch review 별도.
- 자체 digest가 유효해도 persisted Imported의 누락/중복/extra/wrong approval child를 retry/ledger read에서 허용(red24206 4 fail). Exact transitive child/group pin closure 검증, lifecycle lock 포함(green37750 26 pass); scripted corrupted DB row이지 정상 API 공격 증거 아님. 실제 PG17 clock/draft 2 pass, pinned v1/v2·archive·concurrent claim/consume 및 기존 history 보존 확인.
- 장시간 PG group sequence 51483 1 fail/2 pass/1 deselect: line843 waiting_refresh 두 번째 poll, writer `SELECT current_database(), current_user`에서 TransactionTimeout. 기존 writer 5s transaction/3s statement 제한 그대로, 원인·Windows 고유성 미확정. 다른 회귀와 동시 수행하지 않는 동일 시험 단독 재검증89756 1 pass256.97s, 기존 제한/시험/코드 불변. 재현되지 않았으나 간헐 원인 OPEN, 운영 성능 증거 아님. [Session98](../../.ai-context/phases/phase-03/2026-12-16-98.md). TS-03-94 신규 실패 없음(Session97 hosted frontend success, Session98 local target3.3/2.4s), 기존 OPEN 유지/재개하지 않음.

## TS-03-95 — Session97 fixture loop clock deadline / group policy editor

- 미완료 controlled loop의 timeout과 활성 고정 body의 latch 만료를 next_due가 누락하여 cycle close까지 지연. 신규 red34412 2 fail/4 pass, green43637 loop/clock15 pass. Fixture clock에서 미완료 deadline 및 활성 pinned body만 재귀, timeout에서 child 제거 및 하위 Wait 연속성 차단, stage/dedupe/invocation/history 유지. 완료 loop frozen body 및 committed wrapper 계약 보존. 실제 PG17 47990 1 pass36.10s: body 만료 정확한 스케줄, 지연 worker timeout catch-up, 동일 epoch, no intent, future next_due. 운영 clock 또는 전체 timer/committed group 수용 증거는 아님.
- 그룹 정책 입력의 raw JSON 의존을 구조화된 current-frame controls로 보완. 정수/정확 decimal 경계, 원본/비교 프레임 불변, stale 응답 무효화, 잘못된 root policy POST 전 거부. 초기 missing module red33246, Chai matcher fail44048, corrected63406 5 pass; final16185 web120/20 files and full browser8, static/build/format pass. PG integration import/SQL 줄 길이 오류32265 corrected47990. 신규 Windows-specific 이관 없음. [Session97](../../.ai-context/phases/phase-03/2026-12-16-97.md).

## TS-03-94 — Session96 hosted multi-selection browser timeout (OPEN, re-entry)

- Session 105 re-entry verified exact Session 104 push [#232](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/49767201965) Ubuntu frontend: Vitest 121 and Playwright 9 pass; formerly failing case in 1.0 s, all named steps finished. Same eight localhost proxy warnings as #231. Successful exact comparison supports the visibility fix, but historical exact click and lasting flake elimination remain unproven. No Windows deferral or timeout change.
- Session 104 candidate: deterministic visibility checks reproduced zero visible nodes at readiness and an export-time hidden transition on unchanged production. Pinned React Flow re-adopts fresh unmeasured objects and clears geometry; the editor now keeps dimensions only in controlled canvas state and memoizes node projection. Preserved all gestures/assertions and 30 s timeout, added separate first/Ctrl click steps and visibility observation; no trace upload. Native Chromium focused 1/1 and full 9/9 pass, Vitest 121/121, static checks/build pass. The original hosted click is not known; exact candidate Ubuntu evidence is separate.
- Session 104 re-entry: [push #231](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/49752770946), job 153267982602, Ubuntu: Playwright 8 passed and multi-selection tests/strategy.spec.ts:135 timed out at 30000 ms. Original graph export step reported completed; inline snapshot has export focus, zero selected, disabled paste/undo, and no accessible canvas nodes. Raw trace was not uploaded; exact timed-out action and cause are not established by this run alone. This is not a Windows-only deferral. [Session 104 re-entry and repair evidence](../../.ai-context/phases/phase-03/2026-12-16-104.md).

- Session97 후속: #221 backend success 확인, context-only 49633759834 all4 success. Full local Playwright 95538 8 pass24.2s, 34735 8 pass14.0s, 16185 8 pass17.6s; target2.6/2.1/2.8s. 동일 warning에도 통과하여 localhost8000 원인 미입증. Named test.step, list printSteps, retain-on-failure trace, CI failure-only synthetic error-context 출력 추가. 원래 UI 동작/단언/30s timeout 불변. Linux 원 실패 재현/원인 규명은 아직 OPEN, Windows-specific 아님. 새 hosted CI 별도 검증. [Session97](../../.ai-context/phases/phase-03/2026-12-16-97.md).
- [Actions #221](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/49632159835), job152855907988 Ubuntu: Vitest118 pass, Playwright7 pass/1 fail, test strategy.spec.ts:96:1 30000ms timeout, error-context path printed but no uploaded artifacts at inspection. Read actual test and config: Control selection, clipboard/internal edge remap, atomic delete/undo, drag/presentation undo; exact blocked interaction unknown. ECONNREFUSED monitor proxy warnings are not proven causal. Local same case3.0s, #220 and context-only d299219 frontend success; inconsistent outcomes do not establish fix or root cause. No Windows-specific deferral, no retry/timeout weakening or code change. Reproduce full hosted-like suite and isolate exact step on next authorized Session97. [Re-entry evidence](../../.ai-context/phases/phase-03/2026-12-16-reentry-0459.md).

## TS-03-93 — Session96 중첩 만료/참조 예약 및 그룹 편집

- 자식의 연속성 단절/epoch 변경이 부모 Wait에 전달되지 않고 fixture clock에서 child latch deadline 누락; group fixture stale gap도 edge/Wait를 이어갈 수 있었음. red41829 11 fail/5 pass → green98043 16 pass, final81656 related153 pass. Transient output discontinuity, exact pinned child recursion, fixture group watermark TTL and speed trusted denominator fence, retained latch barrier. Loop body/committed group precision 별도 잔여. 원본 receipt 재작성 금지. mypy local variable collisions6 수정.
- Fresh reservation에서 독립 group pin vs 동일 relational ID/version의 저장 checksum 불일치 root/nested 허용; red50250 2 fail/2 pass, clock_store red3693 2 fail → green97574 21 pass. Exact group hash check pre-insert and Imported.children map. Actual PG clock/draft31707 2 pass, nested deadline reschedule and archive race proven in disposable fixture, 정상 API 공격/실주문/운영 DB 증거 아님.
- Group preview stale request/mismatched version and policy, missing client group validation/reorder. New UI guards and tests. Red88822 missing module,61068 3 pass; fixture types and ESLint cleanup refs corrected. Mock HTTP browser Secure __Host cookie CDP invalid fields20239/53169; test-only cookie accessor/header assertion (no auth weakening),86116 exact textarea label timeout -> explicit aria-label,88042 focused pass; final74037 web118/4 browser pass. Actual HTTPS existing browser20113 pass separately. New Windows classification none, original cookie/selector errors fixed generally. [Session96 exact commands and evidence](../../.ai-context/phases/phase-03/2026-12-16-96.md).

## TS-03-92 — Session95 통합 후속: 상태 연속성, 편집 계약, 시험 불안정성

- 정규 세션 외 원본을 cycle 범위만으로 허용, TTL/세션 단절 후 Wait/edge가 잘못 이어짐, fixture clock root latch expiry 미예약: red83296 16 fail/1 pass →50814 17 pass; reviewed calendar 및 source timestamp fence, continuity/expiry/reset 수정. 이후 유효 LATCHED까지 discontinuity가 전파되어 Wait 재시작하는 결함 red20912 5 fail/2 pass →60167 7 pass, 조건-only 단절은 unexpired saturated latch에서 차단(activation/true expiry 유지), risk/Stop/committed wrapper 보존. 과거 receipt mismatch fail closed, 원본 변경 금지.
- UI raw JSON의 역전 BETWEEN/동일 benchmark 등 red28881 2 fail→green, exact decimal/contract, existing wire validation, picker/clipboard/undo. tsc fixture shape, lint ternary, format 초기 오류 수정. 실제 HTTPS/PG typed latch + continuous 7 evaluations/0 intents, 브라우저 reload/state/expiry/reset 검증.
- 기존 dashboard 5s timeout 두 건 exact 재현은 아니나 2 Vitest workers71067 MEXC default lookup deadline fail, catalog pass. 테스트만 실제 lazy module preload/cache clear/scoped queries/direct catalog route, 기존 탐색은 sorting test 보존. Same command42444 4 pass; final16499 115 pass, target1081/399ms. Timeout/production code 불변, 일반 contention-sensitive 불안정성, Windows-specific 미입증.
- Actual PG clock DB89439 fixed sleep2.1s 후 replacement None. 원래 실패 시 SQL time evidence 없음, 특정 clock drift/Windows 원인 단정 금지. 기존 test에 lease_until<=clock_timestamp()/next_due/owner/fence 관측, bounded10s/50ms poll, runtime/lease duration/기존 assertions 불변. Retest24760 1 pass26.43s. 기존 Windows pre-op defer만 보존. [상세 명령과 수용 기준](../../.ai-context/phases/phase-03/2026-12-16-95.md).

## TS-03-91 — Session95 duplicate UNKNOWN / registry identity / typed editor (2026-12-16)

- 동일 첫 crossing 관측의 UNKNOWN을 같은 원본 재평가가 FALSE로 바꿔 NOT/독립 Stop gate에 잘못된 의미를 부여했다. scalar 및 fixture group speed 경로에서 unresolved UNKNOWN 보존, 실제 완료 edge의 중복 FALSE 유지. red22547 6 fail, green6400 73 pass; 이전 immutable 평가/receipt mismatch는 검수 및 fail closed, 자동 rewrite 금지.
- 정확한 hash를 갖더라도 저장 JSON의 ID/version이 relational registry key와 다를 경우 기존 get_definition과 reserve_run retry가 이를 허용했다. 잘못된 저장 상태를 scripted DB rows로 재현한 무결성 결함이며 정상 API 우회나 실제 DB 침해 증거는 아니다. v.version·본문 identity 및 retry root identity 검사, red97566 10 fail/5 pass, green80347 15 pass. 정상 lifecycle/삭제 경쟁 전체 수용은 별도.
- 노드 설정 UI 신설 red35688 missing module, green74658 unit4 pass; tsc strict index/fixture shape 오류 수정. 초기 전체38966 dashboard timeout2/105 pass, 동시 backend 부하 종료 후75620 unchanged107 pass, timeout 변경 없음; Windows 고유 원인 미입증. 첫 실제 browser drag75620 fail 및 instrument80660 no drag events; 전용 draggable span과 fixture viewport 수정, switch handle internals 갱신 후53815 실제 dragstart/dragover/drop/dragend 및 config/undo/export pass. 단일 원인을 분리 입증한 것은 아니다. 이전 fixture monitor API ECONNREFUSED는 운영 E2E 미검증을 뜻한다.
- [Session95 상세 구현·명령·실제 검증과 제한](../../.ai-context/phases/phase-03/2026-12-16-95.md). 기존 Windows TLS 실패와 Phase2 gate는 그대로 보존; 새 실패를 Windows-specific으로 가정하지 않음.
- 통합 회귀: selected backend1350 pass/10 skip/103 deselect, PG17 registry/draft2 pass, final web53184 107 pass 및 fixture browser2 pass, typecheck/lint/format 및 build53815 pass. 실제 통합 browser+API+DB/운영 검증은 별도.

## TS-03-90 — Session94 group speed / latch expiry / editor edge validation (2026-12-16)

- 동일 observation ID의 timestamp 또는 fixed-basis return 변경이 fixture derived speed/evaluator TRUE에 반영됨(red45128,89216). 동일 ID 충돌 검사, trusted denominator 유지/UNKNOWN 및 same-ref fast path 보호,34 pass1868, static2449. 일반 upstream watermark·실제 source/committed proof는 별도.
- 포화 latch의 FALSE→distinct TRUE를 무시한 후 expiry에서 여전히 TRUE가 새 achievement 생성(red27191 5 fail). cap에서도 rearm 소진/last_ref 기록, count/expiry 불변, 진짜 재무장 요구. core13 pass16112/related81 pass34202. 과거 immutable state/replay mismatch는 자동 수정 금지.
- 편집기 generic port check는 invalid edge를 허용; node kind/case/arity/cycle/Stop ancestry local validation 추가(backend authority 그대로). Red10712 missing helper, npx shim85400 실패 후 locked local module 사용,60610 TS strict tuple 수정. Final39030 전체103/typecheck/lint/build/format pass, 10185 기존 browser fixture1 pass with unmocked localhost API unavailable warnings. [상세와 제한](../../.ai-context/phases/phase-03/2026-12-16-94.md).

- TS-03-89 subsequent hosted verification 2026-12-08: [Actions #157](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/48008773895) on c53e211 completed SUCCESS, full backend 716 passed/17 skipped/31 warnings (342.34s). All previously failing Publisher fixture cases passed; future-event production guard and original hashes preserved. Resolved CI regression, not Phase3 acceptance. [Shared repair](../../.ai-context/phases/phase-02/2026-12-08-shared-ci-repair.md).

## TS-03-89 — Publisher PG17 fixture time versus actual Outbox timestamp (2026-12-08; UNRESOLVED)

- **후속 2026-12-08 (LOCAL VERIFIED / HOSTED PENDING):** Test-only event_clock coherent with simulated timestamp before immutable INSERT in all ten fixtures. Actual ten affected PG17 tests 10 passed/307.53s, backend nonintegration 672 passed, Ruff/mypy/schema pass. Production future-original rejection unchanged. Hosted full CI pending. [Repair evidence](../../.ai-context/phases/phase-02/2026-12-08-shared-ci-repair.md).

- **증상:** [Actions #155](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47996798664) full backend 10 failed / 706 passed / 17 skipped. Ten Publisher owner-enrollment/Stop/restart/lock tests expect HTTP200 but return 409 `market outbox reference mismatch`. Prior Session93 Windows tests were green within their original scope/date.
- **코드 증거/원인 진단:** tests freeze `simulated` at 2026-12-07 20:15 UTC while market_store.emit uses PostgreSQL clock_timestamp() for immutable Outbox committed_at. workflow_market_ingress.read_reference rejects event.committed_at > now with exact error. #155 actual time 2026-12-08 05:53 UTC is later than simulated. Test-only observation ingested_at modification cannot change Outbox committed_at. Common time conflict is consistent with code and logs; corrected regression not yet executed.
- **해결 원칙:** coherent disposable fixture-only clocks/time/session/TTL, new date-advance regression. Never weaken production future-event rejection, canonical hashes, Stop-first, or rewrite actual original Outbox. No code modified in this audit.
- **재검증:** NOT RUN; individually affected ten PG17 tests, full backend and hosted CI needed. [Phase3 audit and complete failure list](../../.ai-context/phases/phase-03/2026-12-08-phase3-repository-audit.md).

## TS-03-88 — Session 93 독립 OS 프로세스 2개의 전체 Publisher 복구 동시 실행

- **검증 공백:** 이전 Session88의 `Lock` 관측은 Inbox/Market Ack/Receipt/Stop/Completion을 **단일 단계씩** 실행한 OS 프로세스에 관한 것이었다. Session91–92의 전체 8단계 `--once` 복구는 동일한 두 Owner Run을 **순차적으로** 실행했다. 둘의 장점을 합쳐, 두 별도 OS 프로세스가 다른 Owner Run에 대하여 전체 복구를 동시에 호출할 때 글로벌 Inbox/Ack에 중복이 없는지 실제 PostgreSQL 서버에서 확인해야 한다.
- **재현/계측:** Testcontainers PG17에서 원본 Market Journal6과 독립 Owner session/CSRF로 Publisher-fenced Run A/B를 생성한다. 기존 테스트 전용 `_publisher_restart_worker.py --kill-before-commit`가 `delivery.receive`의 진짜 미커밋 Inbox 행과 checkpoint 잠금을 유지한다. 새로운 `_publisher_recovery_once_worker.py`는 각각 별도 OS PID/DB 연결/`application_name`으로 실제 disposable-only one-shot 여덟 단계를 수행한다. Parent는 두 경쟁 DB 세션이 **같은 DRY_RUN DB의 `pg_stat_activity.wait_event_type='Lock'`** 에 동시에 나타나는 것을 확인하며, 단순 process 시작만으로 잠금 대기를 추론하지 않는다. 초기 미커밋 행은 다른 연결에서 0개인 것을 확인한 후 **테스트 잠금 보유자 트리만** 종료한다.
- **결과:** 잠금 보유자가 종료되면 두 전체 coordinator가 정상 종료한다. 글로벌 Journal6/Inbox6/Ack6, Checkpoint6은 중복 없이 유지되고, 각 Run의 canonical Receipt·Outcome·Stop terminal·Completion cursor1은 각각 1건으로 독립한다. 하나의 원본 event_id를 사용하지만 Run-local 해시는 서로 다르다. Action attempts **0건**. 신규 폐기 PG17 단독 **1 passed/29.74s** (기존 dependency 경고2). 상세 결합 회귀/안전 Docker 정리 및 Git은 [Session93](../../.ai-context/phases/phase-03/2026-12-07-93.md)을 따른다.
- **블루스크린 중단 후 복구:** Session93 진행 중 사용자가 Windows BSOD 발생을 알려 작업을 재개했다. 재접속 시 미커밋 상태로 남은 7개 Session93 파일과 기존 HEAD `176306a`를 보존한 채 정상 확인했으며, OS 테스트 자식 프로세스는 남아 있지 않았다. 전체 비통합시험은 **656 passed/59 deselected/52.84s**, Ruff/format373/mypy178/schema 통과, 실제 폐기 PostgreSQL17의 Session93·92·91·Owner Stop 통합 회귀는 **4 passed/102.32s**였다. 모든 Docker 컨테이너(실행/중지)를 점검한 결과 BSOD 시각에 생성된 **중지 Testcontainers PostgreSQL17 `gracious_meninsky`**가 확인됐다. `org.testcontainers=true`/Python 라벨, 생성 시각, 독점 익명 볼륨을 확인한 뒤 **이 한 개 테스트 컨테이너와 전용 볼륨만 `docker rm -v`로 제거**했다. Seibro/Dockvue/anisette 등 기존 16개 컨테이너를 유지했으며 dangling 이미지 제거는 **58→58개, 0B**였다. **잔여 테스트 컨테이너는 확인된 사실이지만 Windows BSOD의 원인이라고 판단할 근거는 없다.** 실제 충돌 원인은 미확인이다. 구체적인 명령 및 Git 결과는 [Session93 로그](../../.ai-context/phases/phase-03/2026-12-07-93.md).
- **범위/잔여 위험:** 이 테스트는 자동 복구 서비스나 Supervisor를 배포하지 않는다. OS/Python child 종료는 정확한 disposable 테스트 PID에만 적용되며, 운영 Docker, 실 DB, 실제 source HTTP/WS, Keycloak 브라우저, 브로커/실거래는 건드리지 않는다. 분산 Market/DRY_RUN 트랜잭션의 원자성이나 multi-host 운영 환경 HA는 입증되지 않는다.

## TS-03-87 — Session 92 Publisher 32건 초과 적체의 페이지 제한·수동 재개

- **문제/원인:** Session91 수동 `--once` Publisher 복구에서 글로벌 Inbox·Market Ack는 각각 `delivery.receive/acknowledge` 기본 limit32로 한 번만 실행됐다. Journal 원본이 40건이면 첫 Inbox32를 영속화했어도 Ack/Run capture까지 갈 수 없고, 별도 재호출에서도 Ack의 32건 경계를 처리할 페이지 수를 선택할 수 없었다. 이는 원본 데이터 분실이나 Stop 실패를 뜻하지 않으며 **유한한 수동 처리량 설정의 공백**이다.
- **수정:** `--max-reference-pages`를 정수 **1~4**, 기본값1로 추가했다. 각 Inbox 및 Market Ack의 **32건 단위**는 각자 별도 PostgreSQL 연결·트랜잭션에서 처리 후 커밋한다. 페이지 제한 소진, 커서 역행/진행 없음, Inbox/Ack/원본 head 불일치는 즉시 `Conflict` 처리하며, 남아 있는 원본을 아무런 증거 없이 Receipt·Stop으로 재구성하지 않는다. 페이지 제한은 **각 Stage 시도당**, 기존 `--max-attempts` 최대2회는 **일시 DB 오류 시 같은 Stage 전체 재시도에 별도 적용**되므로 한 번의 수동 호출에서 처리량 상한은 Stage당 `32 × 페이지 상한 × 시도 횟수`이다. 무기한 또는 백그라운드 반복은 없다.
- **실제 재현/증거:** 폐기 Testcontainers PG17에서 전체 40개 글로벌 원본 가운데 **39개를 Run Genesis 전에**, 단 **1개의 현재 관측된 Stop crossing만 Genesis 이후에** 게시했다. 인증된 두 Owner Run은 원본 head39에 고정된다. 첫 `--max-reference-pages=1` 호출은 Inbox32/Checkpoint32를 커밋한 뒤 `backlog` Conflict로 중지하고, Market Ack0, Run Receipt/Stop/Completion 모두0이었다. **다음 명시적** `--max-reference-pages=2` 호출은 Inbox32→40, Market Ack0→32→40(독립 트랜잭션 2개)을 기록하고, Run별 고유 원본 해시/Receipt·Stop·Completion을 각각 1건으로 완성했다. 중복 재호출은 원장 변동 없이 종료, Action attempts0. 신규 PG17 **1 passed/36.94s**; 자세한 회귀 및 Docker 안전 정리는 [Session92](../../.ai-context/phases/phase-03/2026-12-07-92.md).
- **한계:** 이미 건너뛴 **Genesis 이후 과거 시장 이벤트**가 여러 개 있는 Run은, 글로벌 참조를 전부 Ack하더라도 Strategy Stop 평가에 필요한 당시의 독립적인 현재 스냅샷이 없으므로 기존 `publisher.capture.verify_next`에서 실패폐쇄한다. 이 기능은 역사적 시세/Stop 리플레이나 장기 운영 Collector/Supervisor가 아니다. 한도 초과 시 이전 페이지의 Inbox(또는 Ack) 부분 커밋은 유지되며, 분산 원자성을 주장하지 않는다. 실제 Yahoo WebSocket·외부 수집·브로커·운영 배포는 검증하지 않았다.

## TS-03-86 — Session 91 단계별 유한 재시도, 커밋 후 Ack 응답 유실 및 미등록 Run 오류

- **검증 범위:** 앞선 Sessions85–90은 PostgreSQL 각 COMMIT 경계의 롤백/원본 확인/락 해제/강제 종료를 따로 검증했지만, 여러 단계를 고정 순서로 호출하고 일부 성공 응답이 소실되어도 **해당 단계만** 재호출하는 제한된 호출자가 없었다. 폐기 PostgreSQL에만 허용된 수동 `--once` coordinator는 Owner Run publisher audit → Inbox receive(COMMIT) → Market Ack(별도 COMMIT) → Receipt capture → Stop-only → audit → Completion → 마지막 audit를 순서대로 실행한다. 한 단계의 응답이 유실되어도 이전에 성공한 단계는 다시 실행하지 않는다. 각 단계 최대 2회, transient SQLSTATE 외에는 재시도하지 않는다. `--max-attempts`는 1/2만 허용하며 기본 실행은 어디에도 스케줄링되지 않는다.
- **실제 초기 결함:** 새 PostgreSQL17 E2E 1차 결과 `6 passed, 1 failed / 20.18s`. 존재하지 않는 Run에 대한 사전 검증에서 기존 `workflow_store.check_import()`가 `KeyError('imported run not found')`를 반환했지만, 새 coordinator의 공개 실패 계약은 `Conflict/PermissionError`였다. 이를 Owner 우회나 DB 원장 오류로 단정하지 않고, **새 coordinator의 preflight adapter 미정규화**로 확인했다. 변경은 `KeyError`만 `store.Conflict('publisher recovery requires an imported Run')`로 변환해 어떤 글로벌 Inbox/Ack 쓰기보다 먼저 실패폐쇄한다. CLI의 모든 일반 예외 출력도 원본 오류·DSN·행 내용 없이 `RECOVERY_FAILED:<type>`으로 제한했다.
- **수정 후 검증:** 최초 신규 단위 6개와 실제 폐기 PG17 E2E 1개 **7 passed/28.28s**, 이후 CLI 안전성 단위 2개 추가로 **총 단위 8 passed/1.29s**, 기존 dependency warning 2개. CLI가 disposable-only를 강제하고 비밀번호·raw source를 오류 출력에 노출하지 않음을 검증했다. 실제 PG17 테스트는 Market Ack SQL의 최종 COMMIT이 끝난 상태에서 synthetic `psycopg.OperationalError`를 발생시키며, retry는 **Ack만 2회**, 나머지 단계는 1회이다. 다른 신규 Owner Run은 별도의 명시적 호출로 처리된다. Journal/Inbox/Ack 각 6개, Run별 canonical Receipt 1개 및 Stop Outcome/Completion 1개, 같은 원본 event ID이나 다른 Run-local hash, Action attempts 0, 전 과정 재호출 시 중복 없음. 원장 조작·권한 실패·미등록 Run은 Ack 전후 단계로 넘기지 않음. 자세한 회귀·환경 기록 [Session91](../../.ai-context/phases/phase-03/2026-12-07-91.md).
- **미해결/운영 제한:** 두 DB의 분산 원자성은 구현하지 않았고, global reference delivery 배치가 한 번에 처리되지 않는 경우 이미 COMMIT된 Inbox/Ack prefix는 남겨둔 채 Run capture는 차단한다. 다른 명시적 `--once` 호출이 있어야 이어갈 수 있다. 본 코드는 **disposable-only 개발 검증용**이며 실제 Provider/WebSocket, 브로커, 정기 스케줄러, 운영 supervisor, OIDC 브라우저, 라이브 주문이나 자동 프로세스 부활을 구현한 것이 아니다. 모든 새로운 권한·제품 단계는 원래 Phase 계획을 따른다.

## TS-03-85 — Session 90 DB 백엔드 종료 요청과 실제 세션 소멸의 구분

- **목적/재현:** Session86의 Python OS 종료와 다른 실패 경계다. 폐기 PostgreSQL17에서 실제 미커밋 Inbox/Market Ack/Run Receipt/Stop Outcome/Completion의 **쓰기 연결만** 관리자가 `pg_terminate_backend`로 종료한다. 원래 Python OS 자식은 계속 살아 있고 `UNCOMMITTED` 경계에서 대기한다. 사용자 세션·CSRF·소스 정책·Run-local 원장 검증은 그대로 유지한다.
- **첫 실패(시험 계측 오류):** 테스트 관리자 `pg_terminate_backend(pid)`가 True를 반환하자마자 같은 `pg_stat_activity` 조회에서 세션 개수가 0이라고 단언했으나, 실제 첫 단독 PG17 실행은 `1 failed/25.55s`였다. 이 함수의 True는 종료 요청 성공을 뜻하며, 실제 세션이 사라진 시점과 동일하지 않다.
- **두 번째 실패(통계 관측 스냅샷):** 서버측 대상 소멸을 최장 8초 확인하도록 고쳤지만 `pg_stat_activity`를 **하나의 장기 관리자 트랜잭션**에서 반복 조회하여 이전 통계 관측값을 계속 읽었다. 두 번째 단독 실행 `1 failed/38.27s`. PostgreSQL 통계 스냅샷의 트랜잭션 범위를 무시한 테스트 계측 문제이며, 이를 운영 DB 장애나 롤백 실패로 판단하지 않는다.
- **수정/검증:** 서버에 정확한 `datname`+`application_name`으로 식별된 하나의 `idle in transaction` 백엔드만 종료하고, 종료 요청 뒤/통계 조회 각 회차 뒤 관리자 연결의 `commit()`으로 **새 통계 스냅샷**을 얻는다. 유한한 8초 대기 내 대상 PID가 실제로 사라진 뒤, 독립 DB 연결에서 미커밋 레코드/커서의 롤백을 확인한다. 원래 Python 자식 프로세스가 여전히 실행 중인 상태에서 새 OS Python 작업자가 같은 원본을 중복 없이 저장해야 하며, 다른 Run의 독립성, canonical hash, Stop terminal, Completion, Action attempt0을 확인한다. 수정 후 신규 단독 PostgreSQL17 **1 passed/61.35s**; 전체 관련 회귀 및 Docker/Git 검증은 [Session90 로그](../../.ai-context/phases/phase-03/2026-12-07-90.md).
- **안전 범위/한계:** PostgreSQL 관리자 권한은 폐기 Testcontainers DB에서만 사용했으며 운영 DB, 다른 프로젝트 Docker 컨테이너, 운영 스케줄러, 웹 공급원, 주문을 건드리지 않았다. 테스트 끝의 Windows `taskkill /T /F`는 이미 DB를 잃은 **그 테스트 프로세스의 정리만** 수행한다. 이 검증으로 원래 Python 앱의 자체 연결 재시도 또는 운영 HA 자동 복구가 구현됐다고 판단해서는 안 된다.

## TS-03-84 — Session 89 잠금 보유자 미종료 상태에서 대기 프로세스 타임아웃·재시도

- **증상/검증 필요성:** Session88은 PostgreSQL 잠금을 가진 자식 프로세스를 종료하면 아직 대기 중인 경쟁자가 이어받을 수 있음을 검증했다. 하지만 보유자가 **계속 살아 있는 동안 경쟁자의 DB 잠금 대기만 먼저 타임아웃**되는 경우는 별개다. 호출자가 Timeout/Failed를 받았다는 사실만으로 Inbox/Ack/Workflow Receipt·Stop·Completion의 durable 상태를 추정하거나 건너뛰면 안 된다. 특히 DRY_RUN Inbox 수신, Market Ack, 각 Run의 Stop·완료 커서는 서로 다른 승인·저장 경계이다.
- **실험/계측:** `test_workflow_publisher_lock_timeout_db.py`는 폐기 PostgreSQL17에 두 Owner Run을 만든 후, 테스트 child A가 실제 SQL write를 한 채 COMMIT 전에 대기하고 child B가 같은 자원에 접근하도록 한다. child B에만 libpq `PGOPTIONS=-c lock_timeout=2500ms`를 적용한다(실제 CLI의 5초 statement timeout 그대로 유지). PostgreSQL 관리자 연결의 `pg_stat_activity.wait_event_type='Lock'`를 관찰한 뒤 실제 `LockNotAvailable` 예외/비정상 종료, 미커밋 DB 증거·커서 불변을 검증한다. 세 번째 새로운 자식이 A 종료 **후에만** 처리하며, 같은 작업 재호출도 정확히 한 번만 저장해야 한다. Run B는 Run A 잠금에 방해받지 않아야 하고 원본/Outcome의 canonical hash와 Action attempts0을 확인한다.
- **테스트 신호 보강:** Session88의 Run-local `--announce-lock-attempt`에 글로벌 `receive`와 `ack`도 추가했다. 앞선 Python interpreter import/권한 검사 시간을 실제 SQL 잠금 대기 시간으로 혼동하지 않기 위해 두 DB 연결 개설 후 production delivery 함수 실행 직전에 시험용 `LOCK_ATTEMPT` 신호를 출력한다. 운영 모듈/DB migration을 수정하거나 잠금 예외를 무시하지 않았다.
- **현재 확인 범위:** 단독 로컬 Windows Testcontainers PG17 **1 passed/111.28s**, 기존 dependency deprecation 경고 2개. 이후 전체 관련 regression·Docker cleanup/Git 결과는 [Session89](../../.ai-context/phases/phase-03/2026-12-07-89.md)에 실제 완료 결과만 기록한다. 이 테스트는 운영 supervisor/자동 재시작, 장시간 soak·데이터 공급자·Keycloak 로그인·거래/호출자 측 timeout 보장 또는 두 DB의 원자적 COMMIT을 입증하지 않는다.

## TS-03-83 — Session 88 실제 PostgreSQL 잠금 경쟁과 미커밋 보유 프로세스 종료

- **검증 필요성과 경계:** 스레드 완료 순서나 자식 OS 프로세스의 시작 순서만으로 **실제 DB 잠금 경합**을 입증할 수 없다. 같은 Run의 두 수신/평가·처리 호출이 경쟁하는 동안 미커밋 Lock 보유자가 강제 종료되면 PostgreSQL이 잠금을 해제하고 검증된 다음 호출만 전진시켜야 한다. 다른 Run의 독립 작업을 같은 원장/해시/커서로 결합하면 안 된다.
- **실제 검증 방식:** 폐기 PostgreSQL17의 첫 Python 프로세스가 Inbox, Market Ack, Receipt, Stop Outcome, Completion 각 단계에서 이미 SQL을 기록했으나 COMMIT 직전에 대기한다. 두 번째 OS Python 프로세스에 독립 PostgreSQL `application_name`을 지정하고 테스트 관리자 `pg_stat_activity`에서 정확한 데이터베이스의 **wait_event_type='Lock'**를 관찰해야만 성공으로 간주한다. 첫 프로세스 트리만 실제 강제 종료하면 기다리던 두 번째 프로세스가 rollback된 원본 경계에서 이어서 1회 커밋한다. Run별 Receipt/Stop/Completion에서는 첫 Run A가 미커밋 상태일 때 Run B가 완성되며, 동일 원본 event ID여도 Run-local hash/terminal/checkpoint는 분리된다.
- **확인 사항과 제한:** 신규 `test_workflow_publisher_process_contention_db.py` 로컬 독립 PG17 **1 passed/92.86s**; 2개 기존 dependency deprecation 경고. 앱/마이그레이션/운영 스케줄러 코드는 변경하지 않았고 원본 감사/Stop-first/Action attempt 0을 그대로 유지했다. 대기 관찰은 **테스트 관리자 전용**이며 타 프로세스 종료·실제 서비스 supervisor 전환에 쓰지 않는다. 로컬 DB 경쟁과 보수적 5초 statement timeout 안에서의 단일 사례로, 생산 환경의 고부하/HA/모든 race/시장 WebSocket/실거래 검증은 아니다. [Session88 기록](../../.ai-context/phases/phase-03/2026-12-07-88.md).
- **묶음 회귀의 동기화 문제/후속:** 신규 단독 시험은 통과했으나 첫 전체 관련 PG17 묶음 실행은 **12 passed/1 failed/748.50s**로, 신규 테스트 Capture 단계에서 경쟁자의 실제 `Lock` 대기를 3.5초 내 관찰하지 못했다. 처음에는 Python 프로세스 시작 시점부터 대기 시간을 재어 자식의 의존성 import 및 APP 권한 검사를 포함했다. SQL에 도달했는지 별도 관측하지 않았으므로 **원인 확정 전 테스트 동기화 가설**로 분류했다. 테스트 전용 자식의 `--announce-lock-attempt`를 추가하여 실제 `store._run`의 `FOR UPDATE` 직전 신호를 받고 나서 PostgreSQL 잠금을 관찰하도록 개선했다. 테스트 검증을 삭제하거나 운영 DB timeout(5초)을 임의 연장하지 않았다. 재검증 결과는 [Session88 로그](../../.ai-context/phases/phase-03/2026-12-07-88.md)에 기록한다.
- **후속 출력 파서 오류:** 동기화 보강 후 첫 독립 재시험에서는 Capture의 실제 잠금·저장 경로가 완료되어 `RESULT:capture:...:received_interrupt`가 출력됐지만, 선행 `LOCK_ATTEMPT` 신호 때문에 새 테스트의 `stdout.startswith('RESULT:')` 단언이 실패(**1 failed/34.50s**). 이 오류는 프로세스 시험의 출력 프로토콜 처리 결함이다. 중복 출력되는 신호를 한 번만 emit하도록 수정하고, `RESULT`로 시작하는 실제 결과 라인을 정확히 하나 파싱하도록 개선했다. DB/원본 해시·중복 없음 검사는 보존했다.

## TS-03-82 — Session 87 COMMIT 성공 후 응답 손실과 시험용 반복문 콜백 바인딩

- **배경/검증 과제:** Session86은 실제 OS 프로세스가 PostgreSQL COMMIT 직전에 사라지면 미커밋 SQL 및 커서가 롤백되는지를 검증했다. 반면 COMMIT이 실제 성공했지만 호출자가 응답을 받기 전 프로세스가 종료되면, 오류로 간주하여 같은 원본을 다시 저장할 위험이 있다. Market의 참조 Inbox와 Ack는 **별도 DB 트랜잭션**이므로 receive 커밋 후 Ack 이전 단절도 정상적인 미확인 중간 상태다.
- **구현/검증:** 테스트 전용 _publisher_restart_worker.py에 --kill-after-commit 모드를 추가했다. 기존 실제 production receive/acknowledge, run_once receipt/stop, reconcile 호출을 사용하되, 연결 context COMMIT 또는 run_once 반환 **후에만** COMMITTED 표식을 출력한다. 부모는 자식 프로세스가 여전히 살아 있을 때 *독립 PG17 연결*에서 Inbox/Ack/Receipt/Outcome/Completion 데이터와 커밋된 checkpoint를 검증한 다음, 해당 테스트 프로세스 트리만 OS kill한다. 이후 다른 Python 프로세스로 호출해도 새 Inbox/Run Receipt/Stop/Completion은 중복 저장되지 않아야 한다. 같은 Publisher 이벤트를 두 Owner Run에서 별개의 Receipt·Stop·Completion으로 저장하고, 원본 공통 Inbox hash 변조 시 새 프로세스에서 Stop이 실패 차단되는 것도 검사한다.
- **실제 수정이 필요했던 문제:** 첫 Ruff 호출에서 신규 테스트의 for 루프 내 클로저 3개가 loop variable run_id를 후기 바인딩하는 B023 문제를 발견했다. 콜백 인자의 default에 해당 반복의 run_id를 명시적으로 캡처해 해결. 앱의 운영 코드나 DB 원장은 변경하지 않았으며, 검사 우회/규칙 완화도 하지 않았다. 첫 묶음 검사 exit1은 **테스트 코드 정적 검사만**의 결과로, 별도 실행된 신규 PG17 테스트는 **1 passed/61.19s**였고 이후 정적 검사 재실행은 통과했다.
- **한계:** 단일 명시적 Runner/부모 테스트와 폐기 PG17에서의 OS 강제 종료·다시 실행 증거이다. 이 테스트가 자동 복구 daemon, 실제 서비스 supervisor, 전체 시장 원본 도착 보장, 두 DB의 cross-DB atomic COMMIT, 외부 Provider WebSocket/Keycloak, 브로커 주문 EXACTLY-ONCE의 증거인 것은 아니다. [Session87 세부 기록](../../.ai-context/phases/phase-03/2026-12-07-87.md).

## TS-03-81 — Session 86 Windows venv PID 분리와 Publisher Journal 총량 혼동

- **증상/재현:** 실제 OS 프로세스 종료 기반 신규 PG17 테스트가 최초에는 Python 자식이 출력한 PID와 subprocess.Popen.pid가 다르다는 단언에서 실패. Windows 가상환경 python.exe는 실제 Python 실행체를 다시 띄우는 redirector일 수 있으며, launcher만 kill하면 DB 연결을 가진 자식 프로세스가 남을 위험이 있다.
- **검증·수정:** 폐기 테스트용 부모 프로세스는 자식이 실제 미커밋 SQL write 경계에 도달했다는 신호를 확인한 뒤 Windows에서는 taskkill /PID <launcher> /T /F로 **해당 테스트 프로세스 트리만** 강제 종료한다. Unix에서는 일반 kill을 사용한다. Windows에서 두 PID가 같아야 한다는 단언을 제거했고 새 Python OS 프로세스의 fresh DB connection, 롤백·재시도·중복 방지를 검사한다. 기존 운영 프로세스를 죽이거나 앱 소스/DB를 수정하지 않는다.
- **두 번째 오류:** Market Publisher Journal에 기준가·Group·Seed·Stop crossing **총 6개** 원본 이벤트가 있는데 테스트가 DRY_RUN Inbox/Market Ack 수신 건수를 1개라고 잘못 기대했다. 해당 글로벌 prefix는 여섯 이벤트가 맞으며 등록된 각 Run의 **후속 Stop Receipt는 1개**다. Global Journal head에서 Inbox/Ack 수량을 검증하고 Run-local ordinal/hash/Outcome/Completion 수량은 따로 검증하도록 테스트만 수정했다.
- **재검증 및 미완료:** 신규 test_workflow_publisher_process_restart_db.py, 실제 Windows + Testcontainers PG17 단독 **1 passed/46.98s**. 다섯 실제 프로세스 종료 지점, 두 독립 Run의 Stop-first, canonical 원본/Outcome, completion cursor, Action attempt 0 확인. 부모가 재시작을 제어하는 테스트일 뿐 운영용 supervisor/systemd, 24시간 daemon, 외부 Yahoo WebSocket, Keycloak 로그인 또는 브로커 테스트가 아니다. [Session86](../../.ai-context/phases/phase-03/2026-12-07-86.md).

## TS-03-80 — Session 85 다중 Run 테스트의 Genesis DB 열 이름 착오 및 재시도 검증 범위

- **증상/재현:** 신규 다중 Run 회귀 테스트의 최초 PostgreSQL17 실행에서 `psycopg.errors.UndefinedColumn: column "start_ordinal" does not exist`가 발생했다. 쿼리는 `workflow.publisher_capture_anchors`의 Run별 공통 Genesis Publisher head가 동일한지 대조하려 했으나 Python `Genesis.start_ordinal`이라는 필드명만 보고 SQL 열 이름으로 사용했다.
- **검증된 원인/수정:** 실제 `0071_publisher_capture_anchor.py` 마이그레이션의 열 이름은 **`start_publisher_ordinal`**이다. `workflow_publisher_capture.load_anchor`는 이를 읽어 Python dataclass의 `start_ordinal`로 매핑한다. **신규 테스트 쿼리만** 원래 SQL 열에 맞춰 수정했으며, 기존 DB·애플리케이션 소스는 올바른 상태였고 변경하지 않았다.
- **복구 계약 확인:** 두 Owner Run이 하나의 Market Journal 이벤트를 소비할 때 하나의 global reference Inbox/Ack가 저장되더라도 각 Run의 Receipt/Stop Outcome/Completion은 고유 해시와 Run-local ordinal을 가져야 한다. 별개 연결에서 예외로 종료된 **미커밋** Inbox, Market Ack, Receipt, Outcome/terminal, Completion은 해당 DB 안에서 전부 롤백하고, 다음 명시 실행은 원본을 다시 검증해야 한다. 공통 Inbox 원본 위조는 양쪽 Run을 Fail-Closed해야 한다. 독립 새 Testcontainers PG17 `test_workflow_publisher_multi_run_recovery_db.py`에서 수행하며 실제 결과는 [Session85](../../.ai-context/phases/phase-03/2026-12-07-85.md)에 기록한다.
- **미검증/거부한 편법:** 파이썬 스레드 완료 순서로 DB publisher ordinal을 추측하지 않으며, 오류 후 Ack를 Outcome 완료로 승격하지 않는다. TestClient/OIDC 전 단계의 합성 Session 및 fresh psycopg reconnect는 **진짜 Keycloak 로그인, 프로세스 관리자 재시작, 역사적 미관측 readiness, 실제 공급자 수집이나 운영 배포**의 증거가 아니다.

## TS-03-79 — Session 84 Publisher Owner→Stop End-to-End 합성 장중 시계 불일치

- **증상/재현:** 장외 시간에 합성 XNYS 거래 시각을 이용해 실제 APP owner HTTP→DRY_RUN Run→Publisher Genesis 등록까지 연결하려면, `ingress.market_snapshot`의 합성 `as_of`와 `arm_new_enrollment`이 `workflow_store.db_now`로 읽는 DB 현재시각이 달라 `interrupt enrollment proof binding`이 발생한다. 소스 수집 Fixture의 `Candidate`는 Python dataclass라 `model_copy`가 없고, 타 Owner에게 없는 Workflow는 의도적으로 HTTP **404**로 존재를 숨긴다. 이는 Test fixture 가정 오류이며 현재 개발 경로의 운영 버그로 판정하지 않았다.
- **해결:** **폐기 PostgreSQL17 테스트 내부만** 동일 2026-12-07 20:15 UTC (유효한 NY 거래 시간) 합성 Market/Enrollment snapshot을 사용한다. `market_store.datetime.now`는 테스트 데이터의 미래 availability를 허용하는 고립된 mock이고, 가격 `ingested_at`은 폐기 DB에만 합성 시각으로 재설정한다. 기존 실제 market permission, source Event Journal, runtime DB role, BFF session/CSRF, Run lock, DRY_RUN Stop-first 및 canonical hashes **운영 코드를 변경하지 않는다**. Dataclass `replace` 사용, 잘못된 403-only 테스트 대신 타 Owner에 대한 안전한 404 거부를 인정.
- **검증:** 신규 `test_workflow_publisher_owner_stop_e2e_db.py`는 실제 Owner API 등록/seed→Publisher 전용 Genesis→Source Journal→Inbound post-commit Ack→진짜 scalar event Receipt capture→Stop-only evaluation 및 processed completion을 연결한다. Ack 전 capture, owner 변경, legacy lane, CSRF 누락, 변조한 Inbox receipt의 Stop 평가는 모두 거부하며, 정상 복구 시 terminal Stop/Outcome canonical 해시 및 **Action attempt 0**을 증명한다. 단순 Unit Mock 대신 isolated Testcontainers PG17과 실제 역할을 사용한다. 관련 결과 [Session84](../../.ai-context/phases/phase-03/2026-12-07-84.md). OIDC handshake·TLS 브라우저·실시간 시세·실거래는 이 테스트에서 검증하지 않았다.

## TS-03-78 — Session 83 512개 초과 원본 감사, 불완전한 Checkpoint 신뢰와 상한 +1

- **증상/계약:** Session82의 Publisher 전체 감사는 `MAX_AUDIT=512`를 엄격히 적용했다. 단순히 마지막 `publisher_workflow_checkpoint` 또는 같은 DRY_RUN DB에 새로 적은 `prefix_hash`만 확인한 뒤 과거 1..N을 생략하는 방식은, 같은 관리자 권한이 원본 Receipt/Outcome과 증명 해시를 동시에 변경하면 변조를 발견할 독립적 근거가 없다. 또한 `audit(512)`가 통과한 직후 **513번째 Receipt를 append할 수 있던 경계**는 다음 감사 시 Run을 영구히 capacity Conflict로 만들 수 있는 위험이 있었다.
- **수정:** `workflow_publisher_recovery.audit`는 **MAX_AUDIT=1024** 안에서 128개씩 *Genesis부터 전수* 확인하고, 매 페이지의 DRY_RUN Inbox와 Market Ack를 범위 조회한 뒤 모든 레코드의 ordinal/event ID/series version/JSONB 원본 SHA·receipt SHA를 검증한다. Journal typed 원본/Market Observation payload, Receipt 이전 해시·시간, Outcome 및 terminal Stop-first, Run owner/lock과 Market RR snapshot은 그대로 사용한다. 마지막 cap에서 Publisher 캡처는 `Conflict`로 1025th append를 미리 거부한다. 1025개 이상 이미 저장된 Run도 우회하지 않고 Conflict.
- **검증/미완료:** 실제 격리 PG17로 129/513/1024개 합성 Run 과거 증거(실제 Market Publisher 원본과 Inbox/Ack)를 검증하고, 초기 Outcome/128→129 링크/페이지 내부 Inbox hash 변조를 모두 거부하며 실패 시 처리완료 Checkpoint 변경 없음을 확인한다. 이들은 전략/Stop 엔진의 실제 동작을 새로 실행한 결과가 아닌 synthetic saved Outcome 증거다. 기본 CLI의 5s statement, 10s Market, 15s DRY_RUN transaction 제한을 유지하고, 별도 운영 성능 SLA는 없다.
- **거부한 대안 및 후속:** 동일 DB만 신뢰한 영속 checkpoint·historical ready 역산·누락 페이지 자동 건너뛰기·이전 원본 없이 Last Outcome만 신뢰하기는 금지. 독립 서명자·별도 WORM 증거 보관·키 회전/폐기·fork/rollback 방어를 갖춘 [신뢰 가능한 Prefix Attestation 별도 설계](../development/PHASE3_PUBLISHER_PREFIX_ATTESTATION.md)를 구현하기 전 과거 검증을 생략하지 않는다. 기록/테스트/환경은 [Session83](../../.ai-context/phases/phase-03/2026-12-07-83.md) 참조.

## TS-03-77 — Session 82 Publisher 복구 감사의 CLI DB timeout과 중복 원본 조회

- **증상 / 측정:** Session81에서 최대 512 Receipt 분할 감사 로직을 구현했으나 실제 129개 통합 테스트는 `statement_timeout=60s`, `transaction_timeout=120s` 테스트 전용 설정을 사용했다. 실사용 CLI의 **5s statement, 15s DRY_RUN, 10s Market** 제한을 만족한다는 증거가 없었다. 같은 disposable PG17 129개 Fixture에서 CLI 제한을 설정한 첫 감사 **1.451s** 정상 통과.
- **확인된 병목:** `market_publisher_journal.read_committed`가 128개 단위 원본 `envelope`을 이미 가져와 Pydantic 모델 및 PostgreSQL `observed_hash`를 검증했지만, `workflow_publisher_recovery._verify_receipt`가 **매 Receipt마다 동일한 Market Journal envelope를 다시 SELECT**해 재검증했다. 저장된 증거 누락을 검출하는 데 필수인 추가 독립 증거가 아니라 같은 트랜잭션의 같은 원본 재조회였다.
- **해결:** `PublisherEntry.event`는 기존 `read_committed`가 이미 타입·원본 DB 해시를 검사한 같은 in-memory `ObservationEvent`를 전달한다. Recovery는 이를 이용해 원본의 typed canonical SHA를 ScalarRef에 대조하고 Market의 persisted source event/payload 검증을 그대로 수행한다. `event=None`은 Fail-Closed이며 DB JSONB SHA와 typed SHA의 서로 다른 영역을 합치지 않는다. 테스트에서 동일 129 Receipt의 한 번 감사 측정 **0.941s**(기존 1.451s 대비 약 35% 단축; 환경 제한된 두 번의 서로 다른 측정이므로 SLA가 아님). **512 Receipt도 실제 CLI 제한에서 5.742s로 통과.** [Session82](../../.ai-context/phases/phase-03/2026-12-07-82.md)에 두 케이스 및 회귀 결과를 기록.
- **별도 회귀 테스트 결함:** `test_market_publisher_journal_serializes_commits_and_preserves_gaps_pg17`에서 DB 커밋 순서와 무관한 사후 Python 스레드 콜백 리스트도 `['price','scalar']`여야 한다는 단언이 일시적으로 `['scalar','price']`로 실패. 진짜 Publisher DB 순서는 해당 테스트의 Journal ordinal 4 NVDA → ordinal 5 UST 검증으로 증명한다. 단순 완료 목록은 `sorted(committed)==['price','scalar']`로만 확인하고 **진짜 DB 순서 검증을 그대로 보존**한다. 소스의 journal commit fence를 바꾸거나 체크를 삭제하지 않는다.
- **잔여 위험:** 더 높은 DB 부하·네트워크 지연·대규모 512개 범위는 별도 실제 성능 수치로 판단해야 한다. 실제 운영 파일 권한/Group historical readiness, strategy/BFF E2E 검증이 없고 기본 timeout을 허가 없이 늘리거나 검사 부분을 생략하면 안 된다. Timeout 발생 시 DRY_RUN 변경은 rollback/Fail-Closed 유지.

## TS-03-76 — Session 81 128개 초과 Publisher Receipt 감사의 전체 Prefix 미검증 위험

- **증상/근거:** Session80 `workflow_publisher_recovery.audit`는 `MAX_AUDIT=128`이며 단일 `SELECT ... ORDER BY ordinal` 및 `journal.read_committed(limit=end)` 호출에 의존했다. Run에 129개 Receipt가 저장되면 모두 정당한 원본/Inbox/Ack/Outcome 증거를 가지고 있어도 Conflict였다. 단순 상한 증가나 마지막 Checkpoint 이후만 검사하면 오래된 변조된 Stop/Outcome을 빠뜨리는 위험이 있다.
- **변경:** Session81에서 `PAGE_SIZE=128`, 총 `MAX_AUDIT=512`로 제한. `(offset,offset+width]` 128개 이하 정확한 DB Receipt 및 `journal.read_committed(after=genesis+offset,limit=width)` 원본을 함께 검사하고, `previous_hash/previous_time/terminal`과 immutable Market head를 페이지 사이에 전달한다. 각 페이지의 개수·순번·원본·Inbox/Ack·Outcome·Stop-first 실패 시 전체 감사가 실패하고 어떤 처리 커서도 전진하지 않는다. Anchored `workflow_publisher_processing.reconcile`도 전수 감사를 먼저 수행해 오래된 Outcome 변조를 최신 Completed cursor로 덮지 못하게 한다.
- **검증:** 실제 폐기 PostgreSQL17에서 시장 Publisher Journal **130개**, 실제 DRY_RUN Inbox/Market Ack **130개**, 합성 저장된 Run Receipt/Outcome **129개**를 만들고 두 페이지 정상 통과, 첫 페이지 구형 Outcome 변조 및 두 번째 페이지 경계 이전 해시 위조 차단, 이전 완료 커서 **16 유지**를 검증한다. 상세 결과는 [Session81](../../.ai-context/phases/phase-03/2026-12-07-81.md). 이 테스트의 129개 Workflow 기록은 전략을 실행한 결과가 아니라 *격리 fixture*이며, 60/120초 테스트 전용 DB timeout을 사용한다. 기존 실사용 짧은 timeout 및 512 초과 시 안전 거부는 유지; 성능·증거 압축 설계는 미완료.

## TS-03-75 — Session 80 오래된 Publisher Receipt 체인 감사 누락과 서로 다른 JSON 해시 기준

- **증상 / 영향:** Session79까지 보호 캡처와 Session76 Outcome 대사는 주로 최신 이전 Receipt/Checkpoint만 조사했다. 오래된 소비 완료 Receipt/Outcome의 무결성은 한 번에 전수 감사하지 않았고, 복구 또는 다음 캡처에 미검증 과거 증거가 남을 수 있었다. 새로운 PG17 감사 테스트 중 `publisher recovery publisher origin discontinuity`가 실제 발생.
- **검증된 원인 1:** 마이그레이션0068의 Journal은 PostgreSQL `encode(sha256(convert_to(NEW.envelope::text,'UTF8')),'hex')`로 **DB JSONB::text byte string**을 해싱한다. 기존 `ScalarRef.envelope_hash`는 `canonical_sha256(ObservationEvent.model_dump(mode="json"))`으로 **Python typed canonical JSON**을 해싱한다. 이 둘은 순서/공백/시간 표현 등이 달라 원칙적으로 동일 해시가 아니다. 기존 Session77 `verify_next`와 이전 테스트는 잘못 동일하다고 전제했으며, 실신호를 거부할 수 있었다. Session80은 둘 중 하나를 신뢰하지 않거나 생략하는 대신 **원본 DB envelope를 각각의 기준으로 독립 검증**한다. Inbox/Ack/Journal끼리는 DB 해시, ScalarRef/Enrollment seed는 typed 해시를 사용한다.
- **검증된 원인 2:** `receipts.bounds/pending`와 `workflow_publisher_processing.reconcile`의 기본 검증은 Run 전수 기록보다는 끝쪽 범위에 집중했다. 오래된 중간 연결/Outcome의 변조는 다음 캡처에서 검출되지 않을 수 있다.
- **수정:** 신규 `workflow_publisher_recovery.audit`는 DRY_RUN Run 잠금 + Market RR read-only 내에서 `0071` seed부터 최대 **128개** 모든 Receipt/Outcome/원본/Inbox/Ack/terminal을 연속 재검사한다. Anchor Run의 `--capture-next-publisher-event`와 `--interrupt-only`는 이 preflight에 실패하면 새 Receipt 또는 Stop 결과를 쓰지 않는다. 독립 `--audit-publisher-recovery --once`는 audit counts만 출력하고 어디에도 cursor/Outcome/Intent를 생성하지 않는다. 제한 초과 시 전체 prefix를 생략하지 않고 Conflict로 거부. Receipt 0개인 최초 등록 Run은 Inbox/Ack 초기화 없이도 빈 체인 확인만 가능하다(주문 준비 완료가 아님).
- **테스트/잔여:** 폐기 PostgreSQL17에서 두 해시 값이 실제 다름을 명시 확인하고 정확한 원본 비교 성공, typed 해시 위조 실패, 오래된 Receipt/Outcome 해시 변조 탐지와 pending suffix 허용을 검증한다. 전체 통합 회귀/정적 결과는 [Session80](../../.ai-context/phases/phase-03/2026-12-07-80.md) 참고. 과거 Group/collector health를 재구성하지 못하며 128개 초과 시 운영 가능한 chunk audit가 필요하다. 실제 Provider/브로커/운영 자동화는 이 수정으로 허용되지 않는다.

## TS-03-74 — Session 79 Publisher로 등록한 Run에서 Unfenced 캡처 옵션 우회

- **증상/실제 코드 경로:** Session78의 `0071 publisher_capture_anchors`를 보유한 Run이라도 기존 `--capture-interrupt`/Market/Group/Mixed 다른 이벤트 수집 옵션 또는 기존 자동 평가가 유지되어 있었다. 이후 Session77 보호 경로로 돌아오면 Receipt 순번/원본 불일치가 검출될 수 있지만, 그 전에 **원본 확인 없는 새 Receipt 또는 독립 평가**가 DRY_RUN에 기록될 가능성이 있어 Stop-first 완전성을 주장할 수 없었다.
- **원인:** Genesis 검증은 `verify_next`의 `publisher_event_only` 분기에서만 실행됐고, Run 등록이 Publisher-fenced라는 사실이 독립 Action-Mixed `replay`의 **모든 Append/worker 모드 공통 진입점**에 반영되지 않았다. Session76의 완료 대사는 별도로 이미 저장된 Receipt에 대한 Inbox/Ack 원본만 확인하여 Anchor의 최초 global publisher 시작 순번까지 강제하지 않았다.
- **변경:** 중앙 `load_anchor`가 DRY_RUN 앵커 및 enrollment proof/hash를 확인하고, `enforce_lane`는 동일 Run의 모든 append 호출에서 Market snapshot **이전** Publisher-only/Stop-only 정책을 적용. Unfenced receipt/일반 자동 action·clock은 무조건 Conflict. 명시적 `--interrupt-only`는 기존 `pending→resolve→check_interrupts→acknowledge`의 저장된 **현재 Run FIFO만** 처리하고 마지막에 새 Market 현재값을 다시 평가하지 않는다. 완료 원장도 Anchor+Run-local ordinal과 exact source version을 다시 검사한다.
- **검증 경계:** 단위 테스트에서 8개 우회 경로가 Market 접근 전에 차단됨을 확인하고 첫 Stop·빈 FIFO의 추가 현재값 평가 금지를 재현. 독립 PG17에서 Ack/Anchor·처리 완료 정합/변조 및 이전 0071 경계를 재검증한다. 레거시 unarmed path는 변경하지 않으며, **anchored Run의 일반 자동 action 실행을 이번에 일부러 차단**했다. 오래된 실제 Ready/Group 상태를 소급 생성하거나 승인 없는 자동 Publisher consumer, provider/broker 호출을 시작하지 않는다. [Session79](../../.ai-context/phases/phase-03/2026-12-07-79.md).

## TS-03-73 — Session 78 첫 Publisher Receipt에 기준 Journal head가 없는 누락 위험

- **증상:** Session77은 이후 두 Receipt 사이의 Market Publisher 순번 차이만 검증한다. 최초 Receipt의 선행 Run 등록 당시 Journal head를 남기지 않으면 다른 Source의 중간 발행을 놓친 상태에서 첫 Scalar +1 이벤트를 `processed` 후보로 잘못 받아들일 수 있다. Inbox Ack만으로는 해당 중간 시점의 전체 Group/Stop ready 상태를 역산할 수 없다.
- **확인된 원인:** 최초 Enrollment의 immutable seed는 per-source event ref를 저장하지만, Session77 `verify_next`는 최초에 이전 Receipt가 없으면 전역 Publisher 순번과 비교할 Run-local starting boundary가 없었다. 이 단절은 Market 현재 head 하나와 Ack 참조만 비교해서 해결되지 않는다.
- **수정:** Session78 신규 `0071_publisher_capture_anchor` DRY_RUN-only run-local immutable genesis 테이블 및 `--enroll --publisher-fenced-enroll --once --dry-run-intents --refresh-scope ...`. 오직 신규 Action-Mixed 등록의 원본 독립 Stop 평가/authority/seed/current Scalar·Group 비교가 성공한 같은 트랜잭션과 Market RR 스냅샷의 Journal head만 원자 저장. 최초 `--capture-next-publisher-event`는 **anchor head +1, source seed version +1**이 아니면 거부하며, 선행 Receipt도 Run-local ordinal+Publisher ordinal을 함께 확인. 임의 기존 Run의 늦은 재등록, 현재값으로 silent reset, 잃어버린 이벤트의 가짜 복구, 다른 독립 Source의 순서 추측을 거부한다.
- **검증/남은 경계:** disposable PostgreSQL17에서 원본 앞/뒤 변화·최초 skip·독립 Ack·저장 rollback·anchor 변조를 재현하고 이전 0069/0070 및 원래 Stop-first 회귀를 확인한다. 이는 매 이벤트의 자동 처리, 실제 Provider, 장시간 장애의 복구, 컨테이너 배포, LIVE나 실거래 검증이 아니다. [Session78](../../.ai-context/phases/phase-03/2026-12-07-78.md) 기록 참조.

## TS-03-72 — Session 77 Inbox만으로 과거 Stop을 재구성할 수 없는 문제

- **증상/설계 위험:** 현재 `publisher_reference_inbox`의 순번·event ID/hash와 별도 Market Ack는 원본이 저장됐다는 사실만 증명한다. 이미 지나간 시점의 다른 Source ready/health, 값, Group 변화, Stop 평가를 복원하여 순번대로 안전하게 처리한다는 의미가 아니다. 그대로 Event를 재생하면 첫 번째 Stop이 사라질 수 있다.
- **확인된 원인:** Session68~73 Action-Mixed의 `next_market_event`는 *현재* Market snapshot에서 한 시리즈 +1 변경과 전체 ready 진단을 증명하지만 과거 임의 Market snapshot으로 전환하지 않는다. Session74~76의 Journal/Inbox/Ack/Run-local 완료원장도 과거 ready snapshot을 자동 저장하지 않는다.
- **선택한 수정:** Session77 `--capture-next-publisher-event --once`를 기존 단일-scalar Run의 `0063` Receipt append 전 원본 Admission Fence로 삽입. 기존 Run lock + Market repeatable-read 안에서 현재 ready `+1` 이벤트를 식별하고 DRY_RUN Inbox receipt hash 및 Market Ack/Journal 완전성·현재 head·선행 Run receipt 원본의 연속 publisher ordinal을 검증한 뒤에만 기존 Receipt를 append. 누락된 Ack/원본, 변조, unobserved 다른 원본, prior source 변화는 Conflict/rollback; 자동 다시 쓰기나 커서 rebase 금지.
- **거절한 방법/잔여:** Reference만으로 과거의 임의 지점까지 가공된 가짜 ready 벡터 생성, 여러 Market/Provider의 전역 발생순서 추측, Ack=Stop TRUE/FALSE 판정, 별도 독립 capture worker 자동 시작, 미승인 브로커 주문 금지. 새로운 Fence도 기존 `capture_market_event`를 소급 변경하지 않고 `0070` Outcome 완료 기록을 만들지 않는다. 기존 Group/multi-scalar/과거 관측 누락 및 장기 outage에 대한 무손실 보장 불가. 실제 DB 검증과 Docker 정리는 [Session77](../../.ai-context/phases/phase-03/2026-12-07-77.md)에 기록.

## TS-03-71 — Session 76 과거 시점 누락과 Publisher 수신 Ack의 처리 완료 오인 방지

- **증상/위험:** Session75의 Inbox와 Ack만 존재하면 원본 event ID/version/hash는 검증할 수 있지만, 당시 Run의 전체 `ready` 상태·Stop 평가 결과가 없을 수 있다. Ack를 전략 처리 완료로 간주하면 아직 평가하지 않은 중간 이벤트를 누락시켜 Stop-first FIFO/UNKNOWN 안전 경계를 위반한다.
- **확인된 설계 원인:** Market Publisher Journal은 참여 Market DB 트랜잭션의 발행 순번만 제공한다. 과거 전체 Run 상태는 Session68~73의 별도 `committed_interrupt_receipts` 및 `committed_interrupt_receipt_outcomes`에 실제로 저장된 범위에서만 검증할 수 있다. 두 DB의 과거 전역 시계·공급자 원본 순서나 누락된 Group/Health snapshot은 기록 없이 재구성할 수 없다.
- **조치:** `0070_publisher_processing`의 독립 Run-local 완료 원장/Checkpoint와 명시적 reconciliation CLI로 분리. 원본 Ack + run enrollment + 유일한 발생 원본을 갖는 hash/previous_hash/ordinal 연속 Receipt + 영속 Outcome + Stop terminal 증거가 모두 맞는 순서만 완료로 저장. 하나라도 없으면 보류 또는 Conflict/rollback. 이전 완료 cursor와 Outcome 변조 검사, Run row 잠금으로 동시 호출 직렬화. Producer Inbox/Market Ack와 신규 Run-local cursor는 서로 독립적이며 0070은 기존 자동 Worker를 교체하거나 새 평가를 하지 않는다.
- **검증 및 미해결:** 독립 PostgreSQL 17에서 기존 Publisher receive/ack 후 receipt-only·pending Outcome에서 완료 0, 합성 *이미 저장된* Outcome에서만 완료 증가, 크래시/rollback, 중복·동시 호출 및 Outcome 해시 변조 차단을 시험한다. 이것은 실제 과거 전체 상태 재생/실서비스 프로덕션 운영 또는 실거래 검증이 아니다. `uncertain`은 UNKNOWN 기록이며 자동 거래 승인 근거로 활용하지 않는다. [Session76](../../.ai-context/phases/phase-03/2026-12-07-76.md).

## TS-03-70 — Session 75 CI 마이그레이션 재실행 및 Publisher Reference Ack 복구

- **GitHub Actions 실측:** `ELSAPHABA/Auto-Axe` main commit `019e3403f680c95b0df72a2abc34b57de0ecbb91`, workflow `Auto-Axe fixture checks` run #146 (run ID 47665996920), `contracts-backend`의 `uv run --project apps/backend --locked pytest apps/backend/tests`에서 **1 failed, 665 passed, 16 skipped**, 나머지 스캐너/프런트/Compose jobs 성공. 실패는 `test_scrape_scheduler_db.py::test_generic_scheduler_and_review_fences` → `psycopg.errors.DuplicateTable: publisher_commit_counter already exists`.
- **검증된 원인:** disposable `provision()`이 이미 HEAD(0068)까지 마이그레이션한 뒤, 기존 스케줄러 테스트가 DRAM mapping만 구버전으로 되돌리고 `ops.alembic_version=0064`를 설정하여 `command.upgrade(..., 'head')`로 0065~0068 DDL을 다시 실행. 0068은 원래 `CREATE TABLE`이 중복되면 실패하도록 돼 있고 실제 최신 스키마 충돌을 숨길 필요가 없다.
- **수정:** 테스트는 처음 설치된 HEAD revision을 저장하고 DRAM의 `0065_dram_usd_module` **실제 마이그레이션만** 실행한 뒤 `command.stamp(config,installed_head)`로 원래 HEAD 마커를 복원. 후속 마이그레이션 객체를 삭제하거나 0068 DDL에 `IF NOT EXISTS`를 남발하지 않음. 새로운 0069를 포함한 disposable PostgreSQL17 재검에서 같은 테스트 통과. 최초 Session75 종료 당시에는 수정 커밋의 Hosted CI가 미검증이었음.
- **사후 Hosted CI 검증(2026-12-07):** `a28a52c`가 `origin/main`에 반영된 상태를 확인하고 [GitHub Actions #147 / 47676146427](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47676146427)의 실제 Jobs 및 backend log 조회. **4개 Job 모두 success**, `contracts-backend` 전체 pytest **667 passed, 16 skipped, 30 warnings**; Executor pytest **3 passed**, 격리 Chromium Scraper pytest **291 passed**, NHPLUG smoke 및 Ruff/mypy/schema 포함 모든 backend 후속 단계 성공. 이전 GitHub #146 DuplicateTable 장애의 Hosted CI 회귀 해소 확인. 다만 과거 Windows 전체 suite의 단일 Group timeout 원인은 별도 확증 없음.
- **소비자 격리:** migration0069와 `workflow_publisher_delivery`는 별도의 참고용 Durable Inbox/Checkpoint와 Market Ack ledger를 생성. DRY_RUN COMMIT **전** Ack 금지; 이후 Ack 실패는 DRY_RUN의 영속 기록으로 재시도. 출처 결손·이전 Receipt 해시 오류·Checkpoint 격차·Market 원본 불일치는 rollback/Fail-Closed. Ack는 원본 참조 수신 증거이지 실제 평가/Stop 완료 신호가 아니며 소비자 서비스·실거래 자동 전환 권한도 아님. [Session75](../../.ai-context/phases/phase-03/2026-12-07-75.md)에 테스트·사고 이력과 잔여 사항 기록.
- **Windows 전체 회귀 추가 관측:** 첫 전수 PG17 실행은 `665 passed, 16 skipped, 2 failed (892.04s)`. CI에서 실패했던 DuplicateTable은 재현되지 않았다. 신규 실패 하나는 기존 Group 동시 replay의 market `transaction_timeout=10s` 초과(장시간 Windows 동시 테스트의 리소스/스케줄링 관련성은 아직 가설). 다른 하나는 Ingress Refresh 합성 실시간 원본의 Market DB/host clock 차이 및 기준시각보다 늦은 초기 `ingested_at` 때문에 Group pair가 `mixed_snapshot_incomplete`로 평가된 현상. 후자의 최초 합성 기준가격 수집시각과 현재 가격 사이를 명시 분리하고, 두 clock보다 미래가 되지 않게 고친 뒤 **단독 PG17 1 passed (101.15s)** 확인. 기존 Group 전체 PG17도 별도 단독 재실행에서 **1 passed/1 deselected (299.25s)**, 원래 실패 재현되지 않음. 전수 Windows 실행에서의 부하/스케줄링 원인은 확인되지 않았으므로 **Windows 전수 재실행의 일괄 통과**로 과장하지 않는다. 별개로 수정 커밋의 Hosted Linux CI 전체는 위 #147에서 실제 성공했다.

## TS-03-69 — 전역 시각 정렬의 대안: 시장 DB 참여 트랜잭션성 Publisher Journal

- 배경: Session73까지 `ops.outbox.created_at`, `envelope.committed_at`, UUID 및 per-series version은 서로 다른 producer 트랜잭션의 확정된 커밋 순서를 제공하지 않는다. PostgreSQL `nextval()`은 트랜잭션 롤백에 되돌아가지 않으며, 별도 시리즈의 `INSERT` 시점 번호만으로는 커밋 순서를 증명할 수 없다.
- 설계/조치: migration 0068, `ops.outbox AFTER INSERT` 트리거가 `market.observation.recorded` 원본만 처리한다. security-definer 함수는 이벤트 ID/source/version 필드를 NULL-safe `IS DISTINCT FROM`으로 비교하고 **시장 DB의 한 행** `market.publisher_commit_counter`를 UPDATE한 후 같은 트랜잭션의 `market.publisher_journal`에 ordinal·원본 ID·저장 당시 JSONB 텍스트 SHA-256을 삽입한다. 카운터 행 잠금은 커밋/롤백까지 유지돼 참여 트랜잭션의 발행 순번이 커밋 순서를 역전하지 못한다. DB reader는 별도 뷰만 읽고 batch ordinal/해시/원본 identity 검증을 한다.
- 최초 폐기 PG17 검증에서 테스트용 `UST_10Y`가 `yfinance` source storage gate에서 거부돼 소스별 기존 fixture 권한을 명시 설정했다. 다음 실행에서 빈 오브젝트 Outbox 삽입이 허용되는 결함을 발견했으며, 원인은 SQL의 NULL 비교가 UNKNOWN을 만들어 `IF`를 통과하는 점으로 확인됐다. `IS DISTINCT FROM`으로 수정해 **필수 필드 누락도 거부**하고 재검증했다. 저장/거래 권한은 전용 폐기 fixture에서만 사용함.
- 기존 회귀의 원본 결손 주입 테스트에서 관리자 권한으로 `ops.outbox`를 삭제한다. 새 Journal에 Outbox 외래키를 두면 삭제 자체가 거부돼 결손 전파 계약이 검증되지 않는다. Journal에는 기존 event ID만 독립적으로 보존하고, 읽기 전용 view JOIN의 누락/ordinal gap 및 counter head의 불일치를 검사하도록 변경했다. 삭제됐다고 Journal 이력을 함께 cascade하는 방법도 기각했다. 전용 PG17 테스트에 **마지막 Outbox 원본 삭제→tail gap 거부**를 추가했다.
- 잔여: Journal은 migration 전 원본을 소급 포함하지 않으며, 서로 다른 DB·외부 provider 자체의 발생순서나 동일 트랜잭션 내 단계별 시장 상태를 제공하지 않는다. **소비자 측 durable inbox/ack/checkpoint 및 DRY_RUN 트랜잭션 연결 미구현**. 이 기능만으로 Session68~73의 원본 gap/multi-head 차단을 풀면 안 된다. 다른 역할로의 DDL/권한 변경 및 실서비스 활성화·실거래를 실시하지 않았다. [Session74](../../.ai-context/phases/phase-03/2026-12-06-74.md) 참조.
- 최종 검증: 전용 PG17 Journal **1 passed (21.93s)**, 기존 복수 Group PG17 **1 passed (29.03s)**, 원본 Group/Clock PG17 **1 passed/1 deselected (300.00s)**, Ingress Anchor 원본 삭제 PG17 **1 passed (95.44s)**, Market Ingress checkpoint 원본 삭제 PG17 **1 passed/2 deselected (38.13s)**, 전체 비통합 **639 passed/43 deselected (24.92s)**, Ruff/포맷/mypy 171파일 통과. 각 시험의 deprecation 경고 2건 및 상세 명령은 Session74 기록 참조.

## TS-03-68 — Outbox 전역 커밋 순서 부재 및 재시작 Receipt 복구 증거

- 조사: `market.ops.outbox`는 `(origin_db,aggregate_type,aggregate_id,aggregate_version)` 유일 제약과 per-series 버전 정보를 제공한다. `market.workflow_observation_events`는 해당 원본에 대한 읽기 전용 뷰이며, `ops.consumer_inbox`/`ops.checkpoints`도 aggregate 단위 버전 증분을 검증한다. `created_at` 및 envelope `committed_at`은 커밋 전 트랜잭션 안에서 취득한 시각으로, 여러 독립 producer의 확정된 전역 사건 선후 순번이 아니다.
- 기각: Outbox created_at/UUID/원본 `source_event_at` 정렬을 global commit sequence처럼 쓰기, 외부 multi-series 이벤트가 누락됐는데 역사적 Group+Scalar snapshot을 임의 복원하기, 재시작 시 head를 현재값으로 조용히 리베이스하기, 기존 manual/Session68~71 Receipt를 Session72 producer 체인으로 간주하기.
- 조치: Session73 `--audit-multi-group-recovery --once`는 기존 `workflow.runs FOR UPDATE` 및 market REPEATABLE READ READ ONLY에서 활성 0063+ Session72 Run의 최대 256개 Receipt/Outcome를 **처음 enrollment seed부터** 일관성 감사한다. ordinal/시간/previous_hash/원본 중복, pinned Groups shared ref 및 baseline·정책·권한, 한 Receipt의 단일 +1 출처, 실제 scalar/group outbox hash, 소비한 Outcome와 종료 증거, 현재 head의 연속성·동시 변경을 검사한다. 감사 자체는 저장/소비/실거래를 하지 않는다.
- 검사 실패 시 기존 추론 실패를 우회하거나 자동 replay하지 않는다. 256개 초과·이벤트 중간 누락·다른 producer 혼합·실제 DB의 outbox 변조·Outcome/Receipt 해시 변경은 Fail-Closed. Run이 이미 `stopped`면 CLI는 감사 성공이라고 주장하지 않는다. 검증 명령 및 합성/폐기 PG17 결과는 [Session73](../../.ai-context/phases/phase-03/2026-12-06-73.md) 참조.
- 잔여: 관측하지 않은 전역 이벤트의 무손실 복원, 역사적 공급자 건강, cross-DB 원자 커밋, >256 영속 history의 streaming audit, 실데이터 provider transport/운영 고가용성 및 실주문은 구현·검증 대상이 아니다.
- 회귀 시험 중 발생: 기존 `test_workflow_group_sequence.py` 전체 PG17에서 Session71 독립 통합 시험과 함께 실행한 첫 시도는 기존 DRY_RUN 생성 API가 HTTP **503**을 반환해 실패(193.92s)했다. Session73 신규 감사 함수가 호출되는 위치가 아니며 실패 원인은 미확정이다. **동일 테스트를 단독 재실행**해 1 passed/1 deselected/2 warnings (289.22s) 확인; 코드/수용 assertion은 변경하지 않았다. 동시 DB 부하는 가능성일 뿐 확정 원인으로 기록하지 않으며 운영 병렬 환경의 안정성 검증으로 간주하지 않는다.

## TS-03-67 — 복수 Group에서 중복된 구성 가격 시리즈의 원본 동일성 및 Worker 경합

- 배경: 현재 지원되는 확정 정규장 가격 원본 매핑은 NVDA·QLD 두 시리즈뿐이다. Group이 여러 개라도 구성 시리즈가 겹칠 수 있다. 동일 NVDA price update를 Group마다 별개의 원본 event로 잘못 세거나 Group마다 다른 version으로 받아들이면 가짜 중간 Stop 또는 같은 이벤트의 중복 Receipt를 기록할 위험이 있다.
- 기각: Group 간 PriceRef가 서로 다른데도 source ID만 보고 합치기, 같은 source event를 Group 수만큼 중복 수신, 원본 commit timestamp로 서로 다른 소스에 가짜 전역 순서 부여, 기존 Session68~71 producer와 묵시 혼용, 미관측 구간을 임의 성공으로 소급.
- 수정: Session72 `--capture-next-multi-group-event`는 2~8 Group, 0개 이상 scalar에 대해 source ID 기준 유일 원본 <=32개를 전수 검사한다. 공유 price의 이전/current 모든 Group 참조가 동일해야 하며 한 원본만 +1 전진 가능하다. 원본 Group policy/baseline/permission/mapping과 event hash를 검증하고 0063 Receipt의 새 선택 marker로 독립 producer lane을 구분한다. Replay는 공유 Group 원본 일치성을 다시 점검한다. `workflow.runs FOR UPDATE` 선행 잠금 재사용, 2개 Worker 중 하나만 Receipt를 생성하고 나머지는 `idle`을 기대한다.
- 검증: 초기 pure fixture `source_event_at` 누락으로 2 failed/35 passed 이후 수정해 37 passed. 초기 PG17 마지막 실패는 기존 Session71 오류 문구 `skipped scalar` 기대와 신규 `skipped source event` 메시지 불일치(48.26s)이며, 조건을 완화하지 않고 기대문만 수정. 최종 pure **37 passed**, backend nonintegration **632 passed/42 deselected/2 warnings (26.78s)**, Session71+72 독립 PG17 **2 passed (76.81s)**, 최종 Session72 PG17 **1 passed (39.31s)**, 기존 Group PG17 **1 passed/1 deselected (331.78s)**, Ruff/mypy 170 소스/포맷/CLI/공백 검사 통과. 실제 외부 원본/운영 장기 Worker 경합 시험이 아님. [Session72 기록](../../.ai-context/phases/phase-03/2026-12-06-72.md).
- 잔여 위험: DRY_RUN 합성/폐기 PG17과 실제 원본 실시간 운영은 다르며, 서로 다른 이벤트의 글로벌 순서·영구 무손실·분산 원자 커밋·provider 활성화 및 실거래는 미검증.

## TS-03-66 — Group+Scalar 이벤트의 혼합 수신과 입증되지 않은 선후 순서

- 원인/재현: Session69 Scalar outbox, Session70 Group 구성 종목 price outbox는 각각 검증 가능하지만, 서로 다른 두 원본이 한 market snapshot 전에 모두 전진하면 실제 순서 및 두 사건 사이의 잠재적인 Stop을 재구성할 수 없다. 기존 분리 producer를 순차 호출해 성공으로 표시하는 방식은 안전하지 않다.
- 조사/기각: Session67 Receipt FIFO·immutable enrollment, Session69 scalar-vector, Session70 pinned price member 원본과 기존 Mixed 평가를 확인했다. 서로 다른 source timestamp를 공통 commit ordering으로 간주하거나, 두 개의 동시 최신값에서 과거 Group+Scalar 상태를 역추론하거나, 기존 producer lane을 묵시적으로 전환하는 방식을 기각했다.
- 조치: `--capture-next-mixed-event`는 scalar 1개 이상 + pinned Group 1개(전체 unique series <=32)에서 모든 source head를 같은 검증 snapshot으로 전수 검사하고 **정확히 한 source의 +1**만 받는다. 해당 source의 현재 원본 증거와 다른 scalar/group price의 불변성을 확인한 뒤 기존 0063 FIFO에 `mixed_event_witness` 및 Scalar 또는 Group 이벤트 origin 하나만 기록한다. producer lane 혼합, 동시에 둘 이상 전진, skipped/regressed version, source/Group 정책·기준가·권한의 변동은 Fail-Closed. 기존 Receipt JSON/hash 및 Stop-first terminal/suffix 불변.
- 검증/잔여: [Session71](../../.ai-context/phases/phase-03/2026-12-06-71.md) 로그에 각 시험 명령 및 최초 실패·교정 내역 기재. 운영 공급자 실제 글로벌 이벤트 순서, 원본 누락 소급 복구, 여러 Group 및 장기 경합은 여전히 미지원. DRY_RUN만 수행하며 거래 권한을 확대하지 않는다.
- 격리 PG17 첫 시도: 신규 Session71 검증 블록 이후 기존 Group anchor의 `all(link["ordinal"] != 1)` 확인에서 **실패(263.25s)**. 가설은 같은 긴 PG fixture 내 synthetic NVDA 최종 값(원래 Session70 104→Session71 테스트 종료 102)의 잔류로 후속 상태가 달라진 것. 원래 값을 새 유효 관측으로 다시 기록하도록 조정했으나 아직 재검 결과가 없으므로 해결된 것으로 간주하지 않는다.
- 후속 검증: Group fixture에 원래 값을 다시 기록한 재시도도 **같은 체크포인트 검증에서 실패(255.66s)**. 단순한 최종 가격 복구가 실제 해결책은 아님을 확인. 공유된 합성 시계·append-only market 원본의 시험 격리를 우선하여 Session71 테스트 블록을 기존 장시간 Group 테스트에서 제거하고, 새로운 `test_workflow_interrupt_mixed_db.py`가 별도 폐기 PG17 DB/원본/owner를 사용하게 했다. 테스트 전용 권한 설정 오류(정보용 가격 source에 trading 요청, 존재하지 않는 yahoo-treasury source permission)를 순서대로 고쳤으며 최종 **독립 PG17 1 passed/2 warnings (22.81s)** 및 **기존 Group PG17 1 passed/1 deselected/2 warnings (279.98s)**. 전체 비통합 **622 passed/41 deselected/2 warnings (19.59s)**, Ruff/mypy/format/CLI/Git 변경 검사 통과. 수용 조건이나 기존 anchor assertion은 완화하지 않음.

## TS-03-65 — Group 가격 구성 원본과 가상의 Group 이벤트 구분

- 문제: Group 자체의 독립 outbox/event는 없다. Group 원본은 가격 구성원의 현재/기준가 PriceRef와 정책·권한으로 합성된다. 다중 구성원이 동시에 전진한 한 스냅샷을 이벤트 여러 개로 쪼개면 실제로 관측되지 않은 중간 Group/Stop을 만들어내게 된다.
- 조사·기각: Group Frame/price.read_price, market.workflow_observation_events, 기존 Session67~69 Receipt 계약을 확인했다. 단순한 구성원 정렬·source timestamp 기반 순서 생성, 불확실한 과거 가격 재구성, baseline 변경을 최신값으로 덮어쓰기, scalar run과 Action run 교차 연결을 기각했다.
- 수정: 신규 `--capture-next-group-event`는 1개 pinned Group과 0개 scalar 참조로만 동작한다. 각 구성 가격의 series head와 outbox를 검증해 단일 +1 이벤트만 수신하고, current PriceRef와 outbox envelope SHA-256을 선택적 group_event_origin에 저장한다. 과거 Receipt replay에서도 원본 event와 관측 증거를 재검증한다. 구성원 동시 변경/결손/기준가·권한 변경은 전체 rollback. 기존 FIFO/Stop 우선 유지. [Session70](../../.ai-context/phases/phase-03/2026-12-06-70.md).
- 테스트 문제: 최초 pure fixture의 모형 enrollment 객체에서 model_dump가 없어 AttributeError 발생. 올바른 hash 계약을 제공하도록 test fixture를 수정했으며 신규·기존 pure 17 passed (최종 1.36s). 백엔드 비통합 612 passed/40 deselected/2 warnings (35.40s), 폐기 PostgreSQL17 Group/Mixed 1 passed/1 deselected/2 warnings (311.07s), Ruff/mypy 170 source files/CLI/포맷 및 git diff 검사 통과. 실제 운영 원본/거래 검증은 아님.
- 잔여: 복수 Group·Group+Scalar 동시 원본, 과거 놓친 중간 값, 공급자 간 전역 commit 순서, DB 간 atomic handoff, 실제 Group transport/운영 부하 검증 미완료.

## TS-03-64 — 다중 원본 관측의 전역 순서 부재와 중간 Stop 증거

- 현상: 두 개 이상의 scalar의 현재 series head가 동일 read-only snapshot에서 전진할 수 있다. 단순한 series_id 정렬 또는 event timestamp 정렬은 서로 다른 공급자 사이의 실제 순서와 중간 Stop 평가를 입증하지 못한다. Session68 단일 scalar 수신기를 무검증 다중 루프로 확장하면 Stop 우선 처리 보장이 훼손된다.
- 조사/기각한 대안: `workflow_interrupt_receipts.next_market_event`·`pending`, `workflow_mixed_sequence.enrolled_interrupt_snapshot`, Session67 FIFO 및 기존 Mixed graph admission 검토. 출처별 event timestamp 가정, 단일 snapshot의 복수 source 갱신을 가짜 순차 Receipt로 분해, condition-only ingress cursor를 Action Run에 결합, 미관측 중간 READY 복원 모두 기각.
- 수정: `next_market_vector`가 2~32 scalar source head를 모두 검사하며 **하나만 연속 +1**이면 outbox ID를 선택한다. `verify_market_vector`가 바뀌지 않은 다른 scalar reference 및 Group pair 원본/권한의 동일성과 변경 source의 현재 검증 원본을 검사. 새 `--capture-next-market-vector`는 수신만 하고 기존 0063 FIFO/Stop/lease·run lock 재사용; 변경 없음 `idle`; 동시에 둘 이상, 버전 결손, 원본/그룹 불일치, 이전 다른 lane는 Conflict→rollback. [Session69](../../.ai-context/phases/phase-03/2026-12-06-69.md).
- 검증: 신규/이전 pure 10 passed (0.97s, 추가 재검 10 passed), backend nonintegration 605 passed/40 deselected/2 warnings (42.26s), disposable PG17 Group/Mixed 1 passed/1 deselected/2 warnings (335.87s), Ruff/mypy 170 sources/CLI help 및 변경 whitespace 검사 통과. 실제 외부 공급자, 운영 DB, 실거래 검증은 미수행.
- 미해결: 실제 공급원에서 이미 지나간 이벤트의 발생 시각·품질·그룹 전체 중간 상태를 별도 신뢰 가능한 원본으로 재구성할 수 없다. 다중 source가 한 번에 전진한 경우 자동 재정렬 불가능; Group 이벤트·원자 cross-DB handoff·전역 ordering·운영 부하·전체 Action semantics는 다음 단계. 실행 명령, 실패 증거와 회귀 결과는 Session69 원장을 따른다.

## TS-03-63 — 독립 Interrupt 수신과 조건 전용 Market Ingress 실행의 분리

- 증상/계약: 기존 `workflow_market_ingress` run은 scalar condition-only graph만 지원하지만 Session67 Receipt FIFO는 immutable enrollment proof가 있는 Action Mixed Run 전용. 두 run의 cursor/ref를 교차 사용하면 권한/시간/원본 의미가 바뀐다.
- 조사: `workflow_market_ingress.dependencies()`, `workflow_mixed_sequence.replay()`의 lane conflict, `workflow_interrupt_receipts.append()/resolve()` 검토. 조건 전용 ingress 원장을 Action Run에 복제하거나 과거 outbox 버전에 현재 latest quote를 대입하는 접근은 기각.
- 조치: 현재 head가 seed/직전 event-origin 기준 정확히 다음 버전일 때만 실제 outbox event ID와 ready ScalarRef를 확인해 기존 0063 FIFO에 opt-in 수신. 누락된 중간 버전, 미준비 seed, 혼합 수신 경로는 fail-closed. Legacy Receipt JSON/hash 및 기존 Stop 소비 원장 불변. [Session68](../../.ai-context/phases/phase-03/2026-12-06-68.md).
- 오류/재검증: 최초 Ruff E501/format 교정 및 mypy CLI `fetchone()` nullable 2건을 명시 assertion으로 수정. 최종 Ruff/mypy 170 source files 성공, 신규 pure 3 passed, 전체 backend 비통합 598 passed/40 deselected/2 warnings, 폐기 PG17 Group/Mixed 1 passed/1 deselected/2 warnings (364.42s). 실제 outbox/event reference의 Stop 및 미소비 suffix 확인. 운영 수용 성공으로 간주하지 않음.
- 남은 위험: 하나의 시장 스칼라가 연속 업데이트되면 head snapshot에서 중간 사건을 재생할 수 없어 수신 차단. 현재 시점 관측과 공급자 사건 시간 구분. 다중 source/Group/Action 일반화, 운영 병렬 부하, 실제 provider 수용 시험은 별도 진행. 테스트 결과는 Session68 기록을 참조.

## TS-03-62 — 독립 Interrupt 영속 수신 FIFO 및 최초 Stop 경계

- 0063 append-only receipt/outcome, --capture-interrupt captures verified original references without evaluation/dispatch; all enrolled evaluation lanes drain pending receipts in observed order before current capture. First proven TRUE terminates and leaves suffix unconsumed. Receipt and terminal hashes, path origin binding, same-time conflicts, gap/capacity guards; no historical health inference for unseen events.
- Initial Ruff E501/import order corrected. Initial PG17 2 passed (223.91s), final expanded PG17 2 passed (196.59s), nonintegration 527 passed (18.15s), static pass. Actual transient stateless/stateful Stop, corrupted earlier receipt rollback, consumed older origin tamper, later suffix unconsumed, retry/capacity and runtime UPDATE denial. [Session67](../../.ai-context/phases/phase-03/2026-11-30-67.md).

## TS-03-61 — 별도 Interrupt 관측과 수집 DB 연결 장애 격리

- 명시적인 enrolled observer --interrupt-only는 동일 run lock 및 immutable enrollment proof, 독립 원장/Stop audit 사용. 일반 Clock readiness 및 평가/새 Refresh/Action 생성 없음. 실제 Stop은 기존 pending 작업 취소. observed는 poll 완료이며 경로 전체 ready를 의미하지 않음.
- 일반 event worker의 market dispatch writer를 독립 평가 이후 ordinary savepoint 내부 lazy context로 이동. 연결 실패에도 검증된 독립 관측 보존, terminal TRUE는 writer 연결 없이 종료. 기존 intentional waiting/직접 replay 호환 유지. 실제 PG17 missing DB connection, retry dedupe, corrupt sibling/ordinary suffix 및 writer 불가 상황의 terminal, standalone observation 검증: 2 passed (245.61s), static pass. [Session66](../../.ai-context/phases/phase-03/2026-11-30-66.md).
- 전체 비통합 회귀 527 passed, 21 deselected, 2 dependency warnings (19.78s), exit0. Ruff check/format, mypy, schema, CLI help, git diff check passed.

## TS-03-60 — 일반 평가 실패 후 검증된 독립 관측 보존

- Managed enrolled lane retains verified independent journal when ordinary replay savepoint rolls back and dispatch writer rolls back; outer mode transaction must still be INTRANS, original error surfaced after commit, no success poll evidence. Direct replay and failed independent lane unchanged. No new schema or inference of unobserved events.
- Actual PG17 ordinary suffix corruption and injected SQL division-by-zero after normal frame/refresh/action and dispatch job writes; independent frames retained, ordinary partial writes rolled back, same-original retry no duplicate. PG17 2 passed (217.17s); nonintegration 527 passed (31.77s), static pass. Initial Ruff import order/E501 corrected. [Session65](../../.ai-context/phases/phase-03/2026-11-30-65.md).

## TS-03-59 — 일반 Mixed 원장/Clock 장애보다 독립 Stop 우선

- New enrolled action worker derives current independent Stop capture from exact enrollment seed/authority/calendar before normal ledger replay and Clock freshness; terminal cancels pending work under run lock without ordinary evaluation. Nonterminal still subject to normal gates; ClockPollPending retains independent observation. No arbitrary historical readiness or global event order inference.
- PG17 regression 2 passed (237.21s), 2 dependency warnings. Actual corrupt ordinary suffix + corrupt sibling Stop history + stale clock, healthy terminal path wins; no first normal clock scenario records low then terminates on next observed TRUE. Initial patch context mismatch, Ruff import order/SQL length fixed. [Session64](../../.ai-context/phases/phase-03/2026-11-30-64.md).
- Final nonintegration 527 passed, 21 deselected, 2 warnings (22.90s), exit0. Ruff check/format, mypy, contract schema and git diff check passed.

## TS-03-58 — Mixed 관측 스냅샷의 admitted Job 출처 분류

- Condition-only Mixed witness replay and fresh tail: exact contiguous scalar target reference, admitted collection proof, complete optional origin tuple. Independent target advances included in selector, responses/legacy/cadence excluded; full tuple recomputed on historical/anchor audit, partial marker/selection missing rejected. Existing group pair/TTL/continuity gates unchanged.
- 초기 patch path 및 Ruff E501 수정. 최초 expanded PG17 (68.86s) 최초 관리형 Clock 이후 ready low frame 미확보로 generation 미생성; 실제 low frame 추가 후 1 passed (82.98s). Nonintegration 526 passed (22.46s), static pass. Actual group and scalar originals/job/DB clocks; synthetic session bounds only in fixture. [Session63](../../.ai-context/phases/phase-03/2026-11-30-63.md).
- 최종 Group/Mixed + Ingress PG17 회귀 3 passed (309.73s), 2 dependency warnings, exit0.

## TS-03-57 — Refresh 대상 시리즈의 실제 Job 응답과 독립 원본 구분

- 0062 market read-only admission 권한 및 immutable pending scalar receipt origin marker. Exact generation/admission/job/proof/original pins; actual response excluded, independent postcreation ready receipt selectable for next generation, fresh followup once. Historical/anchor audit verifies exact admission timestamp and evidence. Legacy/cadence/unwitnessed fallback unchanged.
- 초기 Ruff import order 수정. 최초 PG17 (93.96s) 신규 test hard-coded parent ordinal 2 대신 실제 baseline receipt 순차 재생으로 parent 4 확인; ledger 기반 ordinal assertion으로 수정. Expanded PG17 1 passed (113.79s), nonintegration 525 passed (32.93s), static pass. Actual worker/DB clocks; disposable synthetic session calendar only. [Session62](../../.ai-context/phases/phase-03/2026-11-30-62.md).
- 최종 PG17 대상 묶음 8 passed, 2 warnings (608.01s), exit0; Session61 중단 Group/Mixed 회귀 포함 재검증 완료.

## TS-03-56 — 수집 Job 원본 출처 및 읽기 snapshot 가시성

- 0061 market-only append-only original-set manifest; generic run_one source lock, successful lease fence, version interval and exact outbox/observation pins, job result digest. Duplicate/empty output 구분 및 failure atomic rollback. Refresh writer가 성공을 보더라도 evaluation read snapshot에 신규 proof 미가시이면 대기. 과거 health/commit order 추정 금지, selector 재생 연결은 미완료.
- 초기 Ruff import 및 Jsonb 수정, reader-only current_series_version 대신 기존 source lock 아래 내부 head read. 최초 PG17 runtime observation-view SELECT 부족으로 실패(14.60s); 기존 원본 조회 권한과 동등한 제한 view SELECT만 부여. Phase1 PG17 재시험 1 passed (27.84s), static pass. [Session61](../../.ai-context/phases/phase-03/2026-11-30-61.md).
- Phase3 대상 회귀는 두 pass marker 뒤 연결 단절로 최종 상태 회수 불가; 재연결 후 Docker Linux engine pipe 미존재 및 pytest process 없음 확인. 전체 통과로 간주하지 않음. 비통합 회귀 524 passed, 21 deselected, 2 warnings (65.11s), exit 0.

## TS-03-55 — 최초 Interrupt 등록 증거의 체크포인트 외부 검증

- 0060 append-only enrollment proof 및 신규 worker required flag. Seed/policy/authority/최초 path frame+result hash를 동일 enrollment transaction으로 결합; 최초 terminal audit도 연결. 이후 bounded restore에서도 최초 원본 검증, 누락/변조 차단, legacy 등록 소급 복원 없음.
- 초기 mypy indirect readiness import 오류 수정. Focused 23 passed (8.31s), PG17 2 passed (245.51s), static pass. Runtime UPDATE 거부, 오래된 원본 변조 및 terminal enrollment 검증. [Session60](../../.ai-context/phases/phase-03/2026-11-30-60.md) 상세 한계 및 결과.
- 비통합 524 passed (22.71s). HTTPS push 인증 재실패(exit128), Session58–60 로컬 커밋 보존. 인증 복구 필요.

## TS-03-54 — Worker 등록부터 최초 독립 Interrupt 감시

- 신규 managed action enrollment에서 검증된 seed/동일 market snapshot으로 independent Stop 최초 평가. Worker 등록 FK를 먼저 저장하되 동일 transaction 내에서 journal/terminal audit/stop 처리. 실패하면 등록과 원장 함께 rollback, 최초 TRUE는 active return 없이 stopped, 반복 등록은 기준점을 갱신하지 않음.
- 초기 mypy GroupPolicy 타입 경로 수정, 최초 PG17 FK 위반을 transaction 내 등록 순서 수정으로 해결. 최종 PG17 2 passed (187.39s), static pass. [Session59](../../.ai-context/phases/phase-03/2026-11-30-59.md) 상세 시험 및 한계.
- 비통합 523 passed (18.38s). HTTPS push 인증 재실패(exit128), Session58/59 로컬 커밋 보존. 인증 복구 필요.

## TS-03-53 — Stateless Level Interrupt 감시 공백

- Level/복합 Stop도 중간 TRUE를 놓치고 최신 FALSE가 될 수 있어 managed mixed action worker의 nonterminal stateless path를 기존 독립 참조 원장에 포함. Missing version/continuity gap 이후 sticky UNKNOWN 및 pending/new action 차단, 현재 직접 검증된 stateless TRUE의 terminal fast path 우선 유지. 초기 관측 이전 원본을 소급 복원하지 않음.
- Focused 22 passed (4.97s), 실제 PG17 2 passed (230.45s), static pass. 기존 원장 해시/DB/API 유지. [Session58](../../.ai-context/phases/phase-03/2026-11-30-58.md) 세부 검증 및 한계.
- 원격 반영: HTTPS Git Credential Manager 정체, noninteractive retry exit128 (unable to get password), gh 미로그인 확인. 검증된 로컬 커밋 보존, 인증 복구 후 non-force push 필요. 제품 코드/안전 정책 변경 없음.

## TS-03-52 — 독립 Interrupt 경로별 원장 검증 오류 격리

- 기존 stateful Stop의 선행 path 원장 오류가 후속 정상 Stop을 가리는 문제: nested mode savepoint로 path-local proof 오류 rollback, 후속 TRUE 우선, 실패 path UNKNOWN/interrupt_path_unverified 기록. TRUE 미증명 시 전체 poll rollback 및 원래 오류 전파. Unexpected/global/DB 오류는 전체 fail-closed 유지.
- 초기 Ruff E501 SQL literal 분리, 신규 pure fixture groups 누락 수정. Focused 21 passed, 실제 PG17 2 passed (261.37s), 실제 선행 path frame hash 변조 및 후속 Stop/cancel 검증. 상세 [Session57](../../.ai-context/phases/phase-03/2026-11-30-57.md).

## TS-03-51 — 독립 Interrupt 감시 공백 이후 FALSE 복구 방지

- 새 stateful Stop frame의 coverage는 실제 감지된 missing version/active-session unknown/continuity gap에서 uncertain으로 전환되고 이후 run 내 유지. 실제 TRUE만 terminal Stop; non-TRUE는 UNKNOWN, pending/new action 차단. Anchor predecessor/결과 검증, 기존 reference-only journal 및 legacy hash 유지. stop_uncertain reason을 일반 gap/deadline보다 우선.
- 초기 Ruff I001 수정. 첫 PG17에서 거부는 동작했지만 input_discontinuity가 stop_uncertain reason을 덮어써 수정. 두 번째 PG17에서 기존 mixed refresh의 dispatch COMMIT Windows 10053 연결 종료 (원인 미확정, timeout/권한 변경 없음). 최종 PG17 2 passed (329.40s). [Session56](../../.ai-context/phases/phase-03/2026-11-30-56.md) 검증/한계 및 다음 단계.

## TS-03-50 — Mixed 달성 원본 증거 및 체크포인트 이전 판정

- 누적 hit key만으로는 각 달성의 원본을 특정할 수 없어 origin frame에 path/domain/key/input refs/target union을 결합. Original non-target advance, 실제 replay 판정 및 selector, historical dedupe, span 합집합/index 검증. Anchor 직후에는 직전 bounded segment 재생으로 invocation trace 복원; 신규 수치 저장 없음. Legacy frame은 기존 감사 유지.
- 초기 Ruff E501 SQL literal, mypy set/list local shadowing, Ruff F823 테스트 local import shadowing 수정. 검증 및 잔여 제한은 [Session55](../../.ai-context/phases/phase-03/2026-11-30-55.md).

## TS-03-49 — Mixed Refresh 대기 snapshot witness 및 감사 조인

- 0059 별도 append-only 원장에 실제 관측한 원본 참조만 저장, distinct vector dedupe, 32개 + 33번째 overflow fence. 조건 전용 pending Refresh에서 원본별 재생 후 fresh followup 1회 및 independent non-target hit 병합. Clock witness는 평가/달성 아님. UNKNOWN/gap/expiry/time/authority 불연속 시 보수적 차단.
- 초기 PG17에서 merge/next generation 성공 후 과거 GET 503: 중복 run_id 열의 USING 조인을 explicit ON으로 변경. mypy local 변수 shadowing과 긴 SQL literal 수정. 최종 PG17 2 passed (216.61s), 자세한 결과 [Session54](../../.ai-context/phases/phase-03/2026-11-30-54.md). Action/Interrupt 미관측 원본 재생 및 전체 운영 수용 미완료.

## TS-03-48 — Refresh 대상 시리즈의 생성 전 수신 증거

- 최초 달성 frame 이후 실제 generation 생성 이전 수신 완료된 target receipt는 생성 후 응답과 구분. Frame-bound version/hash/received_at witness 및 per-target 연속성/생성 경계/원본 ready 검증. 해당 원본 advance만 독립 달성 후보, 이후 동일 target 응답은 보수적 제외. Receipt time 변조 시 감사 거부. 기존 one-followup/deadline/dedupe 유지.
- 초기 시험 Ruff E501 긴 SQL literal 분리로 해결. 병렬 비통합 재시험 4분 이상 정체, 해당 pytest process만 종료 후 순차 재시험 515 passed (24.65s), PG17 5 passed (192.36s). 정체 원인 미확정, 제품 정책 변경 없음. 상세 검증 및 postcreation job/event 인과관계 미지원 한계는 [Session53](../../.ai-context/phases/phase-03/2026-11-30-53.md).

## TS-03-47 — 최초 Refresh 달성 경계 및 검증 backlog Clock 처리

- 개별 ready receipt가 first hit 전후에 쌓이면 실제 최초 달성 frame까지만 저장하고 atomically generation/index 생성; 뒤 원본은 pending barrier에 남김. No-hit prefix는 전체 replay. First-hit frame evidence 및 index audit, DB creation time distinct from historical evaluation time.
- Clock CLI에는 dispatch refresh_scope가 없으므로 stored enrollment로 분기. Ready original이 전부 유효하고 완전히 수신된 backlog에서만 idle (새 hit/memory/cursor 없음); stale, unreceived, unknown, tied/regressed receipt, due/session/deadline/worker gap은 기존 conservative path. [Session52](../../.ai-context/phases/phase-03/2026-11-30-52.md) 검증 및 잔여 한계.

## TS-03-46 — pending Refresh 원본 재생 및 다음 세대 증거

- 개별 ready 원본이 pending Refresh 중 여러 버전 쌓이면 실제 refresh ready 이후에만 원본별 조건 재생, fresh followup 1회, non-target 달성의 원본 해시/ordinal·키·대상 결합, next-generation 및 hit index 검증. 장벽/TTL/시간·권한/기한 불확실 시 기존 UNKNOWN/rejection 유지, 원자적 savepoint.
- 첫 PG17 확장 시험에서 테스트 인증 SCOPES JSON 문자열을 poll SCOPES mapping으로 착각해 TypeError 발생; 별도 POLL_SCOPES alias로 수정. 긴 SQL literal Ruff E501 수정. 상세 회귀 결과 및 한계는 [Session51](../../.ai-context/phases/phase-03/2026-11-30-51.md).

## TS-03-45 — durable ready receipt 순차 재생 및 outbox 시각

- 개별 ready witness를 보존한 scalar condition-only Ingress backlog만 receipt_time 순서로 복원. 동일 시각/미확인/역행/TTL/Clock 경계는 기존 conservative gap 유지. 원본 hash·시각·순서 검증과 batch/anchor 원자성, 변경된 receipt time 감사 차단.
- PG17 간헐 drain 차단은 진단 실행 중 재현되지 않았으나, 생산자 host clock +5s 조건에서 기존 코드의 미래 committed_at 차단 재현. emitting DB clock 사용으로 수정, 미래 시각 guard는 유지. Root cwd mypy와 backend 설정 적용 mypy 구분. 상세 초기 실패·재시험·미완료 범위는 [Session50](../../.ai-context/phases/phase-03/2026-11-30-50.md).

## TS-03-44 — 독립 group speed Interrupt 선행 원본 및 dedupe

- GROUP_RETURN_SPEED는 level도 선행 원본 필요. 같은 독립 원장의 preceding group pair와 실제 source timestamp로 기존 resolver 재사용, TTL/baseline/gap/session 및 duplicate/forged prior 차단. Current vector가 동일해도 이전 pair TTL 만료 시 UNKNOWN fence, ref-only checkpoint. DB/API/hash 계약 변경 없음.
- PG17 초기 시험 ordinary Clock status 기대 오류(독립 원장 진행 중 main idle 가능), 두 번째 terminal refs 8 기대 vs 6 unique IDs(공통 기준가 2개 dedupe). Status 허용 및 원본 ID 집합의 정확한 일치 검증으로 수정. Pure 16 passed, nonintegration 513 passed, 최종 PG17 2 passed (184.31s), static pass. [Session49](../../.ai-context/phases/phase-03/2026-11-30-49.md).

## TS-03-43 — 독립 temporal Interrupt의 Clock/원본 동일성

- 동일 관측 반복으로 latch hit/Wait TRUE를 만들지 않는다. 0057/0058 clock reason에 동일한 original refs를 freshness/continuity proof로 기록하고 기존 mixed Clock으로 기한/만료만 전이. Premature/changed vector/duplicate temporal ready replay 거부. Fresh event가 latch expiry/timeout 이후 도착하면 continuous wait memory를 선행 무효화. Clock non-FALSE는 normal action gate 차단, 실제 새 원본으로 Stop 평가. Legacy ready/unknown hash/schema/authority unchanged. Pure 15 passed, nonintegration 512 passed, 최종 PG17 2 passed (183.96s), static pass. [Session 48](../../.ai-context/phases/phase-03/2026-11-30-48.md). Group speed 및 full acceptance 미완료.

## TS-03-42 — stateful Group/Mixed Interrupt의 original pair/checkpoint 확장

- 기존 0057/0058에 optional group refs만 추가하고 empty key 생략, scalar hash/DB schema 보존. Pinned group/member/relative 원본 resolution 및 source version/baseline/TTL gap, group-aware reference checkpoint. 기존 Stop lock/cancel/authority 및 speed/latch/timer 제한 유지.
- 초기 policies binding 위치 오류, Ruff E501, Frame.groups 필드가 module alias를 가린 AttributeError, test closure B023을 binding/format/명시 GroupFrame import/default arg로 수정. 두 PG17 실행의 뒤쪽 group duplicate assertion 실패(200 vs 409)는 독립 Stop 시나리오가 실제 새 NVDA/QLD 원본을 추가한 결과. 기존 duplicate/health gap/unchanged pair recovery 검증을 가격 advance 전으로 재배치, 기대값 및 안전 계약 유지. Pure 11 passed, nonintegration 508 passed, 최종 PG17 2 passed (207.17s), static pass. [Session 47](../../.ai-context/phases/phase-03/2026-11-30-47.md).

## TS-03-41 — independent scalar Interrupt checkpoint 및 cold replay

- 0057의 64-frame bounded full replay를 0058 reference-only anchor(32 interval, 65536 cap)로 확장. 기존 row/hash 보존, old prefix atomic backfill. prior/segment/reference/hash 및 최신 구간 독립 재평가, numeric state 미저장. 상한/누락/훼손/권한 오류 fail closed. 최대 용량 실운영 부하 및 stateful group/latch/timer 미완료.
- 초기 Ruff E501/mypy fetchone optional은 format 및 non-None assertion으로 수정. 새 production cadence test 최초 canonical_sha256 import 누락, 이후 terminal-active 검증에서 이미 사용한 Ledger 재사용으로 pool mismatch; fresh Ledger로 재현하도록 수정, 제품 검증 조건 완화 없음. 최종 backend nonintegration 505 passed, 21 deselected, PG17 group/mixed 2 passed (231.35s), populated upgrade 1 passed (26.36s), static pass. [Session 46](../../.ai-context/phases/phase-03/2026-11-30-46.md).

## TS-03-40 — 상태형 스칼라 Interrupt 독립 원장

- 기존 mixed history는 refresh 대기 중 진행이 멈출 수 있으므로 상태형 Stop의 previous value/extreme을 단순 fresh RunState 또는 일반 history로 대체하지 않는다. 0057 DRY_RUN 전용 append-only per-stop reference journal; 독립 subtree original refs/hash 및 현재 authority 검증, 동일 vector dedupe, gap/TTL/session reset, numeric memory는 RAM replay에만 존재. TRUE terminal frame/result hash를 Stop evidence에 연결하고 기존 run lock/atomic cancel 유지. 64 frame 상한 이후 새 frame Conflict (checkpoint 필요), stateful group/latch/timer 미지원.
- 첫 통합 실행 1 passed / 1 failed (122.35s): 신규 Interrupt history 테스트의 지역 변수 `recorded`가 기존 group history list를 덮어써 후속 `recorded[4]`에서 IndexError. `interrupt_recorded`로 분리, 제품 안전 계약 완화 없음. 추가 Ruff I001 import 순서 오류는 ruff check --fix로 수정. Pure 7 passed, nonintegration 504 passed/21 deselected, mypy 164 files, Ruff 295 files 및 schema check pass. Populated legacy upgrade 1 passed (20.32s). 최종 group/mixed PG17 2 passed (162.27s), exit0.
- 전체 운영 완료가 아닌 bounded 구현 단면. 체크포인트·장기 replay 및 stateful group/timer/activation 등 후속 작업 필요. 실제 provider/실거래/운영 배포 없음. [Session 45](../../.ai-context/phases/phase-03/2026-11-30-45.md).

## TS-03-39 — 독립 Interrupt의 pinned child/group 확장

- 기존에는 committed Stop의 root ancestor만 허용하고 child 호출 자체를 거부했다. 단순히 child 노드 타입만 허용하면 하위 원본 series/group 누락 또는 branch/stateful 조건의 임시 재평가가 발생할 수 있다. 기존 dependency validator로 hash/identity/cycle/size/depth/no-side-effect 검증 후 실제 참조된 모든 child definition에 stateless level/logic/fork/result/call 및 independent edge 제한을 적용. 실제 subtree 입력 및 definition만 evaluator에 전달. 누락은 UNKNOWN, TRUE는 기존 원자적 Stop/cancel 경로. 기존 권한/스냅샷/정규장/위험/실거래 차단 유지.
- 초기 mypy `NodeBase has no attribute node_type [attr-defined]`: NodeBase는 node_type discriminant를 직접 정의하지 않음. 기존 discriminated `Node` union으로 수정하여 163 source files mypy 통과, Ruff 293 files 및 schema check 통과. Pure 3 passed, backend nonintegration 500 passed/21 deselected, actual PG17 group/mixed 2 passed (164.71s), exit0. 기존 deprecation warnings만 관찰.
- 검증: repeated nested group child TRUE/FALSE/UNKNOWN 및 unrelated action scalar 누락, 잘못된 child pin/상태형 source 거부, PG17 scalar+group child Stop during pending refresh, stop audit/immutable proof hash 및 canceled action. 상태형 Interrupt의 durable state/history 및 clock continuity는 별도 구현 필요. [Session 44](../../.ai-context/phases/phase-03/2026-11-30-44.md).

## TS-03-38 — Ingress 과거 원본 경로 감사와 정규장 시각

- 증상: 새 explicit ingress history GET의 PG17 통합 시험에서 HTTP 200 및 root projection/hash 일치 후 child invocation set 기대 {(),left,right} vs 실제 {()}; 초기 2 pass/1 fail, 27.29s. 실제 host 시각은 XNYS 정규장 밖. `workflow_core.evaluate`의 session gate가 `outside_regular_session` UNEVALUATED로 반환하여 하위 호출이 실행되지 않음이 확인되었다. 미평가 child를 임의 생성하거나 calendar/권한을 완화하지 않는다.
- 기존 wall-clock test는 해당 실제 reason에 맞춰 root-only 또는 실제 두 child 경로를 검증. 별도의 기존 fixed regular-session PG17 refresh test에서 독립 parent/child graph와 두 동일 child 참조를 생성하여 실제 평가·원본 재생·redaction을 검증한다. 시간 조작은 기존 disposable fixture helper의 current series_version만 사용. checkpoint 1/4/5, Stop 후 감사, rejected generation 및 원본 outbox 훼손 시 409/GET nonmutation도 검증. 수정 후 4 pass(94.66s), 최종 edge 미평가 표시 보강 후 4 pass(68.62s), 2 dependency warnings, exit0.
- API는 현재 grant/market source authority 및 bounded original replay를 공용화하고 실패 시 run 상태를 변경하지 않는다. Clock/rejected refresh의 edge는 실제 market traversal이 없으므로 unevaluated, child trace 없음. UI는 frame/approval/time/epoch 및 root node binding 검증 후 명시 원본 조회를 표시한다. 제품 DB schema/hash/거래 권한 변경 없음.
- 초기 Windows rg glob 경로 오류 OS error 123은 directory+glob filter로 수정. Playwright fixture 테스트의 연결되지 않은 localhost:8000 proxy warning은 fixture UI의 offline 경로이며 실제 운영 API 검증으로 간주하지 않는다. [Session 43](../../.ai-context/phases/phase-03/2026-11-30-43.md).

## TS-03-37 — 복합 달성·다음 세대·호출별 경로

- 합성 복합 TRUE만으로는 refresh하지 않는다. 동일 epoch의 이전 결과와 활성 upstream 원본 advance가 필요하다. Mixed/ingress 성공 후속 평가에서 요청 대상 응답은 독립 신규 근거에서 제외하며 다른 새 원본 달성만 다음 generation에 반영한다. 모든 중간 관측의 무손실 재생은 보장하지 않는다.
- 최초 mixed PG 시험에서 fixture helper가 UST3M의 과거 outbox timestamp까지 수정해 원본 참조 무결성 검사 실패. UPDATE를 현재 series_version으로 제한해 원본 보존, 재검증 성공. 0056 empty target은 명시 action enrollment의 관련 TRUE action만 허용하고 수집 Job 없이 후속 snapshot과 Risk Gate를 통과한다. 실제 equity 거래 권한은 그대로 차단.
- 경로 감사 추가 중 Ruff E501, mypy 변수명 충돌/누락 Field, TS strict index/port union 오류 수정. 원본 replay 결과를 호출별 분리하고 value 제거; 프런트엔드 검증과 고정 정의 비교 후 표시. [Session 41](../../.ai-context/phases/phase-03/2026-11-30-41.md).

## TS-03-36 — Group refresh 감사 및 공통 모니터

- 0055 명시 refresh_audit 등록에만 group generation/hit/outcome을 저장. 단일 고정 그룹의 전체 가격 참조를 고정하고 미승인 transport는 성공 처리 없이 UNKNOWN 후속 Frame. Clock/Stop/reset/권한 차단 및 replay 검증. Market 수집 요청 0개. Ingress/group/mixed 공통 latest generation metadata는 과거 원장 표시이며 현재 공급원 권한·실행 허가 아님.
- Ruff E501 수정. 최초 PG17 신규 시험 통과. 이후 개발 머신 tunnel 끊김으로 실행 세션 결과 유실, worktree 확인 후 Docker Desktop 재기동(29.9.3), TEMP 로그에 최종 결과 저장하며 재검증. 확인되지 않은 이전 실행의 결과는 성공으로 기록하지 않음. [Session 40](../../.ai-context/phases/phase-03/2026-11-30-40.md).

## TS-03-35 — Ingress Refresh barrier 및 참조 재생

- 0054 explicit scope opt-in, ingress receipt는 계속 수신하되 pending refresh 중 일반 event 평가 보류. 수집 완료 후 원본 version range와 hash를 보존한 한 번의 후속 평가; cadence 재사용은 zero-advance 허용. 만료/실패/coalesced gap/clock interruption은 UNKNOWN 및 memory clear. Stop/reset/권한 또는 원장 차단 시 세대 취소. Legacy hash 및 no-transport 유지.
- Initial E501 및 test ingest() 반환 revision과 series version 혼동을 수정. PG17 actual DB job/receipt/advance/zero-advance/deadline/Stop/anchor audit 통과. 완료 Job/시각은 disposable admin SQL로 제어. 실제 transport/실거래 없음. [Session 39](../../.ai-context/phases/phase-03/2026-11-30-39.md).

## TS-03-34 — 확정 혼합 DRY_RUN Intent 및 Interrupt

- 0053 mixed action enrollment은 명시적 --dry-run-intents 및 scope 필요. Root action은 조건 projection으로 평가하되 별도 activation/rearm/outcome 원장 사용. 성공한 refresh 이후 현재 권한/price mapping/TTL/수량·누적 한도/Stop gate를 모두 확인. 실제 group regular price trading 권한은 hard deny 유지: source_trading_denied 정상 차단이며 실거래 권한 변경 금지.
- 독립 stateless Stop path는 refresh 중 Clock에서도 평가, TRUE는 원본 참조 감사와 run stop/pending 취소. State/child Stop은 미지원. Initial Ruff E501, TS2739 신규 테스트 metadata 누락 수정. Historical GET/UI는 execution_allowed=false/activation/decision만 표시. 실제 DB 거절 및 rollback-only hypothetical positive 테스트를 구분한다. [Session 38](../../.ai-context/phases/phase-03/2026-11-30-38.md).

## TS-03-33 — 혼합 Worker 즉시 갱신 장벽

- 0052 이후 mixed enrollment에 명시 refresh_scope를 고정. 신규 유효 source achievement의 active paths 및 원본 refs로 per-hit key/generation을 기록. Pending 중 normal evaluation 보류, 기존 Market queue의 permission/cadence/single-flight receipt로 중복 dispatch 방지. 완료 후 one followup, failure/deadline/unsupported/clock discontinuity는 UNKNOWN, Stop/reset 취소.
- 초기 E501 및 clock.transition에 잘못 전달한 invocation_trace를 수정. 실제 PG17 DB admission/receipt/one followup/Stop 및 기존 회귀 검증. Job 완료는 폐기용 SQL로 제어했고 실제 provider 호출 없음. Group price transport 미승인, standalone group/ingress generation 및 action activation 미완료. [Session 37](../../.ai-context/phases/phase-03/2026-11-30-37.md).

## TS-03-32 — 스칼라 활성 경로 갱신 대상

- 기존 scalar capture sequence의 auto_refresh는 실제 평가의 활성 downstream/prerequisite 경로만 선택. 연결되지 않은 series, SKIPPED/UNEVALUATED/비선택 branch 및 ordered switch 미검사 case 제외. Child 호출별 trace는 RAM에서만 사용하고 기존 result hash는 유지한다.
- 기존 permission/scope/cadence/single-flight/deadline/Stop/one-followup 보존. 전체 snapshot quality gate는 그대로이며 mixed/group/ingress 자동 generation 및 committed Intent는 아직 미지원. [Session 36](../../.ai-context/phases/phase-03/2026-11-30-36.md).

## TS-03-31 — 확정 그룹 변화속도

- GROUP_RETURN_SPEED는 확정된 두 price-pair snapshot의 평균 수익률 변화량 / 실제 경과 분. 이전 pair refs의 원본/권한/시각/정규장 및 동일 기준가/연속 version을 검증한다. 첫 frame/gap/clock/정정/TTL 만료 시 UNKNOWN. 동일 그룹 관측을 혼합 scalar 변경으로 재평가해도 새 시간을 만들지 않는다.
- optional speed_prior 및 checkpoint refs로 결정론적 복원, 기존 frame hash 유지. 테스트 혼합 snapshot clock 및 run별 anchor count 보완. fresh preview/실제 provider stream 및 주문 미지원. [Session 35](../../.ai-context/phases/phase-03/2026-11-30-35.md).

## TS-03-30 — 혼합 하위 Workflow 재귀 평가

- 전체 pinned dependency tree를 검증하고 각 child에는 필요한 scalar/group subset만 전달한다. 동일 child 정의의 여러 호출은 parent run/node identity 및 checkpoint invocation path로 구분. 불완전 입력/버전 gap/기준가 정정은 child 포함 memory 초기화.
- 기존 root checkpoint link의 path는 생략해 기존 hash 유지. child link의 path, member 및 field와 전체 복원 hash를 검사한다. Clock은 child timer/latch/session을 재귀 처리하되 TRUE/hit/Intent를 생성하지 않는다. loop/action 및 active-path refresh는 미지원. [Session 34](../../.ai-context/phases/phase-03/2026-11-30-34.md).

## TS-03-29 — 혼합 실행 모니터

- REST/SSE는 mixed frame/anchor/poll metadata만 전달. 상세 버튼은 mixed-sequence GET 원본 replay 및 현재 source permission 검증. UI는 run/request/ordinal/hash/실행 불허/value-null을 대조, 실패 또는 frame 변경 시 상세 제거. auth version 변경 시 redacted, scope 부족 시 null, 기존 lane flag 유지.
- 현재 source permission만 변경된 경우 기존 표시를 즉시 삭제한다는 보장 없음; 명시 재조회 필요. mixed child는 evaluator/contracts/checkpoint/clock의 동시 재귀 확장이 필요해 아직 미지원. [Session 33](../../.ai-context/phases/phase-03/2026-11-30-33.md).

## TS-03-28 — 혼합 자동 Worker readiness

- 0051 이후 seed mixed sequence를 --enroll로 명시 등록. 관리형 run의 manual append 금지. --evaluate는 정상 clock poll 120초 이내 및 due clock transition 처리 후 실행. stale/missing poll 또는 time transition 미처리 시 waiting_clock_poll. 시각 증가 전 clock 복구는 waiting_clock_recovery. 동일 transaction에 frame 및 poll 기록, rollback 시 정상 복구 불인정.
- Contiguous fresh scalar/group versions 및 baseline identity는 memory 유지, gap/정정/TTL 초과 시 보수적 reset. 동일 refs/반복 UNKNOWN idle. 실제 원본 이벤트 stream/운영 가동 보장 아님. [Session 32](../../.ai-context/phases/phase-03/2026-11-30-32.md).

## TS-03-27 — 혼합 독립 Clock

- mixed clock-only frame은 scalars={} 및 groups=[], reason=clock, optional invalidate. 새 관측 평가 없이 이전 original identities/현재 품질 및 reviewed session/timer/latch를 확인한다. 새 미평가 입력 및 품질 손실은 전체 memory 보수적 무효화, latch/timeout expiry는 wait continuity 초기화. due timer는 다음 시장 평가가 필요하며 Clock 자체는 TRUE/Intent/refresh를 만들지 않는다.
- source/authority 원본 검증 실패 시 fail-closed. 기존 frame hash 및 anchor 호환, explicit CLI only, mixed automatic evaluation/enrollment/readiness/monitor와 실제 운영은 후속. [Session 31](../../.ai-context/phases/phase-03/2026-11-30-31.md).

## TS-03-26 — 혼합 조건 reference-only checkpoint

- 0050 이후 32-frame 전체 상한을 65536 ledger 및 32-frame 단위 anchor로 확장. numeric state 직접 저장 없이 scalar/group/member/relative 값의 original frame link/전체 state hash 복원. 동일 run lock/transaction에서 frame+anchor 저장. 기존 0049 full 32-frame history는 다음 append에서 검증 후 seal.
- 최신 suffix는 필수 원본과 metadata chain을 확인하며 모든 과거 원본 재검증을 대신하지 않는다. 완료 anchor request GET으로 해당 구간 원본 감사 수행. 원본 retention/current authority 필요, 실제 장기 부하 및 mixed clock/worker/UI 미검증. [Session 30](../../.ai-context/phases/phase-03/2026-11-30-30.md).

## TS-03-25 — 혼합 참조 원장 및 계약 모델명

- 0049 mixed sequence는 원본 refs만 저장하고 현재 권한 및 원본 재생/result hash 검증. 불완전 snapshot은 empty UNKNOWN, source version gap은 memory reset. 다른 평가 lane 혼용 금지. 신규 응답 SequenceResult가 기존 OpenAPI schema와 충돌하여 MixedSequenceResult로 변경 후 TS 계약 재생성/typecheck 통과. 32-frame bound, mixed checkpoint/clock/worker/UI는 후속. [Session 29](../../.ai-context/phases/phase-03/2026-11-30-29.md).

## TS-03-24 — scalar/group 혼합 입력 정합성

- 기존 scalar 및 group 전용 원장을 무리하게 병합하지 않는다. 별도 internal CommittedMixedEvaluation 및 명시 read-only preview. missing/stale/invalid 입력 하나라도 전체 UNKNOWN 및 상태 연속성 초기화, relative current/baseline skew 및 동일 reference/session/adjustment 검사, baseline correction 시 downstream latch 초기화. source head/outbox/original payload hash 및 현재 권한 검사.
- 초기 mypy local variable shadowing 및 nullable timestamp, Ruff 길이/정렬 수정. 순수 stateful 시험 및 폐기용 PG17 API. 새 durable mixed 원장/worker/clock/child/speed/Intent는 아직 미구현. [Session 28](../../.ai-context/phases/phase-03/2026-11-30-28.md).

## TS-03-23 — 그룹 모니터와 상세 재생 분리

- 자동 REST/SSE는 최신 원장 frame/checkpoint/poll metadata만 조회하고, 가격·수익률·판정·원본 refs를 전송하지 않는다. 그룹 상세는 명시 GET 재생 및 현재 source permission 검증. 기존 fixture 활성 집계와 분리. auth 변경 및 scope 누락은 redacted/null, fixture controls는 lane flag에 따라 숨김.
- 초기 mypy RunState import/Ruff 길이/TS test index undefined 오류 수정. PG17/실제 HTTPS Chromium SSE 및 Stop 검증. 같은 frame에서 source permission만 바뀔 때 이미 조회한 과거 결과의 즉시 삭제를 보증하지 않음; 재조회 실패 시 제거. [Session 26](../../.ai-context/phases/phase-03/2026-11-30-26.md).

## TS-03-22 — 관리형 그룹 Worker readiness

- 0048 이후 seed group sequence를 --enroll로 명시 등록. clock 120초 성공 poll 누락/만료 시 --evaluate waiting_clock_poll. clock recovery는 memory invalidation 후 같은 transaction에서 poll 기록; 시각 증가 불가 시 waiting_clock_recovery. rollback은 복구로 인정하지 않는다. 등록 후 신규 manual append 금지.
- latest pair 및 series head 불일치, TTL/health/skew/coverage는 UNKNOWN; skipped version/동일 source time revision은 continuity reset, 중간 crossing/hit 추정 금지. 동일 pair/반복 UNKNOWN idle. source authority 실패는 fail closed. 실제 장기 운영 및 monitor UI는 후속. [Session 25](../../.ai-context/phases/phase-03/2026-11-30-25.md).

## TS-03-21 — 그룹 독립 Clock

- 명시 group clock worker는 새 시장 입력 없이 이전 ready pair의 현재 품질/identity, TTL/health/session 및 latch deadline을 확인한다. source gap/미평가 새 pair는 기존 memory 보수적 무효화; 정상 latch expiry는 기존 그룹 memory를 유지하며 hit/expiry만 지운다. clock frame은 zero refs/no achievement, 기존 hash 호환, rollback/동시성/close 검증.
- 원본/권한 검증 실패 시 clock도 fail-closed 중단. clock idle은 상태 변화 없음이지 실제 지속 가동 보장 아님. 자동 기동/readiness/market evaluation worker 미구현. 고정 기준가를 다음 장에 자동 변경하지 않는다. [Session 24](../../.ai-context/phases/phase-03/2026-11-30-24.md).

## TS-03-20 — 그룹 reference-only checkpoint

- 기존 max32 전체 replay를 32 frame별 anchor 및 최대 65536 ledger로 확장. 그룹 metric/member return 직접 저장 금지, ready frame refs/동일 baseline/last_ref/전체 state hash로 복원. 실제 PG17 34 frames 및 rollback/concurrent append/immutable role 검증.
- 최신 suffix와 완료 구간 감사 구분. 과거 필요 없는 원본의 시험 손상은 최신 suffix에서는 검출하지 않으나 해당 anchor GET 감사에서 409 확인. 관리자 원장 수정 금지. 원본 retention 및 운영 부하/clock/worker/UI 미검증. [Session 23](../../.ai-context/phases/phase-03/2026-11-30-23.md).

## TS-03-19 — 확정 그룹 조건 참조 재생

- 실제 가격을 fixture PriceSample으로 위장하지 않는다. 0046 별도 group sequence, graph/group/policy hash, current permission 및 historical ready refs로 전체 결과 재생. gap/undefined metric은 기존 crossing/extreme/latch continuity 제거, 동일 관측 반복은 append 거절, gap 후 동일 pair UNKNOWN. 초기 mypy 타입 오류 및 Ruff 정렬/길이 수정.
- max32 frames, 별도 owner API, 실행 불허. 같은 run에 fixture/capture/clock/scalar ingress 혼용 금지, Stop 후 신규 append 금지. 과거 결과는 현재 신호가 아니며 source/grant 변경 시 읽기 차단. group checkpoint/clock/worker/UI/다중 그룹 미구현. [Session 22](../../.ai-context/phases/phase-03/2026-11-30-22.md).

## TS-03-18 — 장중 가격 원본과 기준가 정합성

- 기존 NVDA/QLD catalog에는 adjusted 일봉/거래량만 있어 장중 USD 가격으로 대체할 수 없었다. 0045 별도 미승인 source scope 및 명시 ticker mapping, same-session unadjusted metadata contract 추가. 기존 grant 승계/실거래/재배포 금지.
- 기준가 cutoff 이후 도착/저장된 revision, invalidated latest, 10초 초과 TTL/health, 5초 초과 종목 간 편차, 미충족 strict coverage는 UNKNOWN. 이전 valid revision, 일봉, 거래량 등으로 우회 금지. 원본 source_events payload hash 및 현재 권한 검증. 초기 Ruff/시험 함수명 오류 수정 후 PG17/정적 검사 통과. 실제 공급원 전달/권한 및 committed group evaluator 미검증. [Session 21](../../.ai-context/phases/phase-03/2026-11-30-21.md).

## TS-03-17 — Worker poll 복구와 시장 평가 보류

- 0044 이후 기존 poll은 continuity_since가 없어 신규 정상 poll 필요. ingress -> clock -> event 순서로 실행. waiting_ingress_poll / waiting_clock_poll은 누락·만료·비정상 poll, waiting_clock_recovery는 ingress 재시작 뒤 clock 처리 미확인, waiting_ingress_snapshot은 현재 수신 cursor와 마지막 ingress snapshot 불일치. 기존 waiting_ingress는 시장 head 미수신. 수동 poll 시각/cursor 수정 금지.
- 복구 clock은 stale evidence를 검사하고 이전 ready 입력을 await_new_event로 무효화, 기존 만료/reset 규칙 유지. 동일 mode transaction에서 clock frame/poll commit, rollback 시 복구 인정 안 함. 실제 PG17 동시성/rollback 및 새 평가 보류 확인. 최근 poll 자체는 프로세스 uptime/실행 가능 신호가 아님. [Session 20](../../.ai-context/phases/phase-03/2026-11-30-20.md).

## TS-03-16 — intra-epoch 수치 상태 복원

- 이전 32+32 per-cycle cap은 동일 epoch 중 32 frame마다 reference-only state anchor로 회전하도록 확장. numeric memory를 직접 저장하거나 강제 reset하지 않는다. 원본 ready frame/receipt binding, current permission/mapping, 복원 state hash 대조. 기존 reset hash와 record 보존.
- 이전 턴 mypy Literal key mapping 오류는 dict[str,str] 명시로 해결. 순수 전체 replay 동등성 및 PG17 동일 epoch 34 frames/anchor 동시성·rollback·audit 검증. 오래된 필요 baseline ref 삭제 시 현재 suffix도 blocked. 수동 hash/원본 변경 금지. 최초 원인 event provenance와 동일 canonical 값 참조는 구분. 장기 부하 및 128 refs 초과 처리 개선은 후속. [Session 19](../../.ai-context/phases/phase-03/2026-11-30-19.md).

## TS-03-15 — committed reset anchor 및 구간 감사

- 기존 전체 64 frame cap/매번 genesis replay를 실제 clock reset anchor 단위로 확장. reset은 빈 state/hash/cycle 검증 후 같은 mode transaction에 anchor와 frame 저장, 임의 상태 압축 금지. 이전 frame/receipt 유지. 구간 한도 도달 waiting_checkpoint, 정상 reset 전용 1 frame 예약. 32 refs 초과 backlog를 건너뛰지 않음.
- 최신 anchor 원본 및 이후 suffix는 정상 poll에서 검증, 이전 완료 구간의 원본은 명시 --audit-through <anchor ordinal>로 검증. 오래된 outbox 누락은 최신 poll에 영향 없을 수 있지만 audit에서 blocked 확인. DB 관리자에 대한 외부 서명/불변성 보장 아님. audit 실패 후 hash/anchor/receipt 수정 또는 자동 재등록 금지.
- Ruff E501 및 patch context 불일치 수정, PG17 68 frames/33 anchors(제어 시계 및 축소 test cap), 동시성/rollback/audit 및 기존 회귀 통과. intra-epoch compression/부하/운영 health barrier 미완료. [Session 18](../../.ai-context/phases/phase-03/2026-11-30-18.md).

## TS-03-14 — committed monitor와 poll evidence 구분

- 최근 정상 poll만 기록하며 --once도 poll로 집계된다. 최근 120초 및 active 여부를 표시하는 것이지 프로세스 생존이나 거래 신호를 보증하지 않는다. 실패/rollback은 최근 성공 poll을 갱신하지 않는다. 마지막 ingress 당시 head와 현재 receipt/eval cursor의 차이를 별도 표시.
- BFF/SSE는 시장 원본을 재조회하지 않는다. 과거 확정 조건과 현재 권한·품질 검증을 혼동하지 않는다. owner 및 indicators:read/workflows:read 제한, auth_version 변경 시 과거 projection/series/polls 비공개. 새 등록이 기존 화면에 표시되면 입력 UI 동기화를 위해 상세 재조회. server lane guard는 유지.
- 초기 Ruff 문자열 길이/import 순서 수정, 기존 라이브러리 및 bundle 경고 유지. [Session 17](../../.ai-context/phases/phase-03/2026-11-30-17.md).

## TS-03-13 — 독립 clock 및 continuous wait 단절

- 시장 source head가 ingress cursor보다 앞서면 일반 소비는 waiting_ingress. 별도 clock worker는 소비 cursor를 전진시키지 않고 기존 ready 입력 무효화 및 due 시간 전이를 기록한다. clock frame에 새 consumed hash나 TRUE 달성/Intent를 넣지 않는다. session 경계에서 old ready 재사용 불허, 동일 run lock/rollback 및 replay hash 검사.
- 코드 검토에서 latch/timeout expiry 및 child 경계가 downstream wait의 기존 since를 보존할 위험 확인. 전체 의존 연속성을 보수적으로 재검증해 wait 초기화; latch expiry는 hits/expires 제거, armed 보존. 검증된 fixed regular session 회귀 및 실제 PG17 혼합 frame/동시성/rollback 시험 통과. 새 이벤트 없이 wait 완료를 TRUE로 만들지 않는다.
- 최초 clock은 prior market frame 이후, polling worker 명시 기동 필요. event32+clock32 bounded cap이며 장기 rotation/worker health/monitor 미완료. 상세 [Session 16](../../.ai-context/phases/phase-03/2026-11-30-16.md).

## TS-03-12 — committed condition replay 및 혼용 차단

- mode-local frame/ordinal/consumed hashes/result hash를 동일 row로 저장. commit 전 rollback은 이전 cursor 유지, 동시 소비자는 run lock 아래 하나만 새 ordinal 생성. 이전 평가의 모든 consumed refs(중간 coalesced 포함) 또는 원본 outbox가 누락되면 blocked. source head가 아직 수신되지 않았으면 waiting_ingress. 한 series의 복수 신규 참조는 중간 달성 추정 대신 UNKNOWN.
- source 권한은 매 재생 시 확인하고 과거 as-of의 유효 참조를 재생; 신규 frame은 현재 latest/health/TTL 재검증. 이전 UNKNOWN은 새 동일 series 사건 없이는 승격되지 않는다. 신규 fixture/clock/inbox/capture와 혼용 금지. 0038 이전 혼용 상태는 수신/평가 차단. 단순 해시 덮어쓰기·cursor 건너뛰기로 복구하지 않는다.
- 초기 Ruff I001/E501 수정 후 검사 통과. PG17 rollback/동시 소비/원본 누락/Stop/권한 및 lane guard와 고정 정규장 crossing/latch 시험 통과. max 32 frames, 32 신규 refs/frame, 독립 timer/expiry 및 연속 checkpoint rotation 미구현. 상세 [Session 15](../../.ai-context/phases/phase-03/2026-11-30-15.md).

## TS-03-11 — committed reference ingress 및 순번 복구

- 원본 observation과 outbox는 market transaction에 함께 commit된다. read-only snapshot에서 commit 전/rollback 이벤트는 보이지 않으며, run별 baseline 이후 version만 수신한다. mode cursor를 임의 증분하지 않는다. missing version, mismatched envelope/observation, source grant 변경에서 blocked. 오래된 이벤트/현재 latest가 아닌 이벤트는 UNKNOWN evidence로 남긴다. blocked run은 기준점 재설정으로 재개하지 않고 원인을 확인한 뒤 새 run을 등록한다.
- mode receipt와 cursor는 동일 transaction; 독립 두 consumer는 run lock에서 직렬화. 원본 outbox를 ack/삭제하지 않는다. 초기 Ruff E501 및 mypy list type 오류 수정 후 통과. 실제 PG17 disposable test로 동시성/gap/권한/Stop/rollback을 재현. source permission은 market snapshot 시점이며 주문 권한으로 사용 금지.
- [Session 14](../../.ai-context/phases/phase-03/2026-11-30-14.md) 검증 및 후속 범위 참조. 이전 Session 13 CI 46281432333 success 확인.

## TS-03-10 — activation 원장과 capture admission CI timing

- 0037의 신규 metadata는 기존 intent JSON에 소급 추가하지 않는다. legacy unique index와 activation/ordinal unique index를 분리하고, activation payload hash를 duplicate event replay에서 확인한다.
- 개발 초기 upgrade test 들여쓰기 및 B023 loop closure 경고 수정. PG17 최초 실패의 원인은 함수 후반 local canonical_sha256 import의 shadowing; module import만 유지 후 PG17/API 및 populated upgrade 2 passed.
- 이전 CI run 46276626552의 second market capture POST 409: 5초 admission을 다른 작업의 실행시간에 의존하던 fixture 문제로 판단(응답 detail은 원격 기록에 없어 확정 불가). 생산 정책 변경 없이 DB clock과 requested_at 기반 남은 구간만 대기하도록 수정. 최종 실제 PG17 회귀 1 passed, 120.49s. 새로운 CI 결과는 별도 확인.
- 상세 [Session 13](../../.ai-context/phases/phase-03/2026-11-30-13.md).

## TS-03-09 — 연결 조건식 요약 및 Windows 검증

- 증상: 기존 상세 노드 나열만으로는 nested AND/OR 입력이 독립 조건인지 구분하기 어렵고 진행도를 중복 해석할 위험이 있다. FR-530 기준으로 pinned graph의 최종 predicate root와 내부 입력/edge를 server projection으로 분리. 브라우저에서 별도 논리 평가나 새 그룹 정의를 만들지 않는다. raw/effective 차이와 Stop/미평가를 보존. 실제 branch traversal과 운영 대규모 부하는 별도.
- 초기 PowerShell에서 uv command not found. 기존 `.venv-tools/Scripts/uv.exe`의 존재 확인 후 명시 경로 사용으로 schema/pytest/Ruff/mypy 성공. 설치나 PATH의 영구 변경 없음.
- 이전 CI의 opt-in browser/mTLS skip은 실패가 아니며, 이번 실제 HTTPS browser는 별도 실행 성공. Fixture-only E2E의 API proxy ECONNREFUSED 및 Vite chunk size 경고는 이전과 동일한 경계이며 실제 HTTPS/PG17 회귀로 구분. 기존 권한/테스트 조건 완화 없음. [Session 12](../../.ai-context/phases/phase-03/2026-11-29-12.md).

## TS-03-08 — 그룹 일봉 조회 및 서버 초안 참조

- 일봉 조회의 HTTP query `version`은 JSON strict 정수 모델과 구별하여 범위 제한 query 정수로 받는다. 비인가 owner 요청의 기존 인증 응답은 401이며 통합 시험의 잘못된 403 기대값을 수정했다. 권한 차단 자체를 완화하지 않았다.
- 확정 일봉의 최신 revision이 무효화되거나 조정 세대가 다르면 과거 유효 revision으로 되돌아가거나 장중 값을 만들어내지 않는다. source_event_at 미확인 일봉은 명시 거래일 비교만 허용한다.
- 초안 revision 저장과 대상 보관/삭제의 race는 동일 registry 및 group lock으로 직렬화한다. 이전 revision의 참조 원장은 보존하되 열린 초안의 최신 revision만 삭제를 막는다. 명시 닫기 후에는 실행 버전의 참조가 별도로 유지된다.
- 신규 SQL/테스트 장문은 Ruff 규격으로 분할했다. PG17 일봉/초안/upgrade 및 실제 Chromium HTTPS BFF 경로를 재검증했다. [Session 11](../../.ai-context/phases/phase-03/2026-11-29-11.md).

## TS-03-07 — 버전 보관의 HTTP Path 타입

- 신규 archive endpoint의 strict 정수 annotation은 문자열 HTTP path를 422로 거부했다. JSON body의 strict 버전 규격은 유지하고 path만 범위가 제한된 FastAPI Path 정수로 바꾸었다.
- 0032는 immutable archive/release marker만 추가하며 과거 기록을 삭제하지 않는다. 동일 registry/run lock으로 import/ack과 recovery/release를 직렬화하고 mode ledger/Stop audit/open work를 검증한다. 이전 API/worker와 혼용하지 않는다.
- 신규 API/PG17 경쟁/기존 control0031 및 mode0028 upgrade/실제 브라우저 시험을 통과했다. [Session 06](../../.ai-context/phases/phase-03/2026-11-29-06.md).

## TS-03-01 — Decimal 집계 및 evaluator typing

- 증상: 초기 그룹 집계의 `sum()` 시작값 타입 추론으로 정수/Decimal 혼합 typing, 평가 함수의 서로 다른 config 타입 재사용 및 sequence 타입 불일치로 mypy 실패.
- 조사/원인: 그룹 수익률 계산은 Decimal을 유지해야 하며 분기별 config 타입 및 읽기 전용 입력 sequence의 annotation이 정확해야 한다. 런타임 float 변환은 채택하지 않았다.
- 수정: `stock_groups.py`에서 명시적인 Decimal 시작값 및 Decimal 계산, `workflow_core.py`에서 그룹 config 별도 변수와 Sequence 기반 타입 사용. Ruff UP047의 generic 함수 문법 및 SQL 장문 포맷은 `workflow_store.py`에서 수정.
- 재검증: `ruff check apps/backend/src apps/backend/tests apps/backend/migrations`, `python -m mypy --config-file apps/backend/pyproject.toml apps/backend/src` 통과(115 source files). 도메인 및 PG17 시험 통과.

## TS-03-02 — 하위 조건 참조와 실행 재현 경계

- 설계 위험: 그룹/하위 workflow를 latest로 재조회하면 승인 hash 고정과 재시작 시 결과 재현이 깨질 수 있고 삭제와 참조 생성의 race가 발생할 수 있다.
- 수정: `0028_workflow_core.py` immutable FK refs, registry advisory lock, child graph exact version/hash 및 condition-only 검사, 최대 확장량/깊이, mode import에 transitive child snapshot 보존. 하위 호출별 상태 격리. group refs는 group lock으로 삭제와 직렬화한다.
- 검증: 도메인 child 재호출/독립 상태/missing pin/side-effect 거부, PG17 저장된 하위 정의 삭제 409 및 crash reservation→import 결과 확인. 참조 해제 및 orphan 예약 cleanup은 아직 없음. 검증은 수동 합성 모드이며 생산 worker/실제 refresh 경쟁 시험은 미수행.

## TS-03-03 — 프런트엔드 번들 크기 경고

- Vite production build는 통과했지만 500 kB 기준 초과 chunk 경고가 출력되었다(React Flow 포함 index 약 548 kB, ECharts 공용 chunk 약 506 kB). 오류가 아니며 이번에는 기준을 임의 상향하지 않았다. Phase 3 UI 후속 성능 검토에서 route-level lazy loading 등 검토 필요.

[세션 기록](../../.ai-context/phases/phase-03/2026-11-29-01.md) 및 [구현 현황](../development/PHASE_03_IMPLEMENTATION.md) 참조.

## TS-03-04 — 거래일 리셋 및 기존 갱신 ACK의 경계

- 기존 평가에서 ResetPolicy가 선언에 그쳤고, 직접 전달한 합성 ACK만으로 평가가 재개되는 문제가 있었다. 공식 일정 버전 고정, epoch 전환 및 기존 누적 한도 보존, 0029 refresh lifecycle/immutable snapshot, 별도 commit 후 재조회로 보강. 기존 v2의 absent execution_policy는 canonical serialization에서 제외하여 저장된 승인 hash를 보존한다. 이전 기록의 갱신 성공 여부는 추정하지 않는다.
- 구현 중 boolean session_active와 기존 activation list의 변수명 충돌이 mypy 오류를 일으켰으며 이름 분리로 해결했다. SQL 장문은 Ruff E501에 따라 분할했다. PG17 새 DB에서 0029 적용/동시 요청/Stop-after-stage/주기별 Intent unique 검증 통과. 기존 0028 데이터가 있는 DB의 실제 업그레이드 검증은 아직 하지 않았다.
- 정규장 시간 검수 범위 밖 또는 직접 생성한 시장 ACK는 허용하지 않는다. 실제 provider refresh/scheduler는 후속 작업. 자세한 결과는 [세션 02](../../.ai-context/phases/phase-03/2026-11-29-02.md).

## TS-03-05 — 그룹 비교·상태 및 소스 시각의 정합성

- 이전에는 그룹 속도/상대수익률은 API/Workflow 입력 경로에서 사용할 수 없었고, 지연 관측을 새 crossing/hit로 처리할 가능성이 있었다.
- 수정: source time 및 frame input identity 검증, baseline 변경 시 stateful 비교 재기준화, epoch 내 immutable source watermark, 두 그룹 pin 및 참조 보호, nested invocation 품질 gate. 기존 승인 hash의 JSON key 순서는 canonical sorting으로 유지된다.
- 구현 중 tuple frame_key 및 str trigger key, NodeResult와 Truth 변수 재사용에 mypy 오류가 발생해 변수명을 분리했다. 이전 session의 `strategy-real.mjs` 신규 파일에 console no-undef lint 오류가 있어 node:console 명시 import로 수정했다.
- 한계: 기존 run의 watermark 없는 과거 원장 backfill은 아직 없고 동시각 정정은 보류한다. 부분 group 집계는 명시 정책에만 허용하고 intent는 complete snapshot 요구. 실제 market data adapter/clock worker 및 기존 데이터 업그레이드 검증은 미수행.

## TS-03-06 — 분기·반복 및 durable inbox

- Switch 포트 우선순위와 UNKNOWN/default 구분, 미선택 경로의 상태 초기화, 조건 전용 bounded loop와 iteration별 invocation을 추가했다. mypy의 LoopConfig/IntentConfig 변수 충돌은 이름 분리, SQL 장문은 Ruff에 맞추어 분할했다.
- 동기 평가와 queue를 섞으면 FIFO 및 snapshot 순서를 우회할 수 있어 run lock/예약 ID guard, lease 검증 및 Stop 취소를 추가했다. 실패한 평가의 중간 observation reference write도 savepoint rollback한다. 기존 0028→최신 DB upgrade fixture에서 새 default 상태를 소급 기록하지 않는다.
- 활성 수는 단순 저장/예약/수동 실행 및 하위 호출을 포함하지 않는다. clock 등록만으로 worker 생존을 보장하지 않으므로 daemon poll TTL 및 초기 tick을 요구한다. 모니터는 owner/import/해시 확인 후 count와 page를 같은 mode snapshot에서 조회하며 REST polling은 세션 idle TTL을 연장하지 않는다.
- 제한: 합성 입력 전용, wall clock과 historical inbox 혼합 금지. 실제 market RefreshCoordinator, source single-flight 및 실제 운영 daemon/egress/soak는 별도 수용 기준이다.

## TS-03-126 — Group history and native routed startup timing

- Baseline lacked earlier Group metadata (real owner 404, list button absent). Added bounded owner metadata while leaving exact replay and writes unchanged. First combined PG run's later Clock test failed because the new fixture variable shadowed its existing callback; renamed test local, exact isolated HTTPS/PG rerun passed. No production change for that test error.
- First native all-spec run 9/11: existing dashboard and latch/export hit unchanged 30s test deadlines after slow local navigation/assets. New Group and Mixed cases already passed. Trace suggests local latency, not a proven OS-only root cause. No browser/settings/timeouts/skips changed; exact same-build idle rerun 11/11 in 43.1s. If recurring, collect the same timing and separate asset delay from assertion behavior; don't defer unrelated regressions as Windows-only. See [Session 126](../../.ai-context/phases/phase-03/2026-12-17-126.md).

## TS-03-127 — Scalar history discovery and exact verification remain separate

- A supported v1 archive initially returned 409 in the new test because an unrelated active capture still referenced v1. The archive fixture now omits that capture; the unchanged active sibling still covers it. The revised baseline reached a real signed-owner API and reproduced 404 only on the missing collection route. Native routed S126 reproduced the missing UI control.
- A stored, canonical frame can be listed even if original observations are no longer independently retrievable; exact audit still denies and does not mutate the worker. Conversely, changed current permissions/mapping deny the list itself. Treat list and exact audit failures separately, and do not retry with the latest evaluation.
- Fixture-only corrections: distinct root/child UI phrases, properly initialized delayed unit response, scoped duplicate child approval hash selectors. Actual Chromium/HTTPS/PG and native routed tests passed after updates, without changed deadlines or browser settings. Brief executor detach and reattach recovered the workspace; no new Windows-only application issue identified. See [Session 127](../../.ai-context/phases/phase-03/2026-12-17-127.md).

## TS-03-128 — Open built-in templates without saving or replacing server drafts

- Existing venue: local clone/import and the persisted server draft registry are separate. No starter picker existed; both routed and actual authenticated predecessor builds reached a prior draft, then could not find the picker within the existing assertion window. No OS-specific condition found.
- Confirm only when replacing the editor. Cancel keeps dirty input and undo state. Accept binds a new synthetic version 1 and drops inherited saved/draft/run state; ordinary owner reads and session last-seen bookkeeping do not imply strategy writes. Actual database comparison found no workflow/draft/reference/mode/source/grant change.
- Test-only fixes: scoped locators to actual registered-draft and start labels, and made the route fixture's mutable contents a const collection per lint. No timing/workaround or server/API change. See [Session 128](../../.ai-context/phases/phase-03/2026-12-17-128.md).

## TS-03-129 — Explicit alignment vs. drag snapping

- The predecessor could snap drags but did not expose either alignment control. Both routed and actual signed prior builds reached a selected saved graph before the existing button assertion failed. No Windows application fault was identified.
- The geometry-only fix uses selected min x/y, including normal canvas fallback when no position is stored, not the grid or any unselected coordinate. While busy or dragging, for fewer than two, or for invalid or already aligned input, the request does not consume undo history. Alignment does not distribute spacing; two axes can cause overlapping nodes.
- Actual signed owner and registered draft checks confirmed reopened original positions, unchanged canonical approval hash and no write/activation. See [Session 129](../../.ai-context/phases/phase-03/2026-12-17-129.md).

## TS-03-130 — Validate the applied draft without saving

- Both predecessor browsers exported an ordinary unfinished draft but had no separate Validate button. The canonical graph's existing input arity error was already produced on save; this release reuses that rule outside persistence and returns only a fixed code.
- The structural result does not certify references, version/save conflicts or execution. Treat auth/network or malformed responses as unavailable (never raw data or a stale “valid” badge). Editing, undo or another selected draft clears the old result; click again to verify the current draft.
- A test-only Testing Library matcher option was replaced with an anchored name regex after TypeScript rejected it. Canonical/signed/routed behavior and deadlines were unchanged. See [Session 130](../../.ai-context/phases/phase-03/2026-12-17-130.md).

## TS-03-131 — Compare two exact stored Workflow versions without replacing the editor

- Prior native routed and actual signed predecessor builds had no compare after loading the version list. Added explicit comparison for two retained versions; each requested version and approval digest must match. No latest substitution or write path.
- Candidate review found a display collision between dotted node IDs and flattened coordinate labels. Per-node layout comparison fixed it without changing stored data. Stale or denied requests show no prior output.
- First real green attempt counted an unrelated shell dashboard snapshot GET. Isolated that GET from the exact Workflow GET assertion while retaining all non-GET rejection and database checks; same signed test passed. The NTFS preflight produced status 1 before one run, not classified as application or Windows-only failure. See [Session 131](../../.ai-context/phases/phase-03/2026-12-17-131.md).

## TS-03-132 — Whole-Workflow retirement differs from version archive

- Baseline showed the whole action enabled despite old pins and a free latest version. The bounded version list can omit the blocking version. Use the required complete server result; current nonarchived pin must match, missing/malformed/denied state is not eligible.
- An advisory read does not reserve permission to mutate. Keep the original locked DELETE check and confirmation. A controlled conflict clears the prior result and reads status once; no auto-retry, raw error spill, or editor reset. See [Session 132](../../.ai-context/phases/phase-03/2026-12-17-132.md).

## TS-03-133 — Inspect the selected applied child pin, not the latest definition

- The predecessor can pick a reference but has no dedicated child preview. An explicit current-owner read must match the applied ID, exact version and approval hash; ordinary editing text and older or delayed responses cannot select other content on their own.
- Archive/denied/missing/mismatched reads clear the preview rather than using a newer version. This view renders bounded topology, not raw settings or a proof of dependency authorization. See [Session 133](../../.ai-context/phases/phase-03/2026-12-17-133.md).

## TS-03-134 — Drop one verified saved Workflow pin, not a copied graph

- Prior canvas palette supported dragging a node type, but did not offer a saved Workflow as the source of one fixed reference. There is no new endpoint; explicitly load references and selected exact version under existing authority. Archived, missing, mismatched or stale choices are not inserted.
- Browser payload carries only a single-use editor gesture token; chosen saved pin is held locally and bound to current context. Drop/keyboard operation is one draft edit, no network mutation, extra edge or graph clone. Canonical save-time policy still applies. See [Session 134](../../.ai-context/phases/phase-03/2026-12-17-134.md).

## TS-03-135 — Separate an applied fixed reference from evaluation

- The previous Workflow Condition canvas card omitted its pin. A badge derives only from the applied node configuration and shows exact ID/version or a fixed incomplete state; unrelated node types are unchanged.
- Staged text, catalogue names, latest versions and old evaluations provide no replacement value. Existing same-definition evaluation is separate and unchanged. No automatic fetch or edit. See [Session 135](../../.ai-context/phases/phase-03/2026-12-17-135.md).

## TS-03-136 — Keep only the name just verified for the current exact pin

- Previously the exact read already showed the child name in the inspector but not the canvas card. The extra line appears only from the explicit validated result, bound to the current parent and selected applied node, not the latest catalogue.
- On new read pending, denial or mismatch, selection/re-entry/repin clears the name to ID/version. No export/storage/approval change or new request. Scope no execution counts. See [Session 136](../../.ai-context/phases/phase-03/2026-12-17-136.md).

## TS-03-137 — Historical direct-child audited node results, not satisfied business conditions

- Exact Mixed path audit contains pinned invocation identity and NodeResults without node kinds. A TRUE record may be a logic/terminal node; do not describe the tally as a condition-only count or use parent `hits`/current child state as a substitute.
- Show only a nonempty direct invocation after explicitly selecting ready historical Mixed metadata and verifying its exact replay and pins. Count effective TRUE/all audited results; no summary for root, deeper or missing/invalid/no-proof. The existing lane and authority checks are unchanged; no fetch, save, replay invocation or execution is added by rendering the tally. See [Session 137](../../.ai-context/phases/phase-03/2026-12-17-137.md).


## TS-03-138 — Distinguish skipped branches, unevaluated branches, and an UNKNOWN route

- Canvas branch edges had distinct color/line styling and port names, but no destination arrow or per-edge status text. The predecessor browser accepted the rendered edge and failed on the missing status text; this was not an OS-specific shutdown issue.
- Retain the existing synthetic canvas edge projection, and gate it by accepted exact evaluation/definition identity. An evaluated UNKNOWN port is different from no evidence; a stopped run, semantic edit, or late response for a different graph must not supply its predecessor's labels. Switching the displayed graph and later switching back must not resurrect an unaccepted response.
- Arrow/labels are display only, not Graph state, an audit, a condition tally or order permission. No API/authorization/runtime changes. See [Session 138](../../.ai-context/phases/phase-03/2026-12-17-138.md).


## TS-03-139 — Keep canvas copy/paste shortcuts local to the editor

- Toolbar copy/paste already existed, with fresh IDs, internal edges, graph limits and one Undo. On the exact predecessor, the same copy/paste keys on a canvas selection did not invoke these commands. Do not replace the shared graph helpers or use document/global keyboard interception to fill the gap.
- Honor only an eligible, focused canvas key event and leave editable/interactive elements, native text selection, IME, modifier variants, repeats and other active gestures alone. Reuse the editor’s in-memory clipboard and load reset; there is no system clipboard access, cross-definition paste, automatic save, grant, or evaluation.
- The retained graph validation and authority boundaries are unchanged. See [Session 139](../../.ai-context/phases/phase-03/2026-12-17-139.md).


## TS-03-140 — Share guarded local Undo/Redo between keyboard and toolbar

- The existing toolbar had real editor history, but the focused canvas had no history shortcuts. Exact S139 predecessor RED preserved the pasted subgraph after Ctrl+Z. Independent mounted reproduction also found the old toolbar could consume history mid-drag or during an ordinary pending read, mixing an in-progress edit with previously committed local history.
- Route scoped key events into the same history commands as the toolbar. Empty stacks, active edits/drag, the editor’s busy state, fields, text selections, IME/repeat and unhandled modifiers stay native or no-op. When a handled history operation deletes the focused canvas wrapper, move focus to the existing canvas without changing its viewport. No graph/clipboard algorithm, API or stored drafts change.
- [Session 140](../../.ai-context/phases/phase-03/2026-12-17-140.md) records exact cases, retry observations and residual limits.


## TS-03-141 — Add typed connections without pointer drag; keep the existing drag test honest

- Draft edges previously depended on React Flow's pointer Handle gesture. The new native form uses the same node/port and connection contract and commits one local edge only after explicit submit. Reject duplicate, occupied, cyclic or forbidden Stop ancestry through the same guard. Invalid/stale choices do not mutate the draft, and no server/API permission or complete-graph approval follows.
- Decompose the prior hosted [#268](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/50006149764) failure separately: presentation unchanged after the named drag step; failure happened before Undo. Native exact predecessor diagnostic demonstrates that a measured node can be outside the viewport and raw coordinates can miss it. It does not identify the historical hosted pointer target and is distinct from the older TS-03-94 visibility/click evidence.
- Test-only viewport/target preconditions preserve the same real pointer movement and original Undo proof, with no retry/limit/exclusion change. No Windows-only classification. See [Session 141](../../.ai-context/phases/phase-03/2026-12-17-141.md).


## TS-03-142 — Disconnect one exact draft edge without canvas hit testing

- React Flow already exposed its canvas Delete/Backspace path; this adds a separate explicit native inspector selection by existing edge ID and full directional typed endpoints. Occurrence ambiguity, missing/stale edge and active editor gestures must not fall through to a sibling or a node deletion. One local edit leaves complete validation/authorization and save separate.
- Prior [#269](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/50010723849) proved the old node-drag test passed but the S141 native handle test failed before edge release at its intermediate source CSS assertion. This is not the older #268 assertion or the confirmed Windows Proactor issue. See [Session 142](../../.ai-context/phases/phase-03/2026-12-17-142.md) for exact evidence and the bounded test decision.


## TS-03-143 — Distinguish canvas evaluation time from monitor confirmation time

- Colored canvas paths already had a bounded last-synthetic-result proof but the canvas legend did not expose which evaluation ordinal and server-recorded evaluation instant the projection referred to. An envelope `asOf`, source time, Clock observation, or browser time cannot supply that proof.
- Use only the matching evaluator state's positive ordinal and qualified `evaluation_at`; if the existing run/editor/sequence/definition/stopped gate fails, hide both rather than using a stale or newer value. If the exact evaluation exists but its timestamp is missing or invalid, show that the time is unknown. Layout-only edits and semantic Undo reuse the existing proof as appropriate. No new request, evaluation, backend contract or real-time signal. See [Session 143](../../.ai-context/phases/phase-03/2026-12-17-143.md).


## TS-03-144 — A heartbeat does not carry a new Workflow state body

- The server rechecks state and access before heartbeat, but the heartbeat contains no changed state body. A shared envelope clock formerly displayed newer heartbeat contact next to unchanged counts/detail. Separate the server stamp of the accepted snapshot/delta/REST response from latest server contact rather than assigning apparent payload recency or evaluation semantics.
- Maintain the existing authorized fallback, association, cursor/sequence, resync, watchdog and purge. An exact accepted detail/run pin is required to display its state time, and another stream key or denied/failing generation must not inherit old data, time or actionable rows. Never use a browser time or manufacture fresh evaluation from a heartbeat. See [Session 144](../../.ai-context/phases/phase-03/2026-12-17-144.md).


## TS-03-145 — Explain a proven held latch without treating its source as TRUE

- §7.2 requires retained achievement to be distinguished from current input; previous synthetic node detail rendered only the wire raw/effective values and technical reason. Display the explanation only from exact active normal synthetic run+definition proof and its actual result of a `latch` node, with `reason=latched` and `effective=TRUE`. FALSE and UNKNOWN are distinct and no missing proof, epoch, hit count, parent result or clock can substitute.
- Existing result rendering, validity, authority, expiry, clear-on-disconnect/stopped, committed view, history and engine behavior remain unchanged; display does not authorize execution or assert a real source is fresh. See [Session 145](../../.ai-context/phases/phase-03/2026-12-17-145.md).


## TS-03-146 — Use only the exact run row's recorded evaluation timestamp

- The owner-scoped overview already carries `workflow.runs.evaluation_seq` and `r.state.evaluation_at` from one matched run row. The old row displayed the sequence but omitted its recorded time. Use that row's safe positive sequence and qualified time; an actual zero with explicit null describes no ordinary recorded run evaluation, not absence of a committed history. Malformed/missing evidence has no fabricated timestamp.
- Do not borrow overview/SSE heartbeat, other run, newest committed history, REST detail, next-due, source, or browser time. Preserve clicked identity and authorization/purge, cursor, statuses and network. A STOPPED row may still show existing recorded history, not active execution. See [Session 146](../../.ai-context/phases/phase-03/2026-12-17-146.md).


## TS-03-147 — Apply the authoritative active predicate before keyset pagination

- The dashboard active pill previously opened the all-status owner list. Filtering a page after its keyset LIMIT can hide later active runs behind earlier inactive IDs. Apply the same server status set used for the global active count before page slicing, retaining distinct Workflow definition counts and per-run rows.
- Preserve owner/import/hash/capacity/auth checks, existing default all list and exact cursor/stream lifecycle, and do not synthesize active status or enumerate all pages in the browser. Active-only is a read-only filter, not permission to start or evaluate. See [Session 147](../../.ai-context/phases/phase-03/2026-12-17-147.md).


## TS-03-148 — Mark only the exact run whose detail actually opened

- Previously the run list used the clicked row ID to request detail but had no exact opened-row marker. The id-only response check also let an ordinary row-open complete after a new editor load. Use the existing explicit authorized detail, current monotonic load/edit/attempt context, exact row run/Workflow/version and returned pin matched to the actually displayed saved definition. Do not claim a list-provided hash exists.
- An editable ID, same Workflow sibling, pending/failed/cross-context response or duplicated row identity does not mark a row. Preserve the current draft on stale row-open; the row-specific guard does not certify unrelated asynchronous actions. Strictly presentational marker, no auto requests/evaluation/auth change. See [Session 148](../../.ai-context/phases/phase-03/2026-12-17-148.md).


## TS-03-149 — Display only the exact persisted stop reason

- Live-view already exposes stored `state.stop_reason`; previously a stopped detail displayed only the generic stopped flag. Only an exact matching pinned/current owner monitor with literal stopped true may show the fixed reason: `operator` for explicit Stop path, `interrupt` for a proven TRUE Stop, otherwise unknown. Do not echo arbitrary reason text or infer a human actor, connection outage, expiry, uncertainty, history, or order cancellation.
- Existing normal/committed read, auth, transport, history and actions unchanged. No additional detail request or stop trigger. See [Session 149](../../.ai-context/phases/phase-03/2026-12-17-149.md).


## TS-03-150 — Use exact child condition expressions, not all audited nodes

- The prior S137 audited tally deliberately counted all effective node results; `InvocationAudit` does not expose kinds, and archived registry lookup is not an authorized historical substitute. Use canonical condition-summary roots over the immutable imported child graph and complete own results of the exact verified direct invocation for the selected ready Mixed GET only.
- Optional bounded derived counters are presentation-only after existing result integrity and authorization. Missing, unrelated/deeper, unknown/malformed or incomplete continuation does not fabricate a count or use latest Graph/types. A proven 0/M may display; do not mix this with the audited-node tally. No ledger/hash or write-path effect. See [Session 150](../../.ai-context/phases/phase-03/2026-12-17-150.md).

## TS-03-151 — Inspect direct reservations without deciding retirement

- An unreleased run can hold a direct pin on a Workflow version outside the bounded version list. The absence of a listed blocked version, incoming reference, or draft does not prove the Workflow can be retired. The aggregate `retirement_blocked` advisory and the unchanged authoritative retirement mutation still cover all reference classes.
- When inspecting a locked saved Workflow, explicitly request the owned, unreleased direct reservations for that exact Workflow ID, across its versions. The filter is applied before keyset pagination, not to the unfiltered results on the client. A no-match result is indistinguishable from a foreign, unknown, or retired target and does not reveal another owner's run IDs.
- The inspection is read-only and cannot recover, release, start, stop, or retire anything. An empty, invalid or stale result cannot unlock the editor. See [Session 151](../../.ai-context/phases/phase-03/2026-12-17-151.md).

## TS-03-152 — Ignore stale explicit manual run detail responses

- Previously the typed run lookup reused the detail reader but skipped the S148 row-open freshness fence. A delayed valid response could overwrite a newer editor session, unsaved edit or retyped run ID; a late failure could put an unrelated error on the new editor.
- Explicit manual opens and overview-row opens are serialized and fenced by the editor load and draft revision at request time. Manual opens also track the sequence of changes to the typed ID, so changing it away and back is still a new intent. Discard stale success and failure before applying run/editor state or reporting an error. The read may still finish on the server.
- A current explicit manual read still opens its exact returned run and does not mark an overview row. The current-run Clock/status refresh, server authorizations, writes, and save behavior are not part of this fix. See [Session 152](../../.ai-context/phases/phase-03/2026-12-17-152.md).

## TS-03-153 — Show only the operand actually used in the saved level comparison

- A generic indicator result value is not always the operand of its configured comparison: a change-percent trigger computes a baseline-relative value, crossings/reversals use history, and a repeat-ID shortcut can return a value with older truth. A plain evaluated level indicator directly compares the observed decimal to its exact configured threshold.
- In ordinary synthetic run details, show only a direct evaluated level with exact saved pin, complete same-node evidence and a supported simple operator. Do not guess time, infer live/current price, show observation IDs, or recalculate engine truth. Unknown, unsupported and mismatched evidence has no numeric annotation.
- Other lanes, saved data, transport, permissions and evaluation are unchanged. See [Session 153](../../.ai-context/phases/phase-03/2026-12-17-153.md).

## TS-03-154 — Distinguish a saved Mode commit from its caller's completion

- In the disposable PG17 test, confirm one real COMMIT returns, then a distinct runtime connection sees the exact persisted FIFO before test code hides completion at the caller boundary. This contrasts with S120 (no commit method) and S121 (method entered but no COMMIT sent). It does not simulate server or driver response loss on the network.
- The identical missing-writer lookup does not re-consume the stored outcomes, and a healthy same-cut test retry creates one ordinary frame. This does not establish cross-database atomicity, Publisher acknowledgment, production automatic retries or operating acceptance. See [Session 154](../../.ai-context/phases/phase-03/2026-12-17-154.md).

## TS-03-155 — An archived Mixed pin still requires a current web session

- Released run and archived pinned parent/child versions preserve history, not a session exemption. Previously authorized exact metadata/default/opted ready detail reads do not renew the owner web session.
- The expired fixture cookie receives normalized 401 without history, before the private replay data path. A fresh same-owner same-grant fixture session reads identical archived content; a separately revoked data grant remains a distinct authenticated 403. No auth behavior change. See [Session 155](../../.ai-context/phases/phase-03/2026-12-17-155.md).

## TS-03-156 — Keep the current run refresh bound to its editor and pin

- Current run status/Clock lookup is not an explicit open. A response from an older editor generation could previously reattach old telemetry and controls after navigation, or trigger a graph reload for a different returned pin. The canvas highlight guard alone did not prevent that.
- Pin the refresh to the active run and saved Workflow identity/version/hash and check it before handling either result or error. Ignore obsolete success/failure, reject a wrong current pin, and never reload or reset the editor on status refresh. Same-context updates still refresh existing status/history without removing unsaved edits. No route, action or authority changes. See [Session 156](../../.ai-context/phases/phase-03/2026-12-17-156.md).

## TS-03-157 — A provisional release cannot unlock the exact archived version

- The fixture observes a competing exact-version archive waiting on the real registry advisory lock of an uncommitted release. A separate reader still sees the imported run's pin. When release rolls back the waiter returns Conflict; a subsequent owner archive request returns 409.
- A normal committed release followed by archive is a separate successful control. It adds only the release and archive markers, preserves the actual stopped run's history, and does not affect the current v101 definition in the fixture. See [Session 157](../../.ai-context/phases/phase-03/2026-12-17-157.md).

## TS-03-158 — A valid queued Refresh completion does not override the absolute cutoff

- The normal inbox commits the completion's evaluation even at and after the absolute latch cutoff. That is not a successful refresh/intent: the latch is FALSE and the pending generation is canceled, with no new intent. A separate still-future +60s generation deadline isolates the +10s latch boundary.
- The matching before-cut control emits one synthetic DRY_RUN-only intent; same-ID identical retry reads the already committed receipt, and changed input conflicts. Event time is fixture time, not PostgreSQL lease time or operational Clock. See [Session 158](../../.ai-context/phases/phase-03/2026-12-17-158.md).

## TS-03-159 — Absolute expiry signed proof; existing relative evaluation wait remains open

- New signed browser test really authors the offset and saves/reopens the exact normalized v1, then verifies fresh in-session cutoff and next reset cycle against actual PG17. This verifies the absolute setting, not the older relative test.
- Existing S95 relative editor test repeatedly timed out waiting for its second evaluation after reload/manual run lookup. Same timeout on exact unchanged predecessor test files and same product dist. Cause unknown; no Windows-only deferral, assertion change or increased wait. Before any fix, use test-only coarse click/request/response and durable row evidence to locate the failing boundary. See [Session 159](../../.ai-context/phases/phase-03/2026-12-17-159.md).

## TS-03-160 — Wait for the actual selected editor after the S95 reload

- Signed native diagnostics showed the old generic `평가 #1` wait can match the aggregate run overview. In a controlled real owner-detail delivery hold, this enabled early form preparation; accepted detail reset the form as designed, then there was no second browser POST and no durable second evaluation. This reproduces a plausible prior timeout mechanism, not the cause of each uninstrumented incident.
- Test-only wait now binds actual same-run detail 200, saved version/hash and original evaluation #1, then requires the exact selected execution paragraph before typing the second sample. Do not substitute aggregate text, a sleep or a longer deadline. Same build and product, full relative and absolute genuine fixtures resumed passing. See [Session 160](../../.ai-context/phases/phase-03/2026-12-17-160.md).

## TS-03-161 — Count reviewed trading sessions, and do not equate closed input with expiry

- Wednesday's pinned N=2 latch spans a holiday and expires at Friday's reviewed early close, not the next civil day or normal close. Ordinary evaluation exactly at the close records no child invocation; it is not a Clock transition.
- The next qualifying high does not replay the old hit, while genuinely fresh FALSE→TRUE can rearm business expiry. Positive plus negative observations use the original v1 pins even after a v2 changes the configured expiry. See [Session 161](../../.ai-context/phases/phase-03/2026-12-17-161.md).

## TS-03-162 — A committed Inbox receipt can represent Stop, not execution

- When a fresh valid queued Refresh completion carries TRUE independent Stop before its deadline, the processing receipt and evaluation commit but the Refresh cancels and no intent is created. A later already queued item is canceled without evaluation.
- Do not infer an action from the head receipt alone. Compare the durable Stop audit, generation outcome and intent ledger. The exact clear-Stop control and idempotent retries are separate proof. See [Session 162](../../.ai-context/phases/phase-03/2026-12-17-162.md).

## TS-03-163 — An old Refresh receipt is not evidence that a newer generation completed

- On the ordinary synthetic Inbox path, an exact completed event is idempotent by run, event ID and acknowledged canonical body. The returned old receipt does not advance the run, consume a newer pending/queued completion, or create another intent.
- A new event addressed to an already-staged older generation conflicts at the immutable Refresh snapshot; an already committed event ID with a different generation conflicts earlier at Inbox event idempotency. Neither says that the current generation failed. Check generation, activation, receipt ordinal, and original hashes before interpreting an HTTP success or conflict.
- The rejected new ID remains available to the legitimate generation, which queues and commits once. This is a real serialized PG fixture, not a proof of simultaneous independent connections racing the command, crash recovery across two activations, or real external orders. See [Session 163](../../.ai-context/phases/phase-03/2026-12-17-163.md).

## TS-03-165 — A late manual evaluation must not show up on another editor

- If a manually submitted synthetic evaluation completes after switching workflows, the original run may have committed even though nothing appears on the newly opened workflow. Explicitly reopen the original run to view its saved evaluation. Do not infer the original request failed, was canceled or needs resubmission.
- Distinguish the POST reply from a subsequent Clock request. The current editor and run must still match before applying either result or its error/history. Changing editors does not modify the original saved run or authorize a rerun. This covers ordinary manual evaluation only; Refresh/Inbox semantics and separate start/other action lanes are unchanged. See [Session 165](../../.ai-context/phases/phase-03/2026-12-17-165.md).

## TS-03-166 — Sequence stage is not the same as the truth of a later source

- An early B crossing may appear TRUE in its own diagnostics even while the Sequence has not accepted A. Sequence consumes one eligible stage per evaluation. The union of input refs is not a consumed-stage witness; check saved stage/reason and the exact stage-source hash.
- A fresh-enough retained LEVEL can remain TRUE on the later evaluation, while the exact already-observed EDGE pulse cannot be reused. Only a genuine subsequent crossing advances the EDGE example. An exact retry returns its historical response without rewinding durable state. Newly available earlier-time, held/latch, relay and other graph configurations are separate; this is no broad contract change. [Session 166](../../.ai-context/phases/phase-03/2026-12-17-166.md).

## TS-03-167 — An unknown Fork input is not an unselected branch

- With closed gate, both activated-source branches are SKIPPED. Missing gate proof leaves them UNEVALUATED and prevents treating them as excluded selected conditions. For a genuine selected TRUE plus UNKNOWN, ALL waits; ANY may be TRUE while overall source quality false. Inspect condition and quality separately before interpreting results.
- An inactive branch may have no node input refs even though original observations supplied in the event were journaled. The single stored condition-only result and exact duplicate evaluation receipt do not prove one action execution or parallel workers. See [Session 167](../../.ai-context/phases/phase-03/2026-12-17-167.md).

## TS-03-168 — Strict Group UNKNOWN still preserves known coverage and individual data

- In the synthetic Group preview, below the pinned strict requirements is `strict_coverage`; aggregate nulls mean UNKNOWN, never numeric zero. The bar is hidden, while observed/total coverage, weight coverage, exclusion and the valid member rows/source times still describe the current request. Do not confuse a missing aggregate with zero daily return or invalidate otherwise valid individual data.
- Signed coverage covers the exact authored fixture path and same approved v1 Group, not actual price provider mapping, production rights or delayed-response behavior. See [Session 168](../../.ai-context/phases/phase-03/2026-12-18-168.md).

## TS-03-169 — An expired targeted monitor session needs a new authorized view

- The live Workflow detail stream rechecks its session independently of the previously accepted editor detail. If the session is no longer valid it may emit a data-free authorization resync, close the old live source and clear its state/contact timestamps. Check the live panel separately from cached editor history or definitions. An expired session is not evidence that the original stored run or evaluation was removed.
- Reopen the exact run in a new valid context to get a complete fresh snapshot. A terminal authorization denial is not an automatic retry or permission to connect a different owner. This fixture does not test external proxy soak, network timing, or immediate interruption of an already in-progress authorization read. See [Session 169](../../.ai-context/phases/phase-03/2026-12-18-169.md).

## TS-03-170 — The latest committed intraday revision may not be valid at an earlier reference

- The chosen latest committed baseline revision is checked against the selected reference instant. If it was not available by that reference, the preview does not reuse an older superseded revision merely to produce a complete number. An earlier reference can legitimately show UNKNOWN/count and weight coverage while preserving a separate member's exact valid pair.
- Entering the new reference clears the previous positive preview. A newly returned exact snapshot is distinct from historical reuse of raw values, approved provider ingestion or authority revocation. Read-only committed intraday preview is not an execution signal or a historical replay dataset. [Session 170](../../.ai-context/phases/phase-03/2026-12-18-170.md).

## TS-03-171 — A valid owner may get an unknown preview after source revoke

- Same exact group and reference can remain accessible as a read while the source no longer provides licensed/authorized data to the fixture view. On explicit reread, UNKNOWN with zero coverage and source permission exclusions is distinct from expired owner/session, valid zero return, late price revision or service failure.
- Only the committed preview panel and reread are verified. Old price/return/original refs are absent from the new result; do not infer instantaneous removal before reread or a whole-app logout. Existing immutable audit and original records remain. [Session 171](../../.ai-context/phases/phase-03/2026-12-18-171.md).

## TS-03-172 — Opening a draft does not approve its wiring

- The existing local JSON import rejects unsupported workflow envelopes before replacing the applied draft. For recognized editable v2, opening a new unsaved draft doesn't validate graph semantics. An unsupported target port is visible through explicit validation, and explicit save against the server is refused without changing stored versions or runs.
- Correcting the port can make a new local draft structurally valid without turning it into a saved or runnable version. Check the exact saved pin when returning to the former graph. No general implication for cycle import, external references, new schema, or account/order authority. See [Session 172](../../.ai-context/phases/phase-03/2026-12-18-172.md).

## TS-03-173 — Repair a cycle without importing the Workflow again

- Known permitted handles can still form a topology cycle. A valid-looking JSON envelope can open as a local draft before semantic validation rejects the cycle. Choose the offending link by its exact endpoints and ID in the connection inspector; remove only that link. The graph in the same unsaved draft can then validate normally.
- Undo restores the prior local graph and invalidates the last validation result; Redo restores the repair. Neither performs a background validation, save or Run. Structural validation is not a version approval. See [Session 173](../../.ai-context/phases/phase-03/2026-12-18-173.md).

## TS-03-174 — A draft conflict does not replace unsaved edits

- If another editor commits a newer registered draft revision, trying to update from an older revision can return conflict, leaving the current editor at its original bound revision with unsaved edits intact. A list refresh shows the newer server revision, not a silent replacement of the local canvas.
- Inspect both revisions and retain or reconcile local edits deliberately before choosing to open or update again. Do not treat the UI listing as a merge or approval. This fixture verifies two sequential owner submissions and exact preserved rows; it does not cover all close/publish/permission races. [Session 174](../../.ai-context/phases/phase-03/2026-12-18-174.md).

## TS-03-175 — Closing an outdated listed draft can return a version conflict

- Closing uses the revision shown in the chosen row. A stale row can return a conflict after another editor commits a newer draft. The outdated row disappears; the loaded draft and its unsaved changes do not silently close or merge.
- Explicitly list again to inspect the current server revision. This does not replace the current editor. Preserve changes before intentionally reopening or closing anything. In the signed fixture, the r2 draft and exact base/child v1 references survived; no valid current revision was closed. [Session 175](../../.ai-context/phases/phase-03/2026-12-18-175.md).

## TS-03-176 — An evaluated UNKNOWN route need not mean the condition was true

- Ordinary Branch output-path highlighting identifies the route, not a confirmed true input. An invoked child can return UNKNOWN when the input is missing; if the parent has an explicit UNKNOWN route, that route is evaluated and the FALSE/TRUE peers are skipped. A terminal TRUE on the selected path is only a routing token. Bare Branch does not encode a Switch-style selected port.
- Check the exact approved child version and the current accepted frame before comparing an earlier FALSE in evaluation history. The ordinary browser shows the parent and does not provide standalone nested per-node historical proof; for this fixture the child result was separately rederived from the exact persisted event and pre-state. [Session 176](../../.ai-context/phases/phase-03/2026-12-18-176.md).

## TS-03-177 — Healthy source status can coexist with a child UNKNOWN

- In committed Mixed history, a `ready` frame and verified historical inputs do not mean every predicate is determinate. A valid first crossing observation can lack a previous value. Open the exact historical frame and expand the pinned child's path to distinguish `UNKNOWN / UNKNOWN` from `FALSE / FALSE`. A fulfillment count alone cannot distinguish the two.
- The audit view is read-only and the path's evaluated status is not evidence of a true condition. Distinguish a per-event revision from the series generation while reconciling Market provenance. The historical reader checks the exact captured source originals separately from what the browser displays. [Session 177](../../.ai-context/phases/phase-03/2026-12-18-177.md).

## TS-03-178 — A worker's pre-commit result is not a durable Inbox completion

- A condition-only worker can finish its in-transaction evaluation without durably completing that receipt. The independent reader still sees the prior committed execution and existing head lease until its actual database expiry. The next FIFO event cannot overtake the head while the lease is live.
- When a new legitimate worker takes over, verify the new fence, exact immutable event and matching canonical result; not an immediate forced requeue. The fixture measured abrupt subprocess exit before COMMIT, not a lost database response after it. No real worker host or database outage was exercised. [Session 178](../../.ai-context/phases/phase-03/2026-12-18-178.md).

## TS-03-179 — Missing CLI completion output does not prove the event rolled back

- Compare the exact authoritative Inbox receipt and immutable evaluation. A worker can exit after real COMMIT but before printing its normal status. The already terminal head has no live lease and is not reclaimed; the next worker can process the next queued event. An exact retry returns the stored receipt.
- S179 validates that particular observed local process boundary; it does not prove behavior for an ambiguous broker/DB network acknowledgment or actual operations. See [Session 179](../../.ai-context/phases/phase-03/2026-12-18-179.md).

## TS-03-180 — A failed worker does not invalidate staged G2 or reopen completed G1

- Read the exact G2 Inbox receipt and its immutable staged snapshot after a pre-COMMIT worker exit. Pending G2 can survive without the provisional result or intent. Verify natural lease expiry and the active replacement fence, not an ad hoc retry or new generation.
- Compare the original G1 receipt/result/snapshot/intent and exact G2 event/result after replacement. Confirm only the synthetic nonexternal DRY_RUN intent was recorded once. This is not evidence of broker or post-COMMIT network response handling. [Session 180](../../.ai-context/phases/phase-03/2026-12-18-180.md).

## TS-03-181 — A healthy stream close can use REST before a fresh snapshot

- The selected run can fall back to its authenticated no-store live view, then create a fresh SSE connection. Sequence zero belongs to the new connection; it is not proof that the Workflow evaluation reset or that old events were replayed. Check exact run, definition pin, evaluation and presented path.
- S181 measures a controlled graceful EOF on one local native fixture stream, not production proxy or network failure, lossless replay, an auth expiry, or operational readiness. [Session 181](../../.ai-context/phases/phase-03/2026-12-18-181.md).

## TS-03-182 — An old run's late live-view result does not replace the selected run

- After switching runs while an earlier monitor recovers, compare the current run, exact evaluation ordinal, path and snapshot timestamp rather than accepting whichever response arrived last. A contact heartbeat is not a new evaluation.
- The signed fixture holds only the original local A recovery response and releases it after B is visible. It checks the observed interval and does not prove arbitrary network outage, proxy or operational behavior. [Session 182](../../.ai-context/phases/phase-03/2026-12-18-182.md).

## TS-03-183 — Transient authorized monitor 503 versus expired authority

- A retryable 503 may leave the selected-run live view unavailable until a fresh snapshot; do not present the older result or timestamp as current. It differs from terminal authorization failure. Check the recovered run, source and ordinal before interpreting status.
- This is one deliberately closed local disposable Mode read connection through the existing error mapping and normal signed browser recovery. It is not database-server, production proxy, arbitrary wire failure, or operating proof. [Session 183](../../.ai-context/phases/phase-03/2026-12-18-183.md).

## TS-03-184 — A held child result and a past crossing pulse have different provenance

- Compare the declared child output, its pinned version, the prior accepted parent stage and exact consumed observation hashes. A valid held effective TRUE from an explicit Latch is not a fresh EDGE. A previously observed bare EDGE does not advance a later stage merely because its original value is still present.
- [Session 184](../../.ai-context/phases/phase-03/2026-12-18-184.md) checks committed parent history, with child raw/effective details reconstructed from exact inputs and pre-state rather than read from a separate durable child-result row. It does not resolve earlier occurrence first available after A.

## TS-03-185 — An audited input need not be eligible for the current evaluation

- Inspect both source and availability times and compare actual accepted references with the raw submitted event. Before availability the event may be audited while the evaluator reports UNKNOWN. At availability a LEVEL can pass while an EDGE can still require fresh baseline and a new crossing.
- [Session 185](../../.ai-context/phases/phase-03/2026-12-18-185.md) fixes B occurrence strictly after A, and does not resolve the earlier-occurrence/late-availability policy or production transport.

## TS-03-186 — Market originals in a Mixed frame must come from one coherent cut

- Use the exact frame and reference versions, not the latest Market rows, when inspecting history. An independently committed update between two reads must not make one committed Mixed frame combine old and new originals. Verify a fresh reader at the same eligible time separately from the older transactional read.
- [Session 186](../../.ai-context/phases/phase-03/2026-12-18-186.md) is a bounded real PG17 fixture read-cut test, not a distributed transaction or production stream guarantee.

## TS-03-187 — Distinguish Market publication from the accepted Mode receipt prefix

- Check the durable receipt order and exact original ID/hash for each point. A newer Market head must not replace an earlier already accepted reference before its own Mode receipt. An out-of-session result or input-quality label is not a fresh evaluated trading condition.
- [Session 187](../../.ai-context/phases/phase-03/2026-12-18-187.md) checks ordinary two-series synthetic intake and exact history/retry, not broader Publisher losslessness or external transport.

## TS-03-188 — Healthy storage does not make every original eligible

- Check the individual original’s approval/quality qualifiers separately from a source grant. A healthy numeric latest original may explicitly be unusable; scope the preview reason, do not substitute an earlier eligible original, and inspect exact persisted evidence for the incomplete frame before accepting the separate recovered input.
- [Session 188](../../.ai-context/phases/phase-03/2026-12-18-188.md) is a synthetic per-original metadata test, not revoked account authority or provider behavior.

## TS-03-189 — Earlier permission success is not current permission-version evidence

- Compare the approved permission version stored in the capture to the current writer-side version and inspect the actual admission receipt and job list. A blocked admission can accompany a retained incomplete capture and does not indicate permission booleans were revoked.
- [Session 189](../../.ai-context/phases/phase-03/2026-12-18-189.md) verifies this on a disposable database and never runs the resulting control collector. Same-key replay reads its canonical recorded receipt, not a new permission decision.

## TS-03-190 — Partial Sequence history is not state that survives a session reset

- Compare the reviewed session cycle and accepted epoch, not the ordinal alone. At the half-open close the event is outside session; missing that event does not let the old prerequisite carry into the next open. Fresh valid B cannot complete an older A stage.
- [Session 190](../../.ai-context/phases/phase-03/2026-12-18-190.md) verifies exact manually supplied ordinary events with deterministic fixture times. It does not prove wall-clock worker recovery, live-provider timing or general late-input policy.

## TS-03-191 — Freshness does not make a previous-cycle original eligible

- Inspect the origin timestamp against the effective reset cycle and calendar separately from earliest availability and TTL. Raw audited input and its stored hash do not establish a consumed observation or a new latch hit.
- [Session 191](../../.ai-context/phases/phase-03/2026-12-18-191.md) provides a matched synthetic control and exact historical retries on isolated PG17, not live delivery or external venue behavior.

## TS-03-192 — A retained Latch does not prove a continuous Wait stayed active

- Compare both the pinned reset-cycle identity and the Wait's start time. Regular-session closure can restart the continuous timer inside the same reset epoch even when legitimate earned Latch state is retained.
- [Session 192](../../.ai-context/phases/phase-03/2026-12-18-192.md) checks isolated ordinary persisted evidence, not execution uptime of the operating Clock job.

## TS-03-193 — A child UNKNOWN must not mask an independent parent Stop

- Check the pinned child version and terminal parent result separately from the version registry head. The presence of a child UNKNOWN projection is not proof Stop failed, and Stop does not imply the child was never evaluated or that a live order was cancelled.
- [Session 193](../../.ai-context/phases/phase-03/2026-12-18-193.md) covers the ordinary synthetic PG case, not committed refresh/capture, a separate child run, or external order handling.

## TS-03-194 — A shared child version is not a shared invocation state

- Compare the parent node path, synthetic child run ID, and own baseline/latch memory separately from the shared child definition ID, version, and approval hash. An unselected or newly selected sibling does not take over the earlier caller’s condition state.
- [Session 194](../../.ai-context/phases/phase-03/2026-12-18-194.md) checks ordinary isolated PG evidence, not operating or committed nested provenance under all branches.

## TS-03-196 — A late Inbox acknowledgement does not belong to a new editor

- Check the captured selected editor and accepted run before applying the response. The new page can keep its local draft while the original owner can still look up the exact A receipt. Do not infer that a response guard cancels the already committed request or changes its worker contract.
- [Session 196](../../.ai-context/phases/phase-03/2026-12-18-196.md) covers ordinary authorized synthetic input, not `/inbox-refresh`, production race behavior, or cross-user authorization.

## TS-03-197 — The scheduled child cutoff is not Clock's actual consumption time

- Compare the canonical schedule and child pin separately from the DB sampled evaluation time. A bounded late consume can clear the expired Latch without a cycle reset or new observation; immutable earlier evidence and next scheduling behavior must be checked independently.
- [Session 197](../../.ai-context/phases/phase-03/2026-12-18-197.md) uses a reconstructed schedule in a disposable DB, not public historical enrollment or an actual service outage.

## TS-03-198 — Archive eligibility can change when a blocking release commits

- Check the actual advisory-lock waiter/blocker and committed reference disposition separately. Successful archival changes the marker for the old version, not the exact stored definition or its existing audit history.
- [Session 198](../../.ai-context/phases/phase-03/2026-12-18-198.md) checks the supported, stopped, isolated use case, not live concurrency or general retention/deletion.

## TS-03-199 — A committed Inbox receipt does not mean a Refresh intent was admitted

- Compare the independent Stop raw/effective state, the generation resolution, and the queue receipt separately. An ordinary missing Stop input fails closed for a new action without itself stopping the run or dropping its later queued event.
- [Session 199](../../.ai-context/phases/phase-03/2026-12-18-199.md) tests an otherwise qualified synthetic acknowledgment, not real source refresh or external order behavior.

## TS-03-200 — A missing worker report does not make a committed G2 eligible again

- Before retry or takeover, independently inspect the Mode receipt/outcome and G2 generation. A terminal committed head and an otherwise queued tail have different recovery rules; a process can exit after durable COMMIT but before printing its report.
- [Session 200](../../.ai-context/phases/phase-03/2026-12-18-200.md) covers a test-owned local subprocess and normal CLI continuation, not a missing wire COMMIT response or real broker behavior.

## TS-03-201 — A queued Refresh response can arrive after the active editor changes

- Check expected editor/run at application of a receipt, and leave server-side generation eligibility and queue persistence unchanged. A durable queued acknowledgment is not a completed Refresh or a worker result.
- [Session 201](../../.ai-context/phases/phase-03/2026-12-18-201.md) compares a genuine original response and current same-context replay in the isolated authorized route; not synchronous Refresh evaluation or real collection.

## TS-03-202 — A committed synchronous Refresh result remains tied to its original editor

- Check both the active run and captured load identity before applying the result or starting dependent Clock/history reads. Suppressing a stale page update does not undo an already committed original evaluation.
- [Session 202](../../.ai-context/phases/phase-03/2026-12-18-202.md) covers a supported no-intent synthetic same-owner result, not worker delivery, real Refresh collection, or operating authorization.

## TS-03-203 — Current Group freshness does not preserve a speed Stop's earlier comparison

- Compare the current frames, old speed prior and pending deadline independently; a raw ready capture is not always eligible for follow-up if Stop coverage is uncertain. Inspect the typed generation/action and stop journal separately from no-intent or no-worker counts.
- [Session 203](../../.ai-context/phases/phase-03/2026-12-18-203.md) is the scoped approved synthetic no-target comparison, not collector acknowledgement or live execution evidence.

## TS-03-204 — An excluded intraday Group member is still a configured member

- Count configured members separately from accepted pairs. Read the exclusion reason without inferring a missing return as zero or displaying a previous price/time. The group-level policy may show UNKNOWN while the retained eligible rows remain individually readable.
- [Session 204](../../.ai-context/phases/phase-03/2026-12-18-204.md) checks the signed, pinned synthetic fixtures and presentation only, not live input availability or trading authority.

## TS-03-205 — An invalid candidate is different from an admitted UNKNOWN observation

- Check whether the authorized writer rejected before storage. An invalid candidate cannot change the Market head or outbox; it is not a stored intent to invalidate an older legitimate value, which remains subject to its usual freshness window.
- [Session 205](../../.ai-context/phases/phase-03/2026-12-18-205.md) checks the supported adapter and existing synthetic roster; it is not a real provider halt or external dissemination test.

## TS-03-206 — Stopping A must not display A as the active run in B

- Compare actual terminal state and audit of the original run separately from the current editor's selection. Client suppression after navigation does not cancel or undo a valid committed Stop.
- [Session 206](../../.ai-context/phases/phase-03/2026-12-18-206.md) covers a test-only same-owner case with one original successful request, not live trading or manual Clock enrollment.

## TS-03-235 — A valid maximum-length Workflow could produce an invalid clone name

- Reproduce from the saved 128-code-point synthetic Workflow v2 via the toolbar `Workflow 복제`, then the normal structural Validate action. Old code appended three points and returned HTTP 200 `invalid_graph`; Save was enabled and the test did not call it on the failing copy. The source v2 and short-clone controls stayed valid; the backend model isolated `name/string_too_long`.
- Reserve suffix space and clip whole code points only in the generated Workflow label. There is no change to Graph validation or the Group editor. JS `.trim()` is not Graph's whitespace contract: preserve BOM and strip eligible NEL padding on the overflow path. Count code points, not UTF-16 units or grapheme clusters.
- The unchanged native regression reaches the success banner and one explicit `expected_version=0` save/reload after rebuilding. The historical parent/child versions, exact typed pin and layout are preserved. Structure validation alone neither resolves dependencies nor grants execution approval. See [Session 235](../../.ai-context/phases/phase-03/2026-12-19-235.md) for the separate initial locator correction, exact bytes, and verification boundaries.

## TS-03-236 — Distinguish confirmation time from server acceptance

- A prior clear reference advisory and an already open confirmation do not reserve archive eligibility. If a legitimate draft starts referencing the target while the dialog is open, reproduce using a separate disposable signed fixture, verify the new draft readback before accepting, then check the real 409 and single automatic advisory fetch. Preserve the original edit and audit separately. This is a serial request observation, not a database concurrency test. [Session 236](../../.ai-context/phases/phase-03/2026-12-19-236.md).
- If the Windows fixture runner cannot create its temp children under an old root `.pytest_cache`, distinguish setup ACL failure before pytest from a product or loopback failure. Use the existing ignored project-local test-results path with fresh explicit TEMP/TMP/basetemp/cache and keep permissions, fixture roles, and test limits unchanged. The exact native suite and static controls then passed.

## TS-03-240 — Empty activation state is optional on the wire

- When an otherwise successful condition-only ordinary evaluation returns 200 in a fixture, an absent `action_activations` field does not indicate a backend/state regression; the current serializer omits this field when empty. Keep required state keys exact, and separately assert that activations are absent or empty instead of indexing that optional field directly.
- The first S240 fixture stopped at this assertion before reaching the cycle reset. The corrected exact PostgreSQL suite passed without product, authorization, timeout, or Windows support changes. See [Session 240](../../.ai-context/phases/phase-03/2026-12-19-240.md).

## TS-03-245 — Shape success is not storage success for an archived child

- Shape validation deliberately does not resolve version pins. A draft pinned to a now-archived exact child v1 can validate structurally yet fail ordinary save with 404. Compare the physical v1 row and lifecycle marker, current visible v2, exact draft pin, and absence of new stored parent rather than assuming latest fallback.
- Initial native fixture exceeded its existing Node subprocess limit without a conclusive blocked step. The later narrower fixture observes actual Chromium request/404/no-store/alert and checks the original route's error bytes independently by the same request ID, rather than requiring browser-side 404-body parse. This passed without raising limits, changing product, or diagnosing a platform defect. See [Session 245](../../.ai-context/phases/phase-03/2026-12-19-245.md).
