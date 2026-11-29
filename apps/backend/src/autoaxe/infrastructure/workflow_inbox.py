"""Mode-local immutable fixture inputs and bounded fenced FIFO delivery."""

from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import Evaluation, RefreshAck
from autoaxe.infrastructure import workflow_store as store


class InboxReceipt(Model):
    event_id: Id
    ordinal: int
    status: Literal["queued", "leased", "committed", "rejected", "canceled"]
    queued_at: Time
    evaluation_at: Time
    finished_at: Time | None = None
    evaluation_seq: int | None = None
    reason: str | None = None


class InboxPage(Model):
    data: list[InboxReceipt]
    next_cursor: int | None


def _receipt(row: Any) -> InboxReceipt:
    return InboxReceipt(
        event_id=row[0],
        ordinal=row[1],
        status=row[2],
        queued_at=row[3],
        evaluation_at=row[4],
        finished_at=row[5],
        evaluation_seq=row[6],
        reason=row[7],
    )


RECEIPT_COLUMNS = (
    "event_id,ordinal,status,queued_at,evaluation_at,finished_at,evaluation_seq,reason"
)


def get_receipt(
    conn: Connection[Any], owner: str, run_id: str, digest: str, event_id: str
) -> InboxReceipt:
    store.read_run(conn, owner, run_id, digest)
    row = conn.execute(
        "SELECT " + RECEIPT_COLUMNS + " FROM workflow.event_inbox WHERE run_id=%s AND event_id=%s",
        (run_id, event_id),
    ).fetchone()
    if row is None:
        raise KeyError("inbox event not found")
    return _receipt(row)


def list_receipts(
    conn: Connection[Any], owner: str, run_id: str, digest: str, after: int, limit: int
) -> InboxPage:
    store.read_run(conn, owner, run_id, digest)
    rows = conn.execute(
        "SELECT " + RECEIPT_COLUMNS + " FROM workflow.event_inbox "
        "WHERE run_id=%s AND ordinal>%s ORDER BY ordinal LIMIT %s",
        (run_id, after, limit + 1),
    ).fetchall()
    result = [_receipt(row) for row in rows[:limit]]
    return InboxPage(data=result, next_cursor=result[-1].ordinal if len(rows) > limit else None)


def enqueue(
    conn: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    event: Evaluation,
    *,
    generation: str | None = None,
    status: Literal["completed", "failed"] = "completed",
) -> InboxReceipt:
    state = store.read_run(conn, owner, run_id, digest)
    store.require_fixture_lane(conn, run_id)
    if event.refresh is not None or event.event_id.startswith(store.CLOCK_PREFIX):
        raise store.Conflict("reserved event or caller acknowledgement")
    acknowledged = (
        event
        if generation is None
        else event.model_copy(update={"refresh": RefreshAck(generation=generation, status=status)})
    )
    raw = acknowledged.model_dump(mode="json")
    key = canonical_sha256(raw)
    existing = conn.execute(
        "SELECT input_hash,input FROM workflow.event_inbox WHERE run_id=%s AND event_id=%s",
        (run_id, event.event_id),
    ).fetchone()
    if existing:
        if existing != (key, raw):
            raise store.Conflict("inbox event idempotency mismatch")
        return get_receipt(conn, owner, run_id, digest, event.event_id)
    if state.stopped or state.evaluation_seq >= 10000:
        raise store.Conflict("run stopped or evaluation capacity reached")
    if conn.execute("SELECT 1 FROM workflow.clock_schedules WHERE run_id=%s", (run_id,)).fetchone():
        raise store.Conflict("fixture inbox requires manual replay clock")
    if conn.execute(
        "SELECT 1 FROM workflow.evaluations WHERE run_id=%s AND event_id=%s",
        (run_id, event.event_id),
    ).fetchone():
        raise store.Conflict("event already evaluated outside inbox")
    last = conn.execute(
        "SELECT ordinal,evaluation_at FROM workflow.event_inbox "
        "WHERE run_id=%s ORDER BY ordinal DESC LIMIT 1",
        (run_id,),
    ).fetchone()
    # Persist FIFO arrival order; rejected/canceled jobs also retain their IDs.
    ordinal = 1 if last is None else last[0] + 1
    if ordinal > 10000:
        raise store.Conflict("fixture inbox capacity reached")
    latest_open = conn.execute(
        "SELECT count(*),max(evaluation_at) FROM workflow.event_inbox "
        "WHERE run_id=%s AND status IN ('queued','leased')",
        (run_id,),
    ).fetchone()
    assert latest_open is not None
    if latest_open[0] >= 100:
        raise store.Conflict("fixture inbox backlog full")
    if any(
        t is not None and event.evaluation_at <= t for t in (state.evaluation_at, latest_open[1])
    ):
        raise store.Conflict("inbox evaluation time must increase")
    if generation is not None:
        # Pending generation must already exist. Its immutable snapshot commits
        # with this enqueue, before a worker can claim the corresponding event.
        store.stage_fixture_refresh(
            conn, owner, run_id, digest, generation, status, event, auth_version=auth_version
        )
    elif conn.execute(
        "SELECT 1 FROM workflow.refresh_snapshots WHERE run_id=%s AND event_id=%s",
        (run_id, event.event_id),
    ).fetchone():
        raise store.Conflict("event ID reserved for refresh snapshot")
    conn.execute(
        "INSERT INTO workflow.event_inbox"
        "(run_id,event_id,ordinal,auth_version,input_hash,input,evaluation_at,status) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,'queued')",
        (run_id, event.event_id, ordinal, auth_version, key, Jsonb(raw), event.evaluation_at),
    )
    return get_receipt(conn, owner, run_id, digest, event.event_id)


def claim(conn: Connection[Any], worker: str, lease_seconds: int = 30) -> store.InboxLease | None:
    store._dry(conn)
    if not 1 <= lease_seconds <= 120:
        raise ValueError("invalid inbox lease duration")
    row = conn.execute(
        """WITH ready AS (
          SELECT i.run_id,i.event_id FROM workflow.event_inbox i
          WHERE i.status IN ('queued','leased')
            AND (i.status='queued' OR i.lease_until<=clock_timestamp())
            AND NOT EXISTS (
                SELECT 1 FROM workflow.event_inbox older WHERE older.run_id=i.run_id
                AND older.ordinal<i.ordinal AND older.status IN ('queued','leased')
            )
          ORDER BY i.queued_at,i.run_id,i.ordinal FOR UPDATE OF i SKIP LOCKED LIMIT 1
        )
        UPDATE workflow.event_inbox i SET status='leased',fence=i.fence+1,lease_owner=%s,
         lease_until=clock_timestamp()+%s*interval '1 second'
        FROM ready,workflow.runs r
        WHERE i.run_id=ready.run_id AND i.event_id=ready.event_id AND r.run_id=i.run_id
        RETURNING i.run_id,i.event_id,r.owner_ref,r.payload_hash,i.auth_version,
          i.ordinal,i.fence""",
        (worker, lease_seconds),
    ).fetchone()
    return (
        store.InboxLease(
            run_id=row[0],
            event_id=row[1],
            owner=row[2],
            digest=row[3],
            auth_version=row[4],
            ordinal=row[5],
            fence=row[6],
            worker=worker,
        )
        if row
        else None
    )


def consume(conn: Connection[Any], lease: store.InboxLease, *, authorized: bool) -> InboxReceipt:
    state = store.read_run(conn, lease.owner, lease.run_id, lease.digest)
    until = store.require_inbox_lease(conn, lease)
    if (
        state.stopped
        or conn.execute(
            "SELECT 1 FROM workflow.event_inbox WHERE run_id=%s AND ordinal<%s "
            "AND status IN ('queued','leased') LIMIT 1",
            (lease.run_id, lease.ordinal),
        ).fetchone()
    ):
        raise store.InboxLeaseLost("inbox ordering or stop fence")
    row = conn.execute(
        "SELECT input_hash,input,evaluation_at FROM workflow.event_inbox "
        "WHERE run_id=%s AND event_id=%s",
        (lease.run_id, lease.event_id),
    ).fetchone()
    assert row is not None
    reason = None
    seq = None
    if not authorized:
        reason = "authority_changed"
    else:
        try:
            e = Evaluation.model_validate(row[1])
            if (
                canonical_sha256(e.model_dump(mode="json")) != row[0]
                or e.event_id != lease.event_id
                or e.evaluation_at != row[2]
            ):
                raise ValueError("inbox input integrity")
        except ValueError:
            reason = "input_integrity"
        else:
            try:
                with conn.transaction():
                    result = store.commit_evaluation(
                        conn,
                        lease.owner,
                        lease.run_id,
                        lease.digest,
                        e,
                        auth_version=lease.auth_version,
                        inbox_lease=lease,
                    )
                    seq = result.state.evaluation_seq
            except store.InboxLeaseLost:
                raise
            except (ValueError, KeyError):
                reason = "evaluation_rejected"
    if store.db_now(conn) >= until:
        raise store.InboxLeaseLost("inbox lease expired before commit")
    changed = conn.execute(
        "UPDATE workflow.event_inbox SET status=%s,lease_owner=NULL,lease_until=NULL,"
        "evaluation_seq=%s,reason=%s,finished_at=clock_timestamp(),fence=fence+1 "
        "WHERE run_id=%s AND event_id=%s AND status='leased' AND fence=%s AND lease_owner=%s "
        "AND lease_until>clock_timestamp()",
        (
            "rejected" if reason else "committed",
            seq,
            reason,
            lease.run_id,
            lease.event_id,
            lease.fence,
            lease.worker,
        ),
    )
    if changed.rowcount != 1:
        raise store.InboxLeaseLost("inbox terminal transition lost")
    return get_receipt(conn, lease.owner, lease.run_id, lease.digest, lease.event_id)
