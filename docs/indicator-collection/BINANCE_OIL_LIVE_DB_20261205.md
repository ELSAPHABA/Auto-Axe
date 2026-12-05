# Binance oil WebSocket — live Linux/DB verification (2026-12-05 KST)

## Scope and provider contract

The dedicated oil worker owns two independent primary streams. It stores **latest-price
snapshots**, not a complete contiguous trade ledger. The generic metal/spot stream
worker is not used for oil. No change to Yahoo fallback approval, price semantics,
or the trade-ledger design was made.

Actual Linux exchangeInfo HTTP 200 at 22:28 KST:

| Symbol | Status | Contract type | Base | Quote/margin | Underlying |
|---|---|---|---|---|---|
| CLUSDT | TRADING | TRADIFI_PERPETUAL | CL | USDT | COMMODITY / TradFi |
| BZUSDT | TRADING | TRADIFI_PERPETUAL | BZ | USDT | COMMODITY / TradFi |

- WTI: wss://fstream.binance.com/market/stream?streams=clusdt@aggTrade
- Brent: wss://fstream.binance.com/market/stream?streams=bzusdt@aggTrade
- Internal series: WTI_BINANCE_PERP_SNAPSHOT, BRENT_BINANCE_PERP_SNAPSHOT.
- Source event key: ws:<aggregate trade ID>; original Binance T timestamp, p price, q quantity.
- Prices are the linked USDT perpetual contracts, not USD physical spot or dated
  NYMEX/ICE futures.
- Actual direct Linux probe: 25-second bounded sessions, WTI 5 frames
  (27996713–27996717), Brent 3 frames (19025611–19025613). Last prices 82.96 and
  91.28 respectively; raw event time preceded receipt by about 0.70 seconds.
  These are probe observations, not a current quote or a guarantee of market hours.

## Changes

- Yield the event loop after each DB write so one buffered socket cannot monopolize
  shutdown or the other instrument.
- On controlled stop during a primary/fallback session mark its collector disconnected
  and clear selection; no row deletion.
- Handle missing fields, invalid types and overflowing timestamps as schema errors
  without starting fallback.
- Authorized dashboard selects a primary oil source only when it has a value,
  current valid quality and healthy collector status. A stale or unhealthy last
  quote is not an active selected source. History remains readable under permission.
- Set oil Compose stop grace period to 30 seconds. Preserve separate instrument
  sockets, per-source circuits, existing 60-second bounded session and persistent
  reservation, 10-second daemon scan and 10-second snapshot TTL.
- Yahoo remains disabled unless a matching reviewed provider grant and explicit
  evidence are supplied. Quiet sessions, HTTP errors, schema/policy failures and
  clock errors do not trigger fallback. Actual Yahoo collection was out of scope.

## Actual Linux end-to-end test

Opt-in: apps/backend/tests/test_binance_oil_live_disposable.py.
Built the actual Compose target equity-collector, tag autoaxe-oil-linux:verified,
manifest list sha256:7fcf8ba56411f5db91b3d63b12e694b0d37805ffc49ae074172be6520409a8ba.
Debian, UID 10001, read-only, init, tmpfs /tmp, all capabilities dropped,
no-new-privileges, 128 PID, 768 MiB memory and 1 CPU.
Disposable pinned PG17 with real provision/migrations, runtime and read roles.
Only isolated Binance fetch/storage permission was granted; trading and redistribution
false. No actual order, production permission change or Yahoo connection.

Ran unmodified operational module CLI with --allow-binance-oil --daemon. Actual
external WebSocket messages were parsed and written by the real worker; no fixture,
replay or replacement of the provider.

| Series | First count / IDs | Restart count / IDs |
|---|---|---|
| WTI_BINANCE_PERP_SNAPSHOT | 3 / 27996779–27996781 | 5 / 27996779–27996803 |
| BRENT_BINANCE_PERP_SNAPSHOT | 5 / 19025671–19025675 | 8 / 19025671–19025702 |

- 8 initial and 13 final observations. Both SIGTERM stops exited 0.
- Both authenticated dashboard selections pointed to their Binance snapshot while
  active; after controlled stop both selections were null and health disconnected.
- On immediate real restart the persisted reservation returned not_due for both
  instruments four times. Actual elapsed time, not simulated clock; resumed
  acquisition once due. Prior rows were retained, each latest ID advanced.
- Zero duplicate event keys, zero future source events, zero stream checkpoints.
  Gaps between the first and last aggregate IDs are expected for a snapshot
  collector and are **not** repaired. The contiguous trade ledger is untouched.
- Authenticated snapshot and both history APIs returned 200; unauthenticated
  snapshot returned 401. Both latest stored event keys appeared in history.
- Independent real REST /fapi/v1/aggTrades corroborated both final stored rows
  by aggregate ID, original time, price and quantity:
  - CLUSDT 27996803, 82.91, 2026-12-05T13:33:45.396Z.
  - BZUSDT 19025702, 91.23, 2026-12-05T13:33:45.681Z.
- REST used for test corroboration only, not for actual worker gap recovery.
- Containers removed at end of test.

```powershell
docker build --target equity-collector -t autoaxe-oil-linux:verified -f apps/backend/Dockerfile .
$env:AUTOAXE_TEST_OIL_LINUX_IMAGE='autoaxe-oil-linux:verified'
& apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_binance_oil_live_disposable.py -q -s --tb=short
```

Result: OIL_LINUX_LIVE_DB_PASS 13; 1 passed, 2 warnings in 118.93s.
Related regression (oil_fallback, authorized_stream, phase1_providers, phase1_db,
phase2_db, new oil integration test without opt-in): 66 passed, 1 skipped,
29 warnings in 142.37s. Synthetic tests cover independent transport failure and
fallback fencing, quiet socket, HTTP 403/429/503, malformed fields, revocation and
stop state. No actual provider denial or forced network outage was induced.
Ruff and format passed; mypy 166 files; Compose oil config passed (api, oil, web).
Existing deprecation warnings were not addressed in this scope.

## Operations and limitations

Existing oil profile runs autoaxe.entrypoints.oil_fallback_cli.
EC2: host NTP/chrony, fstream.binance.com:443 egress, private DB/TLS/runtime role,
10-second TTL and per-instrument health, source selections, reservation and circuit
monitoring. fapi.binance.com:443 needed for the independent REST diagnostic only,
not this primary snapshot stream itself. A source-wide Binance Futures circuit
also affects this collector. No need to add oil to the metals stream.
Existing bounded retry/reservation and Compose restart policy retained.

Actual EC2/RDS and .env.phase2 were not available/verified. Full natural
60-second session rollover, prolonged market closure, long-term throughput,
real forced network failure and live Yahoo fallback remain separate tests.
The test is conditional on real trades arriving; TRADING status alone does not
guarantee event frequency. This is technical integration, not production activation.
No CME direct calls were made.
