"""Fenced capture of market ledger references, not a provider or evaluation job."""

from datetime import timedelta
from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.application.workflow_refresh import Dispatch
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import Hash
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.workflow_market import MarketPreview


class CaptureManifest(Model):
    run_id: Id
    approval_hash: Hash
    evaluation_seq: int
    reset_epoch: int
    as_of: Time
    snapshot_hash: Hash
    complete: bool
    # Explicit allowlist; never serialize a MarketPoint with its scalar value.
    points: tuple["PointRef", ...]
    unsupported: tuple[str, ...]
    execution_allowed: Literal[False] = False


class PointRef(Model):
    series_id: Id
    status: Literal["ready", "unknown", "denied"]
    reason: str
    expected_units: tuple[str, ...]
    source_id: str | None
    unit: str | None
    permission_version: int | None
    mapping_version: int | None
    observation_id: Id | None
    series_version: int | None
    revision: int | None
    source_event_at: Time | None
    available_at: Time | None
    ingested_at: Time | None


class Receipt(Model):
    request_id: Id
    run_id: Id
    status: Literal["queued", "leased", "captured", "rejected", "canceled"]
    evaluation_seq: int
    reset_epoch: int
    requested_at: Time
    deadline_at: Time
    finished_at: Time | None
    reason: str | None
    manifest_hash: Hash | None
    manifest: CaptureManifest | None
    dispatches: tuple[Dispatch, ...] = ()
    refresh_requested: bool = False


class CaptureLease(Model):
    request_id: Id
    run_id: Id
    owner: str
    digest: Hash
    auth_version: int
    evaluation_seq: int
    reset_epoch: int
    fence: int
    worker: Id
    refresh_requested: bool = False


class LeaseLost(store.Conflict):
    pass


AUTO_PREFIX = "seq-refresh:"


def automatic_targets(conn: Connection[Any], run_id: str, request_id: str) -> frozenset[str]:
    store._dry(conn)
    row = conn.execute(
        "SELECT target_series FROM workflow.committed_condition_generations "
        "WHERE run_id=%s AND followup_request_id=%s",
        (run_id, request_id),
    ).fetchone()
    return frozenset(row[0]) if row else frozenset()


def receipt(
    conn: Connection[Any], owner: str, run_id: str, digest: str, request_id: str
) -> Receipt:
    store._run(conn, owner, run_id, digest)
    row = conn.execute(
        """SELECT c.status,c.evaluation_seq,c.reset_epoch,c.requested_at,c.deadline_at,
          c.finished_at,c.reason,r.manifest_hash,r.manifest,r.snapshot_hash,r.captured_at,
          c.refresh_requested
          FROM workflow.market_captures c LEFT JOIN workflow.market_capture_refs r
          USING(run_id,request_id) WHERE c.run_id=%s AND c.request_id=%s""",
        (run_id, request_id),
    ).fetchone()
    if row is None:
        raise KeyError("market capture not found")
    manifest = CaptureManifest.model_validate(row[8]) if row[8] is not None else None
    if (row[0] == "captured") != (manifest is not None):
        raise store.Conflict("capture receipt integrity mismatch")
    if manifest and (
        canonical_sha256(manifest.model_dump(mode="json")) != row[7]
        or (
            manifest.run_id,
            manifest.evaluation_seq,
            manifest.reset_epoch,
            manifest.snapshot_hash,
            manifest.as_of,
        )
        != (run_id, row[1], row[2], row[9], row[10])
    ):
        raise store.Conflict("capture manifest integrity mismatch")
    return Receipt(
        request_id=request_id,
        run_id=run_id,
        status=row[0],
        evaluation_seq=row[1],
        reset_epoch=row[2],
        requested_at=row[3],
        deadline_at=row[4],
        finished_at=row[5],
        reason=row[6],
        manifest_hash=row[7],
        manifest=manifest,
        dispatches=dispatches(conn, run_id, request_id),
        refresh_requested=row[11],
    )


def dispatches(conn: Connection[Any], run_id: str, request_id: str) -> tuple[Dispatch, ...]:
    store._dry(conn)
    return tuple(
        Dispatch(
            series_id=r[0],
            source_id=r[1],
            permission_version=r[2],
            mapping_version=r[3],
            decision=r[4],
            job_id=str(r[5]) if r[5] else None,
        )
        for r in conn.execute(
            "SELECT series_id,source_id,permission_version,mapping_version,decision,job_id "
            "FROM workflow.market_capture_dispatches WHERE run_id=%s AND request_id=%s "
            "ORDER BY series_id",
            (run_id, request_id),
        ).fetchall()
    )


def record_dispatch(conn: Connection[Any], lease: CaptureLease, ref: Dispatch) -> None:
    if not lease.refresh_requested or prepare(conn, lease) is None:
        raise LeaseLost("capture no longer active")
    conn.execute(
        """INSERT INTO workflow.market_capture_dispatches
          (run_id,request_id,series_id,source_id,permission_version,mapping_version,decision,job_id)
          VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            lease.run_id,
            lease.request_id,
            ref.series_id,
            ref.source_id,
            ref.permission_version,
            ref.mapping_version,
            ref.decision,
            ref.job_id,
        ),
    )


def defer(conn: Connection[Any], lease: CaptureLease) -> None:
    if prepare(conn, lease) is None:
        raise LeaseLost("capture no longer active")
    conn.execute(
        "UPDATE workflow.market_captures SET status='queued',lease_owner=NULL,lease_until=NULL,"
        "available_at=LEAST(deadline_at,clock_timestamp()+interval '2 seconds') "
        "WHERE run_id=%s AND request_id=%s",
        (lease.run_id, lease.request_id),
    )


def enqueue(
    conn: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    request_id: str,
    *,
    refresh_requested: bool = False,
    automatic: bool = False,
) -> Receipt:
    if request_id.startswith(AUTO_PREFIX) != automatic or (automatic and not refresh_requested):
        raise store.Conflict("reserved automatic capture namespace")
    _, state = store._run(conn, owner, run_id, digest)
    store.require_fixture_lane(conn, run_id)
    if conn.execute(
        "SELECT 1 FROM workflow.market_captures WHERE run_id=%s AND request_id=%s",
        (run_id, request_id),
    ).fetchone():
        old = receipt(conn, owner, run_id, digest, request_id)
        if old.refresh_requested != refresh_requested:
            raise store.Conflict("capture request mode changed")
        return old
    if state.stopped:
        raise store.Conflict("run stopped")
    # A short mode-local admission lock bounds the total queue. No market IO
    # and no source/provider rate allowance are granted by this lock.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('market-capture-admission',0))")
    active = conn.execute(
        "SELECT request_id FROM workflow.market_captures "
        "WHERE run_id=%s AND status IN ('queued','leased')",
        (run_id,),
    ).fetchone()
    if active:
        raise store.Conflict("market capture already in flight")
    row = conn.execute(
        "SELECT count(*),max(requested_at) FROM workflow.market_captures WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    assert row is not None
    if row[0] >= 1000:
        raise store.Conflict("market capture capacity reached")
    now = store.db_now(conn)
    if row[1] and (now - row[1]).total_seconds() < 5 and not automatic:
        raise store.Conflict("market capture admission interval")
    available_at = max(now, row[1] + timedelta(seconds=5)) if row[1] else now
    if available_at >= now + timedelta(seconds=30):
        raise store.Conflict("capture admission clock mismatch")
    count = conn.execute(
        "SELECT count(*) FROM workflow.market_captures WHERE status IN ('queued','leased')",
    ).fetchone()
    assert count is not None
    if count[0] >= 100:
        raise store.Conflict("market capture backlog full")
    conn.execute(
        """INSERT INTO workflow.market_captures
          (run_id,request_id,auth_version,evaluation_seq,reset_epoch,requested_at,deadline_at,status,
           refresh_requested,available_at)
          VALUES (%s,%s,%s,%s,%s,%s,%s+interval '30 seconds','queued',%s,%s)""",
        (
            run_id,
            request_id,
            auth_version,
            state.evaluation_seq,
            state.reset_epoch,
            now,
            now,
            refresh_requested,
            available_at,
        ),
    )
    return receipt(conn, owner, run_id, digest, request_id)


def claim(conn: Connection[Any], worker: str, seconds: int = 10) -> CaptureLease | None:
    store._dry(conn)
    if not 1 <= seconds <= 30:
        raise ValueError("invalid capture lease")
    row = conn.execute(
        """WITH due AS (
          SELECT c.run_id,c.request_id FROM workflow.market_captures c
          WHERE (c.status='queued' AND c.available_at<=clock_timestamp())
             OR (c.status='leased' AND c.lease_until<=clock_timestamp())
          ORDER BY c.requested_at,c.run_id,c.request_id FOR UPDATE OF c SKIP LOCKED LIMIT 1
        )
        UPDATE workflow.market_captures c SET status='leased',fence=c.fence+1,
          lease_owner=%s,lease_until=clock_timestamp()+%s*interval '1 second'
        FROM due,workflow.runs r WHERE (c.run_id,c.request_id)=(due.run_id,due.request_id)
          AND r.run_id=c.run_id
        RETURNING c.request_id,c.run_id,r.owner_ref,r.payload_hash,c.auth_version,
          c.evaluation_seq,c.reset_epoch,c.fence,c.refresh_requested""",
        (worker, seconds),
    ).fetchone()
    return (
        CaptureLease(
            request_id=row[0],
            run_id=row[1],
            owner=row[2],
            digest=row[3],
            auth_version=row[4],
            evaluation_seq=row[5],
            reset_epoch=row[6],
            fence=row[7],
            worker=worker,
            refresh_requested=row[8],
        )
        if row
        else None
    )


def check_authority(conn: Connection[Any], lease: CaptureLease) -> bool:
    if not is_configured_owner(lease.owner) or not store.check_worker_authority(
        conn,
        lease.owner,
        lease.run_id,
        lease.digest,
        lease.auth_version,
    ):
        return False
    row = conn.execute(
        "SELECT scopes FROM identity.user_grants WHERE subject_ref=%s", (lease.owner,)
    ).fetchone()
    return bool(row and {"workflows:read", "indicators:read"} <= set(row[0]))


def _locked(
    conn: Connection[Any],
    lease: CaptureLease,
) -> tuple[store.Imported, Any, Any]:
    payload, state = store._run(conn, lease.owner, lease.run_id, lease.digest)
    row = conn.execute(
        """SELECT status,fence,lease_owner,lease_until,deadline_at,
          auth_version,evaluation_seq,reset_epoch,requested_at,refresh_requested
          FROM workflow.market_captures WHERE run_id=%s AND request_id=%s FOR UPDATE""",
        (lease.run_id, lease.request_id),
    ).fetchone()
    if not row or row[:3] != ("leased", lease.fence, lease.worker) or row[3] <= store.db_now(conn):
        raise LeaseLost("capture lease lost")
    if (
        row[5:8] != (lease.auth_version, lease.evaluation_seq, lease.reset_epoch)
        or row[9] != lease.refresh_requested
    ):
        raise store.Conflict("capture lease binding mismatch")
    return payload, state, row


def prepare(conn: Connection[Any], lease: CaptureLease) -> store.Imported | None:
    payload, state, row = _locked(conn, lease)
    if (
        state.stopped
        or state.evaluation_seq != lease.evaluation_seq
        or state.reset_epoch != lease.reset_epoch
        or row[4] <= store.db_now(conn)
    ):
        return None
    return payload


def finish(
    conn: Connection[Any],
    lease: CaptureLease,
    *,
    authorized: bool,
    preview: MarketPreview | None,
    dispatch_configured: bool = True,
) -> Receipt:
    payload, state, row = _locked(conn, lease)
    now = store.db_now(conn)
    reason = None
    if not authorized:
        reason = "authority_changed"
    elif state.stopped:
        reason = "run_stopped"
    elif row[4] <= now:
        reason = "deadline_expired"
    elif (state.evaluation_seq, state.reset_epoch) != (lease.evaluation_seq, lease.reset_epoch):
        reason = "run_advanced"
    elif lease.refresh_requested and not dispatch_configured:
        reason = "dispatch_not_configured"
    elif preview is None:
        reason = "market_unavailable"
    else:
        if (
            preview.run_id != lease.run_id
            or preview.approval_hash != payload.graph.approval_hash()
            or not row[8] <= preview.as_of <= min(now, row[4])
        ):
            raise store.Conflict("market capture snapshot binding mismatch")
        raw = preview.model_dump(mode="json")
        if (
            canonical_sha256(
                {
                    k: raw[k]
                    for k in (
                        "run_id",
                        "approval_hash",
                        "as_of",
                        "points",
                        "unsupported",
                    )
                }
            )
            != preview.snapshot_hash
        ):
            raise store.Conflict("market capture snapshot integrity mismatch")
        manifest = CaptureManifest(
            run_id=lease.run_id,
            approval_hash=preview.approval_hash,
            evaluation_seq=lease.evaluation_seq,
            reset_epoch=lease.reset_epoch,
            as_of=preview.as_of,
            snapshot_hash=preview.snapshot_hash,
            complete=preview.complete,
            points=tuple(
                PointRef.model_validate(p.model_dump(exclude={"value"})) for p in preview.points
            ),
            unsupported=preview.unsupported,
        )
        body = manifest.model_dump(mode="json")
        conn.execute(
            """INSERT INTO workflow.market_capture_refs
              (run_id,request_id,captured_at,snapshot_hash,manifest_hash,manifest)
              VALUES (%s,%s,%s,%s,%s,%s)""",
            (
                lease.run_id,
                lease.request_id,
                preview.as_of,
                preview.snapshot_hash,
                canonical_sha256(body),
                Jsonb(body),
            ),
        )
    if store.db_now(conn) >= row[3]:
        raise LeaseLost("capture lease expired before commit")
    conn.execute(
        "UPDATE workflow.market_captures SET status=%s,reason=%s,finished_at=clock_timestamp(),"
        "lease_owner=NULL,lease_until=NULL WHERE run_id=%s AND request_id=%s",
        ("rejected" if reason else "captured", reason, lease.run_id, lease.request_id),
    )
    return receipt(conn, lease.owner, lease.run_id, lease.digest, lease.request_id)
