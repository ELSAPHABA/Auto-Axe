# DRAMeXchange — user-configured USD/module and live publication (2026-12-06 KST)

## Decision and scope

After the 2026-12-05 live quarantine test, the user explicitly requested dollar
currency. Configure USD/module and currency USD for DRAM_DDR5_UDIMM_AUTO and
DRAM_DDR5_RDIMM_AUTO. These are the existing automatic series, not manual
substitutes. Numeric values are not converted or rescaled.

Public upstream HTML did not establish currency. Keep raw candidates
unit=null, unit_verified=false, manual_review_required. Promotion still requires
the independent result-hash-bound review with the configured unit. Persist
unit_basis=user_configured, source_unit_verified=false, USD/module, USD, exact
item and source URL alongside automated_trading_allowed=false. The unit decision
is project configuration, not an assertion of provider documentation or license.
Source permission, separate adapter grant, manifest, failure circuit and one-day
reservation are unchanged.

0065_dram_usd_module upgrades the catalog and instrument currency to mapping
version 2, appending mapping history rather than overwriting version 1. If the
previously blocked automatic series already contain market observations, abort
the migration for independent review rather than silently relabeling data.
Fresh database seed uses version 2. Existing v1 adapter grants must be reviewed
against version 2; no new permission or grant is created by the migration.
No production DB or grant was changed.

## Live verification

Built backend image autoaxe-dram-backend:usd-verified, re-used the unchanged
static scraper image autoaxe-dram-linux:verified. Actual Linux scheduler,
mTLS broker, worker and disposable PG17 as in the prior report. Real provider
HTTP retrieval and parser; no replay of the former candidates. Two candidates
from the same original displayed update as the previous test
(2026-11-23 06:40 UTC). A disposable test administrator created the independent
review with the configured units. Promotion produced two manual_checked market
observations, with the original values/time preserved and metadata as above.
Duplicate promotion returned duplicate. Authorized snapshot and history expose
the configured units and values; unauthenticated snapshot 401. Immediate repeated
schedule/worker not due/idle. Synthetic 429 with Retry-After 90000 preserved
both normal observations and blocked further scheduling. All disposable DB
permissions and containers are confined to the test. No actual provider denial
or production network/deployment tested.

```powershell
docker build --target backend -t autoaxe-dram-backend:usd-verified -f apps/backend/Dockerfile .
$env:AUTOAXE_TEST_DRAM_LINUX_IMAGE='autoaxe-dram-linux:verified'
$env:AUTOAXE_TEST_DRAM_BACKEND_IMAGE='autoaxe-dram-backend:usd-verified'
& apps/backend/.venv/Scripts/python.exe -m pytest apps/backend/tests/test_dram_live_disposable.py -q -s --tb=short
```

Result: DRAM_LINUX_LIVE_USD_PROMOTION_PASS 2; USER_CONFIGURED_UNIT.
1 passed, 2 existing deprecation warnings, 39.01s.

The provider's actual terms and production restricted egress, EC2/RDS, browser
fallback and actual multi-day recurring collection remain unverified. No actual
trading, third-party redistribution or CME direct request performed.
