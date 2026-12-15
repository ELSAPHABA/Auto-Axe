# Phase 02 — R15 BLS archived CPI actual-vintage qualification (2026-12-15 KST)

## Scope and source selection

- Worker1 in new user-authorized pass at clean main `30fb663`, ahead4 of origin tracking ref; latest functional dbe60b3. Read current CONTEXT, Phase plan §5 P2.2/3/4 and deferral, contracts §§4/6.2/7, Free_Data_Collection §§3/4, latest R15 final review and US_Equity_Witching_Calendar. Preserve actual Treasury, FedWatch, BoE/ECB, revisions, History and other accepted evidence. No new source grants, runtime acquisition or storage, host changes, deployment, commit/push or Docker by worker.
- Highest feasible independent new official actual-vintage proof: BLS archived CPI release. Current parse_bls_actual maps BLS v2 `CUUR0000SA0` to US_CPI (index), with release time null and receipt-based availability. Current latest API cannot establish the originally printed release or its historical availability; archive is a separate evidence path, not inferred from scheduled calendar.
- Official references (public web document check): [BLS archive index](https://www.bls.gov/bls/news-release/cpi.htm), [dated November 2026 CPI archive](https://www.bls.gov/news.release/archives/cpi_12102026.htm), [copyright](https://www.bls.gov/opub/copyright-information.htm), [robots.txt](https://www.bls.gov/robots.txt). BLS copyright describes government-published material as public domain except previously copyrighted photos/illustrations. Wildcard robots group lists no prohibition on this exact archive path. This is source-specific public document evidence, not Auto-Axe operational fetch/storage/trading approval. No guessed endpoint, credentials, redirects, alternate hosts or denied-path retry.
- Other P2.2/3/4: Yahoo real approved fundamentals and adjusted/final bars plus NQ contract/roll/delay remain separate source rights/actual originals gate; regular-session NVDA/QLD transport Phase3. BLS NFP/unemployment and revision chain, BEA/Census/FRED/SEC real actual/vintage remain separate (existing four-source dummy-first development exception unchanged). Exact fixed dated active OCC/CME/Cboe contracts, session/last-trade/settlement and market-wide coverage remain unresolved; prior official calendar/spec cross-check is not active contract proof. No inferred dates or automatic YES/NO. No duplicate prior expiry search or unsupported alternative provider traffic in this pass.

## Actual bounded public evidence

Exactly two direct local HTTPS GETs to the same independently found canonical official dated BLS archive: first structural probe and one post-implementation verification. No cookies, proxies, redirects, retry, credentials, new host configuration, raw response retention or operational storage.

| Session | Result | Original response metadata |
|---|---|---|
| 96101 structural probe | exit0; 8 tables; exact Table1 caption, two-level unadjusted index headers and All items row | HTTP200 text/html, identity, server Date Tue 15 Dec 2026 13:01:39 GMT; 1,375,762 bytes; SHA256 `c2695ca1b91c7db17593d57c91713566b9d3a89ad6665a96ca060413f10f7c73`; no ETag/Last-Modified |
| 91304 qualification after implementation | exit0, same raw bytes digest and length | HTTP200 text/html, identity, server Date Tue 15 Dec 2026 13:03:36 GMT; local receipt 2026-12-15T13:03:35.748895+00:00; no ETag/Last-Modified |

- Actual structure: Table 1 exact CPI-U U.S. city average expenditure category November 2026, base 1982–84=100. `cpipress1.h.1.3` Unadjusted indexes colspan3; `cpipress1.h.2.5` Nov.2026 bound to that group; `cpipress1.r.1` All items. Target cell has those three semantic headers. Distinct from seasonally adjusted percent changes and prior year/month values.
- Actual qualification: `series_id=CUUR0000SA0; observation_month=2026-11; adjustment=not_seasonally_adjusted; unit=index_1982_84_100; archived_index=336.040; release_id=USDL-26-1764; printed_embargo_utc=2026-12-10T13:30:00+00:00; received_at_utc=2026-12-15T13:03:35.748895+00:00; released_at=null; first_seen_at=null; available_at=null; finality_verified=false; current_source_rights=unverified; promotion_authorized=false`. BLS archive release header explicitly 8:30 a.m. ET Thursday December 10, corroborated by URL date and weekday. Embargo is a printed label, not independent evidence of actual contemporaneous availability. Same SHA across two requests does not establish archive immutability, first publication or correction completeness.
- Exact transport for both commands: PowerShell here-string piped to `apps/backend/.venv/Scripts/python.exe -` in repo root. First used stdlib HTMLParser to emit only caption/header bindings and All items row. Second used new qualifier. No response bytes written to disk. Reproducible second command core below (historical evidence, do not rerun solely for counts):

```python
import hashlib,time,json
from datetime import UTC,datetime
import httpx
from autoaxe.domain.bls_cpi_archive import qualify_cpi_archive
url="https://www.bls.gov/news.release/archives/cpi_12102026.htm"
with httpx.Client(trust_env=False,follow_redirects=False,timeout=5) as c:
    with c.stream("GET",url,headers={"User-Agent":"Auto-Axe public archive qualification",
                    "Accept":"text/html, application/xhtml+xml","Accept-Encoding":"identity"}) as r:
        print("status",r.status_code,"date",r.headers.get("date"),"media",r.headers.get("content-type"),
              "encoding",r.headers.get("content-encoding","identity"),
              "etag_present",bool(r.headers.get("etag")),"last_modified",r.headers.get("last-modified"))
        if r.status_code!=200 or r.headers.get("content-type","").split(";")[0].lower() not in (
            "text/html","application/xhtml+xml"
        ) or r.headers.get("content-encoding","identity").lower()!="identity":
            raise SystemExit(2)
        raw=bytearray();deadline=time.monotonic()+20
        for chunk in r.iter_raw():
            raw.extend(chunk)
            if len(raw)>4_000_000 or time.monotonic()>deadline:raise SystemExit(3)
        print("bytes",len(raw),"sha256",hashlib.sha256(raw).hexdigest())
        try:print(json.dumps(qualify_cpi_archive(bytes(raw),url,datetime.now(UTC)),sort_keys=True))
        except ValueError as exc:
            print("qualification_failed",str(exc));raise SystemExit(4)
```

## Implementation and verification

- New `apps/backend/src/autoaxe/domain/bls_cpi_archive.py`: standalone bounded UTF8 text/HTML table qualification, exact HTTPS archive URL/date and explicit embargo identity, correct ET DST/weekday/release identifier year, observation month before release month, exact Table1 title/base and unique semantic header/row/cell binding. Reject missing/ambiguous/invalid fields rather than selecting another column or assuming a release time. Only explicitly printed three-decimal positive unadjusted index accepted; future embargo/naive receipt rejected. No EventRevision creation, source grant, integration with scheduler or promotion, no time/TTL changes. Conservative observed HTML layout; other legitimate layouts/missing values/exceptional releases may fail closed. This is an identity check, not an authenticity proof against arbitrary supplied HTML, and not a complete historic-vintage adapter.
- New offline CLI `apps/backend/src/autoaxe/entrypoints/bls_cpi_archive_audit.py` requires explicit lawfully retained local file, canonical source URL and independently recorded receipt, bounded read (4MB+1), redacted failure, emits evidence metadata/selected public index only. No network, DB or write path. Receipt and origin require independent provenance review; CLI does not sign or certify supplied evidence.
- New synthetic tests `apps/backend/tests/test_bls_cpi_archive.py`: semantic table identity, previous vs target month/NSA vs percent, exact URL and weekday, DST, missing/duplicate/conflicting values and markup, size/encoding/future/naive time and CLI rejection. No actual HTML fixture published.
- Session63797 initial scoped `.venv/Scripts/python.exe -m ruff format ...`, Ruff check, `pytest tests/test_bls_cpi_archive.py -q --tb=short -p no:cacheprovider` 23 pass/1.12s; mypy1 source success. All exit0.
- Session67658 after offline CLI: Ruff check/format pass; `pytest tests/test_bls_cpi_archive.py tests/test_phase2_official_macro.py tests/test_phase2_official_releases.py -q --tb=short -p no:cacheprovider` 50 pass/1 fail, 4.02s. Failure sole CLI fixture byte hash mismatch: Windows text write translates LF to CRLF; semantic metadata identical. Corrected only synthetic fixture to write exact bytes; no runtime hash tolerance or other guard changes. mypy2 source pass. Batch exit1 retained.
- Final session69771 same scoped Ruff check, format --check 3 files, same 3-file pytest 51 passed/3.27s, mypy2 source success, all exit0. Backend workdir apps/backend. New suite 24 tests incl CLI, other 27 existing macro/release tests. No provider GET after post-implementation pass; no Docker/integration DB test. Raw data not saved/added to repo; only selected public evidence and metadata in this log.

## Remaining gates

- Actual BLS archive Table1 identity sample passes and establishes one published-vintage candidate. It does not establish true first release time, first-seen/available timestamps as of historical decision, actual revision chronology, BLS API agreement at original time, full economic metrics or operational rights. Independent reviewed capture and current grant, source-specific retention and exact PIT/revision model required before promotion. No backdated ledger entries.
- P2.2 approved equity original/finality and P2.4 exact dated active contract/session/settlement/coverage rights remain as prior matrix. P2.3 partial new actual proof only. Phase2 VALIDATION_PENDING / R15 OPEN / P2-DEFER-01..06 mandatory / Direct default / Pool NO-GO / LIVE OFF, no Phase3 start. Prime owns overall integration and publication. Worker made only new files above and this log, no commit/push.
