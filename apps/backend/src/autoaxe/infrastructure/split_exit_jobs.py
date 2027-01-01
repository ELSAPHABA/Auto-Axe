"""Caller-transactional, isolated four-cut hypothetical split-exit replay jobs.

Only the fixed S75 evaluator is admitted. Trusted fixture callers supply the
owner and externally kept request pin; no authentication, generic scheduler,
provider, network, order, account, or production runtime is implemented here.
"""

from dataclasses import dataclass
from typing import Any, Final
from uuid import uuid4

from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.domain.split_exit_job_request import SplitExitJobRequest, decode_split_exit_job_request
from autoaxe.domain.synthetic_split_exit_ledger import (
    SyntheticSplitExitLedger,
    resume_synthetic_split_exit_ledger,
)
from autoaxe.infrastructure.replay_jobs import _check, _ref, _uuid

_COLUMNS: Final = (
    "id,owner_ref,status,generation,completed_cuts,total_cuts,request_sha256,ledger_sha256"
)


@dataclass(frozen=True)
class SplitExitJob:
    id: str
    owner: str
    status: str
    generation: int
    completed_cuts: int
    total_cuts: int
    request_sha256: str
    ledger_sha256: str | None


@dataclass(frozen=True)
class SplitExitLease:
    job_id: str
    owner: str
    generation: int
    token: str


class StaleSplitExitLease(ValueError):
    """The claim or observed split-exit prefix no longer permits progress."""


def _view(row: dict[str, Any]) -> SplitExitJob:
    return SplitExitJob(
        str(row["id"]),
        row["owner_ref"],
        row["status"],
        row["generation"],
        row["completed_cuts"],
        row["total_cuts"],
        row["request_sha256"],
        row["ledger_sha256"],
    )


def _request(row: dict[str, Any], trusted_request_sha256: str) -> SplitExitJobRequest:
    if row["request_sha256"] != trusted_request_sha256 or row["total_cuts"] != 4:
        raise ValueError("stored split-exit request pin or schedule mismatch")
    return decode_split_exit_job_request(bytes(row["request_bytes"]), trusted_request_sha256)


def _prefix(request: SplitExitJobRequest, row: dict[str, Any]) -> SyntheticSplitExitLedger | None:
    n = row["completed_cuts"]
    if n == 0:
        if row["ledger_bytes"] is not None or row["ledger_sha256"] is not None:
            raise ValueError("unexpected stored split-exit prefix")
        return None
    rebuilt = request.ledger(n)
    if (
        rebuilt.sha256 != row["ledger_sha256"]
        or row["ledger_bytes"] is None
        or rebuilt.canonical_json.encode("utf-8") != bytes(row["ledger_bytes"])
    ):
        raise ValueError("stored split-exit prefix mismatch")
    return rebuilt


def enqueue(
    conn: Connection[Any], owner: str, key: str, body: bytes, trusted_sha256: str
) -> SplitExitJob:
    """Permanently bind owner+idempotency key to the raw request, without evaluating it."""
    _check(conn, write=True)
    _ref(owner)
    _ref(key)
    decode_split_exit_job_request(body, trusted_sha256)
    with conn.cursor(row_factory=dict_row) as cur:
        fresh = cur.execute(
            f"""INSERT INTO ops.synthetic_split_exit_jobs
                (id,owner_ref,idempotency_key,request_bytes,request_sha256,total_cuts)
                VALUES (%s,%s,%s,%s,%s,4) ON CONFLICT (owner_ref,idempotency_key)
                DO NOTHING RETURNING {_COLUMNS}""",
            (uuid4(), owner, key, body, trusted_sha256),
        ).fetchone()
        if fresh is not None:
            return _view(fresh)
        old = cur.execute(
            f"""SELECT {_COLUMNS},request_bytes FROM ops.synthetic_split_exit_jobs
                WHERE owner_ref=%s AND idempotency_key=%s""",
            (owner, key),
        ).fetchone()
        if old is None or old["request_sha256"] != trusted_sha256 or old["request_bytes"] != body:
            raise ValueError("split-exit idempotency input mismatch")
        return _view(old)


def get_job(conn: Connection[Any], owner: str, job_id: str) -> SplitExitJob | None:
    """Owner-scoped progress only; no receipt reconstruction."""
    _check(conn)
    _ref(owner)
    if not _uuid(job_id):
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            f"SELECT {_COLUMNS} FROM ops.synthetic_split_exit_jobs WHERE id=%s AND owner_ref=%s",
            (job_id, owner),
        ).fetchone()
        return None if row is None else _view(row)


def claim(
    conn: Connection[Any], owner: str, job_id: str, lease_seconds: int = 30
) -> SplitExitLease | None:
    """Claim only this separate kind, using a new DB-clock generation and token."""
    _check(conn, write=True)
    _ref(owner)
    if type(lease_seconds) is not int or not 1 <= lease_seconds <= 600:
        raise ValueError("invalid split-exit lease duration")
    if not _uuid(job_id):
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        locked = cur.execute(
            """SELECT id FROM ops.synthetic_split_exit_jobs WHERE id=%s AND owner_ref=%s
                AND (status='queued' OR (status='running' AND lease_until<=clock_timestamp()))
                FOR UPDATE SKIP LOCKED""",
            (job_id, owner),
        ).fetchone()
        if locked is None:
            return None
        token = uuid4()
        row = cur.execute(
            """UPDATE ops.synthetic_split_exit_jobs SET status='running',generation=generation+1,
                lease_token=%s,lease_until=clock_timestamp()+make_interval(secs=>%s)
                WHERE id=%s AND owner_ref=%s
                AND (status='queued' OR (status='running' AND lease_until<=clock_timestamp()))
                RETURNING generation""",
            (token, lease_seconds, job_id, owner),
        ).fetchone()
        return None if row is None else SplitExitLease(job_id, owner, row["generation"], str(token))


def advance(
    conn: Connection[Any], lease: SplitExitLease, *, trusted_request_sha256: str
) -> SplitExitJob:
    """Add exactly one cut; compare independently rebuilt prior receipt before actual S75 resume."""
    _check(conn, write=True)
    if (
        type(lease) is not SplitExitLease
        or not _uuid(lease.job_id)
        or not _uuid(lease.token)
        or type(lease.generation) is not int
        or not 1 <= lease.generation <= 2**63 - 1
    ):
        raise StaleSplitExitLease("invalid split-exit lease")
    _ref(lease.owner)
    fence = (lease.job_id, lease.owner, lease.generation, lease.token)
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            f"""SELECT {_COLUMNS},request_bytes,ledger_bytes FROM ops.synthetic_split_exit_jobs
                WHERE id=%s AND owner_ref=%s AND generation=%s AND lease_token=%s
                AND status='running' AND lease_until>clock_timestamp()""",
            fence,
        ).fetchone()
        if row is None:
            raise StaleSplitExitLease("inactive split-exit lease")
        request = _request(row, trusted_request_sha256)
        previous = _prefix(request, row)
        count = row["completed_cuts"] + 1
        receipt = (
            request.ledger(count)
            if previous is None
            else resume_synthetic_split_exit_ledger(
                previous,
                trusted_sha256=row["ledger_sha256"],
                schedule=request.schedule,
                signals=request.signals,
                prices=request.prices,
                through=count,
            )
        )
        complete = count == 4
        body = receipt.canonical_json.encode("utf-8")
        # Compute without the row lock. Acquire the lock before evaluating
        # the final deadline, so a waiting writer cannot commit after expiry.
        cur.execute(
            "SELECT id FROM ops.synthetic_split_exit_jobs WHERE id=%s AND owner_ref=%s FOR UPDATE",
            (lease.job_id, lease.owner),
        ).fetchone()
        updated = cur.execute(
            f"""UPDATE ops.synthetic_split_exit_jobs
                SET completed_cuts=%s,ledger_bytes=%s,ledger_sha256=%s,
                status=CASE WHEN %s THEN 'completed' ELSE 'running' END,
                lease_token=CASE WHEN %s THEN NULL ELSE lease_token END,
                lease_until=CASE WHEN %s THEN NULL ELSE lease_until END
                WHERE id=%s AND owner_ref=%s AND generation=%s AND lease_token=%s
                AND status='running' AND lease_until>clock_timestamp()
                AND completed_cuts=%s AND ledger_sha256 IS NOT DISTINCT FROM %s
                AND ledger_bytes IS NOT DISTINCT FROM %s AND request_sha256=%s
                RETURNING {_COLUMNS}""",
            (
                count,
                body,
                receipt.sha256,
                complete,
                complete,
                complete,
                *fence,
                row["completed_cuts"],
                row["ledger_sha256"],
                row["ledger_bytes"],
                row["request_sha256"],
            ),
        ).fetchone()
        if updated is None:
            raise StaleSplitExitLease("split-exit lease or prefix changed")
        return _view(updated)


def cancel(conn: Connection[Any], owner: str, job_id: str) -> SplitExitJob | None:
    """Terminal cancellation preserves only the last committed hypothetical prefix."""
    _check(conn, write=True)
    _ref(owner)
    if not _uuid(job_id):
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            f"""UPDATE ops.synthetic_split_exit_jobs SET status='cancelled',
                lease_token=NULL,lease_until=NULL WHERE id=%s AND owner_ref=%s
                AND status IN ('queued','running') RETURNING {_COLUMNS}""",
            (job_id, owner),
        ).fetchone()
        if row is not None:
            return _view(row)
    return get_job(conn, owner, job_id)


def completed_result(
    conn: Connection[Any], owner: str, job_id: str, *, trusted_request_sha256: str
) -> SyntheticSplitExitLedger | None:
    """Recompute and verify complete receipt only, even if its ledger never closed."""
    _check(conn)
    _ref(owner)
    if not _uuid(job_id):
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            f"""SELECT {_COLUMNS},request_bytes,ledger_bytes FROM ops.synthetic_split_exit_jobs
                WHERE id=%s AND owner_ref=%s AND status='completed'""",
            (job_id, owner),
        ).fetchone()
    if row is None:
        return None
    if row["completed_cuts"] != 4:
        raise ValueError("incomplete stored split-exit result")
    return _prefix(_request(row, trusted_request_sha256), row)
