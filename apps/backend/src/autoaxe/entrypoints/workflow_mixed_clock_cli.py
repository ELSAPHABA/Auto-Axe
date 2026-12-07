"""Explicit run-scoped mixed clock; no provider calls or orders."""

import argparse
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import uuid4

import psycopg

from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.domain.workflow_committed_actions import has_actions
from autoaxe.entrypoints.market_poll_cli import SCOPES
from autoaxe.infrastructure import workflow_mixed_readiness as readiness
from autoaxe.infrastructure import workflow_mixed_refresh as refresh
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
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
    publisher_fenced_enroll: bool = False,
    evaluate: bool = False,
    poll_scope: str | None = None,
    dispatch_dsn: str | None = None,
    intent_enabled: bool = False,
    interrupt_only: bool = False,
    capture_interrupt: bool = False,
    capture_market_event: bool = False,
    capture_publisher_event: bool = False,
    capture_market_vector: bool = False,
    capture_group_event: bool = False,
    capture_mixed_event: bool = False,
    capture_multi_group_event: bool = False,
    audit_multi_group_recovery: bool = False,
    audit_publisher_recovery: bool = False,
) -> str:
    if (
        sum(
            (
                enroll,
                evaluate,
                interrupt_only,
                capture_interrupt,
                capture_market_event,
                capture_publisher_event,
                capture_market_vector,
                capture_group_event,
                capture_mixed_event,
                capture_multi_group_event,
                audit_multi_group_recovery,
                audit_publisher_recovery,
            )
        )
        > 1
    ):
        raise ValueError("enrollment, evaluation and interrupt observation are separate operations")
    if (
        (poll_scope is not None and poll_scope not in SCOPES)
        or (dispatch_dsn is not None and (not evaluate or poll_scope is None))
        or (evaluate and poll_scope is not None and dispatch_dsn is None)
        or (poll_scope is not None and not (enroll or evaluate))
        or (intent_enabled and (poll_scope is None or not (enroll or evaluate)))
        or (publisher_fenced_enroll and (not enroll or not intent_enabled or poll_scope is None))
    ):
        raise ValueError("explicit mixed refresh scope and dispatch configuration required")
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
            raise PermissionError("mixed clock authority denied")
        digest = store.check_import(app, owner, run_id, writable=True)
        if not store.check_worker_authority(app, owner, run_id, digest, row[0]):
            raise PermissionError("mixed clock authority denied")
        with psycopg.connect(dry_dsn, connect_timeout=3) as mode:
            mode.execute("SET LOCAL statement_timeout='5s'")
            mode.execute("SET LOCAL transaction_timeout='15s'")
            payload, fixture = store._run(mode, owner, run_id, digest)
            if fixture.stopped and not audit_publisher_recovery:
                return "stopped"
            with psycopg.connect(market_dsn, connect_timeout=3) as market:
                managed = mode.execute(
                    "SELECT auth_version,policy_hash,refresh_scope,intent_enabled "
                    "FROM workflow.committed_mixed_workers "
                    "WHERE run_id=%s",
                    (run_id,),
                ).fetchone()
                if enroll:
                    if publisher_fenced_enroll and managed is not None:
                        raise store.Conflict("publisher genesis requires fresh action enrollment")
                    if has_actions(payload.graph) != intent_enabled:
                        raise store.Conflict("explicit action enrollment required")
                    last = mode.execute(
                        "SELECT request_id,frame FROM workflow.committed_mixed_history "
                        "WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
                        (run_id,),
                    ).fetchone()
                    if last is None:
                        raise store.Conflict("seed mixed sequence before enrollment")
                    frame = sequence.Frame.model_validate(last[1])
                    verified = sequence.replay(
                        mode,
                        market,
                        owner,
                        run_id,
                        digest,
                        row[0],
                        last[0],
                        initial_enrollment_scope=poll_scope
                        if managed is None and intent_enabled
                        else None,
                    )
                    assert verified is not None
                    pin = row[0], readiness.policy_hash(frame.policies), poll_scope, intent_enabled
                    if managed is not None and managed != pin:
                        raise store.Conflict("mixed worker enrollment changed")
                    if managed is None:
                        if intent_enabled:
                            if store._run(mode, owner, run_id, digest)[1].stopped:
                                return "stopped"
                        else:
                            mode.execute(
                                "INSERT INTO workflow.committed_mixed_workers "
                                "(run_id,auth_version,policy_hash,refresh_scope,intent_enabled) "
                                "VALUES (%s,%s,%s,%s,%s)",
                                (run_id, *pin),
                            )
                    if publisher_fenced_enroll:
                        from autoaxe.infrastructure import workflow_publisher_capture as publisher

                        publisher.arm_new_enrollment(mode, market, payload, run_id, row[0])
                    return "active"
                if evaluate and managed is None:
                    raise store.Conflict("mixed worker not enrolled")
                if managed and managed[0] != row[0]:
                    raise PermissionDenied("mixed worker authority changed")
                if audit_multi_group_recovery:
                    if managed is None or not managed[3]:
                        raise store.Conflict("recovery audit requires enrolled action run")
                    sequence.audit_multi_group_recovery(mode, market, payload, run_id, row[0])
                    return "receipt_chain_verified"
                if audit_publisher_recovery:
                    from autoaxe.infrastructure import workflow_market_ingress as ingress
                    from autoaxe.infrastructure import workflow_publisher_recovery as recovery
                    from autoaxe.infrastructure import workflow_scalar_interrupt as interrupt

                    if managed is None or not managed[3]:
                        raise store.Conflict("publisher audit requires enrolled action run")
                    now = ingress.market_snapshot(market)
                    saved = interrupt.read_enrollment_seed(mode, payload, run_id, row[0], now)
                    if saved is None:
                        raise store.Conflict("publisher audit requires immutable enrollment")
                    proof, seed = saved
                    if (
                        sequence.authority(market, payload, sequence.normalized(seed.policies, now))
                        != proof.authority_hash
                    ):
                        raise PermissionDenied("publisher audit authority changed")
                    audited = recovery.audit(mode, market, run_id=run_id, now=now)
                    return (
                        f"publisher_chain_verified receipts={audited.receipts} "
                        f"outcomes={audited.outcomes} terminal={audited.terminal}"
                    )
                if (
                    interrupt_only
                    or capture_interrupt
                    or capture_market_event
                    or capture_publisher_event
                    or capture_market_vector
                    or capture_group_event
                    or capture_mixed_event
                    or capture_multi_group_event
                ):
                    before = None
                    if (
                        capture_market_event
                        or capture_publisher_event
                        or capture_market_vector
                        or capture_group_event
                        or capture_mixed_event
                        or capture_multi_group_event
                    ):
                        before_row = mode.execute(
                            "SELECT count(*) FROM workflow.committed_interrupt_receipts "
                            "WHERE run_id=%s",
                            (run_id,),
                        ).fetchone()
                        assert before_row is not None
                        before = before_row[0]
                    sequence.replay(
                        mode,
                        market,
                        owner,
                        run_id,
                        digest,
                        row[0],
                        "mixed-interrupt-" + str(uuid4()),
                        interrupt_only=interrupt_only,
                        capture_interrupt=capture_interrupt,
                        capture_market_event=capture_market_event,
                        capture_publisher_event=capture_publisher_event,
                        capture_market_vector=capture_market_vector,
                        capture_group_event=capture_group_event,
                        capture_mixed_event=capture_mixed_event,
                        capture_multi_group_event=capture_multi_group_event,
                    )
                    if (
                        capture_market_event
                        or capture_publisher_event
                        or capture_market_vector
                        or capture_group_event
                        or capture_mixed_event
                        or capture_multi_group_event
                    ):
                        after_row = mode.execute(
                            "SELECT count(*) FROM workflow.committed_interrupt_receipts "
                            "WHERE run_id=%s",
                            (run_id,),
                        ).fetchone()
                        assert after_row is not None
                        after = after_row[0]
                        if (
                            after == before
                            and not store._run(mode, owner, run_id, digest)[1].stopped
                        ):
                            return "idle"
                    return (
                        "stopped"
                        if store._run(mode, owner, run_id, digest)[1].stopped
                        else "received_interrupt"
                        if (
                            capture_interrupt
                            or capture_market_event
                            or capture_publisher_event
                            or capture_market_vector
                            or capture_group_event
                            or capture_mixed_event
                            or capture_multi_group_event
                        )
                        else "observed"
                    )
                admitted_at = store.db_now(mode)
                try:
                    status = evaluate_once(
                        mode,
                        market,
                        dispatch_dsn,
                        owner,
                        run_id,
                        digest,
                        row[0],
                        evaluate=evaluate,
                        poll_scope=poll_scope,
                        intent_enabled=intent_enabled,
                    )
                except sequence.IndependentObservationRetained as retained:
                    # The ordinary mode savepoint and separate dispatch writer
                    # have both rolled back. Commit only the independent
                    # observation, then surface the original failure.
                    # Never record a successful poll for this failed attempt.
                    mode.commit()
                    raise retained.error from retained
                if store._run(mode, owner, run_id, digest)[1].stopped:
                    return "stopped"
                if managed:
                    readiness.record(
                        mode, run_id, "event" if evaluate else "clock", status, admitted_at
                    )
                return status


@contextmanager
def dispatch_connection(dsn: str) -> Iterator[psycopg.Connection]:
    with psycopg.connect(dsn, connect_timeout=3) as writer:
        writer.execute("SET LOCAL statement_timeout='3s'")
        writer.execute("SET LOCAL transaction_timeout='5s'")
        yield writer


def evaluate_once(
    mode: psycopg.Connection,
    market: psycopg.Connection,
    dispatch_dsn: str | None,
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    *,
    evaluate: bool,
    poll_scope: str | None,
    intent_enabled: bool,
) -> str:
    try:
        result = sequence.replay(
            mode,
            market,
            owner,
            run_id,
            digest,
            auth_version,
            ("mixed-event-" if evaluate else "mixed-clock-") + str(uuid4()),
            clock_only=not evaluate,
            automatic=evaluate,
            dispatch_context=(lambda: dispatch_connection(dispatch_dsn)) if dispatch_dsn else None,
            poll_scope=poll_scope,
            intent_enabled=intent_enabled,
            refresh_series=frozenset(SCOPES[poll_scope]) if poll_scope else frozenset(),
            retain_interrupt_observation=True,
        )
    except readiness.ClockRecoveryPending:
        return "waiting_clock_recovery"
    except readiness.ClockPollPending:
        return "waiting_clock_poll"
    except refresh.Waiting:
        return "waiting_refresh"
    return ("evaluated" if evaluate else "clocked") if result else "idle"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    lane = parser.add_mutually_exclusive_group()
    lane.add_argument("--enroll", action="store_true")
    lane.add_argument("--evaluate", action="store_true")
    lane.add_argument("--interrupt-only", action="store_true")
    lane.add_argument("--capture-interrupt", action="store_true")
    lane.add_argument(
        "--capture-next-market-event",
        action="store_true",
        help="capture only the next current, contiguous committed scalar event",
    )
    lane.add_argument(
        "--capture-next-publisher-event",
        action="store_true",
        help="one-shot: capture ready scalar with committed Publisher Inbox/Ack proof",
    )
    lane.add_argument(
        "--capture-next-market-vector",
        action="store_true",
        help="capture only one serial advance across a fully verified multi-scalar vector",
    )
    lane.add_argument(
        "--capture-next-group-event",
        action="store_true",
        help="capture one verified pinned group's single advancing member-price event",
    )
    lane.add_argument(
        "--capture-next-mixed-event",
        action="store_true",
        help="capture one serial event across fully pinned scalars and one group",
    )
    lane.add_argument(
        "--capture-next-multi-group-event",
        action="store_true",
        help="capture one witnessed source advance across multiple pinned groups and scalars",
    )
    lane.add_argument(
        "--audit-multi-group-recovery",
        action="store_true",
        help="read-only bounded audit of committed multi-group receipt and market originals",
    )
    lane.add_argument(
        "--audit-publisher-recovery",
        action="store_true",
        help="read-only audit of an anchored Publisher Run's full bounded receipt FIFO",
    )
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--interval", type=int, default=5, choices=range(1, 61))
    parser.add_argument("--refresh-scope", choices=sorted(SCOPES))
    parser.add_argument("--dry-run-intents", action="store_true")
    parser.add_argument(
        "--publisher-fenced-enroll",
        action="store_true",
        help="arm the current Publisher journal boundary during a fresh action enrollment",
    )
    args = parser.parse_args()
    if args.audit_multi_group_recovery and not args.once:
        parser.error("recovery audit requires --once")
    if args.audit_publisher_recovery and not args.once:
        parser.error("publisher recovery audit requires --once")
    if args.capture_next_publisher_event and not args.once:
        parser.error("publisher fenced capture requires --once")
    if args.publisher_fenced_enroll and (
        not args.enroll or not args.once or not args.dry_run_intents or not args.refresh_scope
    ):
        parser.error(
            "publisher fenced enrollment requires --enroll --once --dry-run-intents and scope"
        )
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
                publisher_fenced_enroll=args.publisher_fenced_enroll,
                evaluate=args.evaluate,
                interrupt_only=args.interrupt_only,
                capture_interrupt=args.capture_interrupt,
                capture_market_event=args.capture_next_market_event,
                capture_publisher_event=args.capture_next_publisher_event,
                capture_market_vector=args.capture_next_market_vector,
                capture_group_event=args.capture_next_group_event,
                capture_mixed_event=args.capture_next_mixed_event,
                capture_multi_group_event=args.capture_next_multi_group_event,
                audit_multi_group_recovery=args.audit_multi_group_recovery,
                audit_publisher_recovery=args.audit_publisher_recovery,
                poll_scope=args.refresh_scope,
                intent_enabled=args.dry_run_intents,
                dispatch_dsn=os.getenv("AUTOAXE_MARKET_RUNTIME_DSN")
                if args.evaluate and args.refresh_scope
                else None,
            )
        except (ValueError, KeyError, PermissionError, PermissionDenied):
            print("mixed clock: invalid run or authority unavailable", flush=True)
            raise SystemExit(1) from None
        except psycopg.Error:
            print("mixed clock: store unavailable", flush=True)
            if args.once or args.enroll:
                raise SystemExit(1) from None
        else:
            if args.once or args.enroll or result not in {"idle", "observed", "received_interrupt"}:
                print("mixed clock: " + result, flush=True)
            if args.once or args.enroll or result == "stopped":
                return
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
