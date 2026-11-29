"""Consume committed ingress checkpoints with reference-only deterministic replay."""

from datetime import datetime
from typing import Annotated, Any, Literal

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import Field

from autoaxe.domain import workflow_committed_clock as clock
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import (
    CommittedObservation,
    CommittedSequenceEvaluation,
    Hash,
    RunState,
    evaluate,
)
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied

MAX_FRAMES = 32
MAX_CLOCK_FRAMES = 32
MAX_ADVANCE = 32


class FramePoint(Model):
    version: Annotated[int, Field(strict=True, ge=0)]
    observation_id: Id | None = None
    receipt_hash: Hash | None = None
    advanced_hashes: Annotated[tuple[Hash, ...], Field(max_length=MAX_ADVANCE)] = ()
    reason: Literal[
        "ready", "no_event", "coalesced_gap", "unknown", "no_longer_ready", "await_new_event"
    ]


class Frame(Model):
    run_id: Id
    ordinal: int
    as_of: Time
    approval_hash: Hash
    points: dict[str, FramePoint]
    kind: Literal["clock"] | None = Field(default=None, exclude_if=lambda value: value is None)


def receipt(mode: Connection[Any], run_id: str, sid: str, version: int) -> dict[str, Any]:
    with mode.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """SELECT series_id,series_version,event_id::text,observation_id::text,
                      revision,permission_version,mapping_version,source_event_at,
                      available_at,ingested_at,envelope_hash,status,reason
               FROM workflow.market_ingress_refs
               WHERE run_id=%s AND series_id=%s AND series_version=%s""",
            (run_id, sid, version),
        ).fetchone()
    if row is None:
        raise store.Conflict("missing ingress receipt")
    return row


def receipt_hash(row: dict[str, Any]) -> str:
    # PostgreSQL timestamps are timezone-aware; canonicalize via the same UTC
    # serializer used by the evaluator's transport model.
    from autoaxe.domain.types import utc_string

    return canonical_sha256(
        {k: utc_string(v) if isinstance(v, datetime) else v for k, v in row.items()}
    )


def resolve(
    market: Connection[Any],
    row: dict[str, Any],
    expected: tuple[str, int, int],
    unit: str,
    ttl: int,
    as_of: datetime,
    now: datetime,
    *,
    current: bool,
) -> CommittedObservation | None:
    """Validate exact original envelope/row, then optionally recheck readiness now."""
    sid, version = row["series_id"], row["series_version"]
    event = market.execute(
        "SELECT event_id::text,envelope FROM market.workflow_observation_events "
        "WHERE series_id=%s AND series_version=%s",
        (sid, version),
    ).fetchone()
    if event is None:
        raise store.Conflict("ingress source event missing")
    checked = ingress.read_reference(market, event[0], sid, version, event[1], expected, ttl, now)
    keys = (
        "series_id",
        "series_version",
        "event_id",
        "observation_id",
        "revision",
        "permission_version",
        "mapping_version",
        "source_event_at",
        "available_at",
        "ingested_at",
        "envelope_hash",
    )
    if checked[:11] != tuple(row[k] for k in keys):
        raise store.Conflict("ingress receipt/source mismatch")
    if row["status"] != "ready" or (current and checked[11] != "ready"):
        return None
    at = row["source_event_at"]
    if (
        at is None
        or not at <= row["available_at"] <= as_of
        or row["ingested_at"] > as_of
        or not 0 <= (as_of - at).total_seconds() <= ttl
    ):
        return None
    # Historical replays intentionally ignore *current* latest/health, but
    # still require immutable original quality, time, mapping and authority.
    with market.cursor(row_factory=dict_row) as cur:
        original = cur.execute(
            """SELECT o.value,o.quality,o.metadata FROM market.source_events e
               JOIN market.observations o
                 ON (o.partition_at,o.observation_id)=(e.partition_at,e.observation_id)
               WHERE e.observation_id=%s AND e.series_id=%s AND o.series_id=e.series_id""",
            (row["observation_id"], sid),
        ).fetchone()
    if original is None:
        raise store.Conflict("ingress observation missing")
    metadata = original["metadata"]
    if (
        original["quality"] != "valid"
        or original["value"] is None
        or metadata.get("bar_closed") is False
        or metadata.get("source_time_verified") is False
        or metadata.get("automated_trading_allowed") is False
        or metadata.get("invalidated") is True
    ):
        return None
    return CommittedObservation(
        series_id=sid,
        observation_id=row["observation_id"],
        unit=unit,
        value=original["value"],
        source_event_at=at,
        available_at=row["available_at"],
    )


def step(
    payload: store.Imported,
    state: RunState,
    frame: Frame,
    observations: tuple[CommittedObservation, ...],
) -> tuple[RunState, str, dict[str, Any]]:
    if frame.run_id != state.run_id or frame.approval_hash != payload.graph.approval_hash():
        raise store.Conflict("ingress frame binding mismatch")
    workflows = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    if frame.kind == "clock":
        result = clock.transition(
            payload.graph,
            state,
            frame.as_of,
            {o.series_id for o in observations},
            workflows,
            all_ready=len(observations) == len(frame.points),
        )
    else:
        result = evaluate(
            payload.graph,
            state,
            CommittedSequenceEvaluation(
                event_id=canonical_sha256(frame.model_dump(mode="json")),
                evaluation_at=frame.as_of,
                observations=observations,
            ),
            workflows=workflows,
        )
    if (
        result.new_intents
        or result.refresh_requests
        or result.state.stopped
        or result.state.evaluation_seq != frame.ordinal
    ):
        raise store.Conflict("invalid committed condition transition")
    projection = {
        "execution_allowed": False,
        "reset_epoch": result.state.reset_epoch,
        "source_quality_ok": result.source_quality_ok,
        "nodes": {
            k: v.model_copy(update={"value": None}).model_dump(mode="json")
            for k, v in result.nodes.items()
        },
    }
    return result.state, canonical_sha256(result.model_dump(mode="json")), projection


def consume(
    app: Connection[Any],
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    *,
    clock_only: bool = False,
) -> str:
    config = mode.execute(
        "SELECT auth_version FROM workflow.market_ingress_runs WHERE run_id=%s", (run_id,)
    ).fetchone()
    if config is None:
        raise store.Conflict("market ingress not enrolled")
    allowed = ingress.authority(app, owner, run_id, digest, config[0])
    payload, fixture = store._run(mode, owner, run_id, digest)
    current = mode.execute(
        "SELECT status FROM workflow.market_ingress_runs WHERE run_id=%s", (run_id,)
    ).fetchone()
    if current != ("active",):
        return str(current[0]) if current else "blocked"
    if (
        not allowed
        or fixture.stopped
        or fixture.evaluation_seq
        or not ingress.clean_fixture_lane(mode, run_id)
    ):
        return ingress.block(mode, run_id, "consumer_authority_or_fixture_changed")
    deps = ingress.dependencies(payload)
    rows = mode.execute(
        """SELECT series_id,source_id,permission_version,mapping_version,
                  baseline_version,last_version
           FROM workflow.market_ingress_series WHERE run_id=%s ORDER BY series_id""",
        (run_id,),
    ).fetchall()
    if {r[0] for r in rows} != deps.keys():
        return ingress.block(mode, run_id, "consumer_dependency_integrity")
    bindings = {r[0]: r[1:4] for r in rows}
    baseline = {r[0]: r[4] for r in rows}
    latest = {r[0]: r[5] for r in rows}
    now = ingress.market_snapshot(market)
    history = mode.execute(
        """SELECT ordinal,as_of,frame,frame_hash,result_hash,projection
           FROM workflow.market_ingress_evaluations WHERE run_id=%s ORDER BY ordinal""",
        (run_id,),
    ).fetchall()
    state = RunState(run_id=run_id)
    cursor = dict(baseline)
    prior_points: dict[str, FramePoint] = {}
    heads: dict[str, int] = {}
    workflows = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    market_frames = clock_frames = 0
    ahead = False
    try:
        for sid, (unit, _) in deps.items():
            if ingress.binding(market, sid, unit) != bindings[sid]:
                raise PermissionDenied("consumer source authority changed")
        # Verify complete receipt range, not only references selected in a frame.
        for sid in deps:
            range_row = mode.execute(
                "SELECT count(*),min(series_version),max(series_version) "
                "FROM workflow.market_ingress_refs WHERE run_id=%s AND series_id=%s",
                (run_id, sid),
            ).fetchone()
            assert range_row is not None
            count, low, high = range_row
            if count != latest[sid] - baseline[sid] or (
                count and (low, high) != (baseline[sid] + 1, latest[sid])
            ):
                raise store.Conflict("consumer checkpoint gap")
            head = market.execute(
                "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
            ).fetchone()
            version = head[0] if head else 0
            if version < latest[sid]:
                raise store.Conflict("consumer source version regressed")
            ahead |= version > latest[sid]
            heads[sid] = version
        for ordinal, at, raw, frame_hash, result_hash, projection in history:
            frame = Frame.model_validate(raw)
            if (
                frame.ordinal != ordinal
                or frame.as_of != at
                or frame.as_of > now
                or frame.ordinal != state.evaluation_seq + 1
                or canonical_sha256(raw) != frame_hash
                or frame.points.keys() != deps.keys()
            ):
                raise store.Conflict("consumer frame integrity")
            observations = []
            advanced = 0
            for sid, point in sorted(frame.points.items()):
                if not cursor[sid] <= point.version <= latest[sid]:
                    raise store.Conflict("consumer frame cursor regression")
                delta = point.version - cursor[sid]
                advanced += delta
                if delta > MAX_ADVANCE or len(point.advanced_hashes) != delta:
                    raise store.Conflict("consumer consumed range mismatch")
                for v, expected_hash in zip(
                    range(cursor[sid] + 1, point.version + 1), point.advanced_hashes, strict=True
                ):
                    consumed = receipt(mode, run_id, sid, v)
                    if receipt_hash(consumed) != expected_hash:
                        raise store.Conflict("consumer consumed receipt mismatch")
                    resolve(market, consumed, bindings[sid], *deps[sid], at, now, current=False)
                if point.version == baseline[sid]:
                    if point != FramePoint(version=point.version, reason="no_event"):
                        raise store.Conflict("consumer baseline used as event")
                else:
                    saved = receipt(mode, run_id, sid, point.version)
                    if (point.observation_id, point.receipt_hash) != (
                        saved["observation_id"],
                        receipt_hash(saved),
                    ):
                        raise store.Conflict("consumer receipt hash mismatch")
                    resolved = resolve(
                        market, saved, bindings[sid], *deps[sid], at, now, current=False
                    )
                    if point.reason == "ready":
                        if (
                            resolved is None
                            or delta > 1
                            or (delta == 0 and prior_points[sid].reason != "ready")
                        ):
                            raise store.Conflict("consumer ready reference invalid")
                        observations.append(resolved)
                cursor[sid] = point.version
            if frame.kind == "clock":
                clock_frames += 1
                lost_ready = (
                    any(
                        prior_points[sid].reason == "ready" and point.reason != "ready"
                        for sid, point in frame.points.items()
                    )
                    if prior_points
                    else False
                )
                if (
                    advanced != 0
                    or not prior_points
                    or not (lost_ready or clock.due(payload.graph, state, at, workflows))
                    or clock_frames > MAX_CLOCK_FRAMES
                ):
                    raise store.Conflict("consumer clock frame invalid")
                _, active, crossed = clock.boundary(payload.graph, state, at)
                if (crossed or not active) and observations:
                    raise store.Conflict("clock frame retains input across session boundary")
            elif not 1 <= advanced <= MAX_ADVANCE:
                raise store.Conflict("consumer frame advance invalid")
            else:
                market_frames += 1
                if market_frames > MAX_FRAMES:
                    raise store.Conflict("consumer event frame capacity")
            state, computed, view = step(payload, state, frame, tuple(observations))
            if (computed, view) != (result_hash, projection):
                raise store.Conflict("consumer replay mismatch")
            prior_points = frame.points
        if ahead and not clock_only:
            return "waiting_ingress"
        if clock_only and not prior_points:
            return "idle"
        if not clock_only and cursor == latest:
            return "idle"
        if not clock_only and market_frames >= MAX_FRAMES:
            return ingress.block(mode, run_id, "consumer_frame_capacity")
        # Process at most one bounded batch. If a series backlog exceeds the
        # budget, block instead of pretending that missing intermediates were
        # seen. A coalesced series is explicitly UNKNOWN for this frame.
        if not clock_only and sum(latest[s] - cursor[s] for s in deps) > MAX_ADVANCE:
            return ingress.block(mode, run_id, "consumer_backlog_capacity")
        if state.evaluation_at is not None and now <= state.evaluation_at:
            raise store.Conflict("consumer clock regression")
        points = {}
        current_observations = []
        crossed = False
        active = True
        if clock_only:
            _, active, crossed = clock.boundary(payload.graph, state, now)
        for sid in sorted(deps):
            previous = cursor[sid]
            version = previous if clock_only else latest[sid]
            if version == baseline[sid]:
                points[sid] = FramePoint(version=version, reason="no_event")
                continue
            # Validate all newly consumed references, including coalesced gaps.
            hashes = []
            for v in range(previous + 1, version + 1):
                consumed = receipt(mode, run_id, sid, v)
                hashes.append(receipt_hash(consumed))
                resolve(
                    market,
                    consumed,
                    bindings[sid],
                    *deps[sid],
                    now,
                    now,
                    current=True,
                )
            saved = receipt(mode, run_id, sid, version)
            observation = resolve(market, saved, bindings[sid], *deps[sid], now, now, current=True)
            reason: Literal[
                "ready", "coalesced_gap", "unknown", "no_longer_ready", "await_new_event"
            ]
            if clock_only and (
                crossed or not active or heads[sid] > version or prior_points[sid].reason != "ready"
            ):
                reason = "await_new_event"
            elif version - previous > 1:
                reason = "coalesced_gap"
            elif version == previous and prior_points[sid].reason != "ready":
                reason = "await_new_event"
            elif saved["status"] != "ready":
                reason = "unknown"
            elif observation is None:
                reason = "no_longer_ready"
            else:
                reason = "ready"
                current_observations.append(observation)
            points[sid] = FramePoint(
                version=version,
                observation_id=saved["observation_id"],
                receipt_hash=receipt_hash(saved),
                advanced_hashes=tuple(hashes),
                reason=reason,
            )
        frame = Frame(
            run_id=run_id,
            ordinal=state.evaluation_seq + 1,
            as_of=now,
            approval_hash=payload.graph.approval_hash(),
            points=points,
            kind="clock" if clock_only else None,
        )
        if clock_only:
            lost_ready = any(
                prior_points[sid].reason == "ready" and point.reason != "ready"
                for sid, point in points.items()
            )
            if not lost_ready and not clock.due(payload.graph, state, now, workflows):
                return "idle"
            if clock_frames >= MAX_CLOCK_FRAMES:
                return ingress.block(mode, run_id, "consumer_clock_capacity")
        _, result_hash, projection = step(payload, state, frame, tuple(current_observations))
    except PermissionDenied:
        return ingress.block(mode, run_id, "consumer_source_authority_changed")
    except ValueError:
        return ingress.block(mode, run_id, "consumer_reference_or_replay_integrity")
    raw = frame.model_dump(mode="json")
    mode.execute(
        """INSERT INTO workflow.market_ingress_evaluations
           (run_id,ordinal,as_of,frame,frame_hash,result_hash,projection)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (
            run_id,
            frame.ordinal,
            frame.as_of,
            Jsonb(raw),
            canonical_sha256(raw),
            result_hash,
            Jsonb(projection),
        ),
    )
    return "clocked" if clock_only else "evaluated"
