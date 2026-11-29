"""Explicit run-scoped committed group clock; no provider calls or orders."""

import argparse
import os
import time
from uuid import uuid4

import psycopg

from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.infrastructure import workflow_group_sequence as sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied


def run_once(app_dsn: str, dry_dsn: str, market_dsn: str, owner: str, run_id: str) -> str:
    if not is_configured_owner(owner):
        raise PermissionError("configured owner required")
    with psycopg.connect(app_dsn, connect_timeout=3) as app:
        app.execute("SET LOCAL statement_timeout='5s'")
        app.execute("SET LOCAL transaction_timeout='20s'")
        row = app.execute(
            "SELECT auth_version,scopes FROM identity.user_grants WHERE subject_ref=%s FOR SHARE",
            (owner,),
        ).fetchone()
        if row is None or not {"workflows:read", "groups:read", "indicators:read"} <= set(row[1]):
            raise PermissionError("group clock authority denied")
        digest = store.check_import(app, owner, run_id, writable=True)
        if not store.check_worker_authority(app, owner, run_id, digest, row[0]):
            raise PermissionError("group clock authority denied")
        with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
            mode.execute("SET LOCAL statement_timeout='5s'")
            mode.execute("SET LOCAL transaction_timeout='15s'")
            _, fixture = store._run(mode, owner, run_id, digest)
            if fixture.stopped:
                return "stopped"
            with psycopg.connect(market_dsn, connect_timeout=3) as market:
                result = sequence.replay(
                    mode,
                    market,
                    owner,
                    run_id,
                    digest,
                    row[0],
                    "group-clock-" + str(uuid4()),
                    clock_only=True,
                )
                return "clocked" if result else "idle"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=5, choices=range(1, 61))
    args = parser.parse_args()
    app = os.getenv("AUTOAXE_APP_RUNTIME_DSN")
    dry = os.getenv("AUTOAXE_DRY_RUN_RUNTIME_DSN")
    market = os.getenv("AUTOAXE_MARKET_READ_DSN")
    owner = os.getenv("AUTOAXE_OWNER_SUBJECT_REF")
    if not app or not dry or not market or not owner:
        parser.error("app, dry-run, market read DSNs and configured owner required")
    while True:
        try:
            result = run_once(app, dry, market, owner, args.run_id)
        except (ValueError, KeyError, PermissionError, PermissionDenied):
            print("group clock: invalid run or authority unavailable", flush=True)
            raise SystemExit(1) from None
        except psycopg.Error:
            print("group clock: store unavailable", flush=True)
            if args.once:
                raise SystemExit(1) from None
        else:
            if args.once or result != "idle":
                print("group clock: " + result, flush=True)
            if args.once or result == "stopped":
                return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
