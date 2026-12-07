"""Explicit disposable-only, bounded Publisher Stop-first DRY_RUN recovery.

This is a development harness, NOT an unattended worker/scheduler. It reads
only already committed Market originals; it does not fetch providers, evaluate
actions, dispatch orders, enroll a Run, or reconstruct missing observations.
Each database write phase commits independently before the next phase begins.
"""

import argparse
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import psycopg

from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.entrypoints import workflow_mixed_clock_cli as clock
from autoaxe.infrastructure import workflow_publisher_delivery as delivery
from autoaxe.infrastructure import workflow_publisher_processing as processing
from autoaxe.infrastructure import workflow_store as store

PHASES = (
    "preflight",
    "receive",
    "ack",
    "capture",
    "stop",
    "audit",
    "complete",
    "verify",
)
MAX_ATTEMPTS = 2
MAX_REFERENCE_PAGES = 4
RETRYABLE_SQLSTATES = frozenset(
    {
        "40001",  # serialization_failure
        "40P01",  # deadlock_detected
        "55P03",  # lock_not_available
        "57014",  # query_canceled / statement timeout
        "57P01",  # admin_shutdown (lost server session)
    }
)


@dataclass(frozen=True)
class Step:
    name: str
    result: str
    attempts: int


def retryable(error: Exception) -> bool:
    """Retry only known transient PostgreSQL errors, never owner/ledger faults."""
    if not isinstance(error, psycopg.Error):
        return False
    sqlstate = error.sqlstate
    if sqlstate in RETRYABLE_SQLSTATES:
        return True
    return isinstance(error, psycopg.OperationalError) and (
        sqlstate is None or sqlstate.startswith("08")
    )


def coordinate(
    operations: Mapping[str, Callable[[], str]],
    *,
    attempts: int = 2,
    sleep: Callable[[float], Any] = time.sleep,
) -> tuple[Step, ...]:
    """Fixed order, finite attempts, no replay of an already returned success.

    Each operation opens fresh connections and must be safe to repeat when its
    COMMIT succeeded but the caller lost the acknowledgement. No retry of
    source/authorization/ledger conflicts or arbitrary exception subclasses.
    """
    if type(attempts) is not int or not 1 <= attempts <= MAX_ATTEMPTS:
        raise ValueError("recovery attempts must be 1 or 2")
    if set(operations) != set(PHASES):
        raise ValueError("recovery requires all fixed Publisher phases")
    completed: list[Step] = []
    for phase in PHASES:
        operation = operations[phase]
        for number in range(1, attempts + 1):
            try:
                result = operation()
                if not isinstance(result, str) or not result:
                    raise store.Conflict("publisher recovery phase returned no evidence")
                completed.append(Step(phase, result, number))
                break
            except psycopg.Error as exc:
                if not retryable(exc) or number == attempts:
                    raise
                # One short bounded delay. Restart this phase on fresh DB
                # connections; never reuse a failed PostgreSQL transaction.
                sleep(0.1 * number)
    return tuple(completed)


def run_once(
    app_dsn: str,
    dry_dsn: str,
    market_read_dsn: str,
    market_write_dsn: str,
    *,
    owner: str,
    run_id: str,
    attempts: int = 2,
    max_reference_pages: int = 1,
    sleep: Callable[[float], Any] = time.sleep,
) -> tuple[Step, ...]:
    """One explicitly requested disposable Run, no automatic enrollment."""
    if os.getenv("AUTOAXE_DISPOSABLE_DB") != "true":
        raise PermissionError("bounded recovery is disposable-only")
    if not owner or not run_id or not is_configured_owner(owner):
        raise PermissionError("configured Owner and one Run required")
    if not all((app_dsn, dry_dsn, market_read_dsn, market_write_dsn)):
        raise ValueError("all four private database connections are required")
    if type(max_reference_pages) is not int or not 1 <= max_reference_pages <= MAX_REFERENCE_PAGES:
        raise ValueError("reference page limit must be 1 to 4")

    # The first operation is a read-only *authenticated* audit of a genuine
    # Publisher-fenced enrollment. Unauthorized Runs cannot even mutate the
    # global reference Inbox or Market acknowledgement in this coordinator.
    def audit() -> str:
        try:
            audited = clock.run_once(
                app_dsn,
                dry_dsn,
                market_read_dsn,
                owner,
                run_id,
                audit_publisher_recovery=True,
            )
        except KeyError as exc:
            # The existing check_import raises KeyError for an unknown Run.
            # Normalize it before any global Publisher write can happen.
            raise store.Conflict("publisher recovery requires an imported Run") from exc
        if not audited.startswith("publisher_chain_verified receipts="):
            raise store.Conflict("publisher recovery preflight was not verified")
        return audited

    def receive() -> str:
        # One source page per independent committed DRY_RUN transaction.
        # No historical market observation is replayed; all pages are
        # bounded immutable Journal references. A failure can leave a
        # durable prefix that the next *explicit* one-shot resumes safely.
        for _page in range(max_reference_pages):
            with psycopg.connect(market_read_dsn) as market:
                with psycopg.connect(dry_dsn) as local:
                    done = delivery.receive(market, local, limit=32)
            state["received_after"] = done.after
            state["publisher_head"] = done.head
            if done.after == done.head:
                return f"reference_cursor={done.after}/{done.head}"
            if done.after <= done.before:
                raise store.Conflict("publisher reference page made no progress")
        raise store.Conflict("publisher reference backlog requires another explicit one-shot")

    def ack() -> str:
        # Reopen DRY_RUN to read only its *committed* Inbox. This is never a
        # distributed transaction with receive(); a lost response is safe.
        # Ack each bounded page in a NEW Market transaction, never before
        # its DRY_RUN Inbox reference has been committed independently.
        for _page in range(max_reference_pages):
            with psycopg.connect(dry_dsn) as committed:
                with psycopg.connect(market_write_dsn) as market:
                    done = delivery.acknowledge(committed, market, limit=32)
            if done.after > state["received_after"]:
                raise store.Conflict("publisher acknowledgement ahead of received references")
            if (
                done.after == done.consumer_head
                and done.after == state["received_after"]
                and done.after == state["publisher_head"]
            ):
                return f"ack_cursor={done.after}/{done.consumer_head}"
            if done.after <= done.before:
                raise store.Conflict("publisher acknowledgement page made no progress")
        raise store.Conflict("publisher acknowledgement backlog requires another explicit one-shot")

    def capture() -> str:
        value = clock.run_once(
            app_dsn,
            dry_dsn,
            market_read_dsn,
            owner,
            run_id,
            capture_publisher_event=True,
        )
        if value not in ("received_interrupt", "idle", "stopped"):
            raise store.Conflict("publisher capture did not return a recognized state")
        return value

    def stop() -> str:
        value = clock.run_once(
            app_dsn,
            dry_dsn,
            market_read_dsn,
            owner,
            run_id,
            interrupt_only=True,
        )
        if value not in ("observed", "stopped", "idle"):
            raise store.Conflict("publisher Stop pass returned an unknown state")
        return value

    def complete() -> str:
        with psycopg.connect(market_read_dsn) as market:
            with psycopg.connect(dry_dsn) as local:
                done = processing.reconcile(local, market, owner=owner, run_id=run_id)
        return f"completion_cursor={done.after}"

    state: dict[str, int] = {}
    return coordinate(
        {
            "preflight": audit,
            "receive": receive,
            "ack": ack,
            "capture": capture,
            "stop": stop,
            "audit": audit,
            "complete": complete,
            "verify": audit,
        },
        attempts=attempts,
        sleep=sleep,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", required=True, action="store_true")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--max-attempts", type=int, default=2, choices=(1, 2))
    parser.add_argument(
        "--max-reference-pages",
        type=int,
        default=1,
        choices=range(1, MAX_REFERENCE_PAGES + 1),
        help="explicit maximum of 32-event Inbox/Ack pages per phase (default 1)",
    )
    args = parser.parse_args()
    if os.getenv("AUTOAXE_DISPOSABLE_DB") != "true":
        parser.error("one-shot Publisher recovery is disposable-only; not a production supervisor")
    needed = {
        "app_dsn": "AUTOAXE_APP_RUNTIME_DSN",
        "dry_dsn": "AUTOAXE_DRY_RUN_RUNTIME_DSN",
        "market_read_dsn": "AUTOAXE_MARKET_READ_DSN",
        "market_write_dsn": "AUTOAXE_MARKET_RUNTIME_DSN",
    }
    if not all(os.getenv(key) for key in needed.values()):
        parser.error("all private application/dry-run/market database connections required")
    owner = os.getenv("AUTOAXE_OWNER_SUBJECT_REF", "").strip()
    if not is_configured_owner(owner):
        parser.error("configured Owner required")
    try:
        result = run_once(
            os.environ[needed["app_dsn"]],
            os.environ[needed["dry_dsn"]],
            os.environ[needed["market_read_dsn"]],
            os.environ[needed["market_write_dsn"]],
            owner=owner,
            run_id=args.run_id,
            attempts=args.max_attempts,
            max_reference_pages=args.max_reference_pages,
        )
    except Exception as exc:
        # The exception may contain a PostgreSQL DSN or source row. Expose
        # only a safe type; never print a traceback, raw error or credentials.
        parser.exit(1, f"RECOVERY_FAILED:{type(exc).__name__}\n")
    for stage in result:
        print(f"RECOVERY:{stage.name}:attempts={stage.attempts}:{stage.result}")


if __name__ == "__main__":
    main()
