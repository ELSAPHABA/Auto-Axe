"""One-shot, explicitly opted-in official source collection (never scheduled)."""

import argparse
import json
import os

import httpx

from autoaxe.adapters.macro_sources import BLS_IDS
from autoaxe.application.official_macro import collect_bls_v1
from autoaxe.application.official_poll import poll_once_report


def main() -> None:
    parser = argparse.ArgumentParser(description="Authorized BLS API v1 official collection")
    parser.add_argument(
        "--execute-approved",
        action="store_true",
        help="Explicit one-shot invocation; still requires DB source approval",
    )
    parser.add_argument("--series", nargs="+", choices=sorted(BLS_IDS), required=True)
    args = parser.parse_args()
    if not args.execute_approved:
        parser.error("Live provider collection is disabled; --execute-approved required")
    dsn = os.environ.get("AUTOAXE_MARKET_RUNTIME_DSN")
    if not dsn:
        parser.error("AUTOAXE_MARKET_RUNTIME_DSN not configured")
    if len(set(args.series)) != len(args.series):
        parser.error("duplicate BLS series")
    # Share the scheduled task's durable slot, daily quota, source circuit and
    # late-result admission. The explicit CLI still supports a series subset.
    with httpx.Client(trust_env=False, follow_redirects=False, timeout=10.0) as client:
        outcome = poll_once_report(
            dsn,
            "bls_actual",
            lambda permit: collect_bls_v1(client, authorize=permit, series_ids=tuple(args.series)),
        )
    if outcome.status != "stored":
        parser.exit(1, f"BLS collection {outcome.status}\n")
    print(
        json.dumps(
            {
                "source": "bls",
                "observations": outcome.observations,
                "new_revisions": outcome.new_revisions,
                "daily_requests_used": outcome.daily_requests_used,
            },
        )
    )


if __name__ == "__main__":
    main()
