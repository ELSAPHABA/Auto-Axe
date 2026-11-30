"""Explicit run-scoped committed group clock; no provider calls or orders."""

import argparse
import os
import time
from uuid import uuid4

import psycopg

from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.infrastructure import workflow_group_readiness as readiness
from autoaxe.infrastructure import workflow_group_refresh as refresh
from autoaxe.infrastructure import workflow_group_sequence as sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied


def run_once(
    app_dsn: str,
    dry_dsn: str,
    market_dsn: str,
    owner: str,
    run_id: str,
    *,
    enroll: bool = False,
    evaluate: bool = False,
    refresh_audit: bool = False,
) -> str:
    if enroll and evaluate:
        raise ValueError("enroll and evaluate are separate operations")
    if refresh_audit and not (enroll or evaluate):
        raise ValueError("refresh audit is explicit enrollment/event only")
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
                managed = mode.execute(
                    "SELECT auth_version,policy_hash,refresh_audit "
                    "FROM workflow.committed_group_workers WHERE run_id=%s",
                    (run_id,),
                ).fetchone()
                if enroll:
                    last = mode.execute(
                        "SELECT request_id,frame FROM workflow.committed_group_history "
                        "WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
                        (run_id,),
                    ).fetchone()
                    if last is None:
                        raise store.Conflict("seed a committed group sequence before enrollment")
                    frame = sequence.Frame.model_validate(last[1])
                    verified = sequence.replay(mode, market, owner, run_id, digest, row[0], last[0])
                    assert verified is not None
                    pin = row[0], frame.policy.checksum(), refresh_audit
                    if managed is not None and managed != pin:
                        raise store.Conflict("group worker enrollment changed")
                    if managed is None:
                        mode.execute(
                            "INSERT INTO workflow.committed_group_workers "
                            "(run_id,auth_version,policy_hash,refresh_audit) VALUES (%s,%s,%s,%s)",
                            (run_id, *pin),
                        )
                    return "active"
                if evaluate and managed is None:
                    raise store.Conflict("group worker not enrolled")
                if managed and managed[0] != row[0]:
                    raise PermissionDenied("group worker authority changed")
                try:
                    result = sequence.replay(
                        mode,
                        market,
                        owner,
                        run_id,
                        digest,
                        row[0],
                        ("group-event-" if evaluate else "group-clock-") + str(uuid4()),
                        clock_only=not evaluate,
                        automatic=evaluate,
                        refresh_audit=refresh_audit,
                    )
                except readiness.ClockRecoveryPending:
                    readiness.record(mode, run_id, "clock", "waiting_clock_recovery")
                    return "waiting_clock_recovery"
                except PermissionDenied:
                    if managed and managed[2]:
                        refresh.cancel(mode, run_id, "source_authority_changed")
                        return "blocked"
                    raise
                status = (
                    ("evaluated" if result else "idle")
                    if evaluate
                    else ("clocked" if result else "idle")
                )
                if (
                    evaluate
                    and result is None
                    and not readiness.clock_recent(mode, run_id, store.db_now(mode))
                ):
                    status = "waiting_clock_poll"
                if managed:
                    readiness.record(mode, run_id, "event" if evaluate else "clock", status)
                return status


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    lane = parser.add_mutually_exclusive_group()
    lane.add_argument("--enroll", action="store_true")
    lane.add_argument("--evaluate", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=5, choices=range(1, 61))
    parser.add_argument("--refresh-audit", action="store_true")
    args = parser.parse_args()
    app = os.getenv("AUTOAXE_APP_RUNTIME_DSN")
    dry = os.getenv("AUTOAXE_DRY_RUN_RUNTIME_DSN")
    market = os.getenv("AUTOAXE_MARKET_READ_DSN")
    owner = os.getenv("AUTOAXE_OWNER_SUBJECT_REF")
    if not app or not dry or not market or not owner:
        parser.error("app, dry-run, market read DSNs and configured owner required")
    while True:
        try:
            result = run_once(
                app,
                dry,
                market,
                owner,
                args.run_id,
                enroll=args.enroll,
                evaluate=args.evaluate,
                refresh_audit=args.refresh_audit,
            )
        except (ValueError, KeyError, PermissionError, PermissionDenied):
            print("group clock: invalid run or authority unavailable", flush=True)
            raise SystemExit(1) from None
        except psycopg.Error:
            print("group clock: store unavailable", flush=True)
            if args.once or args.enroll:
                raise SystemExit(1) from None
        else:
            if args.once or args.enroll or result != "idle":
                print("group clock: " + result, flush=True)
            if args.once or args.enroll or result == "stopped":
                return
            if result == "blocked":
                raise SystemExit(1)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
