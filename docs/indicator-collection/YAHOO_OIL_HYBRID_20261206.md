# Yahoo oil fallback — 2026-12-06 KST

## CURRENT DECISION — 2026-12-08: Yahoo WTI/Brent HTTP-only on Binance failure

The user explicitly replaced the planned Yahoo oil WebSocket stream with
**Chart API HTTP-only** contingency for `CL=F` and `BZ=F`. The existing
per-instrument Binance `CLUSDT`/`BZUSDT` aggTrade WebSockets remain primary.
An actual per-symbol **Binance transport disconnect** (only `StreamFailure`)
must occur, and the primary socket must be closed, **before** any Yahoo
Chart HTTP request. **No Yahoo oil WebSocket connects, subscribes or retries**.
Do not switch on quiet / ended Binance sessions, schema or timestamp errors,
permission revocation, Binance HTTP 403/429/503, TLS/policy denial, or user
refresh. The older WS-first details in this document are superseded history.

Pinned Chart endpoint: `https://query2.finance.yahoo.com/v8/finance/chart/`
plus percent-encoded `CL=F` / `BZ=F`, exactly
`range=5d&interval=1d&includePrePost=false`. The existing read-only
`AUTOAXE_YAHOO_OIL_EVIDENCE` source grant must match an independent
digest-pinned `AUTOAXE_YAHOO_OIL_HTTP_CONTRACT` and
`AUTOAXE_YAHOO_OIL_HTTP_CONTRACT_SHA256`. The same provider-wide Yahoo
circuit, permission/version fence, secure no-proxy/no-redirect HTTP transport,
bounded request and **per-symbol >=300 s durable Chart reservation** remain.
At the next 60-second Binance session reservation, attempt the primary again;
valid primary quotes replace the informational Yahoo selection. Reuse cached
recent Chart observations rather than polling while the 300 s slot has not
expired. Missing contract, invalid grant, rate-limited provider or revoked
permission fail closed with no substitute request.

Chart `regularMarketPrice`/`regularMarketTime` may supply an open-session
`last_quote` on the same pinned daily response; otherwise preserve source
daily bar/close and actual provider time, `STALE/UNKNOWN`, provenance,
contract month unverified, USD/bbl and `automated_trading_allowed=false`.
The price is not a guaranteed real-time settlement nor an interchangeable
Binance USDT perpetual. `WTI_YAHOO_FUTURES_WS` and
`BRENT_YAHOO_FUTURES_WS` stay in the database/catalog only for historic
compatibility, never as new selected/ingested series. This was implemented
and tested with off-network unit fixtures and a disposable PG17 API path;
production Yahoo source grants, actual Binance→Yahoo failover over the
public Internet and operational deployment are **not** established.
See [2026-12-08 implementation log](../../.ai-context/phases/phase-02/2026-12-08-yahoo-oil-http-only.md).

**2026-12-07 independent WS follow-up:** At 23:48:52–23:49:49 KST,
`CL=F` and `BZ=F` were subscribed on **separate successful WebSockets**
for 55 s, each receiving **0 frames**, with no handshake denial. A simultaneous
`NVDA` control received **95 frames**, and `^VIX` got 4 delayed frames.
Yahoo's web-delayed futures quote pages do not prove streamer WS coverage.
Thus **no real Yahoo oil WS quote/fallback has been validated**, but 0 frames
cannot prove permanent non-support. Existing policy is fail-closed: a quiet
Yahoo WS is never treated as a quote; only a separately approved, pinned
Chart History contract can supply an informational (not-tradable) fallback.
Synthetic tests for WTI and Brent cover this boundary. See
[live probe](../../.ai-context/phases/phase-02/2026-12-07-yahoo-vix-oil-ws-probe.md).

**2026-12-07 regular-session follow-up:** The bounded Yahoo WS five-symbol
subscription at 23:31:55 KST returned **0 frames** for both `CL=F` and `BZ=F`.
The socket delivered 111 frames across other symbols, so this is **no evidence
of Yahoo oil live support**, not proof of permanent unsupported symbols.
No live Yahoo oil DB ingest or Binance failure-based fallback was exercised.
[Evidence](../../.ai-context/phases/phase-02/2026-12-07-yahoo-ws-live.md).

## Transport and observed data
The Binance primary remains unchanged: CLUSDT / BZUSDT, USDT-linked
perpetuals, distinct from Yahoo continuous futures quotes CL=F / BZ=F
(USD/bbl). No conversion, splicing, or trading eligibility for Yahoo.
Only genuine per-symbol transport failure qualifies for fallback. Quiet
Binance, policy denial, HTTP rejection/rate limit, schema or TLS failure
do not authorize a provider switch. Once the primary is closed, use **only
the independently approved Chart HTTP endpoint**, irrespective of scheduled
session; quote-vs-close interpretation still respects source timestamps and
the conservative NYMEX calendar.

2026-12-06 KST actual Windows host Chart API HTTP 200 for both symbols:
range=5d, interval=1d, includePrePost=false, fixed query2.finance.yahoo.com.
WTI 83.15 USD/bbl, raw daily close 83.1500015258789, provider time
2026-12-04T21:59:58Z; Brent 91.63 USD/bbl, raw daily close
91.62999725341797, provider time 2026-12-04T21:59:30Z.
Last daily bar label 2026-12-04. Same-response quote metadata agrees
with daily close within float precision; not official CME settlement,
contract month, independent confirmation or verified real-time price.
No live Yahoo or Binance WS requests were made for this verification.

## Collection policy and operating prerequisites
Ordinary NYMEX hours use America/Chicago, Sunday 17:00 CT through
Friday 16:00 CT with the daily 16:00–17:00 break (Monday KST 08:00
standard / 07:00 daylight). 2026/2027 conservative holiday exclusions
also skip shortened days; not an exact product-specific special-hours
calendar. Unknown years fail the guarded market session calculation. CME reference:
https://www.cmegroup.com/markets/energy/crude-oil/light-sweet-crude.html
and https://www.cmegroup.com/markets/energy/crude-oil/brent-crude-oil.html
No Binance schedule inferred from Yahoo hours.

Migration 0067 registers WTI_YAHOO_FUTURES_HISTORY and
BRENT_YAHOO_FUTURES_HISTORY separately from existing WS observations.
Original provider timestamps, USD, stale/unknown, provenance, bar label,
raw close, unverified contract month and no trading. 10-second TTL is
informational only, never upgrades unknown to valid. History minimum
300 seconds per symbol, durable slots and current source permission
version, source-wide Yahoo circuit shared with other Yahoo collectors.
Cache corroborated last ordinary-session close in closed periods; missing
or uncertain close can be retried subject to the reservation. Primary
is probed again on the existing bounded cycle; the history selection
is cleared during the primary probe and restored if fallback is needed.
HTTP requests are bounded and synchronous in the existing shared DB
worker; no claim of concurrent REST latency. There is no Yahoo oil WS
recovery path after 2026-12-08.

The oil Compose profile needs approved matching
AUTOAXE_YAHOO_OIL_EVIDENCE and a separate digest-pinned chart-only
manifest AUTOAXE_YAHOO_OIL_HTTP_CONTRACT /
AUTOAXE_YAHOO_OIL_HTTP_CONTRACT_SHA256. Example expired/unapproved
docs/examples/oil-history.contract.example.json never authorizes fetch.
No production permissions, EC2/RDS deployment or real trading performed.

## Verification and remaining work
Local backend selected regression suite 80 tests passed before final
permission-version deduplication correction; mypy 170 sources passed.
Frontend 11 tests passed on serial rerun (20 s test timeout); initial
existing test exceeded 5 s under load. No timeout change committed.
New disposable PostgreSQL integration test
apps/backend/tests/test_oil_history_disposable.py exercises fixture
Chart -> real PG17 -> authorized API, cache, synthetic Binance recovery,
and shared 429 circuit. Default is fully offline. Explicit
AUTOAXE_TEST_OIL_HISTORY_LIVE=1 during a closed session uses actual
Chart transport with injected Binance disconnect, never live WS.
Local Docker server is unresponsive; local Linux image and DB validation
not yet established. Use GitHub Linux fixture CI for synthetic DB
verification before merging, and distinguish that from real transport
or full live E2E. Live Yahoo WS test deferred to Monday at user's request.
