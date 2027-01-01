"""Export one committed, owner-scoped cohort of actual fixed S89 jobs.

A trusted local caller provides the disposable backtest connection and both
external pins for each job. One SELECT reads all completed rows in a single
committed snapshot; no queue, write, execution, provider or account access.
"""

import json
from datetime import datetime
from decimal import Decimal
from hashlib import sha256
from typing import Any

from psycopg import Connection
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from autoaxe.application.synthetic_replay_runner import (
    BACKTEST_DB,
    BACKTEST_ROLE,
    LOOPBACK_HOSTS,
    require_fixture,
)
from autoaxe.domain.split_exit_job_request import SplitExitJobRequest, decode_split_exit_job_request
from autoaxe.domain.synthetic_condition_ledger import SCOPE
from autoaxe.domain.synthetic_ledger_realized_report import (
    LedgerCohortMember,
    _coverage,
    _members,
    _time,
    build_synthetic_ledger_realized_report,
)
from autoaxe.domain.synthetic_replay_report import _canonical
from autoaxe.domain.synthetic_split_exit_report import (
    FORMAT,
    MAX_REPORT_BYTES,
    CompletedSplitExitReport,
    SplitExitJobRef,
    _owner_sha256,
    _refs,
)
from autoaxe.domain.weekly_realized_returns import WeekCoverage


def export_completed_split_exit_report(
    conn: Connection[Any],
    *,
    owner: str,
    jobs: tuple[SplitExitJobRef, ...],
    start_at: datetime,
    opening_balance: Decimal,
    coverage: tuple[WeekCoverage, ...],
    weekly_risk_free: Decimal,
    periods_per_year: int,
) -> CompletedSplitExitReport:
    """Build the exact disclosed S76/S26 aggregate from independently verified completed jobs."""
    owner_pin = _owner_sha256(owner)
    refs = _refs(jobs)
    start = _time(start_at)
    weeks = _coverage(start, coverage)
    require_fixture()
    if (
        conn.closed
        or not conn.autocommit
        or conn.info.transaction_status != TransactionStatus.IDLE
        or conn.info.dbname != BACKTEST_DB
        or conn.info.user != BACKTEST_ROLE
        or conn.info.hostaddr not in LOOPBACK_HOSTS
        or conn.info.server_version // 10000 != 17
    ):
        raise PermissionError("idle autocommit disposable backtest runtime required")
    # One autocommit statement, even under READ COMMITTED, cannot observe
    # caller-provisional completion or assemble members from differing snapshots.
    # Enforce the actual login/current role ceilings inside that same statement.
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """SELECT j.id,j.request_bytes,j.request_sha256,j.ledger_bytes,j.ledger_sha256
               FROM ops.synthetic_split_exit_jobs j
               JOIN pg_roles r ON r.rolname=current_user
               WHERE j.owner_ref=%s AND j.id=ANY(%s::uuid[])
               AND j.status='completed' AND j.completed_cuts=4 AND j.total_cuts=4
               AND current_database()=%s AND current_user=%s AND session_user=%s
               AND NOT (r.rolsuper OR r.rolcreatedb OR r.rolcreaterole
                        OR r.rolreplication OR r.rolbypassrls)
               AND NOT EXISTS (SELECT 1 FROM pg_auth_members a WHERE a.member=r.oid)""",
            (owner, [ref.job_id for ref in refs], BACKTEST_DB, BACKTEST_ROLE, BACKTEST_ROLE),
        ).fetchall()
    by_id = {str(row["id"]): row for row in rows}
    if len(by_id) != len(refs):
        raise ValueError("all exact completed split-exit owner jobs required")

    requests: list[SplitExitJobRequest] = []
    members: list[LedgerCohortMember] = []
    for ref in refs:
        row = by_id[ref.job_id]
        if (
            row["request_sha256"] != ref.request_sha256
            or row["ledger_sha256"] != ref.ledger_sha256
            or row["ledger_bytes"] is None
        ):
            raise ValueError("completed split-exit job pin mismatch")
        request = decode_split_exit_job_request(bytes(row["request_bytes"]), ref.request_sha256)
        requests.append(request)
        members.append(
            LedgerCohortMember(request.schedule, request.signals, request.prices, ref.ledger_sha256)
        )
    cohort_members = tuple(members)
    # Check all member schedules and the aggregate tape cap before any replay.
    _members(cohort_members, start, weeks[-1].end_at)
    for ref, request in zip(refs, requests, strict=True):
        ledger = request.ledger(4)
        if (
            ledger.completed_cuts != 4
            or ledger.sha256 != ref.ledger_sha256
            or ledger.canonical_json.encode("utf-8") != bytes(by_id[ref.job_id]["ledger_bytes"])
        ):
            raise ValueError(
                "completed split-exit receipt differs from independently rebuilt facts"
            )
    cohort = build_synthetic_ledger_realized_report(
        members=cohort_members,
        start_at=start,
        opening_balance=opening_balance,
        coverage=weeks,
        weekly_risk_free=weekly_risk_free,
        periods_per_year=periods_per_year,
    )
    # Read only freshly produced bounded product bytes, never a stored job
    # receipt or caller-supplied net. Bind both existing canonical artifacts.
    body = _canonical(
        {
            "format_version": FORMAT,
            "scope": SCOPE,
            "external_order_allowed": False,
            "owner_sha256": owner_pin,
            "jobs": [
                {
                    "job_id": ref.job_id,
                    "request_sha256": ref.request_sha256,
                    "ledger_sha256": ref.ledger_sha256,
                }
                for ref in refs
            ],
            "cohort_sha256": cohort.sha256,
            "cohort": json.loads(cohort.canonical_json),
            "artifact_sha256": cohort.artifact.sha256,
            "artifact": json.loads(cohort.artifact.canonical_json),
        }
    )
    if not 1 <= len(body) <= MAX_REPORT_BYTES:
        raise ValueError("generated split-exit report exceeds byte limit")
    return CompletedSplitExitReport(body, sha256(body).hexdigest(), cohort)
