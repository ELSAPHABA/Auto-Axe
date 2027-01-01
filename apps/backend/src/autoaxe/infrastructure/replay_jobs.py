"""Caller-transactional, owner-scoped synthetic replay jobs in the backtest DB only.

Commit a claim before advancing it. No scheduler, generic job consumer, outbox, network
access, or order effects. A trusted local caller supplies the owner (not authentication).
"""

from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.domain.replay_job_request import ReplayJobRequest, decode_replay_job_request
from autoaxe.domain.workflow_replay import WorkflowReplayCheckpoint

MAX_NEW_CUTS = 16
_COLUMNS: Final = (
    "id,owner_ref,status,generation,completed_cuts,total_cuts,request_sha256,checkpoint_sha256"
)


@dataclass(frozen=True)
class ReplayJob:
    id: str
    owner: str
    status: str
    generation: int
    completed_cuts: int
    total_cuts: int
    request_sha256: str
    checkpoint_sha256: str | None


@dataclass(frozen=True)
class ReplayLease:
    job_id: str
    owner: str
    generation: int
    token: str


class StaleReplayLease(ValueError):
    """The claim or the observed prefix no longer permits this write."""


def _check(conn: Connection[Any], *, write: bool = False) -> None:
    if conn.info.dbname != "autoaxe_backtest":
        raise ValueError("synthetic replay jobs require the backtest database")
    if write and conn.autocommit:
        raise ValueError("caller-managed transaction required")


def _ref(value: str) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or not value.strip()
        or "\x00" in value
    ):
        raise ValueError("invalid replay owner or idempotency key")
    return value


def _uuid(value: str) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _view(row: dict[str, Any]) -> ReplayJob:
    return ReplayJob(
        str(row["id"]),
        row["owner_ref"],
        row["status"],
        row["generation"],
        row["completed_cuts"],
        row["total_cuts"],
        row["request_sha256"],
        row["checkpoint_sha256"],
    )


def _request(row: dict[str, Any]) -> ReplayJobRequest:
    request = decode_replay_job_request(bytes(row["request_bytes"]), row["request_sha256"])
    if len(request.cutoffs) != row["total_cuts"]:
        raise ValueError("stored cut schedule mismatch")
    return request


def enqueue(
    conn: Connection[Any], owner: str, key: str, body: bytes, trusted_sha256: str
) -> ReplayJob:
    """Bind owner + key permanently to the exact canonical executable input."""
    _check(conn, write=True)
    _ref(owner)
    _ref(key)
    request = decode_replay_job_request(body, trusted_sha256)
    with conn.cursor(row_factory=dict_row) as cur:
        fresh = cur.execute(
            f"""INSERT INTO ops.synthetic_replay_jobs
                (id,owner_ref,idempotency_key,request_bytes,request_sha256,total_cuts)
                VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (owner_ref,idempotency_key)
                DO NOTHING RETURNING {_COLUMNS}""",
            (uuid4(), owner, key, body, trusted_sha256, len(request.cutoffs)),
        ).fetchone()
        if fresh is not None:
            return _view(fresh)
        old = cur.execute(
            f"""SELECT {_COLUMNS},request_bytes FROM ops.synthetic_replay_jobs
                WHERE owner_ref=%s AND idempotency_key=%s""",
            (owner, key),
        ).fetchone()
        if old is None or old["request_sha256"] != trusted_sha256 or old["request_bytes"] != body:
            raise ValueError("replay idempotency input mismatch")
        return _view(old)


def get_job(conn: Connection[Any], owner: str, job_id: str) -> ReplayJob | None:
    _check(conn)
    _ref(owner)
    if not _uuid(job_id):
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            f"SELECT {_COLUMNS} FROM ops.synthetic_replay_jobs WHERE id=%s AND owner_ref=%s",
            (job_id, owner),
        ).fetchone()
        return None if row is None else _view(row)


def claim(
    conn: Connection[Any], owner: str, job_id: str, lease_seconds: int = 30
) -> ReplayLease | None:
    """Claim this one job only; a DB-clock expiry permits a new generation/token."""
    _check(conn, write=True)
    _ref(owner)
    if type(lease_seconds) is not int or not 1 <= lease_seconds <= 600:
        raise ValueError("invalid replay lease duration")
    if not _uuid(job_id):
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        locked = cur.execute(
            """SELECT id FROM ops.synthetic_replay_jobs WHERE id=%s AND owner_ref=%s
                AND (status='queued' OR (status='running' AND lease_until<=clock_timestamp()))
                FOR UPDATE SKIP LOCKED""",
            (job_id, owner),
        ).fetchone()
        if locked is None:
            return None
        token = uuid4()
        row = cur.execute(
            """UPDATE ops.synthetic_replay_jobs SET status='running',generation=generation+1,
                lease_token=%s,lease_until=clock_timestamp()+make_interval(secs=>%s)
                WHERE id=%s AND owner_ref=%s
                AND (status='queued' OR (status='running' AND lease_until<=clock_timestamp()))
                RETURNING generation""",
            (token, lease_seconds, job_id, owner),
        ).fetchone()
        return None if row is None else ReplayLease(job_id, owner, row["generation"], str(token))


def advance(conn: Connection[Any], lease: ReplayLease, *, max_cuts: int = 1) -> ReplayJob:
    """Rebuild/verify the old S17 prefix; then publish at most 16 new virtual cuts.

    Work per invocation is bounded by the complete request (256 cuts, 1024 rows);
    the increment cap is not a claim that re-verifying a long prefix is free.
    """
    _check(conn, write=True)
    if type(max_cuts) is not int or not 1 <= max_cuts <= MAX_NEW_CUTS:
        raise ValueError("invalid replay advance size")
    if (
        not _uuid(lease.job_id)
        or not _uuid(lease.token)
        or type(lease.generation) is not int
        or not 1 <= lease.generation <= 2**63 - 1
    ):
        raise StaleReplayLease("invalid replay lease")
    _ref(lease.owner)
    fence = (lease.job_id, lease.owner, lease.generation, lease.token)
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            f"""SELECT {_COLUMNS},request_bytes FROM ops.synthetic_replay_jobs
                WHERE id=%s AND owner_ref=%s AND generation=%s AND lease_token=%s
                AND status='running' AND lease_until>clock_timestamp()""",
            fence,
        ).fetchone()
        if row is None:
            raise StaleReplayLease("inactive replay lease")
        req = _request(row)
        old_count = row["completed_cuts"]
        old_pin = row["checkpoint_sha256"]
        if (req.checkpoint(old_count).sha256 if old_count else None) != old_pin:
            raise ValueError("stored replay prefix mismatch")
        count = min(old_count + max_cuts, row["total_cuts"])
        new_pin = req.checkpoint(count).sha256
        complete = count == row["total_cuts"]
        # Never hold a job row lock while computing. Acquire it *before* the final
        # clock evaluation: a no-change row-lock waiter may wake after lease expiry.
        cur.execute(
            "SELECT id FROM ops.synthetic_replay_jobs WHERE id=%s AND owner_ref=%s FOR UPDATE",
            (lease.job_id, lease.owner),
        ).fetchone()
        updated = cur.execute(
            f"""UPDATE ops.synthetic_replay_jobs SET completed_cuts=%s,checkpoint_sha256=%s,
                status=CASE WHEN %s THEN 'completed' ELSE 'running' END,
                lease_token=CASE WHEN %s THEN NULL ELSE lease_token END,
                lease_until=CASE WHEN %s THEN NULL ELSE lease_until END
                WHERE id=%s AND owner_ref=%s AND generation=%s AND lease_token=%s
                AND status='running' AND lease_until>clock_timestamp()
                AND completed_cuts=%s AND checkpoint_sha256 IS NOT DISTINCT FROM %s
                AND request_sha256=%s RETURNING {_COLUMNS}""",
            (
                count,
                new_pin,
                complete,
                complete,
                complete,
                *fence,
                old_count,
                old_pin,
                row["request_sha256"],
            ),
        ).fetchone()
        if updated is None:
            raise StaleReplayLease("replay lease or prefix changed")
        return _view(updated)


def cancel(conn: Connection[Any], owner: str, job_id: str) -> ReplayJob | None:
    """Immediate terminal cancellation, retaining only the last committed progress."""
    _check(conn, write=True)
    _ref(owner)
    if not _uuid(job_id):
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            f"""UPDATE ops.synthetic_replay_jobs SET status='cancelled',
                lease_token=NULL,lease_until=NULL WHERE id=%s AND owner_ref=%s
                AND status IN ('queued','running') RETURNING {_COLUMNS}""",
            (job_id, owner),
        ).fetchone()
        if row is not None:
            return _view(row)
    return get_job(conn, owner, job_id)


def completed_result(
    conn: Connection[Any], owner: str, job_id: str
) -> WorkflowReplayCheckpoint | None:
    """Only a completed owner's original, fully recomputed and verified S17 result."""
    _check(conn)
    _ref(owner)
    if not _uuid(job_id):
        return None
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            f"""SELECT {_COLUMNS},request_bytes FROM ops.synthetic_replay_jobs
                WHERE id=%s AND owner_ref=%s AND status='completed'""",
            (job_id, owner),
        ).fetchone()
    if row is None:
        return None
    if row["completed_cuts"] != row["total_cuts"]:
        raise ValueError("incomplete stored replay result")
    result = _request(row).checkpoint(row["total_cuts"])
    if result.sha256 != row["checkpoint_sha256"]:
        raise ValueError("stored replay result mismatch")
    return result
