"""Explicit run-scoped, DB-only market reference ingress. No provider transport."""

import argparse
import os
import time
from contextlib import nullcontext

import psycopg

from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.entrypoints.market_poll_cli import SCOPES
from autoaxe.infrastructure import workflow_ingress_evaluation as evaluation
from autoaxe.infrastructure import workflow_ingress_monitor as monitor
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store


def run_once(
    app_dsn: str,
    dry_dsn: str,
    market_dsn: str,
    owner: str,
    run_id: str,
    *,
    enroll: bool = False,
    evaluate: bool = False,
    clock: bool = False,
    audit_through: int | None = None,
    refresh_scope: str | None = None,
    dispatch_dsn: str | None = None,
) -> str:
    if sum((enroll, evaluate, clock, audit_through is not None)) > 1:
        raise ValueError("enrollment, evaluation, clock and audit are separate operations")
    if (
        (refresh_scope is not None and (refresh_scope not in SCOPES or not (enroll or evaluate)))
        or (dispatch_dsn is not None and (not evaluate or refresh_scope is None))
        or (evaluate and refresh_scope is not None and dispatch_dsn is None)
    ):
        raise ValueError("explicit ingress refresh scope and dispatch DSN required")
    if not is_configured_owner(owner):
        raise PermissionError("configured owner required")
    with psycopg.connect(app_dsn, connect_timeout=3) as app:
        app.execute("SET LOCAL statement_timeout='5s'")
        app.execute("SET LOCAL transaction_timeout='20s'")
        digest = store.check_import(app, owner, run_id, writable=True)
        with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
            mode.execute("SET LOCAL statement_timeout='5s'")
            mode.execute("SET LOCAL transaction_timeout='15s'")
            with psycopg.connect(market_dsn, connect_timeout=3) as market:
                if enroll:
                    row = app.execute(
                        "SELECT auth_version FROM identity.user_grants WHERE subject_ref=%s",
                        (owner,),
                    ).fetchone()
                    if row is None:
                        raise PermissionError("owner grant missing")
                    return ingress.enroll(
                        app,
                        mode,
                        market,
                        owner,
                        run_id,
                        digest,
                        row[0],
                        refresh_scope=refresh_scope,
                    )
                if audit_through is not None:
                    return evaluation.consume(
                        app, mode, market, owner, run_id, digest, audit_through=audit_through
                    )
                if evaluate or clock:
                    with (
                        psycopg.connect(dispatch_dsn, connect_timeout=3)
                        if dispatch_dsn
                        else nullcontext(None)
                    ) as writer:
                        if writer is not None:
                            writer.execute("SET LOCAL statement_timeout='3s'")
                            writer.execute("SET LOCAL transaction_timeout='5s'")
                        result = evaluation.consume(
                            app,
                            mode,
                            market,
                            owner,
                            run_id,
                            digest,
                            clock_only=clock,
                            refresh_scope=refresh_scope,
                            dispatch_writer=writer,
                            refresh_series=frozenset(SCOPES[refresh_scope])
                            if refresh_scope
                            else frozenset(),
                        )
                    monitor.record_poll(mode, market, run_id, "clock" if clock else "event", result)
                    return result
                result = ingress.drain(app, mode, market, owner, run_id, digest)
                monitor.record_poll(mode, market, run_id, "ingress", result)
                return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument(
        "--enroll", action="store_true", help="pin current source versions, then exit"
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--evaluate", action="store_true", help="consume committed references")
    parser.add_argument("--clock", action="store_true", help="apply due clock-only transitions")
    parser.add_argument(
        "--audit-through", type=int, help="audit one completed segment through its anchor"
    )
    parser.add_argument("--interval", type=int, default=5, choices=range(1, 61))
    parser.add_argument("--refresh-scope", choices=sorted(SCOPES))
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
                clock=args.clock,
                audit_through=args.audit_through,
                refresh_scope=args.refresh_scope,
                dispatch_dsn=os.getenv("AUTOAXE_MARKET_RUNTIME_DSN")
                if args.evaluate and args.refresh_scope
                else None,
            )
        except (ValueError, KeyError, PermissionError):
            print("market ingress: invalid run or authority unavailable", flush=True)
            raise SystemExit(1) from None
        except psycopg.Error:
            print("market ingress: store unavailable", flush=True)
            if args.once or args.enroll or args.audit_through is not None:
                raise SystemExit(1) from None
        else:
            if args.once or args.enroll or args.audit_through is not None or result != "idle":
                print("market ingress: " + result, flush=True)
            if result in {"blocked", "stopped"}:
                raise SystemExit(1 if result == "blocked" else 0)
            if result == "audit_not_found":
                raise SystemExit(1)
            if args.once or args.enroll or args.audit_through is not None:
                return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
