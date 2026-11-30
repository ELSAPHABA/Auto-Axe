"""Explicit, scoped admission to existing poll jobs; never invokes a transport."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.application.polling import CADENCE, _open, schedule_due
from autoaxe.domain.catalog import catalog
from autoaxe.domain.stock_groups import Id, Model
from autoaxe.infrastructure import collection_provenance as provenance
from autoaxe.infrastructure.market_store import PermissionDenied, gate, verify_connection
from autoaxe.infrastructure.workflow_market import MarketPoint

ELIGIBLE = frozenset(
    {
        "no_committed_observation",
        "stale_observation",
        "collector_health_unverified",
    }
)


class Dispatch(Model):
    series_id: Id
    source_id: str
    permission_version: int
    mapping_version: int
    decision: Literal["scheduled", "coalesced", "blocked", "cadence"]
    job_id: str | None = None


def eligible(point: MarketPoint, scope: frozenset[str], *, refresh_ready: bool = False) -> bool:
    return (
        point.series_id in scope
        and point.series_id in CADENCE
        and (
            (point.status == "unknown" and point.reason in ELIGIBLE)
            or (refresh_ready and point.status == "ready")
        )
        and point.source_id is not None
        and point.source_id != "fixture"
        and point.permission_version is not None
        and point.mapping_version is not None
    )


def _principal(conn: Connection[Any]) -> None:
    verify_connection(conn, write=True)
    if conn.execute("SELECT current_database()").fetchone() != ("autoaxe_market",):
        raise PermissionDenied("wrong refresh database")


def _permitted(conn: Connection[Any], ref: Dispatch) -> bool:
    series = catalog().get(ref.series_id)
    if series is None or series.source_id != ref.source_id:
        return False
    try:
        return all(
            info["permission_version"] == ref.permission_version
            and info["mapping_version"] == ref.mapping_version == series.mapping_version
            and info["source_id"] == ref.source_id
            and info["unit"] == series.unit
            and info["ttl_seconds"] == series.ttl
            for info in (gate(conn, ref.series_id, a) for a in ("fetch", "storage", "trading"))
        )
    except PermissionDenied:
        return False


def admit(
    conn: Connection[Any],
    point: MarketPoint,
    scope: frozenset[str],
    request_hash: str,
    *,
    refresh_ready: bool = False,
) -> Dispatch:
    _principal(conn)
    if not eligible(point, scope, refresh_ready=refresh_ready):
        raise ValueError("refresh outside configured poll scope")
    assert point.source_id is not None and point.permission_version is not None
    assert point.mapping_version is not None
    blocked = Dispatch(
        series_id=point.series_id,
        source_id=point.source_id,
        permission_version=point.permission_version,
        mapping_version=point.mapping_version,
        decision="blocked",
    )
    # Same scheduling lock, owner and slot as periodic polling. Never create a
    # second queue or make an external request from this transaction.
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('poll-schedule',0))")
    prior = conn.execute(
        "SELECT receipt FROM ops.workflow_refresh_admissions WHERE request_hash=%s",
        (request_hash,),
    ).fetchone()
    if prior:
        saved = Dispatch.model_validate(prior[0])
        if (saved.series_id, saved.source_id, saved.permission_version, saved.mapping_version) != (
            blocked.series_id,
            blocked.source_id,
            blocked.permission_version,
            blocked.mapping_version,
        ):
            raise PermissionDenied("refresh admission binding changed")
        return saved
    result = _admit_locked(conn, blocked)
    conn.execute(
        "INSERT INTO ops.workflow_refresh_admissions(request_hash,receipt) VALUES (%s,%s)",
        (request_hash, Jsonb(result.model_dump(mode="json"))),
    )
    return result


def _admit_locked(conn: Connection[Any], blocked: Dispatch) -> Dispatch:
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("source:" + blocked.source_id,)
    )
    now = conn.execute("SELECT clock_timestamp()").fetchone()
    assert now is not None
    if not _permitted(conn, blocked) or not _open(conn, blocked.series_id, now[0]):
        return blocked
    active = conn.execute(
        """SELECT id FROM ops.jobs WHERE owner_ref=%s AND kind='collect'
           AND input_ref->>'series_id'=%s AND status IN ('queued','running','cancel_requested')
           ORDER BY id LIMIT 2""",
        ("poll:" + blocked.source_id, blocked.series_id),
    ).fetchall()
    if len(active) > 1:
        return blocked
    if active:
        return blocked.model_copy(update={"decision": "coalesced", "job_id": str(active[0][0])})
    jobs = schedule_due(conn, [blocked.series_id], now[0])
    if not jobs:
        return blocked.model_copy(update={"decision": "cadence"})
    return blocked.model_copy(update={"decision": "scheduled", "job_id": jobs[0]})


def waiting(
    conn: Connection[Any],
    ref: Dispatch,
    as_of: datetime,
    *,
    snapshot: Connection[Any] | None = None,
) -> bool:
    _principal(conn)
    if ref.job_id is None or not _permitted(conn, ref):
        return False
    stamp = conn.execute("SELECT clock_timestamp()").fetchone()
    assert stamp is not None
    if not _open(conn, ref.series_id, stamp[0]):
        return False
    row = conn.execute(
        "SELECT status,finished_at,result_ref FROM ops.jobs "
        "WHERE id=%s AND kind='collect' AND owner_ref=%s "
        "AND input_ref->>'series_id'=%s",
        (ref.job_id, "poll:" + ref.source_id, ref.series_id),
    ).fetchone()
    if (
        snapshot is not None
        and row
        and row[0] == "succeeded"
        and isinstance(row[2], dict)
        and row[2].get("collection_evidence") == provenance.PROTOCOL
    ):
        visible = provenance.job_row(snapshot, ref.job_id)
        if visible is None or visible[4] in {"queued", "running"}:
            # Writer may observe a commit after the evaluation snapshot was
            # acquired, even when its precommit finished_at precedes as_of.
            return True
    return bool(row and (row[0] in {"queued", "running"} or (row[1] and row[1] > as_of)))


def completed(
    conn: Connection[Any],
    ref: Dispatch,
    as_of: datetime,
    *,
    snapshot: Connection[Any] | None = None,
) -> bool:
    """Cadence reuse or a successfully finished job, never an unsuccessful fetch."""
    _principal(conn)
    now = conn.execute("SELECT clock_timestamp()").fetchone()
    assert now is not None
    if not _permitted(conn, ref) or not _open(conn, ref.series_id, now[0]):
        return False
    if ref.decision == "cadence":
        return True
    if ref.job_id is None:
        return False
    row = conn.execute(
        "SELECT status,finished_at FROM ops.jobs WHERE id=%s AND kind='collect' AND owner_ref=%s "
        "AND input_ref->>'series_id'=%s",
        (ref.job_id, "poll:" + ref.source_id, ref.series_id),
    ).fetchone()
    if not (row and row[0] == "succeeded" and row[1] is not None and row[1] <= as_of):
        return False
    proof = provenance.read(conn, ref.job_id)
    if proof is None:
        return True  # Legacy job status proves no original-event attribution.
    if (
        (proof.series_id, proof.source_id, proof.permission_version, proof.mapping_version)
        != (ref.series_id, ref.source_id, ref.permission_version, ref.mapping_version)
        or proof.owner_ref != "poll:" + ref.source_id
        or proof.finished_at != row[1]
    ):
        raise ValueError("refresh collection provenance binding")
    return snapshot is None or provenance.read(snapshot, ref.job_id) == proof
