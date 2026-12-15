# Phase 02 — R15 P2.2 original adjusted equity bar evidence (2026-12-15 KST)

## Scope / rights / entry

- Worker1 authorized follow-up at clean main `b2d984c`, origin tracking equal at entry. Re-read latest CONTEXT, PHASE_PLAN §5 P2.2 and deferred requirements, final review, contracts §§4/6/8, data-collection and source policies, [Yahoo valuation/MA specification](../../../docs/indicator-collection/YFinance_Valuation_and_Moving_Averages.md), [source validation](../../../docs/indicator-collection/YFinance_Data_Validation.md), existing equity_http/equity_yahoo/equity_worker/history_candidates/confirmed_cache/calendar/feature code. Preserve all accepted tests/evidence; regular-session equity price transport Phase3, not a new Phase2 blocker.
- Existing Yahoo HTTP adapter explicitly states that locked yfinance implementation paths are not official public authorization; express prior permission for exact paths and adjustment generation must be independently reviewed and digest-pinned. Current policy does not permit using yfinance, chart endpoint, another host, public history page, a substitute feed or previous WS receipt as a rights workaround. Prior actual 1Hz sampler/volume receipt is not actual finalized daily OHLCV or adjustment evidence. No new provider GET or web extraction undertaken.
- Presence-only PowerShell check of AUTOAXE_YAHOO_HTTP_CONTRACT, AUTOAXE_YAHOO_HTTP_CONTRACT_SHA256 and AUTOAXE_MARKET_RUNTIME_DSN all False. No env values, credentials or raw protected data printed. `.phase0-cache` filename/size inventory found earlier FedWatch/Toss evidence and probes, no retained equity chart originals. No attempt to access provider account, start existing DB, or create operational permission. No actual raw source/hash for this task.
- Current runtime `ApprovedHTTP.final_sessions` maps symbol/date to reviewed reference; calendar close and date reference alone do not cryptographically bind a particular returned revision. Source publication time remains unknown and historical backfill validity false. Existing runtime guards unchanged. New audit ties future legitimately retained original bytes to exact independently reviewed evidence and does not create runtime grants.

## Implementation

- New `apps/backend/src/autoaxe/entrypoints/equity_bar_audit.py` standalone offline CLI and pure qualifier. Requires independently pinned evidence manifest (max256KB) and exact raw response SHA256 (max1MB), strict UTF8 JSON/no duplicate keys/nonfinite numbers, registered symbol and exact existing chart URL, <=600 calendar-day span, explicit receipt/review/cutoff order, per-session original/adjusted close and finality references, independently reviewed calendar version, regular-session/adjustment/rights/reviewer references. Explicit reviewed timestamp convention regular_open (09:30 ET) or local_date_label (00:00 ET); cannot infer which convention applies to real provider. Reject missing/extra session rows, unreviewed calendar, original capture before any included scheduled close, invalid OHLCV, null rows, mismatched raw/adjusted close or order.
- Cross-checks actual production chart_rows adjustment math (adjusted close/raw close factor for O/H/L; original integer volume unchanged), history_candidates (receipt, null source_event_at, no historical backfill), confirmed_cache and feature_snapshot. Requires full contiguous covered interval, not arbitrary partial series. Calendar schedule is not live exchange-status proof; explicit independent finality and regular-session evidence is still needed. The qualifier's temporary ApprovedHTTP is only an in-memory adapter input after local evidence verification; no callable transport, DB, network or reusable permission output.
- Conservative offline availability is max(receipt, review)=review timestamp, never historical session close. Checks zero candidate availability immediately before review and full supplied session coverage at review. This is in-memory simulation of the audit evidence boundary, not a production ledger read, proof of contemporaneous historic data availability, or change to actual runtime PIT policy. Feature validity applies to supplied interval only, not freshness or actual current decision readiness. New output is safe summary, hashes, times, counts and feature names (no prices, raw bytes, evidence references or stageable rows). Explicit source_authenticity_verified=false, current_rights_verified=false, actual_provider_finality_independently_verified=false, historical_backfill_valid=false, promotion_authorized=false. Hashes establish integrity against independently known bytes, not authenticity or license.

## Future authorized input / executable operator procedure

1. Obtain express provider/market-data permission covering exact existing Yahoo chart path, exact NVDA/QLD daily regular-session bars, retention/adjustment use and appropriate source grant. Verify current scope/expiry/source rights independently via existing source inventory/approval process; review the documented HTTP contract, do not use this audit to manufacture a contract. Without verified permission/retention stop here.
2. From a lawful, independently authorized single response retain exact original UTF-8 JSON bytes (not reserialized, rounded, copied UI, adjusted CSV or yfinance-reconstructed response) only where retention is explicitly allowed. Retain request identity and exact inclusive ET start/end bounds, status/media/receipt UTC, raw SHA256 and independent provenance. Existing documented chart parameters period1 ET start midnight, period2 day after end midnight, interval=1d, includePrePost=false, events=div,splits, includeAdjustedClose=true. No new direct request command is authorized by this log. No provider cookies/account material in evidence.
3. Independent reviewer checks provider's explicit finality for each included exact bar/version, regular-session scope, adjustment generation and raw vs adjusted closes/corporate-action evidence, reviewed calendar version, actual receipt >= scheduled close (including half-day), and records actual independent review time. For 200-session SMA and EMA warmup use complete >=200 reviewed sessions in bounded interval, with same adjustment generation. No close-only or date-only guess. If actual originals or any evidence are missing, stop or qualify only a separately justified shorter complete interval (not full warmup).
4. Create local private manifest with exactly following fields. Example shape uses placeholders, not real evidence and not a permission grant; fill exact actual facts and one row for every reviewed open session in interval. Independently pin the completed manifest bytes after review. Do not put protected originals, evidence references or manifest into Git.

```json
{
  "version": 1,
  "raw_sha256": "<exact-original-sha256>",
  "symbol": "NVDA",
  "source_url": "https://query2.finance.yahoo.com/v8/finance/chart/NVDA",
  "start": "<YYYY-MM-DD>",
  "end": "<YYYY-MM-DD>",
  "received_at": "<actual-offset-aware-receipt>",
  "reviewed_at": "<actual-offset-aware-independent-review>",
  "rights_evidence_ref": "<verified-rights-reference>",
  "reviewer_ref": "<independent-reviewer-reference>",
  "regular_session_evidence_ref": "<source-session-scope-reference>",
  "adjustment_evidence_ref": "<source-adjustment-reference>",
  "adjustment_generation": "<reviewed-generation>",
  "timestamp_basis": "regular_open",
  "sessions": {
    "<YYYY-MM-DD>": {
      "finality_ref": "<exact-bar-finality-reference>",
      "raw_close": "<independently-reviewed-decimal-string>",
      "adjusted_close": "<independently-reviewed-decimal-string>",
      "calendar_version": "<reviewed-calendar-version>"
    }
  }
}
```

5. Offline from repository root, only after actual authorized inputs exist:

```powershell
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.equity_bar_audit --chart-file '<private-original-chart.json>' --evidence-file '<private-reviewed-manifest.json>' --evidence-sha256 '<independently-pinned-manifest-sha256>' --cutoff '<offset-aware-audit-cutoff>'
```

Use existing independently reviewed calendar manifest path/SHA pair only if needed; otherwise bundled known calendar. Do not create a new calendar or adjust clock to pass. CLI exit0 means supplied evidence structure/integrity/normalization/cache consistency, never current operating grant or source finality certification. Missing/inconsistent input exits nonzero with redacted message. Review the actual rights, capture provenance, finality and correction chronology separately; only existing approved production path may collect/store. For a later corrected or adjusted generation, create a separate exact capture/manifest with actual new receipt and review, never overwrite or backdate earlier evidence. Cross-capture revision chronology and true historical PIT remain separate.

## Actual verification and hashes

- New tests only: `apps/backend/tests/test_equity_bar_audit.py`, synthetic bytes/metadata; complete 3-session interval across Thanksgiving/weekend/early close, 200-session interval all 13 features valid, exact raw/manifest pin tamper, wrong source/symbol/adjustment evidence/calendar version, reversed/missing/null bars, invalid original OHLCV, fractional volume, zero adjustment, receipt before close, missing per-session proof, future review cutoff, exact early close boundary, offline CLI success/redacted failure. All invented test data; no replay of already accepted tests.
- Exact command batch from apps/backend (session39767):
  - `.venv/Scripts/python.exe -m ruff format src/autoaxe/entrypoints/equity_bar_audit.py tests/test_equity_bar_audit.py` -> 2 files reformatted, exit0.
  - `.venv/Scripts/python.exe -m ruff check src/autoaxe/entrypoints/equity_bar_audit.py tests/test_equity_bar_audit.py` -> All checks passed, exit0.
  - `.venv/Scripts/python.exe -m pytest tests/test_equity_bar_audit.py -m 'not integration' -q --tb=short -p no:cacheprovider` -> **23 passed in 2.03s**, exit0.
  - `.venv/Scripts/python.exe -m mypy src/autoaxe/entrypoints/equity_bar_audit.py` -> Success: no issues found in 1 source file, exit0.
- Working file SHA256 via Get-FileHash -Algorithm SHA256: audit `6a1d2de3153cb77d7101d2d065ba72bca616ddcefa9c53a02e8df5b9766be120`, tests `eb5f2c6e23cda18c1e353716a60de4a8b52faff16b8a6f8bedf9a2fbbd5d7d62`. git diff --check exit0 (tracked concurrent modifications by prime/other worker, LF/CRLF warnings; untracked new files checked by Ruff). No test failure in scoped batch. No Docker calls, DB connection, new source grants or data storage; no commit/push, shared docs/auth/runtime or previous BLS files touched.

## Remaining blockers

Real exact authorized NVDA/QLD adjusted final bars, actual regular-session inclusion, provider adjustment/corporate-action vintage and correction chronology, real receipt/review evidence and current rights/operating permissions remain absent. This closes a reproducible offline qualification procedure gap only, not actual source acceptance. Actual provider data cannot be fabricated from fixtures or alternate source. Phase2 VALIDATION_PENDING / R15 OPEN / Linux P2-DEFER mandatory / Direct default / Pool NO-GO / LIVE OFF. Prime owns integration/final context and publication.
