"""One-shot approved document capture; never inserts reviewed financial values."""

import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg import Connection

from autoaxe.application.official_macro import OfficialSourceError
from autoaxe.infrastructure.event_store import require_event_permission
from autoaxe.infrastructure.jobs import retry_after
from autoaxe.infrastructure.market_store import PermissionDenied, verify_connection

CADENCE = {
    "boj": 3600,
    "sec_edgar": 900,
    "fed": 21600,
    "boe": 21600,
    "ecb": 21600,
    "nvda_ir": 21600,
    "binance_options": 21600,
}


def _grant(conn: Connection[Any], source: str) -> int:
    version = require_event_permission(conn, source)
    circuit = conn.execute(
        "SELECT permission_version,blocked,retry_at>clock_timestamp() "
        "FROM ops.poll_circuits WHERE source_id=%s",
        (source,),
    ).fetchone()
    if circuit and ((circuit[0] == version and circuit[1]) or circuit[2]):
        raise PermissionDenied("document source circuit open")
    return version


def capture_once[T](
    dsn: str,
    source: str,
    fetch: Callable[[Callable[[], None]], T],
    *,
    persist: Callable[[Connection[Any], T, int], None] | None = None,
) -> T:
    """Same source leader as official poller; commit reservation before network.

    All document operations share a per-source interval, including discovery,
    errors, process restarts and attempts to change the selected document.
    """
    if source not in CADENCE:
        raise ValueError("unsupported document source")
    seconds = CADENCE[source]
    with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as conn:
        verify_connection(conn, write=True)
        leader = conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0))",
            ("official:" + source,),
        ).fetchone()
        if not leader or not leader[0]:
            raise PermissionDenied("official source busy")
        with conn.transaction():
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("source:" + source,)
            )
            version = _grant(conn, source)
            row = conn.execute(
                """INSERT INTO ops.official_poll_slots VALUES
                (%s,%s,clock_timestamp(),clock_timestamp()+make_interval(secs=>%s),%s)
                ON CONFLICT(task_id) DO UPDATE SET last_requested_at=EXCLUDED.last_requested_at,
                  next_requested_at=EXCLUDED.next_requested_at,
                  permission_version=EXCLUDED.permission_version
                WHERE ops.official_poll_slots.next_requested_at<=clock_timestamp()
                RETURNING last_requested_at""",
                ("document:" + source, source, seconds, version),
            ).fetchone()
            if row is None:
                raise PermissionDenied("document capture not due")
            reserved_at = row[0]

        def permit() -> None:
            if _grant(conn, source) != version:
                raise PermissionDenied("document permission changed")
            slot = conn.execute(
                "SELECT last_requested_at,permission_version FROM ops.official_poll_slots "
                "WHERE task_id=%s AND source_id=%s",
                ("document:" + source, source),
            ).fetchone()
            if slot != (reserved_at, version):
                raise PermissionDenied("document reservation changed")

        try:
            permit()
            result = fetch(permit)
            with conn.transaction():
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("source:" + source,)
                )
                permit()
                if persist is not None:
                    persist(conn, result, version)
            return result
        except OfficialSourceError as exc:
            with conn.transaction():
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("source:" + source,)
                )
                # Preserve a newer denial/cooldown rather than replacing it
                # with this request's stale error report.
                try:
                    permit()
                except PermissionDenied as denied:
                    raise denied from None
                now = conn.execute("SELECT clock_timestamp()").fetchone()
                assert now is not None
                delay = max(seconds, retry_after(1, exc.retry_header, now[0]))
                blocked = exc.status in (401, 403) or delay > 604800
                retry_at = None if blocked else now[0] + timedelta(seconds=delay)
                if source == "binance_options":
                    # A provider ban or unsupported response is not a transient retry.
                    blocked = blocked or exc.status not in (429, 500, 502, 503, 504, None)
                    invalid_retry = False
                    if exc.retry_header is not None:
                        try:
                            invalid_retry = not math.isfinite(float(exc.retry_header))
                        except ValueError:
                            pass  # HTTP-date headers are handled by retry_after.
                    if invalid_retry or delay > 604800:
                        # Require an explicit operator resolution; a grant rotation alone
                        # must not shorten a ban with unusable/very long Retry-After.
                        blocked = True
                        retry_at = datetime(9999, 1, 1, tzinfo=UTC)
                    elif exc.status == 418:
                        retry_at = now[0] + timedelta(seconds=max(delay, 259200))
                    elif blocked:
                        retry_at = None
                conn.execute(
                    """INSERT INTO ops.poll_circuits VALUES (%s,%s,%s,%s,%s)
                    ON CONFLICT(source_id) DO UPDATE SET
                      permission_version=EXCLUDED.permission_version,
                      blocked=EXCLUDED.blocked,retry_at=EXCLUDED.retry_at,
                      reason=EXCLUDED.reason""",
                    (
                        source,
                        version,
                        blocked,
                        retry_at,
                        "document_http_" + str(exc.status or "error"),
                    ),
                )
            raise
