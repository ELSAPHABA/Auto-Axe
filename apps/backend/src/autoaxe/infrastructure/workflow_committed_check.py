"""Resolve exact captured observations and run an isolated historical condition check."""

from typing import Any, Literal

from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import (
    CommittedEvaluation,
    CommittedObservation,
    Hash,
    NodeResult,
    RunState,
    evaluate,
    supports_committed_check,
)
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied, gate, verify_connection
from autoaxe.infrastructure.workflow_capture import CaptureManifest, PointRef
from autoaxe.infrastructure.workflow_market import MarketPoint


class CommittedCheck(Model):
    mode: Literal["historical_committed_check"] = "historical_committed_check"
    execution_allowed: Literal[False] = False
    run_id: Id
    request_id: Id
    approval_hash: Hash
    snapshot_hash: Hash
    as_of: Time
    source_quality_ok: bool
    nodes: dict[str, NodeResult]


def resolve_point(conn: Connection[Any], ref: PointRef) -> MarketPoint:
    raw = ref.model_dump()
    if ref.status != "ready":
        return MarketPoint(**raw)
    series = catalog().get(ref.series_id)
    info = gate(conn, ref.series_id, "storage")
    gate(conn, ref.series_id, "trading")
    if (
        series is None
        or series.source_id == "fixture"
        or info["source_id"] != ref.source_id
        or info["permission_version"] != ref.permission_version
        or info["mapping_version"] != ref.mapping_version
        or series.mapping_version != ref.mapping_version
        or info["unit"] != ref.unit
        or series.unit != ref.unit
        or info["ttl_seconds"] != series.ttl
        or ref.observation_id is None
    ):
        raise PermissionDenied("capture source authority changed")
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT o.series_version,o.revision,o.permission_version,o.mapping_version,
                 o.source_event_at,o.available_at,o.ingested_at,o.value,o.quality,o.metadata
               FROM market.source_events e JOIN market.observations o
                 ON (o.partition_at,o.observation_id)=(e.partition_at,e.observation_id)
               WHERE e.observation_id=%s AND e.series_id=%s AND o.series_id=e.series_id""",
            (ref.observation_id, ref.series_id),
        ).fetchone()
    if row is None or any(
        row[k] != raw[k]
        for k in (
            "series_version",
            "revision",
            "permission_version",
            "mapping_version",
            "source_event_at",
            "available_at",
            "ingested_at",
        )
    ):
        raise store.Conflict("captured observation missing or changed")
    if (
        row["quality"] != "valid"
        or row["value"] is None
        or row["metadata"].get("bar_closed") is False
        or row["metadata"].get("automated_trading_allowed") is False
        or row["metadata"].get("source_time_verified") is False
    ):
        raise store.Conflict("captured observation quality mismatch")
    return MarketPoint(**raw, value=row["value"])


def resolve_event(
    payload: store.Imported,
    manifest: CaptureManifest,
    points: tuple[MarketPoint, ...],
) -> CommittedEvaluation:
    if (
        manifest.approval_hash != payload.graph.approval_hash()
        or manifest.unsupported
        or not points
    ):
        raise store.Conflict("unsupported captured scalar dependencies")
    raw = {
        "run_id": manifest.run_id,
        "approval_hash": manifest.approval_hash,
        "as_of": manifest.model_dump(mode="json")["as_of"],
        "points": [p.model_dump(mode="json") for p in points],
        "unsupported": list(manifest.unsupported),
    }
    if canonical_sha256(raw) != manifest.snapshot_hash:
        raise store.Conflict("captured snapshot hash mismatch")
    observations = []
    for p in points:
        if p.status != "ready":
            continue
        series = catalog().get(p.series_id)
        if (
            series is None
            or series.ttl is None
            or p.unit is None
            or p.value is None
            or p.source_event_at is None
            or p.available_at is None
            or p.ingested_at is None
            or p.observation_id is None
            or not p.source_event_at <= p.available_at <= manifest.as_of
            or p.ingested_at > manifest.as_of
            or (manifest.as_of - p.source_event_at).total_seconds() > series.ttl
        ):
            raise store.Conflict("captured snapshot freshness mismatch")
        observations.append(
            CommittedObservation(
                series_id=p.series_id,
                observation_id=p.observation_id,
                unit=p.unit,
                value=p.value,
                source_event_at=p.source_event_at,
                available_at=p.available_at,
            )
        )
    return CommittedEvaluation(
        event_id=manifest.snapshot_hash,
        evaluation_at=manifest.as_of,
        observations=tuple(observations),
    )


def evaluate_snapshot(
    payload: store.Imported,
    manifest: CaptureManifest,
    points: tuple[MarketPoint, ...],
    request_id: str,
) -> CommittedCheck:
    if (
        not manifest.complete
        or any(p.status != "ready" for p in points)
        or any(not supports_committed_check(g) for g in (payload.graph, *payload.children))
    ):
        raise store.Conflict("historical check requires complete stateless scalar conditions")
    event = resolve_event(payload, manifest, points)
    result = evaluate(
        payload.graph,
        RunState(run_id=manifest.run_id),
        event,
        workflows={(g.workflow_id, g.workflow_version): g for g in payload.children},
    )
    if result.new_intents or result.refresh_requests or result.state.stopped:
        raise store.Conflict("historical check side effect")
    return CommittedCheck(
        run_id=manifest.run_id,
        request_id=request_id,
        approval_hash=manifest.approval_hash,
        snapshot_hash=manifest.snapshot_hash,
        as_of=manifest.as_of,
        source_quality_ok=result.source_quality_ok,
        nodes={k: v.model_copy(update={"value": None}) for k, v in result.nodes.items()},
    )


def check(
    conn: Connection[Any], payload: store.Imported, manifest: CaptureManifest, request_id: str
) -> CommittedCheck:
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute("SET LOCAL statement_timeout='5s'")
    verify_connection(conn, write=False)
    if conn.execute("SELECT current_database()").fetchone() != ("autoaxe_market",):
        raise PermissionDenied("wrong market database")
    if not manifest.complete or manifest.unsupported:
        raise store.Conflict("capture incomplete")
    points = tuple(resolve_point(conn, p) for p in manifest.points)
    return evaluate_snapshot(payload, manifest, points, request_id)
