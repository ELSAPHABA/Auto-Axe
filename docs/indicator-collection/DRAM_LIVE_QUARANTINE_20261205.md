# DRAMeXchange — live Linux quarantine integration (2026-12-05 KST)

Historical result at mapping version 1. On 2026-12-06 KST the user explicitly
configured USD/module. See [the subsequent USD promotion verification](./DRAM_USD_PROMOTION_20261206.md)
for the current mapping and publication behavior. The original source-unit
evidence and earlier quarantine-only result below remain unchanged.

## Actual provider and parser

- Fixed public homepage https://www.dramexchange.com/ via the existing IP-pinned
  Scrapling FetcherSession, HTTPS certificate validation and no redirects.
- Initial live HTTP 200, 183,112 bytes. No login, paid page, chart/history endpoint
  or browser fallback. The HTML contained Module Spot Price and both exact DDR5 rows.
- The public DOM contains td.tab_title header cells, nested item text, a section
  Last Update label followed by a Price Notice link, and duplicate table IDs
  elsewhere. Scope the table to its own Module Spot Price section.
- Corrected reviewed_dom.py to support the observed td headers and exact optional
  notice suffix, retaining unique selectors, required headers, positive numeric
  prices, two exact rows and GMT+8 validation.
- New reviewed selector example: docs/examples/dram-dom.contract.example.json.
  Its permission version, evidence and expiry are deliberately invalid
  placeholders, not an approved grant.
- Source display was 2026-11-23 14:40 GMT+8 (06:40 UTC, 15:40 KST), not the
  acquisition date. The two candidates retained this same original timestamp.
  At acquisition this was about twelve days old. No newer publication claimed.
- The public table and corroborating TrendForce public price page did not
  identify an explicit currency/price unit for these two module values.
  Both candidates retain unit=null, unit_verified=false. Do not infer USD/module
  from the numeric values, chip price tables or membership subscription currency.
- Provider terms: https://www.dramexchange.com/About/TermsOfUse. Automated
  recurring use/storage, downstream use and redistribution require separate
  policy review; the disposable test grant is not provider permission.
  No provider raw HTML or prices are committed.

## Live Linux test

apps/backend/tests/test_dram_live_disposable.py uses explicitly opted-in images:
autoaxe-dram-linux:verified (scraper target, static path) and
autoaxe-dram-backend:verified (backend target). Debian Linux non-root,
read-only root filesystem, temporary TLS identities and PG17 disposable DB.
The real scheduler CLI, TLS broker and unmodified worker CLI run in separate
containers sharing the temporary PG container network namespace. Worker mounts
only its CA, client identity and reviewed contract, not the DB DSN or server key.
This is not proof of the production restricted egress or actual EC2/RDS network.
The browser-capable Compose worker target was not rebuilt/tested in this scope.

Real HTTP capture -> parse -> mTLS -> ops.scrape_results:
one quarantined job with two real candidates, payload SHA-256 verified;
both source timestamps preserved, both values positive, two manual_required
health entries, zero market.observations. Immediate scheduler/worker retry
not due/idle. Persisted next_due_at is at least 86400 seconds after scheduling
(completion can extend the fence).

Independent test review with a synthetic USD/module assertion was rejected by
promote_reviewed: verified source units required. The actual automated series
catalog still has unverified units. Authenticated owner snapshot returns HTTP
200, no_data/null for both series, manual_required collector status; unauthenticated
snapshot 401, history empty. This is a successful quarantine and safe-publication
guard test, not successful promotion or market price publication.

The next due date was simulated in the disposable DB only. A synthetic HTTP 429
with Retry-After 90000 was passed through the real mTLS failure route. The circuit
and delay were persisted, further scheduling blocked, the earlier quarantined
result retained and market observations still zero. No actual provider denial
was induced. No system clock or source timestamp changed.

Initial two live integration attempts reached quarantine but exposed incorrect
test assumptions (exact one-day interval instead of a lower bound, and review
time taken only from the slightly ahead container DB). Final test uses the
existing conservative host/DB clock review pattern and minimum interval.
All disposable containers were removed on exit.

```powershell
docker build --target scraper -t autoaxe-dram-linux:verified -f apps/scraper/Dockerfile .
docker build --target backend -t autoaxe-dram-backend:verified -f apps/backend/Dockerfile .
$env:AUTOAXE_TEST_DRAM_LINUX_IMAGE='autoaxe-dram-linux:verified'
$env:AUTOAXE_TEST_DRAM_BACKEND_IMAGE='autoaxe-dram-backend:verified'
& apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_dram_live_disposable.py -q -s --tb=short
```

Final actual result: DRAM_LINUX_LIVE_QUARANTINE_PASS 2;
PUBLICATION_BLOCKED_UNVERIFIED_UNIT; 1 passed, 2 warnings, 43.14s.
Scraper regression: 99 passed, 1 skipped, 24 warnings; mypy 17 source files passed.

## Deployment status

Technical live intake/quarantine and source-specific parser integrated.
Publication/normal market observation and production activation remain blocked:
explicit provider unit evidence, source permission/adapter grant, current
versioned reviewed selector contract, independent review, restricted production
egress and actual DB configuration are needed. The existing daily polling and
manual review policies are unchanged. No actual 24-hour rollover or weekly
update/revision publication tested. Do not use a manual series or set a fictitious
unit to bypass this block. Source data must not be used for automatic trading.
No CME direct capture was performed.
