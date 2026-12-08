# Shared CI repair — TS-02-63 and TS-03-89 (2026-12-08)

## Scope
User approved fixing both hosted CI failures and continuing Phase2. Baseline main 3065b6876627ce67d70a6f08ba7bfdf5d4dee858. Recovered existing uncommitted eleven test changes and R01 audit; inspected actual diffs, completed outstanding validation. No production source, permissions, raw capture, original hashes or future-event guard changed in this repair.

## Implementation and evidence
- TS-02-63: test_fedwatch_import.py resolves a checkout-relative optional capture directory without indexing a nonexistent ancestor. Only two raw-capture-dependent tests skip if unavailable; independent broker tests and new layout regression still execute. No raw data packaged into CI.
- TS-03-89: all ten affected publisher PG17 tests use a test-only event_clock monkeypatch before immutable Outbox INSERT, preserving real database identity and canonical digest generation. Fixed XNYS simulation, source times, store clock and emitted envelope now coherent even after 2026-12-07. No production guard or persisted original is rewritten; genuine PostgreSQL lock/process/commit behavior retained.
- Actual isolated Docker Chromium CI-equivalent build/run: focused 3 passed, 2 skipped (missing raw capture); full 295 passed, 2 skipped, 111 warnings in 170.68s, exit0. Playwright cleanup TargetClosedError messages after successful exit, historical known warning; not claimed absent.
- Actual ten changed backend PG17 integration tests: 10 passed, 2 warnings in 307.53s, exit0 (all ten formerly failing cases).
- Actual full backend nonintegration: 672 passed, 61 deselected, 2 warnings in 26.86s; backend Ruff check and 375 files format check, scraper Ruff check and 35 files format check succeeded. Backend mypy 178 source files, generated contract schemas check, scraper mypy 19 source files all succeeded.
- Session76 cleanup: checked 16 existing containers (2 running, 14 stopped); no disposable container left. Test-only image autoaxe-scraper-ci-repair:local unused, removed by exact tag; 59 unique images -> 58. Dangling-only image prune reclaimed 0B; no existing service removed or stopped.
- R01 [source matrix](2026-12-08-P2-R01.md) completed as documentation audit, not global Phase2 acceptance. Historical BEA/Census/FRED/SEC fixture-first authorization preserved.
- Hosted CI and full fixture-compose workflow not revalidated on this repaired commit yet. Local focused verification is VERIFIED; hosted CI gate remains pending. No new provider, operating DB, broker, LIVE or deployment. Phase2 VALIDATION_PENDING, Phase3 IN_PROGRESS. Next: R02 source contract alignment; hosted verification requires publishing the repair in authorized scope.

## Subsequent hosted verification (2026-12-08)
- Published commit c53e211c7848c01282846350c571d07f9d4c5963; [Actions #157](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/48008773895) completed SUCCESS; all four jobs success. Actual backend log 716 passed, 17 skipped, 31 warnings in 342.34s; isolated Chromium 295 passed, 2 skipped, 111 warnings in 134.62s. Previous TS-02-63 and TS-03-89 hosted failures now resolved and verified. This supersedes the pending-hosted-status paragraph above, not previous historical facts. No new provider or production authorization. R02 changes have separate evidence.
