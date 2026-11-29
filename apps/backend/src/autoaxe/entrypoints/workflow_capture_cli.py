"""Opt-in DB-only capture worker. No network transport or provider credential."""

import argparse
import os
import time
from uuid import uuid4

import psycopg

from autoaxe.infrastructure import workflow_capture as capture
from autoaxe.infrastructure import workflow_market as market


def run_once(app_dsn: str, dry_dsn: str, market_dsn: str, worker: str) -> str:
    with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
        mode.execute("SET LOCAL statement_timeout='5s'")
        lease = capture.claim(mode, worker)
    if lease is None:
        return "idle"
    try:
        with psycopg.connect(app_dsn, connect_timeout=3) as app:
            app.execute("SET LOCAL statement_timeout='5s'")
            allowed = capture.check_authority(app, lease)
        payload = None
        if allowed:
            with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
                mode.execute("SET LOCAL statement_timeout='5s'")
                payload = capture.prepare(mode, lease)
        preview = None
        if payload is not None:
            try:
                with psycopg.connect(market_dsn, connect_timeout=3) as conn:
                    preview = market.preview(conn, payload, lease.run_id)
            except (psycopg.Error, ValueError, PermissionError):
                pass
        # No database transaction spans the read of the market ledger.
        # Recheck the principal and hold the grant lock while committing the
        # reference-only receipt. Source grants are historical at snapshot time.
        with psycopg.connect(app_dsn, connect_timeout=3) as app:
            app.execute("SET LOCAL statement_timeout='5s'")
            allowed = allowed and capture.check_authority(app, lease)
            with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
                mode.execute("SET LOCAL statement_timeout='5s'")
                return capture.finish(mode, lease, authorized=allowed, preview=preview).status
    except capture.LeaseLost:
        return "lease_lost"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, choices=range(1, 61), default=2)
    args = parser.parse_args()
    app = os.getenv("AUTOAXE_APP_RUNTIME_DSN")
    dry = os.getenv("AUTOAXE_DRY_RUN_RUNTIME_DSN")
    market_dsn = os.getenv("AUTOAXE_MARKET_READ_DSN")
    if not app or not dry or not market_dsn:
        parser.error("app, dry-run and market read DSNs are required")
    worker = "capture-" + uuid4().hex
    while True:
        try:
            result = run_once(app, dry, market_dsn, worker)
        except (psycopg.Error, ValueError, KeyError, PermissionError):
            print("capture worker: store or authority unavailable", flush=True)
            if args.once:
                raise SystemExit(1) from None
        else:
            if args.once or result != "idle":
                print("capture worker: " + result, flush=True)
            if args.once:
                return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
