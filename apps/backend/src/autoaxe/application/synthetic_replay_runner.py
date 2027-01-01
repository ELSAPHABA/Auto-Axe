"""One exact operator-selected synthetic backtest job; no scheduler or external effects."""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from psycopg import Connection, IsolationLevel
from psycopg.pq import TransactionStatus

from autoaxe.infrastructure import replay_jobs as jobs
from autoaxe.infrastructure.config import Settings

Connect = Callable[[], Connection[Any]]
MAX_STEPS = 16
BACKTEST_DB = "autoaxe_backtest"
BACKTEST_ROLE = "autoaxe_backtest_runtime"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})


@dataclass(frozen=True)
class RunnerReport:
    """Only committed job metadata, not a claim of result or provider authentication."""

    status: str
    generation: int
    completed_cuts: int
    total_cuts: int
    steps_committed: int
    stop_reason: str
    external_order_allowed: Literal[False] = False


def require_fixture() -> None:
    if os.getenv("AUTOAXE_DISPOSABLE_DB") != "true":
        raise PermissionError("disposable fixture DB required")
    Settings()


def validate_target(owner: str, job_id: str, request_sha256: str) -> None:
    require_fixture()
    if (
        not isinstance(owner, str)
        or not 1 <= len(owner) <= 128
        or not owner.strip()
        or "\x00" in owner
        or not isinstance(job_id, str)
        or str(UUID(job_id)) != job_id
        or not isinstance(request_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", request_sha256)
    ):
        raise ValueError("invalid replay job target")


def _bounded(value: int, limit: int) -> None:
    if type(value) is not int or not 1 <= value <= limit:
        raise ValueError("invalid replay runner bound")


def _check_connection(conn: Connection[Any], *, read_only: bool) -> None:
    # The caller factory is trusted. Verify the actual destination, login and
    # current role, not only the provided DSN. Do this before touching any job.
    if (
        conn.closed
        or conn.autocommit
        or conn.info.transaction_status != TransactionStatus.IDLE
        or conn.info.dbname != BACKTEST_DB
        or conn.info.user != BACKTEST_ROLE
        or conn.info.hostaddr not in LOOPBACK_HOSTS
        or conn.info.server_version // 10000 != 17
    ):
        raise PermissionError("isolated backtest runtime required")
    conn.isolation_level = IsolationLevel.READ_COMMITTED
    conn.read_only = read_only
    conn.execute("SET LOCAL statement_timeout = '10s'")
    conn.execute("SET LOCAL lock_timeout = '5s'")
    role = conn.execute(
        """SELECT current_database(), current_user, session_user,
            r.rolsuper, r.rolcreatedb, r.rolcreaterole, r.rolreplication, r.rolbypassrls,
            EXISTS(SELECT 1 FROM pg_auth_members a WHERE a.member=r.oid)
            FROM pg_roles r WHERE r.rolname=current_user"""
    ).fetchone()
    if role != (
        BACKTEST_DB,
        BACKTEST_ROLE,
        BACKTEST_ROLE,
        False,
        False,
        False,
        False,
        False,
        False,
    ):
        raise PermissionError("nonprivileged backtest runtime required")
    if conn.execute("SHOW transaction_read_only").fetchone() != (("on" if read_only else "off"),):
        raise PermissionError("unexpected backtest transaction mode")


def _target(conn: Connection[Any], owner: str, job_id: str, request_sha256: str) -> jobs.ReplayJob:
    job = jobs.get_job(conn, owner, job_id)
    if job is None or job.request_sha256 != request_sha256:
        raise ValueError("unknown or mismatched replay target")
    return job


def _report(job: jobs.ReplayJob, steps: int, reason: str) -> RunnerReport:
    return RunnerReport(
        job.status, job.generation, job.completed_cuts, job.total_cuts, steps, reason
    )


def _read(connect: Connect, owner: str, job_id: str, request_sha256: str) -> jobs.ReplayJob:
    with connect() as conn:
        _check_connection(conn, read_only=True)
        result = _target(conn, owner, job_id, request_sha256)
    return result


def read_targeted_replay(
    connect: Connect, *, owner: str, job_id: str, request_sha256: str
) -> RunnerReport:
    """Read-only committed status of the exact target; never evaluate or advance it."""
    validate_target(owner, job_id, request_sha256)
    return _report(_read(connect, owner, job_id, request_sha256), 0, "status_only")


def run_targeted_replay(
    connect: Connect,
    *,
    owner: str,
    job_id: str,
    request_sha256: str,
    max_steps: int = 1,
    lease_seconds: int = 30,
    cuts_per_step: int = 1,
) -> RunnerReport:
    """One claim and up to max_steps committed chunks of S67 replay.

    Each transaction uses a fresh connection. Claim acknowledgement must precede
    the first advance; each advance acknowledgement must precede the next.
    Ambiguous commit failures propagate, never blindly retry. A partial run
    abandons its in-memory token and leaves the DB lease for natural expiry.
    """
    validate_target(owner, job_id, request_sha256)
    _bounded(max_steps, MAX_STEPS)
    _bounded(lease_seconds, 600)
    _bounded(cuts_per_step, jobs.MAX_NEW_CUTS)
    with connect() as conn:
        _check_connection(conn, read_only=False)
        job = _target(conn, owner, job_id, request_sha256)
        if job.status in {"completed", "cancelled"}:
            lease = None
        else:
            lease = jobs.claim(conn, owner, job_id, lease_seconds)
    if lease is None:
        # Resolve a possible competing committed cancel/completion without
        # reporting an uncommitted snapshot or stealing a still-active lease.
        job = _read(connect, owner, job_id, request_sha256)
        reason = job.status if job.status in {"completed", "cancelled"} else "lease_unavailable"
        return _report(job, 0, reason)

    steps = 0
    for _ in range(max_steps):
        try:
            with connect() as conn:
                _check_connection(conn, read_only=False)
                # Recheck the external input pin in every write transaction.
                _target(conn, owner, job_id, request_sha256)
                updated = jobs.advance(conn, lease, max_cuts=cuts_per_step)
        except jobs.StaleReplayLease:
            job = _read(connect, owner, job_id, request_sha256)
            reason = job.status if job.status in {"completed", "cancelled"} else "lease_lost"
            return _report(job, steps, reason)
        steps += 1
        job = updated
        if job.status == "completed":
            return _report(job, steps, "completed")
    return _report(job, steps, "step_limit")
