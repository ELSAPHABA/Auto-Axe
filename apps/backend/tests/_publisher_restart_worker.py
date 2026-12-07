"""Session86-89 disposable-process harness for PostgreSQL crash/lock recovery.

Spawned as a separate OS Python process. This is not a production daemon and
never contacts any market provider or trading gateway. Simulated XNYS time and
the fault points are confined to the test subprocess.
"""

import argparse
import os
import sys
import time
from datetime import UTC, datetime

import psycopg

from autoaxe.entrypoints.workflow_mixed_clock_cli import run_once
from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_publisher_processing as processing
from autoaxe.infrastructure import workflow_store as store


def _uncommitted_barrier(phase: str) -> None:
    print(f"UNCOMMITTED:{phase}:pid={os.getpid()}", flush=True)
    while True:
        time.sleep(1)


def _committed_barrier(phase: str) -> None:
    """Signal ONLY after the real operation's database transactions committed.

    This models an acknowledgement lost after commit, not an uncommitted
    rollback. The controlling test process checks persisted rows *before*
    terminating this actual OS process.
    """
    print(f"COMMITTED:{phase}:pid={os.getpid()}", flush=True)
    while True:
        time.sleep(1)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("receive", "ack", "capture", "stop", "complete", "audit"))
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--kill-before-commit", action="store_true")
    parser.add_argument("--kill-after-commit", action="store_true")
    parser.add_argument(
        "--announce-lock-attempt",
        action="store_true",
        help="test-only signal before the phase's real database lock operation",
    )
    args = parser.parse_args()

    if os.getenv("AUTOAXE_DISPOSABLE_DB") != "true":
        parser.error("disposable-only test process")
    if args.kill_before_commit and args.kill_after_commit:
        parser.error("choose exactly one crash boundary")
    if args.announce_lock_attempt and args.phase == "audit":
        parser.error("read-only audit has no write lock attempt")
    simulated = datetime.fromisoformat(os.environ["AUTOAXE_TEST_XNYS_AT"]).astimezone(UTC)
    app = os.environ["AUTOAXE_APP_RUNTIME_DSN"]
    dry = os.environ["AUTOAXE_DRY_RUN_RUNTIME_DSN"]
    market_read = os.environ["AUTOAXE_MARKET_READ_DSN"]
    market_write = os.environ["AUTOAXE_MARKET_RUNTIME_DSN"]
    owner = os.environ["AUTOAXE_OWNER_SUBJECT_REF"]

    real_snapshot = ingress.market_snapshot

    def test_snapshot(conn):
        real_snapshot(conn)
        return simulated

    ingress.market_snapshot = test_snapshot
    store.db_now = lambda conn: simulated

    if args.announce_lock_attempt:
        # A child process can need several seconds to import dependencies
        # and validate Owner authority before reaching the DRY_RUN Run lock.
        # Signal AFTER those preparations, immediately before the concrete
        # FOR UPDATE, so the parent does not guess from Popen scheduling.
        if args.phase in {"capture", "stop"}:
            real_run = store._run
            announced = False

            def announced_run(*a, **kw):
                nonlocal announced
                if not announced:
                    print(f"LOCK_ATTEMPT:{args.phase}:pid={os.getpid()}", flush=True)
                    announced = True
                return real_run(*a, **kw)

            store._run = announced_run
        else:
            real_reconcile = processing.reconcile

            def announced_reconcile(*a, **kw):
                print(f"LOCK_ATTEMPT:{args.phase}:pid={os.getpid()}", flush=True)
                return real_reconcile(*a, **kw)

            processing.reconcile = announced_reconcile

    if args.phase == "receive":
        with psycopg.connect(market_read) as market, psycopg.connect(dry) as local:
            if args.announce_lock_attempt:
                print(f"LOCK_ATTEMPT:receive:pid={os.getpid()}", flush=True)
            done = delivery.receive(market, local)
            assert done.after > 0 if args.kill_before_commit else done.after >= done.before
            if args.kill_before_commit:
                _uncommitted_barrier(args.phase)
        result = f"received={done.after}"
    elif args.phase == "ack":
        with psycopg.connect(dry) as committed, psycopg.connect(market_write) as market:
            if args.announce_lock_attempt:
                print(f"LOCK_ATTEMPT:ack:pid={os.getpid()}", flush=True)
            done = delivery.acknowledge(committed, market)
            assert done.after > 0 if args.kill_before_commit else done.after >= done.before
            if args.kill_before_commit:
                _uncommitted_barrier(args.phase)
        result = f"acknowledged={done.after}"
    elif args.phase == "complete":
        with psycopg.connect(dry) as local, psycopg.connect(market_read) as market:
            done = processing.reconcile(local, market, owner=owner, run_id=args.run_id)
            if args.kill_before_commit:
                assert done.after == 1
                _uncommitted_barrier(args.phase)
        result = f"completed={done.after}"
    else:
        if args.kill_before_commit:
            if args.phase == "capture":
                original = receipts.append

                def interrupted_append(*a, **kw):
                    value = original(*a, **kw)
                    _uncommitted_barrier(args.phase)
                    return value

                receipts.append = interrupted_append
            elif args.phase == "stop":
                original = receipts.acknowledge

                def interrupted_acknowledge(*a, **kw):
                    value = original(*a, **kw)
                    _uncommitted_barrier(args.phase)
                    return value

                receipts.acknowledge = interrupted_acknowledge
            else:
                parser.error("audit is read-only and has no commit fault point")
        result = run_once(
            app,
            dry,
            market_read,
            owner,
            args.run_id,
            capture_publisher_event=args.phase == "capture",
            interrupt_only=args.phase == "stop",
            audit_publisher_recovery=args.phase == "audit",
        )
    if args.kill_after_commit:
        if args.phase == "audit":
            parser.error("read-only audit is not a commit boundary")
        _committed_barrier(args.phase)
    print(f"RESULT:{args.phase}:pid={os.getpid()}:{result}", flush=True)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Keep DSNs and provider credentials out of process stderr.
        print(f"TEST_WORKER_FAILED:{type(exc).__name__}", file=sys.stderr, flush=True)
        raise SystemExit(1) from None
