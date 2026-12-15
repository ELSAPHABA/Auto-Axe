# Phase 0–1 disposable development stack

## Optional BFF connection pool (Phase 2)

`authorized-bff.yaml` and `phase2-operational.yaml` pass the five documented `AUTOAXE_BFF_POOL_*` settings to the API only, defaulting to direct connections (`ENABLED=false`). No DB migration, public port, worker/collector/Executor pool, or extra proxy service is introduced. Enabling requires actual ASGI lifespan, independent DB-role authority and security/fault/rotation tests, connection budget review and separate operational approval. See [ADR-011](../../docs/tech-stack/bff-connection-pool.md) and [Phase 2 operations](../../docs/user-guide/PHASE2_OPERATIONS.md); do not enable on a running production deployment as a performance-only change.

Use only a dedicated fixture instance. Not a deployment or production auth.
Create the ignored environment file with `python scripts/init_dev_env.py`, then
`docker compose --env-file .env.phase0 -f infra/compose/dev.yaml config --quiet`.
`docker compose --env-file .env.phase0 -f infra/compose/dev.yaml up --build -d`.
Visit http://127.0.0.1:18174 (override with AUTOAXE_DEV_WEB_PORT if needed). PostgreSQL is private, API is private, executor has no network and is opt-in smoke only.
`docker compose --env-file .env.phase0 -f infra/compose/dev.yaml --profile executor-smoke run --rm executor`.
Phase 1: rerun init_dev_env.py for existing installations to create missing fixture role passwords without replacing existing ones. The ignored environment file is local only. Migrate uses disposable admin credentials; API uses the market read role, fixture collector uses the separate write role. No market provider or broker credential is needed.

Run a synthetic collection job: `docker compose --env-file .env.phase0 -f infra/compose/dev.yaml --profile fixture-collect run --rm fixture-collector`. Read `http://127.0.0.1:18174/api/v1/market/observations?series_id=FIXTURE_PRICE`. This is not external data. See [Phase 1 implementation](../../docs/development/PHASE_01_IMPLEMENTATION.md).
Recurring synthetic smoke (bounded two cycles): `docker compose --env-file .env.phase0 -f infra/compose/dev.yaml --profile fixture-collect run --rm --build fixture-collector /app/.venv/bin/python -m autoaxe.entrypoints.market_cli fixture-poll --cycles 2 --sleep 5`. Rebuild the profile image after changing backend code. External collection remains disabled.
To stop this stack: `docker compose --env-file .env.phase0 -f infra/compose/dev.yaml down`. Use `down -v` only to discard this explicitly disposable project volume. Do not run the fixture bootstrap on a production cluster.

## PizzINT DOUGHCON collector

Private single-user deployment; the separate `pizzint.yaml` never bootstraps a
database, exposes a port, or enables trading. It contains only the fixed
DOUGHCON HTTPS API adapter and the market ledger runtime client. The dedicated
`pizzint-collector-browser` image additionally packages Scrapling 0.4.15 and
Chromium for an explicitly opted-in, single-endpoint fallback; it is **not**
a generic browser crawler. Unless the external network is independently
verified and enabled, this collector retains its IP-pinned HTTPS transport.
Do not run any other PizzINT polling process against the same service.

1. Use the existing PostgreSQL 17 `autoaxe_market` database with the
   market runtime/read roles, migrated to `0006_pizzint_cadence` using the
   normal migration owner procedure. Ensure the canonical PizzINT catalog row
   is present (`seed_catalog` for admin-only catalog provisioning, not fixture
   cluster bootstrap). Verify the current [terms](https://www.pizzint.watch/terms):
   public API reasonable rate limiting; informational/educational use only.
   No specific 5-minute rate is guaranteed by the provider.
2. On a trusted admin host only, record the source approval through the
   existing administrator-only `set_permission` function. Set
   `AUTOAXE_MARKET_ADMIN_DSN` in that host's environment (not in the worker).
   Example, after reviewing the terms and confirming the private deployment:

   ```sh
   uv run --project apps/backend --locked python -c "import os, psycopg; from autoaxe.infrastructure.market_store import set_permission; c=psycopg.connect(os.environ['AUTOAXE_MARKET_ADMIN_DSN']); set_permission(c,'pizzint',approved=True,evidence='PizzINT terms 2026-06-25, private informational DOUGHCON public API; operator reviewed terms',fetch=True,storage=True); c.commit(); c.close()"
   ```

   Keep redistribution and trading disabled. For revocation use the same
   administrative function with approved=False, fetch=False, storage=False
   and an appropriate evidence note; no deletion of history is required.
3. Supply `AUTOAXE_MARKET_RUNTIME_DSN` (the existing market runtime login,
   not admin) and `AUTOAXE_MARKET_NETWORK` (the existing private Docker
   network on which the DB hostname is reachable) through deployment secrets
   or the shell. Do not commit real DSNs or print Compose expanded config.

Optional Scrapling stages (both egress environment variables default to `0`):
   Select `AUTOAXE_PIZZINT_IMAGE_TARGET=pizzint-collector-browser` **and**
   `AUTOAXE_PIZZINT_SCRAPLING_EGRESS_VERIFIED=1` to permit the fixed
   `Fetcher.get()` step only after a separate network egress review;
   additionally setting `AUTOAXE_PIZZINT_BROWSER_EGRESS_VERIFIED=1` enables
   `DynamicFetcher.fetch()` then `StealthyFetcher.fetch()` **only for
   network/transport failures**, not HTTP refusal, bad MIME, schema errors
   or redirects. The external egress filter must deny private/LAN targets and
   permit only the public PizzINT API destination. The PizzINT page itself
   is never scraped. Neither flag grants source fetch/storage permission.
   The default `AUTOAXE_PIZZINT_IMAGE_TARGET=pizzint-collector` remains the
   lightweight IP-pinned reader; setting egress flags without installing the
   browser variant aborts at startup rather than silently falling back. The
   browser-capable image has higher disk/memory requirements and uses a
   seccomp profile, sandbox, 1 GiB memory/pids limits and private DB network.

   ```sh
   docker compose -f infra/compose/pizzint.yaml config --quiet
   docker compose -f infra/compose/pizzint.yaml up --build -d
   docker compose -f infra/compose/pizzint.yaml logs --tail 30 pizzint-collector
   ```

   The daemon checks the DB every 10 seconds and reserves at most one request
   per 300 seconds using the DB clock; no missed-slot backfill or immediate
   retry. Same-DB duplicate instances serialize via advisory lock. Restart
   policy is unless-stopped. HTTP 429 respects Retry-After (at least 300s);
   401/403/418 blocks until a new permission version, no bypass. Invalid response
   never generates a level. Stored observations deduplicate by API timestamp
   and payload; older source times cannot displace newer observations.
4. On the existing authenticated BFF/API configure `AUTOAXE_MARKET_READ_DSN`,
   `AUTOAXE_APP_RUNTIME_DSN` and `AUTOAXE_OWNER_SUBJECT_REF`, with the
   existing HTTPS/OIDC setup. Only the owner can read private data without
   redistribution rights. `GET /api/v1/dashboard/authorized/market/PENTAGON_PIZZA_PIZZINT`
   supplies the latest stored level, API timestamp and collection health to the
   dashboard (DB-only browser refresh, no provider request). The timestamp
   does not prove a new underlying data update. This is a reference indicator,
   not financial or strategic decision data.
5. Stop only this worker: `docker compose -f infra/compose/pizzint.yaml down`.
   It does not delete the external database or network. The fixture stack is
   still offline for external collection, and is not the production deployment.

## Phase 2 approved MEXC REST and official document capture

Use the existing migrated market DB (head `0014_mexc` or later), admin-reviewed
source grants and restricted egress/private market networks. The
`phase2-collectors.yaml` approved profile defaults each service to help output;
it does not grant rights, enable trading or expose a provider endpoint to the web.
MEXC uses a dedicated 300-second reservation; do not add it to the generic
poller. The stored price is a NAS100_USDT perpetual REST observation with UNKNOWN
quality, not a verified live CME quote.

After source rights, private network and runtime DB configuration are verified,
the operator can run the one-shot or explicit daemon command (use `--daemon`
only for an approved ongoing service):

```sh
docker compose -f infra/compose/phase2-collectors.yaml --profile approved config --quiet
docker compose -f infra/compose/phase2-collectors.yaml --profile approved run --rm mexc /app/.venv/bin/python -m autoaxe.entrypoints.mexc_cli --allow-mexc
```

The BOJ/SEC document CLI produces unapproved candidate JSON or references, not
automatic financial values. Use the approved official service or a trusted
runtime environment with `AUTOAXE_SEC_CONTACT` configured for SEC; do not put
administrator DSNs in containers. With source grants and explicit opt-in:

For free API key registration and environment setup, see the [user guide](../../docs/user-guide/PROVIDER_SETUP.md).

```sh
python -m autoaxe.entrypoints.document_fetch_cli --execute-approved discover-boj 2026
python -m autoaxe.entrypoints.document_fetch_cli --execute-approved discover-sec <CIK>
python -m autoaxe.entrypoints.document_fetch_cli --execute-approved fetch-sec <CIK> <accession>
```

Subcommands share a source reservation (BOJ 3600s, SEC 900s); do not retry to
bypass it. BOJ fetch-boj accepts official HTML and native-text PDF statement URLs.
SEC fair-access applies to the total traffic of all SEC clients in deployment.
Inspect and independently approve candidates using `document_review_cli` before
promotion. See the latest Phase 2 session log for constraints and verification.

## Phase 2 Binance QQQ REST and BEA calendar

Use market DB head `0015_qqq` or later. The QQQUSDT perpetual is an
ETF-linked USDT instrument, not the Nasdaq-100 cash index or CME NQ. Its
5-minute snapshots remain UNKNOWN until live/session verification. Obtain a
source approval whose evidence explicitly covers QQQUSDT; the registry gate
is source-level and does not independently validate the product scope. The
dedicated worker requires explicit opt-in; do not add it to the generic poller.
The BEA calendar is the official key-free ICS feed, polled every 21600 seconds.
It does not establish the actual release timestamp or vintage.

After verifying the existing restricted networks, DB and source approvals:

```sh
docker compose -f infra/compose/phase2-collectors.yaml --profile approved run --rm binance-qqq /app/.venv/bin/python -m autoaxe.entrypoints.binance_qqq_cli --allow-binance-qqq
docker compose -f infra/compose/phase2-collectors.yaml --profile approved run --rm official /app/.venv/bin/python -m autoaxe.entrypoints.official_poll_cli --execute-approved --tasks bea_calendar
```

Add `--daemon` only for an approved ongoing service. No provider calls or
production deployment were performed in the implementation session. SSE uses
named heartbeat messages; keep proxy buffering disabled and verify the actual
IdP, TLS, database and proxy configuration before operating it.

## Phase 2 Step 1 collectors (0019_expiry_sessions or later)

All service commands remain opt-in and must use approved source grants; this is
not an operating deployment. MEXC Protobuf is separate from REST and is UNKNOWN
until live verification. The vendored official wire descriptor is SHA-pinned.

```sh
docker compose -f infra/compose/phase2-collectors.yaml --profile approved run --rm mexc-ws /app/.venv/bin/python -m autoaxe.entrypoints.mexc_ws_cli --allow-mexc-ws
docker compose -f infra/compose/phase2-collectors.yaml --profile approved run --rm official /app/.venv/bin/python -m autoaxe.entrypoints.official_poll_cli --execute-approved --tasks census_calendar census_retail_calendar fed_calendar
docker compose -f infra/compose/phase2-collectors.yaml --profile approved run --rm official-documents /app/.venv/bin/python -m autoaxe.entrypoints.document_scheduler_cli --execute-approved --sources boj
```

For SEC, explicitly add `sec_edgar`, `--ciks` with intended CIKs, and set
`AUTOAXE_SEC_CONTACT`. `--daemon` is for approved continuous collection. Documents
are staged, never promoted automatically; admin `document_review_cli inbox-list`
and `inbox-export` provide review inputs. Native PDF only, unknown documents
remain review_required. Product-specific expiration calendars may be imported
through `expiry_cli --permission-version VERSION submit-calendar FILE` and
separately reviewed with `review-calendar`. Missing verified coverage gives null,
not a weekday approximation. Direct OCC/CME/Cboe automated access requires source-specific operational checks; the original specification allows manual fallback.

R15-A (`0072_policy_decision_sources`): the same opt-in `official-documents`
service supports `--sources fed boe ecb --policy-plan /review/policy-plan.json`
after actual source/egress/DB approval. Mount only the reviewed published-document
plan read-only with Compose `run -v <absolute-plan-path>:/review/policy-plan.json:ro`;
never mount the admin review DSN or credentials. The default remains `--help`.
Explicit `document_fetch_cli --execute-approved capture-policy` uses the same
durable per-source slot. Actual discovery and operating approval are not implied.
See [Phase 2 operations](../../docs/user-guide/PHASE2_OPERATIONS.md) for schema,
independent review/approval/promotion and scope limits.

2026-12-15 follow-up: fixed-index automatic discovery for `fed boe ecb nvda_ir`
is opt-in with `--sources fed boe ecb nvda_ir --discover fed boe ecb nvda_ir`
on the same service, **only after source-specific rights, actual layout,
egress and operating DB approval**. Existing explicit plan and BOJ/SEC modes,
6h source reservation, review-required inbox, admin separation and default
`--help` are preserved. Optional `--recheck-revisions` (migration0076)
checks one already captured canonical URL in the current validated index
only when no unseen candidate exists, under the same slot and permission.
Different raw hashes enter independent review, never automated publication.
The BoE existing index redirects to an error path and the separately checked
official list exposed no static candidate links; do not enable that discovery
path before qualification. Read-only public response and synthetic HTTP +
disposable PostgreSQL evidence are not operational approval.

`equity_calendar_cli --root PATH refresh --symbol NVDA|QLD --allow-official-refresh`
stages official reference evidence under a durable 24-hour reservation and
generates an unapproved calendar draft when the explicit table grammar matches.
Review the printed dates against the source, then run
`equity_calendar_cli --root PATH publish-reviewed --draft FILE --approve-reviewed --reviewer-ref REF`.
This explicitly publishes a validated manifest; set both printed
manifest and SHA256 variables for the history collector. No inferred year.

SEIBro browser is a separate sandboxed container (`seibro-browser.yaml`), built
before use, with external source-only egress and no DB credentials. The trusted
private runtime CLI `seibro_review_cli capture-browser --execute-approved
--egress-verified --country US --period 1 --basis 4` reserves before launching
one query and stages the result for independent review. Basis 1/2 preserve
only the displayed buy/sell amount, with the other three fields null. Basis
3/4 preserve the full amount set, marking derived values explicitly. Never attach the
browser to the market network or disable the Chromium sandbox.

Session 31: browser services use the checked-in [Chromium seccomp profile](security/README.md) with cap_drop ALL and no-new-privileges retained. Run `python scripts/phase2_ops.py browser-check` on the intended host before enabling the separate SEIBro launcher or standalone browser workers. It requires no provider network or credentials.

### SEIBro daily collection (0024_seibro_daily)

Session 24 supersedes the single-query schedule for normal US collection. The
trusted host launcher uses the same restricted browser image, with Scrapling
Selector extracting the rendered visible grid, and a single bounded batch
of 15 scopes (five periods × buy/sell/net). It uses the source-wide 24-hour
durable reservation, so the legacy single capture cannot overlap or consume
an additional slot. A failed batch is not retried inside the reserved day.
All 15 scopes must validate before atomic promotion. No per-capture human
review is needed for the approved adapter. Preserve old manual review records.

Before activation, independently verify source fetch/storage/trading rights,
the real rendered result and the restricted egress configuration. Use an
administrator grant in `ops.seibro_adapter_grants` tied to the current
source permission version (adapter/schema version 1, interval_seconds 86400,
real reviewer_ref and evidence_ref). Do not seed synthetic grants in production.
The new SEIBro transport runs `Fetcher.get()` only for the fixed WebSquare
loader, then `DynamicFetcher.fetch()` for the 15 visible UI queries. A
`StealthyFetcher.fetch()` retry is permitted only after a browser transport
exception, in the **same independently reviewed egress network**. Provider HTTP
denial, redirects, malformed HTML, UI mismatch, partial TOP50, missing
freshness evidence and fence failure never trigger a retry. SEIBro still
requires all 15 results from one browser page for atomic promotion.

In addition to supplying `AUTOAXE_SEIBRO_RESTRICTED_EGRESS_NETWORK`, set
`AUTOAXE_SEIBRO_BROWSER_EGRESS_VERIFIED=1` only after verifying its external
network filter. Without it, the one-shot browser command fails closed before
reading a reservation. The optional last stage requires a **second** flag,
`AUTOAXE_SEIBRO_STEALTH_EGRESS_VERIFIED=1`, which defaults to off. Both flags
must never substitute for a source-specific fetch/storage permission grant or
independently reviewed adapter evidence. The image includes both pinned
Playwright Chromium and Patchright Chromium binaries. The `pids_limit: 256`
is deliberate: Patchright Chromium exceeded the earlier 128-PID cap.
The image keeps the checked-in seccomp profile, non-root sandbox and resource
limits. Offline container tests validate 15 DynamicFetcher scopes and one
StealthyFetcher TOP50 scope.
The source's `allow_trading` controls trading eligibility; LIVE order
approval is separate. Rebuild the browser image after source changes:

```sh
docker compose -f infra/compose/seibro-browser.yaml --profile browser build seibro-browser
python -m autoaxe.entrypoints.seibro_review_cli capture-daily --execute-approved --egress-verified
```

For continuous daily operation, use
`python -m autoaxe.entrypoints.seibro_review_cli run-daily --execute-approved --egress-verified`.
The browser worker accepts up to **180 s** for one normal UI POST, **240 s**
for a single-scope launch and **900 s** for the 15-scope daily batch. The
2026-12-04 live page test verified 15 scopes / 750 rows with all one-year
queries first in 361.7 s; see
[`SEIBRO_LIVE_15_SCOPE_20261204.md`](../../docs/indicator-collection/SEIBRO_LIVE_15_SCOPE_20261204.md).
This was a read-only developer run, **not** operational source permission or
external egress approval. HTTP refusal/fence failure remains terminal.
The host daemon checks the DB slot every 300 seconds, not the provider;
the 86400-second reservation controls actual capture frequency.

Run the trusted launcher from the repository root using the backend runtime
environment, with `AUTOAXE_MARKET_RUNTIME_DSN` and
`AUTOAXE_SEIBRO_RESTRICTED_EGRESS_NETWORK` configured. Never pass the DB DSN
to the isolated browser or mount the Docker socket into it. Use only one
daily launcher; do not schedule the legacy single capture alongside it.

## Yahoo HTTP, VIX and oil collectors (0020_oil_ws)

These commands require independently reviewed source grants and existing private
networks/DB. They do not establish vendor permission. The default commands are
help-only; no Yahoo requests were made in Session 17. Do not use synthetic
evidence references in production.

```sh
docker compose -f infra/compose/phase2-collectors.yaml --profile approved run --rm oil /app/.venv/bin/python -m autoaxe.entrypoints.oil_fallback_cli --allow-binance-oil --daemon
docker compose -f infra/compose/phase2-collectors.yaml --profile approved run --rm vix /app/.venv/bin/python -m autoaxe.entrypoints.vix_cli --allow-vix-ws --evidence-ref REVIEWED_REF --daemon
```

Oil Yahoo fallback requires `--yahoo-provider-evidence REVIEWED_REF` matching
the Yahoo source grant, plus a separately reviewed SHA256-pinned
`AUTOAXE_YAHOO_OIL_HTTP_CONTRACT` Chart manifest. Independent bounded Binance
sessions (60 seconds) select Binance first; after a **genuine per-symbol Binance
transport failure only**, Yahoo WTI/Brent use **Chart HTTP GET only**. No Yahoo
oil WebSocket is opened, at any market hour. Durable Chart request reservation
is at least **300 seconds per symbol**, shared Yahoo circuit/permission fences
still apply; a quiet Binance socket or provider denial never qualifies.
History quotes are informational and not interchangeable with Binance USDT
perpetuals; no continuous trade-ledger guarantee. VIX uses a dedicated
quote stream, origin TTL 10 seconds, a separate 60-second reconnect budget,
and internal `refresh_vix`; unverified quotes cannot satisfy fresh signals.

The equity daily worker can compute from authorized, confirmed local OHLCV without
HTTP. Remote missing-range collection additionally requires a reviewed JSON
manifest mounted read-only with `AUTOAXE_YAHOO_HTTP_CONTRACT` (container path)
and `AUTOAXE_YAHOO_HTTP_CONTRACT_SHA256` (exact file digest), supplied via
`docker compose run -v ...:ro -e ...`. Manifest keys: `version` (1),
`evidence_ref`, `expires_at` (timezone-aware), `adjustment_generation`,
`chart_url` (`https://query2.finance.yahoo.com/v8/finance/chart`),
`summary_url` (`https://query2.finance.yahoo.com/v10/finance/quoteSummary`),
and `final_sessions` (symbol -> ISO session date -> independently reviewed
finality evidence reference). Grant evidence must match; no fabricated manifest
or date-based finality inference. Run the equity service with
`/app/.venv/bin/python -m autoaxe.entrypoints.equity_cli daily --allow-yahoo`
and optionally `--continuous`. The local-cache path does not make remote calls
when the needed confirmed observations already exist.

## Reviewed generic HTML contract (Session 18)

Naver/DRAM generic worker requires a read-only JSON DOM manifest and
its exact SHA256 via `AUTOAXE_SCRAPE_DOM_CONTRACT` (container path) and
`AUTOAXE_SCRAPE_DOM_CONTRACT_SHA256`, passed explicitly using `docker compose
run -v ...:ro -e ...`. No manifest is supplied for these providers because the
actual HTML selector and automated collection rights have not been verified.
Manifest keys: `version` (1), `source_id`, exact registered `source_url`,
`permission_version` (must match broker lease), `expires_at` (offset-aware ISO),
`evidence_ref` (reviewed source/DOM evidence), and `selectors` (CSS strings).
Naver: root/symbol/yield/timestamp;
DRAM: root/title/table/timestamp. Selectors must resolve exactly one node;
all extracted data must come from reviewed static HTML text, not guessed
fixture attributes. Naver timestamp must explicitly include timezone offset;
DRAM must show Last Update with GMT+8. Missing/ambiguous DOM fails closed.
Session 27: DRAM acquisition uses Scrapling FetcherSession with a fixed
public-IP TLS destination, strict response bounds, no proxy/redirect/retry
or browser fallback. Rebuild the generic scraper image after the lock change.
The base image installs the HTTP fetchers extra but no Chromium binary.
Dynamic pages need a separate independently approved rendering contract.
The operator must independently pin and record the manifest hash in the
adapter-grant evidence; source permissions and adapter-grant review remain
separate from the worker-side manifest validation. No automatic granting.

Session 19: CNN is JSON-only at the fixed graphdata endpoint, with no DOM
manifest or HTML fallback. Migration 0021_cnn_json_naver invalidates the
previous CNN HTML grants, and extends outstanding Naver schedules to at least
900 seconds. CNN still requires independent source and adapter grants, and
the worker only quarantines score/rating/original timestamp. No live provider
activation or provider permission is implied. Naver grant intervals shorter
than 900 seconds are clamped to 900; longer approved intervals are respected.

## TossInvest US 2Y (0023_toss_2y; supersedes Naver above)

The Naver source and pending leases are retired by the migration; historical
observations are preserved. Toss uses a distinct source and series
`UST_2Y_TOSS`, fixed public page
`https://www.tossinvest.com/indices/ROB.US2YT-RR`, 900-second minimum
schedule and independent source/adapter grant. No production grant is seeded.
Session 25: the pinned Scrapling 0.4.15 browser group uses Fetcher first
with a bounded HTTP body callback, no impersonation, no retries and no redirects.
Only a recognized normal page requiring rendering falls back to DynamicSession;
HTTP failures never trigger a second transport. The session's context fence is
installed before navigation. Rebuild the browser image after the lock change.
The browser only reads the unique visible US bonds 2Y row. Source quote time
is unknown; results are quarantined for independent review and remain owner-only.
Session 23 permits private automated trading decisions only for newly reviewed
observations with a current source grant including `trading=True`. The administrator
must record real source-use evidence via `set_permission` and renew the adapter grant
for the resulting permission version; no production rights are seeded. Scraper
candidates remain nontrading before review. A reviewed receipt is usable for at most 960 seconds
(900-second cadence plus scheduling grace, not a market-data TTL).
Treasury daily fallback is separately labeled.

After migration, rights review, source/adapter grant, TLS provisioning and
external network verification, run the existing scheduler overlay and:

```sh
docker compose -f infra/compose/scrape-broker.yaml --profile toss up -d scrape-broker toss-worker
```

Set `AUTOAXE_TOSS_EGRESS_VERIFIED=1` only after independently enforcing
the exact browser host allowlist in `toss_browser.py` and blocking private
destinations, DNS rebinding and unintended egress. Keep the browser sandbox
enabled; do not attach to the market network. The flag does not itself create
network restrictions. Provider failures do not cause retries within a job;
broker cooldown and Retry-After remain authoritative. Ordinary Chrome DOM
inspection succeeded; hardened container live execution and production grants
have not been verified.
# Phase 2 통합 운영 진입점 (Session 28)

`phase2-operational.yaml` 및 `scripts/phase2_ops.py` 사용법은 [Phase 2 운영 가이드](../../docs/user-guide/PHASE2_OPERATIONS.md)를 참조한다. 기존 개별 Compose는 보존한다. 실제 DB/IdP/egress 준비 전에는 `config`와 격리 테스트만 수행한다. BEA/Census/FRED/SEC는 사용자 승인에 따라 mock test 전용이며 이 운영 구성에서 제외한다.
