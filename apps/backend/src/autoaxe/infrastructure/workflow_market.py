"""Read-only committed scalar input preview; never convert to fixture observations."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.stock_groups import Id, Model, Number, Time
from autoaxe.domain.types import utc_string
from autoaxe.domain.workflow_core import Hash, IndicatorNode, IntentNode, group_pins
from autoaxe.infrastructure.market_store import PermissionDenied, gate, verify_connection
from autoaxe.infrastructure.workflow_store import Imported


class MarketPoint(Model):
    series_id: Id
    expected_units: tuple[str, ...]
    status: Literal["ready", "unknown", "denied"]
    reason: str
    source_id: str | None = None
    unit: str | None = None
    permission_version: int | None = None
    mapping_version: int | None = None
    observation_id: Id | None = None
    series_version: int | None = None
    revision: int | None = None
    source_event_at: Time | None = None
    available_at: Time | None = None
    ingested_at: Time | None = None
    value: Number | None = None


class MarketPreview(Model):
    mode: Literal["market_read_preview"] = "market_read_preview"
    execution_allowed: Literal[False] = False
    run_id: Id
    approval_hash: Hash
    as_of: Time
    points: tuple[MarketPoint, ...]
    unsupported: tuple[str, ...]
    complete: bool
    snapshot_hash: Hash


def read_point(
    conn: Connection[Any], sid: str, units: set[str], freshness: int, now: datetime
) -> MarketPoint:
    base: dict[str, Any] = dict(series_id=sid, expected_units=tuple(sorted(units)))
    series = catalog().get(sid)
    if series is None or series.source_id == "fixture":
        return MarketPoint(**base, status="unknown", reason="not_external_catalog_series")
    try:
        info = gate(conn, sid, "storage")
        gate(conn, sid, "trading")
    except PermissionDenied:
        return MarketPoint(**base, status="denied", reason="source_permission_denied")
    if (
        info["source_id"] != series.source_id
        or info["mapping_version"] != series.mapping_version
        or info["unit"] != series.unit
        or info["ttl_seconds"] != series.ttl
    ):
        return MarketPoint(**base, status="denied", reason="catalog_mapping_mismatch")
    base.update(
        source_id=series.source_id,
        unit=series.unit,
        permission_version=info["permission_version"],
        mapping_version=series.mapping_version,
    )
    if units != {series.unit} or series.ttl is None:
        return MarketPoint(**base, status="unknown", reason="unit_or_freshness_contract_unverified")
    ttl = min(freshness, series.ttl)
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT o.observation_id,o.series_version,o.revision,o.source_event_at,o.available_at,
              o.received_at,o.ingested_at,o.value,o.quality,o.metadata,o.permission_version,
              o.mapping_version,h.status AS health,h.checked_at
            FROM market.latest_observations l JOIN market.observations o
              ON (o.partition_at,o.observation_id)=(l.partition_at,l.observation_id)
            LEFT JOIN ops.collector_health h ON h.series_id=l.series_id
            WHERE l.series_id=%s AND o.series_id=l.series_id
              AND o.available_at<=%s AND o.ingested_at<=%s""",
            (sid, now, now),
        ).fetchone()
    if row is None:
        return MarketPoint(**base, status="unknown", reason="no_committed_observation")
    if (
        row["permission_version"] != info["permission_version"]
        or row["mapping_version"] != series.mapping_version
    ):
        return MarketPoint(**base, status="denied", reason="observation_authority_changed")
    if (
        row["quality"] != "valid"
        or row["value"] is None
        or row["source_event_at"] is None
        or row["metadata"].get("bar_closed") is False
        or row["metadata"].get("automated_trading_allowed") is False
        or row["metadata"].get("source_time_verified") is False
    ):
        return MarketPoint(**base, status="unknown", reason="observation_quality_unverified")
    if not (row["source_event_at"] <= row["received_at"] <= row["available_at"] <= now):
        return MarketPoint(**base, status="unknown", reason="observation_time_invalid")
    if (now - row["source_event_at"]).total_seconds() > ttl:
        return MarketPoint(**base, status="unknown", reason="stale_observation")
    if (
        row["health"] != "healthy"
        or row["checked_at"] is None
        or not 0 <= (now - row["checked_at"]).total_seconds() <= ttl
    ):
        return MarketPoint(**base, status="unknown", reason="collector_health_unverified")
    return MarketPoint(
        **base,
        status="ready",
        reason="committed_scalar_preview",
        observation_id=str(row["observation_id"]),
        series_version=row["series_version"],
        revision=row["revision"],
        source_event_at=row["source_event_at"],
        available_at=row["available_at"],
        ingested_at=row["ingested_at"],
        value=row["value"],
    )


def preview(conn: Connection[Any], payload: Imported, run_id: str) -> MarketPreview:
    # Own a single repeatable read snapshot of the market ledger and permission registry.
    conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute("SET LOCAL statement_timeout='5s'")
    verify_connection(conn, write=False)
    if conn.execute("SELECT current_database()").fetchone() != ("autoaxe_market",):
        raise PermissionDenied("wrong market database")
    clock = conn.execute("SELECT transaction_timestamp()").fetchone()
    assert clock is not None
    now = clock[0]
    dependencies: dict[str, tuple[set[str], int]] = {}
    unsupported = set()
    for graph in (payload.graph, *payload.children):
        for node in graph.nodes:
            if isinstance(node, IndicatorNode):
                config = node.config
                units, ttl = dependencies.get(config.series_id, (set(), config.freshness_seconds))
                dependencies[config.series_id] = (
                    units | {config.unit},
                    min(ttl, config.freshness_seconds),
                )
            if isinstance(node, IntentNode):
                unsupported.add("intent_price_mapping:" + node.config.price_series_id)
            for pin in group_pins(node):
                unsupported.add(f"group_baseline_mapping:{pin.group_id}:{pin.group_version}")
    if len(dependencies) > 200:
        raise ValueError("market preview capacity exceeded")
    points = tuple(
        read_point(conn, sid, units, ttl, now) for sid, (units, ttl) in sorted(dependencies.items())
    )
    approval_hash = payload.graph.approval_hash()
    complete = bool(points) and not unsupported and all(p.status == "ready" for p in points)
    body = dict(
        run_id=run_id,
        approval_hash=approval_hash,
        as_of=utc_string(now),
        points=[p.model_dump(mode="json") for p in points],
        unsupported=sorted(unsupported),
    )
    return MarketPreview(
        run_id=run_id,
        approval_hash=approval_hash,
        as_of=now,
        points=points,
        unsupported=tuple(sorted(unsupported)),
        complete=complete,
        snapshot_hash=canonical_sha256(body),
    )
