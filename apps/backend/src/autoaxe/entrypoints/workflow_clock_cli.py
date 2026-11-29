"""Independent clock-only fixture worker. No provider requests or order actions."""

import argparse
import os
import time
from uuid import uuid4

import psycopg

from autoaxe.infrastructure import workflow_store as store


def run_once(app_dsn: str, dry_dsn: str, worker: str) -> str:
    with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
        mode.execute("SET LOCAL statement_timeout='5s'")
        lease = store.claim_clock(mode, worker)
    if lease is None:
        with psycopg.connect(app_dsn, connect_timeout=3) as app:
            store._app(app)
        return "idle"
    # Claim committed before checking authority and processing. No I/O to a
    # provider. Holding the grant share lock prevents grant-change races.
    with psycopg.connect(app_dsn, connect_timeout=3) as app:
        app.execute("SET LOCAL statement_timeout='5s'")
        allowed = store.check_clock_authority(app, lease)
        try:
            with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
                mode.execute("SET LOCAL statement_timeout='5s'")
                status = store.consume_clock(mode, lease, authorized=allowed)
        except store.ClockLeaseLost:
            return "lease_lost"
    return status.status


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=2, choices=range(1, 61))
    args = parser.parse_args()
    app = os.getenv("AUTOAXE_APP_RUNTIME_DSN")
    dry = os.getenv("AUTOAXE_DRY_RUN_RUNTIME_DSN")
    if not app or not dry:
        parser.error("app and dry-run runtime DSNs are required")
    worker = "clock-worker-" + uuid4().hex
    while True:
        try:
            result = run_once(app, dry, worker)
            if not args.once:
                with psycopg.connect(dry, connect_timeout=3) as mode:
                    mode.execute("SET LOCAL statement_timeout='5s'")
                    store.worker_pulse(mode, "clock", args.interval)
        except (psycopg.Error, ValueError, PermissionError, KeyError):
            # Never print DSNs, identities, SQL payloads or exception contents.
            print("clock worker: store or authority unavailable", flush=True)
            if args.once:
                raise SystemExit(1) from None
            time.sleep(args.interval)
            continue
        if args.once or result != "idle":
            print("clock worker: " + result, flush=True)
        if args.once:
            return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
