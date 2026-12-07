"""Session93: disposable-only independent OS process for the real one-shot.

This is deliberately not a scheduled worker or a market-data producer. The
single synthetic XNYS clock matches the isolated Testcontainers PG17 fixture.
No broker, external HTTP, WebSocket, source credentials or order dispatch.
"""

import os
import sys
from datetime import UTC, datetime

from autoaxe.entrypoints import workflow_publisher_recovery_once as recovery
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store


def main() -> None:
    if os.getenv("AUTOAXE_DISPOSABLE_DB") != "true":
        raise PermissionError("disposable-only test child")
    run_id = os.environ["AUTOAXE_TEST_RUN_ID"]
    simulated = datetime.fromisoformat(os.environ["AUTOAXE_TEST_XNYS_AT"]).astimezone(UTC)
    real_snapshot = ingress.market_snapshot

    def fixture_snapshot(conn):
        real_snapshot(conn)
        return simulated

    ingress.market_snapshot = fixture_snapshot
    store.db_now = lambda conn: simulated
    outcome = recovery.run_once(
        os.environ["AUTOAXE_APP_RUNTIME_DSN"],
        os.environ["AUTOAXE_DRY_RUN_RUNTIME_DSN"],
        os.environ["AUTOAXE_MARKET_READ_DSN"],
        os.environ["AUTOAXE_MARKET_RUNTIME_DSN"],
        owner=os.environ["AUTOAXE_OWNER_SUBJECT_REF"],
        run_id=run_id,
        max_reference_pages=2,
        attempts=2,
    )
    # Sanitize the only result handed to the parent: stage names and bounded
    # attempt counts only, never DSNs or original market rows.
    assert len(outcome) == len(recovery.PHASES)
    phases = ",".join(f"{step.name}:{step.attempts}" for step in outcome)
    assert [stage.name for stage in outcome] == list(recovery.PHASES)
    assert dict((step.name, step.result) for step in outcome)["verify"] == (
        "publisher_chain_verified receipts=1 outcomes=1 terminal=True"
    )
    print(f"RESULT:recovery:pid={os.getpid()}:run={run_id}:stopped:{phases}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"TEST_RECOVERY_FAILED:{type(exc).__name__}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
