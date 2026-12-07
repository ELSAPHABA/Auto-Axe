# Phase2 — 2026-12-08 FedWatch 실수집 결과의 운영형 DB 경로 연결

## METADATA / USER REQUIREMENT

- 사용자 현재 지시: **"좋아요. 실수집 데이터의 운영 DB 통합을 진행해 주세요."** 직전 명시 변경은 **FedWatch 최신성은 마지막 정상 스크래핑을 기준**으로 판단, CME 미국 현지시간 `Data as of`를 억지로 verified `source_event_at`에 입력할 필요 없음. `source_event_at=null`은 시험 데이터가 아니라 원본 이벤트 시각을 별도로 신뢰 검증하지 않는 기존 데이터 모델의 상태다. 정상 검증된 수집 결과의 사용을 방해하지 않는다.
- 시작 Git: `main` HEAD `352243484b7a2be928626c33abd4b904363546d2`, clean, origin/main보다 2 커밋 앞섬. 참조: [2026-12-08 단발 CN 원본 확보](2026-12-08-fedwatch-cn-live-once.md), [Phase 2 원래 운영 절차](../../../docs/user-guide/PHASE2_OPERATIONS.md), [FedWatch 지표](../../../docs/indicator-collection/CME_FedWatch.md). `AGENTS.md` / Phase plan 검토.
- 범위: 기존 CN 실사이트 1회 수집물 그대로 재사용, **새 CME 네트워크 요청 없음**, 운영 수집 시나리오에서 요구하는 승인·검수·조회 경로는 유지. 임의로 운영 DB 사용자/권한을 만들어 버리지 않음. 자동매매/외부 배포/원격 Push 없음.

## ACTUAL OPERATIONAL ENVIRONMENT PREFLIGHT — BLOCKED

- `AUTOAXE_SCRAPE_BROKER_MARKET_DSN`, `AUTOAXE_MARKET_READ_DSN`, `AUTOAXE_APP_RUNTIME_DSN`, `AUTOAXE_SCRAPE_DOM_CONTRACT`, `AUTOAXE_FEDWATCH_EGRESS_VERIFIED`, `AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED` 현재 세션 모두 미설정; 루트 `.env.phase2` 없음.
- `docker ps -a`: 기존 `autoaxe-seibro-local-postgres-1` 컨테이너는 36시간 전 종료 상태, 다른 Phase0 Seibro proxy와 독립 타 프로젝트 컨테이너는 여전히 사용 중. 중지된 로컬 DB가 **운영 DB라는 입증도 없음**. 재가동하거나 새 운영 DB라고 가정하지 않는다.
- 무쓰기 운영 사전 점검: `apps/backend/.venv/Scripts/python.exe scripts/phase2_ops.py --profile fedwatch --profile fedwatch-archive preflight` → **exit1**, `Phase 2 operation refused: operational environment file missing`. `python -m autoaxe.entrypoints.fedwatch_status` → **exit1**, 환경 DSN 없음. 이 차단은 공급자 권한·운영 DB 연결·OIDC/eBFF 검증이 끝났다는 뜻이 아니다.
- **판정: 실제 존재하는 운영 DB에는 이번 세션에서 접근/쓰기하지 못함. 따라서 운영 반영 완료나 실제 운영 배포 완료라고 주장할 수 없다.** 이 부분은 접속 가능한 실제 `.env.phase2` 및 제한된 운영 네트워크, 승인된 source grant/adapter grant, 독립 검수자 접근이 필요하다.

## REAL CAPTURE / INTEGRITY

- Git ignored existing result `.phase0-cache/fedwatch-cn-live-result.json` SHA256 **`239897b68c62d121b453dec0ff1358e9172c6629fc725f94710f4e63f2d2d85a`**, audit `.phase0-cache/fedwatch-cn-live-attempt.json` SHA256 `57d9b2968664ab9787c0f5367cbb6eb6b7724910ceb331d5bba231915f5d89d8`, original `daily/2026-12-07.json` SHA256 `97e031bcecce62e0549a1924e3b9302eb59eca3e57edd738739853c110617d34`.
- Actual browser CAPTURE: `2026-12-07T15:57:24.161669Z` (2026-12-08 00:57:24.161669 KST), source `https://www.cmegroup.cn/fed-watch/`, 8/8 unique FOMC meetings, 48 target rate bins, current target **375–400 bps**, value `100.0`. Original `source_event_at=null`, `quality=manual_review_required`, `automated_trading_allowed=false` intentionally not changed. Provider's displayed `7 Dec 2026 09:45:59 CT` remains independent reference metadata, not freshness admission key.
- Captured program 8/8 succeeded and contract integrity crosschecked. Since this capture is now old relative to the import moment, any **new import** has to preserve actual artifact time evidence separately. Existing backend review broker sets observation `received_at=broker submitted_at`, *not original capture time*. The original scrape time is pinned by artifact/audit; this limitation is documented and replay is bounded to <24h, only while future meetings are valid.

## IMPLEMENTATION

1. `apps/scraper/src/autoaxe_scraper/fedwatch_import.py` — narrowly scoped **one-time verified local artifact staging**, not a new browser/provider collector. Checks three exact immutable known SHA256 digests, published CN parent source, capture/audit timestamps, 8 strictly increasing meeting dates, 48 fully matching normalized bins, current target/summary. **24h age maximum**, no already-past meeting, fail closed if any mismatch.
   - `--preflight --capture-dir .phase0-cache` validates proofs with **no HTTP/DB access**. Live locally exit0: `capture_proof_valid=true`, 8 meetings, captured_at UTC, no broker request.
   - `--execute --capture-dir <readonly-dir> --confirm-capture-sha256 <exact sha>` requires manually acknowledged fixed SHA and already configured private mTLS broker client identity; uses existing **scheduled-only claim/heartbeat/result** to **quarantine only**. No DB credentials inside worker, no source grant creation, no automatic reviewer, **no auto-promotion or CME requests**. Broker/scheduler still enforce independent source fetch/storage, permission_version, adapter grant, 24h capture-start quota, lease. Explicit one-shot only. Local `--execute` *without* SHA confirmation exits2 before broker contact.
   - **Quota subtlety:** existing backend `claim` conservatively records a start even for replay; therefore this *no-new-CME-request* replay still consumes 1 durable scheduled `ops.fedwatch_capture_starts` slot. It cannot silently bypass source rate budget. Running the importer twice in separate approved scheduled jobs can create separate review records, therefore operator must not do that; test verifies one job and subsequent no-job rather than pretending global snapshot-digest dedupe is present.
2. `apps/backend/tests/test_fedwatch_real_capture_disposable.py` — opt-in `AUTOAXE_TEST_FEDWATCH_CAPTURE_IMPORT=1` (never in default unit suite); original real artifact from Git ignored cache, unmodified. Real **disposable PostgreSQL17** with migration, ephemeral source/storage grant ONLY in fixture DB and correct 21600s independent adapter grant. Actual TLS/mTLS loopback broker, real operator `stage_once` claim/heartbeat/result, Quarantine, independent fixture reviewer proof `ops.scrape_reviews`, real `promote_reviewed` to ledger with stable payload canonical hash, repeated promote returns duplicate, `fedwatch_status` verified receipt, distinct Owner OIDC session and nonOwner/private API 401/403, Owner 200 and exact 8×48 distribution. No operating DB/real provider fetch. The real snapshot cannot be replayed as live direct indicator after its earliest meeting has passed; test explicitly skips later rather than falsifying the clock or changing recorded FOMC dates.
3. `apps/scraper/tests/test_fedwatch_import.py` — four fast synthetic/no-network tests: pinned actual artifact + expiry, proof tamper failure, stage-one claim/heartbeat/result with no retry/auto-promotion, no scheduled job → no submission.
4. Docs and logs updated; normal `fedwatch-worker` production capture pipeline unchanged. No DB migration or other series touched.

## VERIFICATION

- `apps/scraper/.venv/Scripts/python.exe -m autoaxe_scraper.fedwatch_import --preflight --capture-dir .phase0-cache` → **exit0**, `capture_proof_valid=true; meetings=8; database_write=false; broker_request=false`.
- Same command `--execute` with no `--confirm-capture-sha256` → **exit2 before network**.
- Initial new disposable test revealed two **test-only** errors: first `fedwatch_status()` called after a statement inside the same PG transaction (requires `SET TRANSACTION ... READ ONLY` first); moved status to fresh connection. Second test wrongly required raw Decimal string `100.0` to match BFF normalized `100`; switched to Decimal numeric equality, preserving source numeric meaning.
- After fixes first **real pinned artifact + mTLS broker + PG17 + Owner API E2E**: **1 passed / 18.70s / 2 dependency deprecation warnings**. After connecting the new real importer function to E2E: **1 passed / 22.18s / same two dependency deprecation warnings**, output `FEDWATCH_REAL_CAPTURE_DISPOSABLE_E2E_PASS` + SHA, 8 meetings, 48 rows, `operational_db_written=false`.
- Dedicated importer unit `pytest apps/scraper/tests/test_fedwatch_import.py -q` → **4 passed / 0.30s**; Ruff check for affected files passed; broader regression and final git state recorded separately on completion.
- This is **real provider-origin data** through **real isolated broker/database infrastructure**; not a real production DB write, not authorized-live data publication. No new provider call, no production source permission or commercial redistribution granted.

### FINAL FULL REGRESSION / STATIC GATES

- Backend full non-integration: `apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests -q -m 'not integration' --tb=short` → **672 passed, 61 integration deselected, 2 preexisting Starlette/testcontainers warnings / 28.50 s** (the new actual-capture PG17 test is opt-in, run separately above).
- Scraper full non-integration: `apps/scraper/.venv/Scripts/python.exe -m pytest apps/scraper/tests -q -m 'not integration' --tb=short` → **293 passed, 2 skipped, 104 lxml deprecated `strip_cdata` warnings / 216.61 s**. During Playwright test cleanup two nonfatal `TargetClosedError` destroyed/pending-task notices appeared; test exit **0**, independent CME external requests **0**.
- Backend Ruff check passed, format **375** files checked, mypy **178** source files no errors; scraper Ruff check passed, format **35** files checked, mypy **19** source files no errors. Backend `PYTHONPATH=apps/backend/src python -m autoaxe.adapters.schema --check` → **`contract schemas checked`**.

### SESSION 76 DOCKER RESOURCE SAFETY

- Inspected **all running/stopped containers** and images before cleanup; found the same **16 pre-existing containers** (2 running: `autoaxe-seibro-egress-proxy` and unrelated `anisette`; 14 stopped including `autoaxe-seibro-local-postgres-1` and other-project `dockvue` services). **58** distinct images, **0** dangling images. Ephemeral PG17 Testcontainers instance from this session had exited and been disposed; no session-owned orphan identified.
- Executed safe **`docker image prune --force`**, result **0 B reclaimed**. Re-inspection: **16 containers, 2 running, 58 images, 0 dangling**, unchanged. No `-a` prune, no delete/stop of unrelated or historical containers/volumes.
- `git diff --check` passed; Windows `core.autocrlf` informational LF→CRLF warning only.

## REMAINING OPERATIONAL STEPS

- Existing production `.env.phase2`/mTLS broker/Market DB credentials, approved source fetch+storage, independent restricted CN egress and adapter grant must be set up by authorized operator. No credentials/keys must be pasted in logs or Git.
- Execute ordinary `fedwatch-status`, operational preflight; ensure one scheduled source job and no other worker concurrently claims it, and 24h quota. In private trusted scraper worker environment, read-only mount preserved SHA-pinned three files and run one-shot `autoaxe_scraper.fedwatch_import --execute ... --confirm-capture-sha256 <sha>`. If snapshot age>24h / 2026-12-09 FOMC has passed, **do not replay**; use newly authorized live browser collection instead.
- Importer returns `staged_job_id` and quarantined result, NOT published observation. Independent reviewer verifies trusted artifact/provenance and approves via existing privileged review flow. After review, only existing `scrape_scheduler_cli promote <job_id>` can insert. Verify `fedwatch-status` integrity, one observation, Owner API auth and current source. Preserve quality `manual_checked`, null source event timestamp and explicit nontrading restriction. No automatic trade or public redistribution.
- Phase 2 remains `VALIDATION_PENDING` until independent real operating gates passed, regardless of test success.
