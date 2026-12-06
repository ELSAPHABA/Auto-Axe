"""Explicit one-shot, reference-only publisher inbox delivery and post-commit ack.

No scheduler, broker transport, strategy evaluation or external requests.
All three DB credentials are required; never print them or raw exceptions.
"""

import argparse
import os

import psycopg

from autoaxe.infrastructure import workflow_publisher_delivery as delivery


def run_once(
    market_read_dsn: str, dry_run_dsn: str, market_writer_dsn: str, limit: int = 32
) -> str:
    # Phase 1: record references and cursor in DRY_RUN, then commit.
    with psycopg.connect(market_read_dsn) as market:
        with psycopg.connect(dry_run_dsn) as dry:
            received = delivery.receive(market, dry, limit=limit)
    # Phase 2: reopen the *committed* consumer DB, then acknowledge.
    # Crash or connection loss between these phases leaves a safe retryable
    # unacknowledged DRY_RUN prefix; no attempt at distributed transactions.
    with psycopg.connect(dry_run_dsn) as committed:
        with psycopg.connect(market_writer_dsn) as market_writer:
            ack = delivery.acknowledge(committed, market_writer, limit=limit)
    return (
        f"reference_received={received.after - received.before} "
        f"reference_head={received.after}/{received.head} "
        f"durable_ack={ack.after - ack.before} "
        f"ack_head={ack.after}/{ack.consumer_head}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", required=True)
    parser.add_argument("--limit", type=int, default=32)
    args = parser.parse_args()
    if not os.environ.get("AUTOAXE_OWNER_SUBJECT_REF", "").strip():
        parser.error("configured private owner is required")
    needed = (
        "AUTOAXE_MARKET_READ_DSN",
        "AUTOAXE_DRY_RUN_RUNTIME_DSN",
        "AUTOAXE_MARKET_RUNTIME_DSN",
    )
    missing = [name for name in needed if not os.environ.get(name)]
    if missing:
        parser.error("missing private reference delivery database connection configuration")
    print(
        run_once(
            os.environ[needed[0]],
            os.environ[needed[1]],
            os.environ[needed[2]],
            limit=args.limit,
        )
    )


if __name__ == "__main__":
    main()
