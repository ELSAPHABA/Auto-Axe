"""Explicit read-back of already-completed publisher-backed Interrupt receipts.

This only reconciles committed Workflow outcome evidence for one private run.
It neither evaluates a strategy nor acknowledges fresh Market references.
"""

import argparse
import os

import psycopg

from autoaxe.infrastructure import workflow_publisher_processing as processing


def run_once(
    market_read_dsn: str, dry_run_dsn: str, owner: str, run_id: str, limit: int = 16
) -> str:
    with psycopg.connect(market_read_dsn) as market:
        with psycopg.connect(dry_run_dsn) as dry:
            done = processing.reconcile(dry, market, owner=owner, run_id=run_id, limit=limit)
    return (
        f"run_receipts_verified={done.after - done.before} "
        f"run_receipt_checkpoint={done.after} publisher_reference_head={done.received_head}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", required=True, action="store_true")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--limit", type=int, default=16)
    args = parser.parse_args()
    owner = os.environ.get("AUTOAXE_OWNER_SUBJECT_REF", "").strip()
    market = os.environ.get("AUTOAXE_MARKET_READ_DSN", "")
    dry = os.environ.get("AUTOAXE_DRY_RUN_RUNTIME_DSN", "")
    if not owner or not market or not dry:
        parser.error("private owner and both reference processing database connections required")
    print(run_once(market, dry, owner, args.run_id, limit=args.limit))


if __name__ == "__main__":
    main()
