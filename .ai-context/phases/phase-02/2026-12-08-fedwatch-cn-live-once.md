# Phase 2 — 2026-12-08 CME FedWatch 중국어 포털 1회 실제 수집 성공

## METADATA / USER REQUEST

- **사용자 지시:** "좋아요. 테스트를 1회 시도해 주세요." 직전 브리핑의 제안대로 **공식 중국어 포털을 첫 시도로 선택**. **이번에는 실사이트 직접 수집을 1회만** 수행하며 한국어 포털 추가 시도·실패 후 재시도·상시 가동·운영 DB 쓰기·실거래 금지. Asia/Seoul 2026-12-08, 시작 HEAD `08a3ca103a888e0845d4aa67f4c5d479e884655f`, `main` clean, `origin/main`보다 1 commit ahead.
- Source parent: `https://www.cmegroup.cn/fed-watch/`; QuikStrike iframe path `https://cmegroup-tools.quikstrike.net/User/QuikStrikeTools.aspx` (**query/session identifiers are never reported/committed**). Current native v6 renderer `apps/scraper/src/autoaxe_scraper/fedwatch_native.py`, opt-in CLI `scripts/fedwatch_live_capture.py --portal cn --execute` (Headless).
- Previous actual partial result on 2026-12-06: rendered parent/iframe/probability table, 163 browser requests, **3 meetings completed then `SchemaChanged("FedWatch selected meeting did not update")`**, no accepted result. After that date 30-second meeting wait, displayed-date-only verification, bounded N-1→N retry, EASE/frame/table resilience were implemented but not actually tested live. See [previous investigation](../../../docs/indicator-collection/CME_NATIVE_BROWSER_20261206.md).

## PRE-FLIGHT: NO SUPPLIER REQUEST

- Local `git status -sb` clean. `.phase0-cache/fedwatch-live.sqlite3`: **0 of 4** local 24-hour capture starts at preflight; last prior start 2026-12-06T09:52:04.850243Z. CN and KO public entry cache both exist; `frame_url` validated cached CN public `cmegroup-tools.quikstrike.net/User/QuikStrikeTools.aspx`; no session URL replay. Venv and Playwright/Scrapling imports succeed. Relevant public hostnames resolved to non-private IPv4; no `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` set, no concurrent FedWatch Python workers. This is development diagnostic preflight, **not** a production restricted-egress penetration test, vendor permission approval, or legal access determination.
- `AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED=1` set **only in the test subprocess's process environment** to satisfy the local diagnostic portal guard, then removed in `finally`. It was not saved to `.env.phase2`, Docker Compose or operating system; no enduring operating egress permission should be inferred. Prior public CN URL/cache and user opt-in were already known. Normal Chromium uses browser-owned navigation/resources with **no CDP interception**. There are still unreviewed browser resource domains in the observed request counts; production requires separate genuinely restricted egress.
- Offline recheck before actual run: `apps/scraper/.venv/Scripts/python.exe -m pytest apps/scraper/tests/test_fedwatch_native.py -q --tb=short` → **20 passed / 92.93s / exit0**, with late **nonfatal** Playwright async shutdown `TargetClosedError` callback warnings. `test_fedwatch_reference.py` → **17 passed / 0.30s / exit0**. Neither fixture test fetched CME.

## ONLY LIVE ATTEMPT — SUCCESS

- **Single local start reserved:** `2026-12-07T15:57:05.982682Z = 2026-12-08 00:57:05.982682 KST`. The only live capture command was equivalent to:

  ```powershell
  $env:AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED='1'  # temporary diagnostic process only
  try {
      & apps/scraper/.venv/Scripts/python.exe -u scripts/fedwatch_live_capture.py --portal cn --execute
  } finally {
      Remove-Item Env:AUTOAXE_FEDWATCH_CN_EGRESS_VERIFIED -ErrorAction SilentlyContinue
  }
  ```

- **Result:** `capture_ok=true`, process **exit 0**, **8/8 complete meetings**, **171 observed browser requests**, `fence_checks=16`, `diagnostic_checkpoint=complete`, `flow_phase=ready`, `ease_visible=1`, `probability_table_visible=1`, `interception_enabled=0`. All eight meeting date changes independently confirmed from the actual displayed DOM; current target range consistently **375–400 bp**. Local 24h budget after = **1/4 used**, **3 remain**. **No second live CME/KO trial**.
- `resource_hosts` benign host counters: QuikStrike103, CME China5, image CDN51 and optional external analytics/fonts/etc. The diagnostic recorded 2 media aborts, 2 script DNS errors, 4 other script errors and 6 console errors, none terminal; no provider 401/403/429 was reported and they did not invalidate the rendered 8-tab result. Browser resource counts do **not** prove narrow network egress; all-origin browser behavior is a separate production concern.
- Result series `US_FED_RATE_PROBABILITY`: value **100.0** (current target 375–400 bp, next meeting 2026-12-09). Source report displayed `* Data as of 7 Dec 2026 09:45:59 CT`; captured `scrape_time=2026-12-07T15:57:24.161669Z` (Dec 8 00:57:24 KST), about **11m25s** after that as-of time. **`source_event_at=null`, `quality=manual_review_required`, `automated_trading_allowed=false`** intentionally retained: displayed as-of text is not independently validated canonical source event timestamp.
- Offline results integrity (no additional network): meeting dates **2026-12-09, 2027-01-27, 03-17, 04-28, 06-09, 07-28, 09-15, 11-17** strictly increasing and unique; current probability bin counts **3+4+5+6+7+7+8+8 = 48**; 48 unique (meeting, rate) rows in same-snapshot CSV. Each normalized probability equals original daily JSON NOW value, NOW distribution sums 99.9–100.0%; 1d/1w/1mo comparison sums within 0.1% of 100% (display rounding); NEXT hike derived from positive bins agrees with source UI summary (100.0% for first 7 meetings, 99.3% last). No missing meeting passed as complete.
- The **first ad-hoc independent audit** returned exit1 because its comparison-distribution check mistakenly required every rounded total to be `<=100.0`, rejecting valid 100.1% display rounding. The corrected independent audit allowed ±0.5% and **passed exit0** for all eight NOW and available comparison columns, all 48 CSV rows, duplicate/date checks and summary-hike consistency. This first audit failure is not a live provider/capture failure, and did **not** trigger a second live attempt.
- Cross-source contextual check **after** live run, not another CME request: Federal Reserve 2026-10-28 FOMC statement says target **3.75–4.00%**; 2026-12-07 Reuters news reports December rate increase fully priced; consistent with source 100% hike but does **not** independently certify the exact per-bin CME values. Sources: https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm and https://www.reuters.com/world/china/global-markets-global-markets-2026-12-07/.

## LOCAL ARTIFACTS (GIT-IGNORED, NO RAW DATA COMMIT)

| File path under `.phase0-cache/` | Bytes | SHA256 | Data classification |
|---|---:|---|---|
| `fedwatch-cn-live-result.json` | 6878 | `239897b68c62d121b453dec0ff1358e9172c6629fc725f94710f4e63f2d2d85a` | Direct normalized capture; `manual_review_required` |
| `fedwatch-cn-live-attempt.json` | 1068 | `57d9b2968664ab9787c0f5367cbb6eb6b7724910ceb331d5bba231915f5d89d8` | Diagnostic counts and checkpoint |
| `fedwatch-reference/daily/2026-12-07.json` | 11057 | `97e031bcecce62e0549a1924e3b9302eb59eca3e57edd738739853c110617d34` | 8 meetings, raw comparison columns |
| `fedwatch-reference/fedwatch_history.csv` | 3701 | `416511658b95a275d705469ce6232213f7f4ea04c50018e6cd1e2a52be1057e6` | 48 historical rows, unique for snapshot |

- This Git log only records hashes and safe summaries. The real FedWatch distributions stay in local `.phase0-cache` (ignored). No DB source grant, review/promotion, automatic scheduler, portal auto-fallback, external redistributor, broker/order execution or production deployment. This run **did not test** end-to-end live CME→mTLS broker→PostgreSQL→Owner API; existing synthetic E2E and independent archive E2E remain separate.

## STATUS / NEXT

- **Direct CME CN technical one-shot: VERIFIED for 8/8 real meeting DOM extraction and locally saved JSON/CSV**. **Manual data review, provider/egress permission, fully approved DB promotion and 24h operating reliability: NOT VERIFIED**. Historical 2026-12-06 CN 3-meeting stall no longer reproduced, but a single complete capture does not prove that N−1 recovery actually fired; no recovery-activation counter was collected. Do not claim automatic rollback occurred in this successful run.
- No further live tests authorized inside this request: user asked **1 attempt**, precisely one actual browser capture consumed. For optional next stage require a separate request/authorization and confirm budget/source policy, then isolate legitimate provider result ingestion into disposable PG17 without altering production grants.
