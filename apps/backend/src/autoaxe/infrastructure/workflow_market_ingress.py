"""Durable committed observation references; never create fixture inputs or orders."""

from datetime import datetime
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.domain.workflow_core import IndicatorNode, supports_committed_sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied, gate, verify_connection

MAX_BATCH = 32
MAX_SERIES = 32
MAX_REFS = 10000


def authority(app: Connection[Any], owner: str, run_id: str, digest: str, version: int) -> bool:
    if not is_configured_owner(owner) or not store.check_worker_authority(
        app, owner, run_id, digest, version
    ):
        return False
    row = app.execute(
        "SELECT scopes FROM identity.user_grants WHERE subject_ref=%s", (owner,)
    ).fetchone()
    return bool(row and {"workflows:read", "indicators:read"} <= set(row[0]))


def market_snapshot(market: Connection[Any]) -> datetime:
    market.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    market.execute("SET LOCAL statement_timeout='5s'")
    market.execute("SET LOCAL transaction_timeout='10s'")
    verify_connection(market, write=False)
    if market.execute("SELECT current_database()").fetchone() != ("autoaxe_market",):
        raise PermissionDenied("wrong market database")
    return store.db_now(market)


def dependencies(payload: store.Imported) -> dict[str, tuple[str, int]]:
    if not all(supports_committed_sequence(g) for g in (payload.graph, *payload.children)):
        raise store.Conflict("market ingress requires scalar condition-only graph")
    result: dict[str, tuple[str, int]] = {}
    for graph in (payload.graph, *payload.children):
        for node in graph.nodes:
            if not isinstance(node, IndicatorNode):
                continue
            config = node.config
            series = catalog().get(config.series_id)
            if (
                series is None
                or series.source_id == "fixture"
                or series.unit != config.unit
                or series.ttl is None
            ):
                raise store.Conflict("unverified market ingress dependency")
            previous = result.get(config.series_id, (config.unit, series.ttl))
            result[config.series_id] = (
                config.unit,
                min(previous[1], config.freshness_seconds, series.ttl),
            )
    if not 1 <= len(result) <= MAX_SERIES:
        raise store.Conflict("market ingress dependency capacity")
    return result


def binding(market: Connection[Any], sid: str, unit: str) -> tuple[str, int, int]:
    series = catalog()[sid]
    info = gate(market, sid, "storage")
    gate(market, sid, "trading")
    if (
        info["source_id"] != series.source_id
        or info["mapping_version"] != series.mapping_version
        or info["unit"] != unit
        or info["ttl_seconds"] != series.ttl
    ):
        raise PermissionDenied("market ingress mapping changed")
    return series.source_id, int(info["permission_version"]), series.mapping_version


def clean_fixture_lane(mode: Connection[Any], run_id: str) -> bool:
    """No preexisting fixture/clock/capture work; caller holds run row lock."""
    return (
        mode.execute(
            """SELECT 1 FROM workflow.event_inbox WHERE run_id=%s
           UNION ALL SELECT 1 FROM workflow.clock_schedules WHERE run_id=%s
           UNION ALL SELECT 1 FROM workflow.market_captures WHERE run_id=%s
           UNION ALL SELECT 1 FROM workflow.committed_group_history WHERE run_id=%s
           UNION ALL SELECT 1 FROM workflow.committed_mixed_history WHERE run_id=%s LIMIT 1""",
            (run_id, run_id, run_id, run_id, run_id),
        ).fetchone()
        is None
    )


def enroll(
    app: Connection[Any],
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    *,
    refresh_scope: str | None = None,
) -> str:
    if not authority(app, owner, run_id, digest, auth_version):
        raise PermissionDenied("market ingress authority denied")
    payload, state = store._run(mode, owner, run_id, digest)
    if state.stopped or state.evaluation_seq or not clean_fixture_lane(mode, run_id):
        raise store.Conflict("market ingress requires fresh active fixture run")
    existing = mode.execute(
        "SELECT status,auth_version,refresh_scope "
        "FROM workflow.market_ingress_runs WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if existing:
        if existing != ("active", auth_version, refresh_scope):
            raise store.Conflict("market ingress cannot re-enroll; start a new run")
        return "active"
    deps = dependencies(payload)
    market_snapshot(market)
    baselines = []
    for sid, (unit, _) in sorted(deps.items()):
        source, permission, mapping = binding(market, sid, unit)
        row = market.execute(
            "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
        ).fetchone()
        version = row[0] if row else 0
        baselines.append((run_id, sid, source, permission, mapping, version, version))
    mode.execute(
        "INSERT INTO workflow.market_ingress_runs(run_id,auth_version,refresh_scope) "
        "VALUES (%s,%s,%s)",
        (run_id, auth_version, refresh_scope),
    )
    for row in baselines:
        mode.execute(
            "INSERT INTO workflow.market_ingress_series VALUES (%s,%s,%s,%s,%s,%s,%s)", row
        )
    return "active"


def read_reference(
    market: Connection[Any],
    event_id: str,
    sid: str,
    version: int,
    envelope: Any,
    expected: tuple[str, int, int],
    ttl: int,
    now: datetime,
) -> tuple[Any, ...]:
    event = ObservationEvent.model_validate(envelope)
    if (
        event.origin_db != "autoaxe_market"
        or (
            event.event_id,
            event.series_id,
            event.aggregate_id,
            event.aggregate_version,
            event.source,
        )
        != (event_id, sid, sid, version, expected[0])
        or event.payload.revision < 1
        or event.committed_at > now
    ):
        raise store.Conflict("market outbox reference mismatch")
    with market.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT o.series_version,o.revision,o.permission_version,o.mapping_version,
               o.source_event_at,o.available_at,o.received_at,o.ingested_at,o.quality,
               o.value IS NOT NULL AS has_value,o.metadata,
               l.observation_id=o.observation_id AS latest,h.status AS health,h.checked_at
               FROM market.source_events e JOIN market.observations o
                 ON (o.partition_at,o.observation_id)=(e.partition_at,e.observation_id)
               LEFT JOIN market.latest_observations l ON l.series_id=o.series_id
               LEFT JOIN ops.collector_health h ON h.series_id=o.series_id
               WHERE e.observation_id=%s AND e.series_id=%s AND o.series_id=e.series_id""",
            (event.payload.observation_id, sid),
        ).fetchone()
    if row is None or (
        row["series_version"],
        row["revision"],
        row["source_event_at"],
        row["available_at"],
        row["quality"],
    ) != (
        version,
        event.payload.revision,
        event.source_event_at,
        event.available_at,
        event.payload.quality,
    ):
        raise store.Conflict("committed observation reference mismatch")
    if (row["permission_version"], row["mapping_version"]) != expected[1:]:
        raise PermissionDenied("observation authority changed")
    source_at = row["source_event_at"]
    checked = row["checked_at"]
    metadata = row["metadata"]
    reason = "ready_reference"
    if (
        row["quality"] != "valid"
        or not row["has_value"]
        or metadata.get("bar_closed") is False
        or metadata.get("automated_trading_allowed") is False
        or metadata.get("source_time_verified") is False
        or metadata.get("invalidated") is True
    ):
        reason = "quality_unverified"
    elif source_at is None or not source_at <= row["received_at"] <= row["available_at"] <= now:
        reason = "time_unverified"
    elif row["ingested_at"] > now or (now - source_at).total_seconds() > ttl:
        reason = "stale_or_future"
    elif not row["latest"]:
        reason = "superseded_or_late"
    elif (
        row["health"] != "healthy"
        or checked is None
        or not 0 <= (now - checked).total_seconds() <= ttl
    ):
        reason = "collector_health_unverified"
    return (
        sid,
        version,
        event_id,
        event.payload.observation_id,
        event.payload.revision,
        row["permission_version"],
        row["mapping_version"],
        source_at,
        row["available_at"],
        row["ingested_at"],
        canonical_sha256(event.model_dump(mode="json")),
        "ready" if reason == "ready_reference" else "unknown",
        reason,
    )


def block(mode: Connection[Any], run_id: str, reason: str) -> str:
    mode.execute(
        "UPDATE workflow.market_ingress_runs SET status='blocked',reason=%s "
        "WHERE run_id=%s AND status='active'",
        (reason, run_id),
    )
    from autoaxe.infrastructure.workflow_ingress_refresh import cancel

    cancel(mode, run_id, reason)
    return "blocked"


def drain(
    app: Connection[Any],
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
) -> str:
    # Caller holds the app grant transaction; run row serializes Stop, cursor
    # and reference inserts. No provider IO, no cross-DB atomicity claim.
    config = mode.execute(
        "SELECT auth_version FROM workflow.market_ingress_runs WHERE run_id=%s", (run_id,)
    ).fetchone()
    if config is None:
        raise store.Conflict("market ingress not enrolled")
    allowed = authority(app, owner, run_id, digest, config[0])
    payload, state = store._run(mode, owner, run_id, digest)
    current = mode.execute(
        "SELECT status FROM workflow.market_ingress_runs WHERE run_id=%s", (run_id,)
    ).fetchone()
    if current != ("active",):
        return str(current[0]) if current else "blocked"
    if state.stopped:
        mode.execute(
            "UPDATE workflow.market_ingress_runs SET status='stopped',reason='run_stopped' "
            "WHERE run_id=%s",
            (run_id,),
        )
        return "stopped"
    if not allowed or state.evaluation_seq or not clean_fixture_lane(mode, run_id):
        return block(mode, run_id, "authority_changed_or_fixture_advanced")
    deps = dependencies(payload)
    cursor_rows = mode.execute(
        """SELECT s.series_id,s.source_id,s.permission_version,s.mapping_version,s.last_version,
                  s.baseline_version,count(r.series_version),min(r.series_version),max(r.series_version)
           FROM workflow.market_ingress_series s LEFT JOIN workflow.market_ingress_refs r
             ON (r.run_id,r.series_id)=(s.run_id,s.series_id)
           WHERE s.run_id=%s GROUP BY s.run_id,s.series_id ORDER BY s.series_id""",
        (run_id,),
    ).fetchall()
    if {r[0] for r in cursor_rows} != deps.keys():
        return block(mode, run_id, "dependency_integrity")
    # A cursor is not authority to skip history. Contiguity follows from
    # the unique version key, exact count and both endpoints.
    for _, _, _, _, last, baseline, count, low, high in cursor_rows:
        if count != last - baseline or (count and (low, high) != (baseline + 1, last)):
            return block(mode, run_id, "checkpoint_integrity")
    cursors = [r[:5] for r in cursor_rows]
    now = market_snapshot(market)
    budget = min(MAX_BATCH, MAX_REFS - sum(r[6] for r in cursor_rows))
    if budget <= 0:
        return block(mode, run_id, "reference_capacity")
    refs: list[tuple[Any, ...]] = []
    try:
        # Check every binding even if the first series fills the batch.
        for sid, source, permission, mapping, _ in cursors:
            if binding(market, sid, deps[sid][0]) != (source, permission, mapping):
                raise PermissionDenied("market ingress authority changed")
        # Bound each series to a fair share; do not starve slower series.
        for sid, source, permission, mapping, last in cursors:
            limit = min(max(1, budget // len(cursors)), budget - len(refs))
            rows = market.execute(
                "SELECT event_id::text,series_version,envelope "
                "FROM market.workflow_observation_events "
                "WHERE series_id=%s AND series_version>%s ORDER BY series_version LIMIT %s",
                (sid, last, limit),
            ).fetchall()
            latest = market.execute(
                "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
            ).fetchone()
            head = latest[0] if latest else 0
            if head < last:
                raise store.Conflict("market series version regressed")
            for eid, version, envelope in rows:
                if version != last + 1:
                    raise store.Conflict("market outbox gap")
                refs.append(
                    read_reference(
                        market,
                        eid,
                        sid,
                        version,
                        envelope,
                        (source, permission, mapping),
                        deps[sid][1],
                        now,
                    )
                )
                last = version
            if last > head or (len(rows) < limit and last < head):
                raise store.Conflict("market outbox gap")
            if len(refs) == budget:
                break
    except PermissionDenied:
        return block(mode, run_id, "source_authority_changed")
    except ValueError:
        return block(mode, run_id, "market_reference_integrity_or_gap")
    for ref in refs:
        mode.execute(
            """INSERT INTO workflow.market_ingress_refs
               (run_id,series_id,series_version,event_id,observation_id,revision,permission_version,
                mapping_version,source_event_at,available_at,ingested_at,envelope_hash,status,reason)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (run_id, *ref),
        )
        changed = mode.execute(
            "UPDATE workflow.market_ingress_series SET last_version=%s "
            "WHERE run_id=%s AND series_id=%s AND last_version=%s",
            (ref[1], run_id, ref[0], ref[1] - 1),
        )
        if changed.rowcount != 1:
            raise store.Conflict("market ingress checkpoint mismatch")
    return "received" if refs else "idle"
