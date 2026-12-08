# Phase 2 — repository re-entry and acceptance audit (2026-12-08)

## METADATA
- Repository: https://github.com/ELSAPHABA/Auto-Axe; branch main; baseline HEAD `aea3d2ec631285bc1a3d00678e1fc2a4feffd0c5`. Date: 2026-12-08 KST.
- Status: **VALIDATION_PENDING**. This is a repository/status audit, not R01 implementation or operational activation.
- Remote main and latest hosted CI were inspected. On resuming the document write, actual Windows checkout was verified with git status, rev-parse and ls-remote: clean main, local HEAD = origin/main = remote main at baseline. No new runtime, provider, database or Docker test was executed.
- [CONTEXT](../../CONTEXT.md), [template](../../PHASE_LOG_TEMPLATE.md), [Phase plan §5](../../../docs/development/PHASE_PLAN.md), [previous handoff/15-session plan](2026-12-08-phase2-remaining-plan-handoff.md), [implementation](../../../docs/development/PHASE_02_IMPLEMENTATION.md), [dated status](../../../docs/development/PHASE_02_STATUS_20261206.md), [operations](../../../docs/user-guide/PHASE2_OPERATIONS.md), [FR](../../../docs/function/specification.md), [contracts](../../../docs/tech-stack/contracts.md), [security](../../../docs/tech-stack/security.md), [troubleshooting](../../../docs/troubleshooting/phase-02.md).

## TASK / USER SPECIFICATION
- User requested resumption preparation: read CONTEXT, PHASE_LOG_TEMPLATE, PHASE_PLAN and relevant specifications, inspect the real repository, establish detailed unfinished Phase 2 and 3 status, preserve the existing requirements/contracts, and persist ongoing progress, decisions, errors, implementation and verification evidence. Phase completion requires real verified evidence.
- Previous GitHub write attempt did not update main; user denied an unexpected authorization prompt and subsequently explicitly requested retry of the denied document-persistence operation without the unfamiliar contact details. Use existing configured Git identity only, do not set arbitrary identity or persist unrelated contact data; no product implementation or provider activation authorized by this request.
- Preserve single configured Owner, personal/educational/nonprofit/noncommercial use, OIDC/CSRF/Origin, source-specific rights and immutable hashes, least privilege, quarantine and independent promotion, fail-closed quality/TTL/UNKNOWN, no new permissions or live orders. Preserve Session76 targeted disposable/dangling Docker cleanup rule during actual development sessions; no broad prune.
- Latest user source decisions override older records: official CME CN portal ONLY; KO collection removed and canceled KO failure-only log must not be recreated. Yahoo oil CL=F/BZ=F Chart HTTP ONLY after real corresponding Binance stream transport failure; no oil WS or fallback on quiet/invalid/denied source. Yahoo VIX ~900s delay is an explicit unresolved real-time suitability exception; keep STALE/UNKNOWN and don't falsely declare live. Most recent successful FedWatch snapshot means last collected, not verified provider event time or perpetual freshness. DRAM USD/module remains configured assumption pending independent unit evidence.

## CURRENT STATE / ACCEPTANCE MATRIX
| Work package | Existing implementation / dated verification | Remaining gate |
|---|---|---|
| P2.1 BFF/Owner | Code+PKCE, nonce/state, opaque PG session, Owner/CSRF/Origin; disposable Keycloak/Caddy HTTPS proof Session51 | Actual IdP, certificates, ingress and secret lifecycle, long-running operation |
| P2.2 equities | Real NVDA/QLD WS, fixed market_hours decoder/sampler, 28 real observations in disposable PG17; bars and indicator components | Full actual adjusted bars/candles/SMA/EMA/volume/PIT chain, session and rights/quality validation |
| P2.3 index/macro/policy | MEXC NAS100 REST/protobuf WS, separate QQQUSDT derivative, Treasury official five maturities via PG/API | Official FRED/Fed/BoJ/BoE/ECB/BEA/BLS/Census release/revision/PIT coverage and permissions; do not equate derivative with spot index |
| P2.4 disclosures/calendar/expiry | SEC/IR/guidance, exchange calendar and quarterly expiry contracts/fixtures | Complete actual 8-K/exhibit/IR, verified exchange holiday/early close/OCC/CME/Cboe expiry evidence |
| P2.5 isolated scraping | mTLS broker, lease/fencing/nonce, rights, quarantine/review/promote, isolated PG17 E2E | Operating DSNs/egress/credentials/cert lifecycle/scheduler; new container CI test path blocker |
| P2.6 sources | Binance BTC Spot, metals/oil perps, 24 ratios, CNN fixed JSON, PizzINT DOUGHCON, Toss 2Y, SEIBro 15 scopes/750 rows, DRAM two lines, CME CN 8/8 meetings/48 bins individually tested at different tiers | Combined all-source integration, rights, continuous operation, real oil failover, DRAM original unit, VIX real-time suitability |
| P2.7 dashboard | React/Query/Zustand, quality/source cards/charts and fixture E2E | Complete source-to-chart, mobile/accessibility, STALE/UNKNOWN and performance acceptance |
| P2.8 SSE | Snapshot/replay/gap/resync/heartbeat/reconnect/permission revocation in isolation | Full authenticated all-source UI E2E, long-running simultaneous streaming, load/backpressure/recovery |

Prior [handoff](2026-12-08-phase2-remaining-plan-handoff.md) proposes six stages and 15 sessions P2-R01–R15, starting with read-only full coverage inventory. **No R-series session is started or approved for implementation merely by this audit.** L1 fixtures, L2 actual provider, L3 disposable PG/Owner API, L4 integrated UI/SSE, L5 actual operating environment are separate evidence tiers. A partial successful source observation does not verify every source or whole Phase.

## DONE / VERIFIED HISTORICAL EVIDENCE
- FedWatch CN one approved capture completed 8/8 meetings, 48 probability bins, 171 browser requests on 12/8 KST; subsequently real capture passed disposable mTLS broker → quarantine → independent review → PG17 → Owner API, not actual operating DB. SHA-pinned importer only accepts original within 24h/before first meeting and stages quarantine only. No new request in this audit. Earlier .env.phase2 and operating Market/App/broker DSNs absent; current runtime was not queried. Never bypass age, permission or timestamp checks.
- Prior CN-only cleanup: backend nonintegration 672 passed / 61 deselected, scraper focused 86 passed, web unit 41 passed, real capture disposable PG E2E 1 passed. These are historical recorded test runs, not reruns in this audit.
- Current application code spot-checked: fedwatch_import.py (SHA-pinned capture, CN source, null event time, nontrading); oil_fallback.py (Binance transport failure then Chart HTTP, source/permission/receipt guard). Relevant original specs and latest logs reviewed; no source code modified.

## FAILED / UNRESOLVED — HOSTED CI (new evidence)
- [Actions #155](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47996798664) at exact baseline HEAD, 2026-12-08: `contracts-backend` failed full pytest: **10 failed / 706 passed / 17 skipped / 30 warnings in 406.17s**; `fixture-compose` failed; frontend and secret-scan succeeded. Executor/scraper checks after backend failure skipped. See [Phase3 audit](../phase-03/2026-12-08-phase3-repository-audit.md) for the ten backend failures.
- [Actions #153](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47866943683) and [#154](https://github.com/ELSAPHABA/Auto-Axe/actions/runs/47872309465) failed both isolated scraper Chromium regression and fixture-compose. All three fixture-compose failures report `tests/test_fedwatch_import.py:12`, `ROOT = Path(__file__).resolve().parents[3]`, `IndexError: 3`, exit 2 at pytest collection.
- **TS-02-63 confirmed portability defect:** container path `/app/tests/test_fedwatch_import.py` has no fourth parent. Host checkout-depth assumption runs at import time before tests can skip absent local capture. This is NOT evidence of real CME collection failure or permission failure.
- Fix recommendation (not applied): safe repository/capture directory resolution without fixed ancestor depth; skip only actual capture-dependent tests when local proof isn't mounted; keep isolated independent broker tests collected and executed. Do not publish raw capture or weaken proof/source policy to make CI pass. Revalidate isolated Chromium and compose, then full hosted CI. [Troubleshooting](../../../docs/troubleshooting/phase-02.md).

## VERIFICATION
| Check | Evidence | Actual result |
|---|---|---|
| Remote branch and commit | GitHub branch/commit API | baseline main aea3d2e |
| Local checkout upon retry | git status --short --branch; git rev-parse HEAD/origin/main; git ls-remote origin refs/heads/main | clean main, exact SHA match |
| Hosted full backend | #155 actual job log | failed 10, passed 706, skipped 17 |
| Hosted scraper/compose | #153–155 actual job logs | collection IndexError, exit 2 |
| New test/DB/provider/deployment | none | NOT RUN / NOT CONNECTED; no approval implied |

## DECISIONS / NEXT
- Keep Phase2 VALIDATION_PENDING, Phase3 IN_PROGRESS. Prior local pass and present hosted failure both matter; do not mark global completion.
- Recommend fix shared CI blockers before new feature work, then perform authorized R01 L1–L5 evidence matrix and R02–R15 in approved scope. Preserve VIX exception, CN-only, oil HTTP-only, original timestamps, Owner/permissions and no trading.
- Phase2 provider permissions, full SEC/macro/calendar, DRAM unit, real failover, all-source integration, UI/SSE and actual operating gates remain unclosed. No production DB, browser or Docker work performed for documentation audit. Current Docker inventory unknown; inspect before next development and follow Session76.
- Related [Phase3 audit](../phase-03/2026-12-08-phase3-repository-audit.md) and [CONTEXT](../../CONTEXT.md). No new source modification or tests. Git history records actual documentation commit; no self-referential SHA.
