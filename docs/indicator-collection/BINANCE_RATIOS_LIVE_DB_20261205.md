# Binance Long/Short Ratio — live Linux/DB verification (2026-12-05 KST)

## Scope and provenance

- Existing 24 series: BTCUSDT, XAUUSDT, XAGUSDT, COPPERUSDT, CLUSDT, BZUSDT × four statistics.
- Official USDⓈ-M Futures REST: https://fapi.binance.com/futures/data/ with symbol, period=5m, limit=2.
- [Official REST reference](https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Long-Short-Ratio).
- [Official market WebSocket catalog](https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams). No documented direct public stream for these four statistics was found. Do not equate trade or kline streams with account/position ratios; no invented WS endpoint.
- BTC price source is Spot, these ratios are Futures. Commodity ratios belong to Binance TradFi perpetuals, not physical spot or exchange-traded dated futures. Taker buy/sell is volume, not position ratio.

| Kind | Endpoint suffix | Value field |
|---|---|---|
| global_accounts | globalLongShortAccountRatio | longShortRatio |
| top_accounts | topLongShortAccountRatio | longShortRatio |
| top_positions | topLongShortPositionRatio | longShortRatio |
| taker_volume | takerlongshortRatio | buySellRatio |

## Live results

Initial actual Linux direct transport probe at 2026-12-05 19:37 KST: 24/24 HTTP 200, two rows per request, all 48 normalized without a fixture. All three account/position endpoints returned symbol, longAccount, shortAccount, longShortRatio, timestamp; top position endpoint uses the same raw account-named fields (preserved as returned, not relabeled as account semantics). Taker returned buySellRatio, buyVol, sellVol, timestamp, without symbol: identity derives from the fixed request. Source timestamps were five-minute aligned, not replaced by receipt time.

Latest rows of this initial probe (not simultaneous, not a current quote):

| Symbol | Global accounts | Top accounts | Top positions | Taker volume |
|---|---:|---:|---:|---:|
| BTCUSDT | 3.1511 | 3.6062 | 1.9716 | 0.4471 |
| XAUUSDT | 1.5013 | 2.0184 | 1.8338 | 0.8618 |
| XAGUSDT | 4.3648 | 5.0277 | 1.9365 | 0.5934 |
| COPPERUSDT | 1.9019 | 1.9806 | 1.4466 | 0.6843 |
| CLUSDT | 2.2669 | 2.5398 | 1.8616 | 0.1187 |
| BZUSDT | 1.1030 | 1.0292 | 0.8154 | 0.2963 |

Source times in the probe ranged from 19:20 through 19:35 KST including both rows; newest taker observations were 19:25 or 19:30, not necessarily the newest account/position period. Ratios are dimensionless, not percentages.

## Continuous live E2E

Opt-in test: apps/backend/tests/test_binance_ratios_live_disposable.py.
Existing Debian backend image autoaxe-metals-linux:verified (same production code as base HEAD fb57424). Non-root, read-only, tmpfs /tmp, init, all capabilities dropped, no-new-privileges, 128 PID, 768 MiB, 1 CPU. Disposable pinned PostgreSQL 17, real provisioning and migration, dedicated runtime/read roles. Only test DB permission was granted; trading and redistribution false in the test, no actual order or production grant change.

The test invokes the real market_poll_cli.main with --scope ratios --execute-approved --daemon inside Linux, with a diagnostic observer around ProviderTransport._get that returns the unmodified live bytes and emits public responses to disposable container logs. No mocked fetch, candidate, scheduler, database or worker. It checks URL, request parameters and raw JSON against stored values, metadata and original timestamps, plus authenticated API. Second container runs the unmodified module CLI directly.

- scheduled=24 processed=24; 24 successful HTTP calls, 48 observations and 24 independent series.
- Every stored value, original timestamp and supplied metadata matched the corresponding raw row; no future source timestamp, no duplicate event key in the initial capture.
- 18 healthy; 6 stale (all taker volume). Existing 600-second TTL preserved; older data is stored, not represented as fresh. The provider timestamp denotes the period start for taker volume. A single run cannot establish its long-term publication lag; do not relax TTL or invent a new source timestamp.
- SIGTERM/stop completed with exit 0; immediate direct CLI restart scheduled=0 processed=0.
- Each of 24 authenticated market API requests returned 200 and matching latest stored value; unauthenticated requests returned 401.
- Simulated later five-minute slot replays captured candidates only to test idempotency: no extra rows, health no_update or stale. No claim that real five minutes elapsed.
- Synthetic 429 with Retry-After 900: source-wide cooldown, existing 48 rows preserved, next tick schedules/processes zero. Existing phase1 DB regression separately covers synthetic 403, new permission version, 299/300s cadence.
- Disposable containers removed after the test; no production deployment.

Test command (Windows PowerShell host running Linux Docker):

```powershell
$env:AUTOAXE_TEST_RATIOS_LINUX_IMAGE='autoaxe-metals-linux:verified'
& apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_binance_ratios_live_disposable.py -q -s --tb=short
```

Result: 2 passed, 2 warnings in 36.78s; RATIOS_LINUX_LIVE_DB_PASS 48 24. Warnings: existing Starlette httpx and testcontainers.postgres deprecations.

## Operations

Existing ratios Compose profile / market_poll_cli needs no production implementation change. Cadence 300 seconds per series, default daemon scan 60 seconds; 24 requests per full cycle, two newest buckets each, TTL 600 seconds. Do not assume complete history after extended outage, market closure, or delayed publication. Source-wide circuit uses binance_futures, so denial/cooldown can affect other Binance Futures collectors; no bypass through another host.

For EC2: fapi.binance.com:443 egress, host chrony/NTP, private DB with TLS and runtime/read roles, monitor per-series source timestamps, health, poll_slots and poll_circuits. Existing profile is opt-in and requires existing approved source and DB. No production .env.phase2 was found; actual EC2/RDS, continuous five-minute live recurrence, long outage/backfill, long-term taker delay and actual provider denial remain unverified. No CME direct calls were made.
