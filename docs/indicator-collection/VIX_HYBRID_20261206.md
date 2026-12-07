# VIX Yahoo hybrid — 2026-12-06 KST

**2026-12-07 follow-up, independent real WS test:** Yahoo officially lists
**US Cboe Indices as 15-minute delayed / ICE Data Services**
(https://help.yahoo.com/kb/finance/article-exchanges-data-delays-sln2310.html).
At 23:48:52–23:49:49 KST, a fixed one-symbol `^VIX` subscriber received
**4 distinct timestamped protobuf frames**, **901.234–902.360 s old**
(median 901.601 s). Provider timestamp advanced **45 s**, so this is delayed
updating data rather than an unchanged frozen frame. A read-only host NTP
comparison reported about 0.55 s offset. **Retain original source time and
10 s TTL; always mark this delayed quote STALE and unverified for trading.**
Independent real-time Cboe feed entitlement is not proven. Follow-up:
[VIX delay and oil WS probe](../../.ai-context/phases/phase-02/2026-12-07-yahoo-vix-oil-ws-probe.md).

**2026-12-07 regular-session follow-up:** A bounded real Yahoo WS subscription at
23:31:55–23:32:31 KST received **2 `^VIX` protobuf frames** with provider
timestamps approximately **902 seconds behind host receipt**. Connection and
decoding succeeded, but this is *not* a fresh 10-second-TTL VIX feed, an
official Cboe final price, or production authorization. No VIX database WS
ingest was attempted. See [live session evidence](../../.ai-context/phases/phase-02/2026-12-07-yahoo-ws-live.md).

## Scope and decisions

User approved a schedule-aware VIX WebSocket primary and History fallback for
weekends, market holidays and a quiet open session. The independent Yahoo
Quote Summary endpoint was attempted twice (2026-12-06 KST); both returned
HTTP 401 Unauthorized / Invalid Crumb. It is **not** a VIX operating transport:
no quoteSummary, cookie/crumb acquisition, alternate endpoint or auth bypass.
Other equity fundamentals using a separately approved summary contract are
unchanged.

Primary: wss://streamer.finance.yahoo.com/?version=2, ^VIX, locked yfinance
1.8.0 protobuf, VIX_YAHOO_WS, max 900 s session, 60 s durable reconnect budget.
Fallback: fixed HTTPS GET
https://query2.finance.yahoo.com/v8/finance/chart/%5EVIX
with range=5d, interval=1d, includePrePost=false, VIX_YAHOO_HISTORY.
One history request every >=300 seconds when needed; no request for an already
cached same-session corroborated close. Quote metadata from the **same chart**
response is optional corroboration, not an independent API or proof of finality.
Use the last scheduled completed session daily close; where the same-day
provider quote time is at/after the scheduled close and price matches the bar
within float precision, retain the provider quote price/time and last_close
classification. Otherwise retain the daily bar label, raw daily close and
daily_close_candidate classification. During open session fallback may use
the newest provider regularMarketPrice/Time; no invented timestamp or
forward-fill observation.

Cboe C1 calendar policy is based on the published 2026 and 2027 options
holiday schedules and the spot VIX FAQ:
https://www.cboe.com/about/hours/us-options/
https://www.cboe.com/tradable_products/vix/faqs
US/Eastern zoneinfo determines DST and the preceding evening GTH opening
at 20:15 ET. Korea Monday 10:15 in standard time, 09:15 in DST.
Only expect quote dissemination in 03:15–09:25 and 09:31–16:15 ET,
13:00 ET on the listed early-close dates. A brief pre-dissemination or
between-session gap is not a failure. At the next scheduled close stop WS.
Per user policy, skip holiday GTH sessions even when Cboe offers shortened
holiday trading. Calendar is a schedule, not live market status; unscheduled
closures and years outside 2026/2027 require review. Unreviewed year fails
closed. The daemon checks the schedule on each bounded session/receive loop;
between sessions it checks every five seconds, subject to durable budgets.

60 seconds of no price frames during expected dissemination ends a WS session
and permits a History fallback. Preopen cold start may seed History if no
cached value. Normal socket rollover uses the same leader and reconnect slot.
A provider HTTP denial, rate limit, invalid schema or transport failure uses
the existing source-wide Yahoo circuit and does not switch around the limit.
Malformed nonfinite Retry-After fails closed. Stop and restart preserve the
reservations. No unsupported trade-ID continuity or backfill claim.

## Storage, API and dashboard

0066_vix_history creates a separate series referencing the existing VIX
instrument and leaves legacy VIX minute bars and VIX_YAHOO_WS untouched.
Both new collector paths retain TTL 10 s and are informational only. Quote
semantics are unverified; unknown ages to stale in both authenticated
snapshot and history APIs. Ingested values/quality/timestamp are not rewritten.
History stores original daily bar label, raw daily close, quote corroboration,
price type, source timestamp semantics, session_verified=false,
live_verified=false, automated_trading_allowed=false. Current source
permission version is enforced on both WS and History reads. Existing gate
denies trading for both these series.

Dashboard selects History when no WS value exists or its source time is newer
than/equal to a stale WS observation. A recent WS quote takes precedence on
reopening. A newer stale WS observation is not overwritten by an older
History value. Closed state is displayed from worker session_closed status,
separately from quality; fallback label distinguishes History from WS. The
original source and time remain available in the detail route. No assertion
of verified real-time or official Cboe finality is made.

## Live verification and reproducibility

2026-12-06 KST weekend: real TLS WS subscription previously held 45 seconds,
no VIX prices; actual Linux quiet-worker test connected, coalesced request,
stopped exit 0, preserved reconnect budget, zero live price frames. Synthetic
protobuf frames were tested separately. This is not live WS quote validation.

Real fixed Chart API returned HTTP 200 and a five-session daily series with
last regularMarketTime corresponding to 2026-12-04 21:15:01 UTC. Latest
daily close and regularMarketPrice agreed. No raw provider payload in git.
The actual Linux equity-collector target (yfinance 1.8.0) was used with
PG17 disposable database, separate non-production grant, no trading or
redistribution, digest-pinned temporary chart-only manifest, read-only root
filesystem, no capabilities, non-root. Production CLI --daemon, real
History HTTP retrieval, one separate history observation (stale), auth API
200 (original timestamp and unit), no WS reservation or observation during
weekend. Stop/start/stop exit 0, same durable History reservation and exactly
one History observation, so no repeated HTTP collection while cached.
Earlier live test passed 1 test / 2 deprecation warnings (63.10 s).
A separate synthetic test covers quiet open fallback, 300-second reservation,
WS reopening, source timestamps, stale TTL, 429 circuit, no fallback on rate
limit, auth 401/200 and deduplication. Calendar fixtures cover DST, holiday,
early close, next trading day and unreviewed year. Frontend tests exercise
selection including old cache and reopening.

```powershell
docker build --target equity-collector -t autoaxe-vix-hybrid:verified -f apps/backend/Dockerfile .
$env:AUTOAXE_TEST_VIX_LINUX_IMAGE='autoaxe-vix-hybrid:verified'
& apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_vix_live_disposable.py -q -s --tb=short
```

Only opt in during a calendar-closed session. Without the environment flag,
the same test runs synthetic DB paths only. No calendar clock or timestamp is
changed for the live test.

## Operating prerequisites and remaining verification

Use the vix Compose profile and the real approved evidence reference,
source permission, chart-only manifest (see docs/examples/vix-history.contract.example.json)
and SHA-256 in AUTOAXE_VIX_HTTP_CONTRACT / AUTOAXE_VIX_HTTP_CONTRACT_SHA256.
The example has no evidence and an expired date; it cannot authorize a fetch.
Migration 0066 before activation. Do not use the generic Yahoo equity HTTP
contract as a substitute. Source-wide cooldown affects other Yahoo collectors.
No production grant, EC2/RDS deployment or external publishing was performed.

Actual open-market ^VIX frames, latency, actual session transition from History
to WS, multi-day calendar and long-run reconnection remain to be verified in
a real scheduled session. Quote Summary 401 is a diagnostic outcome, not
a live production circuit that was reset. No source permission circumvention.
