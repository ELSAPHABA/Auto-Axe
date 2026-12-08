# Phase 3 — repository re-entry and acceptance audit (2026-12-08)

## METADATA
- Repository https://github.com/ELSAPHABA/Auto-Axe; branch main; inspected remote and local baseline `aea3d2ec631285bc1a3d00678e1fc2a4feffd0c5`; 2026-12-08 KST. Local checkout confirmed clean and equal to origin/main and actual remote before documentation write.
- Phase3 **IN_PROGRESS**, not VERIFIED; latest hosted CI failed. This is a diagnostic/status audit, not Session94 implementation.
- [CONTEXT](../../CONTEXT.md), [log template](../../PHASE_LOG_TEMPLATE.md), [Phase plan §6](../../../docs/development/PHASE_PLAN.md), [Session93](2026-12-07-93.md), [implementation](../../../docs/development/PHASE_03_IMPLEMENTATION.md), [Workflow specification](../../../docs/function/trading-workflow.md), [Group specification](../../../docs/function/stock-groups.md), [Workflow engine](../../../docs/tech-stack/workflow-engine.md), [contracts](../../../docs/tech-stack/contracts.md), [security](../../../docs/tech-stack/security.md), [troubleshooting](../../../docs/troubleshooting/phase-03.md).

## TASK / USER SPECIFICATION
- User requested accurate current status of unfinished Phase2/3 based on actual repository, original requirements and verified results; maintain persistent detailed progress, errors and decisions. Retry interrupted documentation storage using existing configured Git identity without unrelated unfamiliar contact data. No source code changes or runtime operations requested in this retry.
- One Owner, DRY_RUN only, separate market/app/mode role boundaries, immutable originals and canonical receipts, Stop-first FIFO, fail-closed source/permission/provenance checks. No real broker/order/provider/PAPER/LIVE, new operating supervisor or deployment authorization. Preserve Session76 targeted disposable/dangling cleanup at every development session end (never image prune -a); no Docker action in this documentation-only audit.

## CURRENT STATE — P3.1–P3.8
| Work package | Dated implementation/test evidence | Outstanding acceptance |
|---|---|---|
| P3.1 groups | Versioned definitions, pinned references/snapshots, Group/Mixed receipt handling and disposable PG coverage | Full CRUD/clone/import/export/deletion and UI acceptance evidence not closed |
| P3.2 versioned graph | Typed graph, immutable execution hashes, Owner-locked Run enrollment | Full node/port/ref/approval lifecycle and editor E2E acceptance |
| P3.3 evaluator | Durable Run state, receipt/outcome/checkpoint, single-writer and Stop-first paths | Whole node catalog/runtime and all replay/branch/failure semantics |
| P3.4 stateful | Source version/gap/cadence/Stop-first and calendar conditions in scoped tests | All latch/continuous/session reset and time-boundary variants |
| P3.5 reuse/dependencies | WorkflowCondition, pinned histories, Group/Scalar/Mixed proofs | Full nested lifecycle, reference deletion races, UI acceptance |
| P3.6 refresh/safety | Original hashes, independent Stop, audit, rollback/duplicate/lock/restart recovery | Authorized continuous runtime/source refresh, operating recovery and multi-day proofs; current CI regression |
| P3.7 editor/monitor | Existing API/view/UI support, fixture tests | Full React Flow editor, monitoring and browser acceptance evidence |
| P3.8 DRY_RUN E2E | Owner session/CSRF → publisher-fenced Run → Stop terminal; isolated Action attempts 0 | Whole UI/API/engine round trip and full Linux CI acceptance; no broker by design |

This table summarizes acceptance coverage rather than declaring the listed implementations absent. Per-contract code/test traceability and actual test evidence remain necessary before marking a work package VERIFIED.

## LAST DEVELOPMENT SESSION / HISTORICAL EVIDENCE
- Session93 commit 2401b0f; not an unfinished BSOD session. Historical Windows standalone disposable PG17 1 passed/29.74s, post-BSOD focused 4 passed/102.32s, nonintegration 656 passed/59 deselected and Ruff/format/mypy/schema passed. Actual two separate OS coordinators under server-observed PostgreSQL Lock, holder termination, six unique global Journal/Inbox/Ack originals, independent per-Run Receipt/Outcome/Stop/Completion hashes, Action attempts 0. BSOD cause unknown. Only proven orphan test container/volume removed at that time; all other services preserved.
- Current source `entrypoints/workflow_publisher_recovery_once.py` defines explicit eight stages preflight/receive/ack/capture/stop/audit/complete/verify, max two attempts, max four reference pages, narrow transient SQLSTATE retry and disposable guard. This is manual one-shot development harness, not production scheduler/supervisor, global atomic commit or broker integration.
- Verified current test source exists: `test_workflow_publisher_concurrent_coordinators_db.py` and test worker, uses genuine Owner session, disposable DB, real OS processes/PG contention and synthetic time; previous local results valid for their exact date/environment.

## FAILED / UNRESOLVED — TS-03-89 (NEW HOSTED CI)
- [Actions #155](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47996798664) on baseline aea3d2e: contracts-backend full suite **10 failed / 706 passed / 17 skipped / 30 warnings in 406.17s**. All 10 Publisher PG17 integration failures returned HTTP409 `market outbox reference mismatch` at Owner enrollment/setup where 200 expected. Affected files under apps/backend/tests:
  - test_workflow_publisher_backend_termination_db.py:272
  - test_workflow_publisher_concurrent_coordinators_db.py:272
  - test_workflow_publisher_lock_timeout_db.py:272
  - test_workflow_publisher_multi_page_resume_db.py:282
  - test_workflow_publisher_multi_run_recovery_db.py:270
  - test_workflow_publisher_owner_stop_e2e_db.py:259
  - test_workflow_publisher_postcommit_restart_db.py:271
  - test_workflow_publisher_process_contention_db.py:272
  - test_workflow_publisher_process_restart_db.py:271
  - test_workflow_publisher_recovery_once_db.py:266
- **Evidence-based diagnosis, not yet regression-verified fix:** tests freeze `simulated = datetime(2026,12,7,20,15,tzinfo=UTC)`; replace `workflow_market_ingress.market_snapshot` and `workflow_store.db_now`, plus host datetime in fixture. However production `market_store.emit` uses `event_clock(conn)` = SELECT current_database(), clock_timestamp() for immutable Outbox `committed_at`. `workflow_market_ingress.read_reference` raises that exact conflict if `event.committed_at > now` (also checks identity/version/source). Hosted failure 12/8 05:53 UTC is after frozen fixture time. Test-only update of observations.ingested_at does not change immutable Outbox committed_at. The common time inconsistency matches the observed failures; do not assert corrected CI or every predicate observed independently before rerunning.
- Correct fixture-only time model so real event committed_at is not future relative to synthetic evaluation, with session/holiday/TTL and ordering preserved; consider coherent controlled test clock and add regression against date advancement. Do NOT relax production future-original guard or rewrite immutable original rows/hashes to fake success. No fix applied.
- Independent Phase2 CI blocker (TS-02-63): FedWatch importer container test path IndexError #153–155. #155 frontend and secret-scan green, entire CI not green. [Phase2 audit](../phase-02/2026-12-08-phase2-repository-audit.md).

## VERIFICATION / ENVIRONMENT
| Check | Evidence | Result |
|---|---|---|
| Remote branch/local worktree | GitHub main; git status, rev-parse and ls-remote | clean local main at aea3d2e, origin and remote equal |
| Prior Windows Session93 PG17 | dated log | focused 4 passed, 656 nonintegration passed |
| Actual hosted backend #155 | job log | 10 failed, 706 passed, 17 skipped |
| Actual hosted compose #155 | job log | collection failure |
| New code/test/DB/Docker operation | none | NOT RUN; runtime/Docker state unknown |

## NEXT / DECISIONS
- Suggested next authorized development task: narrowly fix TS-02-63 and TS-03-89 while retaining fail-closed immutable source/Stop-first checks; rerun isolated affected PG17 cases, full backend, container scraper, full hosted CI. Do not repeat old Session93 solely due to historical interruption; repair the current regression.
- Then audit P3.1–P3.8 requirements against code and tests and select genuine remaining gap for Session94; no new session started. Phase2 remains VALIDATION_PENDING independently; new operating provider, DB or real broker not authorized.
- Prior dated evidence retained; this audit supersedes any inference that latest CI is green. Separate [troubleshooting](../../../docs/troubleshooting/phase-03.md) entry and CONTEXT link. No new application, migration, source or settings changes; documentation commit recorded by Git history.
