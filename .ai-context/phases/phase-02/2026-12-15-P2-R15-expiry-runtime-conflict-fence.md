# Phase 02 — P2-R15 expiry runtime conflict fence

## METADATA

- Repository ELSAPHABA/Auto-Axe; branch main; logical worker1 session 2026-12-15-expiry-runtime-conflict; KST. Entry HEAD `f6547cb`, clean main equal to local origin tracking ref. Prime owns publication; worker has not committed or queried remote.
- P2.4 conflict fence: VERIFIED (unit and actual disposable PG17 integration, scoped only). Phase2 VALIDATION_PENDING/R15 OPEN. P2.2 actual approved source/finality remains blocked.
- Read [CONTEXT](../../CONTEXT.md), [PHASE_PLAN](../../../docs/development/PHASE_PLAN.md), [expiry specification](../../../docs/indicator-collection/US_Equity_Witching_Calendar.md), [prior offline evidence audit](2026-12-15-P2-R15-expiry-cross-document.md), [offline CLI](2026-12-15-P2-R15-expiry-evidence-offline-cli.md), [equity audit](2026-12-15-P2-R15-equity-bar-evidence.md).

## TASK

Compare offline qualification with actual capture/review/storage/PIT and implement a concrete missing fence, not another audit-only tool. Targeted unit and disposable integration test. Preserve legacy independent manual-review and source-rights contracts.

## USER SPECIFICATION

- New pass at f6547cb or later; own P2.2/P2.4 runtime integration gap. Find actual hash/grant/review/adjustment-generation fence defect; implement and test. No Yahoo/exchange traffic without explicit rights, no inferred approval; no rework accepted scope without new defect. No shared docs edits, commit/push. Dedicated PHASE_LOG_TEMPLATE-format log.
- Coordinate Docker with prime before any container test, no simultaneous heavy workload. No container launched before express allocation. All nonintegration invocations explicitly exclude integration marker. Current task supersedes earlier offline-only restriction only for this scoped runtime change.

## CURRENT STATE

- P2.2: existing approved HTTP manifest uses date-specific finality references and adjustment generation, explicit receipt/close/calendar/cache fences. Exact original bytes audit exists; runtime v1 contract does not hash-bind each original bar. This is a remaining possible extension, not a new source approval. No change in this worker pass to legacy equity runtime, accepted tests or rights.
- P2.4: discovered concrete runtime defect by reading expiry_store/query_expiry and expiry_api/classify_reviewed. Current grant, independent review and latest observed revision fences already exist; however, different evidence keys for the same exact source-local contract can contain contradicting checked facts and still publish a definitive witching event. Prior offline audit catches these contradictions, runtime family YES/NO classifier did not. Also product-session DTE ignored explicit last-trade date absent from reviewed calendar.

## ARCHITECTURE / DECISIONS

- Extract existing explicit date/timestamp/settlement-basis consistency logic into shared domain `consistent_contract_dates`; offline audit uses same logic, no duplicated qualification. Apply runtime only to positive records of same source_id/family/contract_ref, selected at PIT cutoff and latest reviewed revision by existing classifier/ledger. Do not conflate different products, source-local IDs, or absent precision. Contradictory effective/nominal session, last-trade, processing, settlement or basis facts and differing visible grant versions mark affected sessions conflicted, affected family UNKNOWN, event PENDING. Preserve family-wide negative coverage rules and existing YES/NO conflict handling.
- Do not change submission/review storage, reject legacy date-only positive evidence, require new independent document counts, auto-approve any source, or infer same contract across providers. Preserve contradictory records and corrections as auditable evidence rather than discard or change them. Independent review and current permission remain existing requirements; this is a read/promotion-boundary conflict fence, not proof of actual exchange data.
- Runtime API suppresses individual calendar/trading DTE for conflicting same-contract facts; reviewed metadata remains visible for inspection. Individual trading DTE also refuses explicit last-trade date within calendar coverage but absent from session list. If one document omits this date while another establishes the contradiction, all same-contract trading DTEs become null. Missing calendar coverage retains existing DTE policy; calendar contradiction suppresses trading DTE, not independent reviewed expiry classification. Aggregate DTE already requires no conflict and matching non-null counts.
- No schema migration, additional grant, source request, clock relaxation or runtime ledger mutation beyond existing review path.

## DONE

- `expiry_evidence.py`: shared ContractDates, consistent_contract_dates and conflicting_contracts; classifier uses visible latest revision groups. `expiry_cross_document.py`: existing offline checks reuse shared facts without tightening completeness. `expiry_dte.py`: individual consistency and explicit last-trade calendar check. `expiry_api.py`: per-contract DTE suppression, including sibling-document calendar contradiction. `test_expiry_runtime_conflicts.py`: 9 targeted unit tests, 1 marked disposable integration test.
- Unit cases: nominal/session/timestamp/processing/basis conflict, prior cutoff vs later checked conflict vs corrected revision, distinct contract not conflated, legacy missing precision preserved, explicit calendar omission, direct production API function with mocked authority/read transport preserving contradictory metadata and suppressing DTE. No source values or new approvals.
- Actual PG17 integration executed after explicit prime allocation, session45082 exit0. Existing disposable DB provision, roles, synthetic storage-only grants for OCC/CME/Cboe, submit and independent review, read query at actual DB cutoffs, conflict quarantine of classification, revision correction, historical cutoff retained, current revoke denies historical display. Before/after inventories identical; no Testcontainers entries retained. Docker slot released to prime.

## FAILED / UNRESOLVED

- Actual Yahoo adjusted/final original bars and actual exchange contract/settlement/rights remain unavailable. No provider requests. P2.2 runtime versioned per-bar hash fence discussed with prime as potential subsequent scope, not implemented here.
- Scoped git diff/stat inspected; ancillary rg command in session77456 returned exit2 because apps/backend/alembic/versions was not actual path (no modification/impact). No scoped test failures.
- Disposable PG verification passed after explicit allocation; scoped synthetic data only. No independent qualified Linux/time/production authority acceptance. Two dependency deprecation warnings (Starlette TestClient httpx and testcontainers.postgres), not test failures.

## FILES

Working SHA256 from Get-FileHash, session24293:

| File | SHA256 |
|---|---|
| apps/backend/src/autoaxe/domain/expiry_evidence.py | c7b998e5caf77fe1c13582a84c8350a0a792e1044d6a185f95d364628c598be9 |
| apps/backend/src/autoaxe/domain/expiry_cross_document.py | 8976f1db11e4e23e504c3000f616f0a5a9204fd8fc3ffeb5310a884fdb56eee0 |
| apps/backend/src/autoaxe/domain/expiry_dte.py | 9468c55ebd3309e4f5a870f698d22c8612840081bb1d433d45ae5d22f1b57dfe |
| apps/backend/src/autoaxe/adapters/expiry_api.py | ecc8c2ecc81f38a38ab2fa3748043cb192deda3a21e671d4a5a1c79b0b4b054f |
| apps/backend/tests/test_expiry_runtime_conflicts.py | 7b94ff057b659b4ed1eb9b5f0a9bc9a82e073025375edc24cd51b4f5ff3371db |

## VERIFICATION

Commands executed from apps/backend:

| Requirement | Command/environment | Result | Remaining |
|---|---|---|---|
| Shared conflict logic and changed-scope regression | Session66118: `.venv/Scripts/python.exe -m pytest tests/test_expiry_runtime_conflicts.py tests/test_expiry_cross_document.py tests/test_expiry_dte.py tests/test_phase2_expiry_evidence.py -m 'not integration' -q --tb=short -p no:cacheprovider` | 37 passed,2 deselected,1 existing Starlette warning in5.02s, exit0 | Actual exchange rights/data |
| Final API sibling calendar fence | Session62937: `.venv/Scripts/python.exe -m pytest tests/test_expiry_runtime_conflicts.py -m 'not integration' -q --tb=short -p no:cacheprovider` | 9 passed,1 deselected,1 warning in3.12s, exit0 | Actual exchange rights/data |
| Actual disposable PostgreSQL17 review/PIT/grant | Session45082: `.venv/Scripts/python.exe -m pytest tests/test_expiry_runtime_conflicts.py::test_reviewed_contract_conflict_runtime_pit_and_grant_disposable -m integration -q --tb=short -p no:cacheprovider` | 1 passed,2 deprecation warnings in27.07s, exit0 | Scoped synthetic rights only |
| Resource inventory / cleanup | Sessions60661 (before) and29935 (after): `docker ps --format '{{.ID}} {{.Image}} {{.Names}}'`; `docker ps -a --filter 'label=org.testcontainers=true' --format '{{.ID}} {{.Image}} {{.Names}} {{.Status}}'` | Both exit0; unchanged existing proxy896b6c4e392a and anisettea98ec17dc03f; no Testcontainers entries before/after | Docker slot released |
| Static | Sessions66118/62937: Ruff format then check scoped 4 source files+new test; mypy on 4 source files | All checks passed / mypy success, exit0 | No schema changed |
| Diff | Session24293 `git diff --check -- apps/backend/src/autoaxe/domain/expiry_evidence.py apps/backend/src/autoaxe/domain/expiry_cross_document.py apps/backend/src/autoaxe/domain/expiry_dte.py apps/backend/src/autoaxe/adapters/expiry_api.py` | exit0, LF/CRLF notices only; new test formatted/linted | Git integration prime |

## ENVIRONMENT / GIT STATE

- Native Windows checkout, current backend .venv. Entry clean f6547cb; other concurrent changes in official releases/document/SEIBro/PizzINT/web and generated contracts belong to prime or worker2. This worker only edits four scoped source files, new test and this log. No commits/push, no actual operating provider rights or credentials used.

## AGENT STATE

- Existing worker1, no additional spawn. Prime notified of concrete defect, implementation, exact tests; explicitly allocated first released Docker slot and instructed prioritize P2.4 without optional equity fingerprint. Single integration executed then slot released promptly. Worker2 owns separate scope. No source traffic.

## NEXT

1. Prime integrates scoped files, independent review, publication. Current source permission, real exact exchange settlement and adjusted bars remain separately gated. No additional worker Docker runs required.

## SESSION HISTORY

- Entry inspection f6547cb, scoped conflict defect identified, prime notified and Docker allocation requested.
- Session66118 initial shared change unit regression pass. Session62937 final API sibling-document DTE targeted tests pass. Session24293 scoped hashes and diff check pass.
- Prime allocated Docker; inventory60661 no prior testcontainers; integration45082 passed 1/1; inventory29935 same existing resources, no testcontainers. Prime notified immediately slot released. Final scoped implementation verified.

## 기록 체크

- [x] Existing context and related specifications checked.
- [x] New instructions and unchanged approval scope preserved.
- [x] Implementation, results, limitations and next command recorded.
- [ ] Shared troubleshooting/context updated by prime (worker prohibited from shared docs).
- [x] No secrets or original provider payloads.
- [x] Actual scoped integration verified after allocation.
- [ ] Publication verified by prime (worker prohibited commit/push).
