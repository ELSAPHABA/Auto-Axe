# Phase 02 — R15 P2.4 executable reviewed expiry evidence preflight (2026-12-15 KST)

## Scope and implementation

- Additional authorized worker1 task at HEAD `b2d984c069d594c4ed64f1a31f4bac12cbd84471`. Existing `expiry_cli.py` submits/reviews through runtime DSN, not an offline audit. Prior `expiry_cross_document.audit_contract_evidence` has no CLI. Preserve prior qualified evidence and domain tests, no repeat source search or provider requests, no restricted exchange fetch, no runtime writes/permissions, Docker or commits.
- New `apps/backend/src/autoaxe/entrypoints/expiry_evidence_audit.py` exposes the existing domain preflight. One explicitly supplied local bundle, bounded 256000 bytes, independently pinned exact lowercase SHA256. Existing `strict_json` rejects duplicate keys and nonfinite numbers before Pydantic strict JSON validation. Reuses `Contract`, `UtcTime`, `ReviewedExpiryView` and `ExpiryClaim`/`ReviewedExpiry`; calendar wrapper mirrors `ProductSessionCalendar` with strict types and length bounds. Extra fields and derived dashboard fields rejected, records 1–32, calendar sessions 1–800; caller must independently select authorized current reviewed revisions. Calls existing `audit_contract_evidence` unchanged; no new qualification algorithm.
- Prints only hash/cutoff/document count/missing fact names/completeness and existing false authenticity, rights and promotion flags. No contract IDs, source URLs, dates of individual events, source references or payload echoed. Exit0 complete preflight; exit3 valid but incomplete (JSON report identifies missing evidence); exit1 malformed/unreadable/hash mismatch/conflicting evidence (fixed redacted stderr, no stdout); argparse usage exit2. No DB, network, credentials, or evidence output file. The CLI imports existing view models but invokes no operational services.

## Future authorized procedure

Select independently reviewed current revision evidence for one exact standard contract from lawfully retained sources. Review current provider rights, source authenticity, calendar completeness, last trade/session/settlement, review provenance, and permission version separately. Do not extract or persist original material prohibited by provider. This CLI does not prove these rights or authenticate original source documents. If exact source facts are absent, leave fields null rather than guess. A known date without exact time remains date-only; no family-wide conclusion follows.

Create a private JSON bundle (do not commit) with exactly:

- `version`: integer 1.
- `as_of`: actual explicit offset-aware cutoff ISO timestamp (UTC recommended).
- `records`: list of 1–32 objects containing `claim` (existing `ExpiryClaimView` schema), `revision` (positive integer), `first_seen_at` and `available_at` (offset-aware timestamps), `permission_version` (positive integer). Use actual independently reviewed records, not synthesized confirmations. Do not include derived dashboard fields. The claim fields are candidate_date, family, source_id, evidence_key, status, session_date, contract_ref, nominal_expiry_date, last_trade_at, processing_at, settlement_at, settlement_basis, source_url, evidence_ref, family_coverage; optional last_trade_date, processing_date, settlement_date. Dates use YYYY-MM-DD. Required nullable fields must be present, null if not known.
- `calendar`: null if unavailable, otherwise reviewed product calendar object with source_id, family, contract_ref, permission_version, coverage_start, coverage_end, sessions (ordered unique date list), available_at (actual review timestamp), evidence_ref. Calendar source document verification is external; the existing domain object does not contain its source URL.

Independently pin exact reviewed bundle bytes and run from repository root:

```powershell
apps/backend/.venv/Scripts/python.exe -m autoaxe.entrypoints.expiry_evidence_audit --evidence-file '<private-reviewed-bundle.json>' --evidence-sha256 '<independently-pinned-lowercase-sha256>'
```

Compare digest to independent review record, not a freshly computed self-asserted approval. A complete consistency preflight is only a check of supplied evidence metadata; it cannot establish current rights, source authenticity, actual finality, latest ledger revision or operational DTE/witching confirmation. Missing evidence produces exit3, conflicts exit1. No new provider collection, grant or promotion authorized.

## Verification

- New `apps/backend/tests/test_expiry_evidence_audit.py` uses only synthetic data from existing domain test fixture; actual child-process invocation tests positive, incomplete, conflicting/hash mismatch, malformed/duplicate-key/nonfinite/non-UTF8/oversized data, strict types, timestamps, derived fields, invalid scope/calendar and redacted failures. Existing domain tests not rerun separately.
- Exact commands (apps/backend, session19175 exit0):
  - `.venv/Scripts/python.exe -m ruff format src/autoaxe/entrypoints/expiry_evidence_audit.py tests/test_expiry_evidence_audit.py` → 2 files reformatted, exit0.
  - `.venv/Scripts/python.exe -m ruff check src/autoaxe/entrypoints/expiry_evidence_audit.py tests/test_expiry_evidence_audit.py` → all checks passed, exit0.
  - `.venv/Scripts/python.exe -m pytest tests/test_expiry_evidence_audit.py -m 'not integration' -q --tb=short -p no:cacheprovider` → **22 passed in 42.13s**, exit0.
  - `.venv/Scripts/python.exe -m mypy src/autoaxe/entrypoints/expiry_evidence_audit.py` → success 1 source file, exit0.
- Working file SHA256: CLI `1f8ad86fdea6c3da2872331b91bbbe6e2683db364a8f0170a9ed2302cba58164`; test `d056b15e33ee770ff52550efbd46c2839d02b10ba5ce75440e69e91aa9677d70`. git diff --check exit0, concurrent tracked LF/CRLF warnings only; untracked new files checked by Ruff.
- No provider requests, raw actual input, Docker, DB connection, operational permission changes, commits or push. No errors in scoped tests. No change to earlier BLS/equity/expiry runtime/domain or shared docs.

## Remaining blocker

Actual independently verified exact standard contract/session/last trade/settlement and calendar/source permissions remain unavailable. CLI closes the later executable offline validation gap only, not actual P2.4 source acceptance. R15 OPEN/Phase2 VALIDATION_PENDING, no new exemption. Prime owns integration and publication.
