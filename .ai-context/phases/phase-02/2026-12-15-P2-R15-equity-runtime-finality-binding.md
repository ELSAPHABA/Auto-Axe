# Phase 02 — P2-R15 exact equity bar runtime finality binding

## METADATA

- ELSAPHABA/Auto-Axe, main, base HEAD `f6547cb24ff4adcf0d722d016a7884502dd2cc49`, 2026-12-15 KST, worker1 follow-up in same run. Concurrent prime/worker2 changes preserved. Scoped runtime binding VERIFIED (synthetic HTTP + disposable PG17); actual provider source acceptance BLOCKED. Phase2 VALIDATION_PENDING / R15 OPEN.
- [CONTEXT](../../CONTEXT.md), [PHASE_PLAN](../../../docs/development/PHASE_PLAN.md), [equity source contract](../../../docs/indicator-collection/YFinance_Valuation_and_Moving_Averages.md), [prior evidence audit](2026-12-15-P2-R15-equity-bar-evidence.md).

## TASK / USER SPECIFICATION

- Explicit follow-up authorization: close actual P2.2 v1 date→reference finality hole; strict backward-compatible v2 exact per-session original OHLCV+adjclose+timestamp fingerprint and adjustment-generation binding; v1 remains usable for permitted fetch/summary but cannot newly finalize. No historical ledger rewrite, no unrelated direct candidate/legacy fixture invalidation.
- Integrate actual chart_rows → history_candidates → store/cache, offline audit in-memory exact review; test changed row under same generation and stale grants. No provider I/O, no inferred rights. Coordinate Docker with prime, scoped integration and impacted R03 test only. Dedicated log, no shared docs or commit/push.

## CURRENT STATE / ARCHITECTURE / DECISIONS

- Verified code defect: date-only finality reference was sufficient for any future changed original row on the same session under an unchanged generation. Actual approved source rights and exact original bars still unavailable. No Yahoo/exchange traffic or actual provider material handled.
- `equity_finality.py` provides FinalBarReview and shared exact fingerprint functions. SHA256 over UTF-8 canonical JSON (sorted keys, compact separators, ensure_ascii=false) of version integer2, symbol, currency USD, interval 1d, adjustment_generation, integer epoch-second timestamp, open/high/low/close/volume/adjclose as canonical decimal strings. Canonical numeric equality (e.g. 100.000 and 100) is intentional, not byte-identical JSON spelling. Decimal parsing retains exact original number values; duplicate JSON keys/nonfinite constants rejected for daily chart HTTP and offline audit. Other Yahoo transports unchanged.
- Existing digest-pinned HTTP manifest supports version1 (same fields/date→ref, original <=65536-byte limit), version2 (<=1MB for 200-session warmup of both symbols, <=2000 session reviews per registered symbol). Both exact endpoint paths, expiry, grant reference and generation remain required. Strict extra/duplicate fields, canonical dates, review SHA lowercase, evidence and generation validation. In v2 final_sessions per session must contain exactly evidence_ref, original_bar_sha256 and adjustment_generation; latter equals top-level generation. v1 exact map empty, date refs never produce provider_final=true on new chart rows. Direct constructor retains legacy fourth positional map; explicit exact reviews are separate fifth argument. Existing non-daily consumers continue compatible. No operational approval inferred.
- Chart computes fingerprint on original numeric fields (not adjusted output) and marks final only if exact review and generation match. Invalid OHLCV rejected; changed valid original or missing review remains nonfinal and history_candidates skips it. Successful binding carries finality_binding_version=2, original_bar_sha256, reviewed_bar_sha256, original_session_timestamp (session label, not source event), normalized_bar_sha256, finality_grant_ref, plus existing adjustment_generation/provider_final_evidence. Normalized hash binds normalized OHLCV, source-local symbol/session, original/review hashes, original timestamp, generation, finality/grant refs; no raw provider payload or extra original unadjusted OHLCV retained.
- history_candidates validates v2 binding and timestamp consistency before normalizing, preserves marker/hash metadata; receipt-time availability and null source_event_at unchanged. Store verifies bound hash, value and current capture_permission_version / grant reference after source lock and gate. Worker verifies exact reviewed bar before staging, checks active grant and contract expiry before requests and final commit, records capture version. Cache/display paths validate new binding metadata; older unmarked direct/internal/legacy rows retain previous validation, no migration/rewrite. Explicit new review replacing an old same-day exact hash/ref/generation excludes that bar from current worker cache planning; original expected EMA seed computed first, unrelated rows unaffected. Historical ledger visibility remains governed by original PIT and permission rules, not rewritten by config change. A newly reviewed corrected capture can append using existing revision machinery.
- Offline equity_bar_audit retains prior exact raw bytes/manifest pin and reviewer checks, derives transient v2 exact review map from the independently pinned original, uses same production decoder/fingerprint/normalizer/cache. Does not output reusable grant or operational contract. Hash binding verifies consistency of supplied evidence and normalized record, not authenticity, actual finality or source rights. Trusted legacy direct candidate interfaces remain intentionally compatible; markerless historical data not retroactively certified as v2. No new DB schema, provider grant or policy exception.

## DONE / FILES

| Scoped file | Final working SHA256 (session23761) |
|---|---|
| apps/backend/src/autoaxe/domain/equity_finality.py (new) | a9ecca9fc5341af2bcaa9608453253397d77a835ec67a65b6fb8682e18f6e194 |
| apps/backend/src/autoaxe/adapters/equity_http.py | a86abb6b134815240e5d226d67ed275e0bbbdb2050c8d266bdee3d8b030091b4 |
| apps/backend/src/autoaxe/domain/equity_samples.py | 862f575180beb8fb8ba56d258b3cd561dff1f57bd8afe283f82670765f3163b6 |
| apps/backend/src/autoaxe/domain/equity_cache.py | d1f148c03bc3d7393934509174b1330a5853e134ec5ebb7fb660d0cfb62f60e1 |
| apps/backend/src/autoaxe/application/equity_worker.py | 1b0ddb77eec3034f07233f84a074aaa2cacf3985c40a37ffd6330d7567cd679e |
| apps/backend/src/autoaxe/infrastructure/market_store.py | 444e7ab8c001938463f92d814d318148e0ac8764ecb3c506d6eb32c8ef03d39b |
| apps/backend/src/autoaxe/entrypoints/equity_bar_audit.py | e8b462e589c8e9b628699cc82da772a042ecad2ebfa278ba23ffb4c44a6e66f7 |
| apps/backend/tests/test_equity_finality_binding.py (new) | d2637721f32c472b6dd985c8807cd2600b0ef038e908afc787bd64e2b16b5b45 |
| apps/backend/tests/test_equity_cache_http.py | e036344a043c4d3b29b3609a86f45664b9bf2a70be3d9ecfaf2508c897941e32 |
| apps/backend/tests/test_equity_daily_owner_disposable.py | f62186d02753646c241b4f097e5f76ab5f3070afe09a53228b1ac8006ca442ba |

- New targeted tests cover legacy file load/no finality, pinned v2 manifest and invalid generation/hash/schema, mutation of each original field including timestamp and adjusted close, numeric representation canonicalization, normalized hash tampering, preserved legacy reads, independent SHA canonical vector. Narrow PG17 test executes actual daily_symbol through httpx.MockTransport and current storage/fetch grant; exact reviewed row stored, changed second row under same generation excluded, old capture refused on grant rotation, active-version cache empty. R03 daily-owner fixture updated to explicit per-session synthetic exact reviews and existing 400-bar ledger/feature/owner/API path verified without browser.

## VERIFICATION

All commands from apps/backend unless stated. No integration command launched before express prime allocation.

| Requirement | Command / session | Actual result |
|---|---|---|
| Initial changed-scope | 38735 `.venv/Scripts/python.exe -m pytest tests/test_equity_finality_binding.py tests/test_equity_cache_http.py tests/test_equity_bar_audit.py tests/test_phase2_equity.py -m 'not integration' -q --tb=short -p no:cacheprovider` | 58 passed,1 deselected/2.28s; mypy7 pass; batch exit1 due two Ruff imports |
| Static correction | 60662 Ruff check --fix two scoped files; format --check ten files | exit0, two imports fixed, formatted |
| Shared strict decoder follow-up | 6520 same scoped pytest + mypy7 | 58 passed,1 deselected/2.84s; initial Ruff E501 before formatter, batch exit1; format fixed |
| Static final before timestamp | 69904 scoped Ruff check and format --check | exit0, ten files |
| Explicit timestamp preservation | 22438 `.venv/Scripts/python.exe -m pytest tests/test_equity_finality_binding.py -m 'not integration' -q --tb=short -p no:cacheprovider` and scoped Ruff/mypy3 | 12 passed,1 deselected/1.76s; exit0 |
| New actual disposable PG17 | 5072 `.venv/Scripts/python.exe -m pytest tests/test_equity_finality_binding.py::test_bound_daily_runtime_disposable -m integration -q --tb=short -p no:cacheprovider` | 1 passed/35.14s,1 dependency deprecation warning, exit0 |
| Impacted R03 owner integration | 86308 `Remove-Item Env:AUTOAXE_R15_EQUITY_BROWSER -ErrorAction SilentlyContinue; .venv/Scripts/python.exe -m pytest tests/test_equity_daily_owner_disposable.py::test_equity_daily_volume_and_regular_price_owner_e2e -m integration -q --tb=short -p no:cacheprovider` | 1 passed/68.76s,2 dependency deprecation warnings, exit0; no browser |
| Final changed-scope regression | 11187 same four-file nonintegration pytest | 58 passed,1 deselected/1.56s, exit0 |
| Final static | 11187 Ruff check/format --check scoped ten files, mypy seven production files listed above | all pass, exit0 |
| Scoped diff/hash | 23761 Get-FileHash -Algorithm SHA256 scoped ten files; git diff --check scoped tracked files | exit0, LF/CRLF notices only |

- Container inventory before9048 and after21713: `docker ps --format '{{.ID}} {{.Image}} {{.Names}}'` and `docker ps -a --filter 'label=org.testcontainers=true' --format '{{.ID}} {{.Image}} {{.Names}} {{.Status}}'`. Both exit0, identical existing proxy896b6c4e392a and anisettea98ec17dc03f, no Testcontainers rows. Both integration tests sequential under prime allocation after its slot release. Docker returned promptly; no host/network/operating container modification.
- Final scoped check passed, no runtime test failures. Ruff initial formatting/import issues preserved above; no weakened validation to pass.

## NEXT / FAILED / UNRESOLVED

- Future independently approved runtime manifest format: same fields as v1 except version=2 and final_sessions per symbol/day object `{"evidence_ref":"<independently reviewed exact finality reference>","original_bar_sha256":"<exact original fingerprint>","adjustment_generation":"<same as top level>"}`. Build exact fingerprint from lawfully retained original review only, independently pin full manifest SHA as before. No source refetch, approval manufacturing, historical backdating, or retention outside granted scope. Existing offline audit command may validate supplied originals; it is not a grant issuer. Source rights and true actual source-finality evidence remain blockers; current phase status unchanged. No broad regression/production deployment or Phase3 activation by worker.
- No shared docs or commits/push; prime integrates and records final publication. Current authority actual source and independently qualified Linux remain separate.

## AGENT STATE / SESSION HISTORY

- Reused worker1, no spawn. Prime directed mandatory binding after P2.4 proof; held Docker while prime sustained DB test ran, then explicit allocated sequential new test and impacted R03. Prime informed of result and release. No new data permission or operational request.
