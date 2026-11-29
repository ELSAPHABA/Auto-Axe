"""Bounded mixed history: immutable original references, no persisted numeric state."""

from datetime import datetime
from typing import Annotated, Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.workflow_core import (
    CommittedGroupSnapshot,
    CommittedMixedEvaluation,
    CommittedObservation,
    Hash,
    NodeResult,
    RunState,
    evaluate,
)
from autoaxe.infrastructure import workflow_group_sequence as groups
from autoaxe.infrastructure import workflow_ingress_evaluation as scalar
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied

MAX_FRAMES = 32


class ScalarRef(Model):
    series_id: Id
    series_version: int
    observation_id: Id
    event_id: Id
    revision: int
    permission_version: int
    mapping_version: int
    source_event_at: Time
    available_at: Time
    ingested_at: Time
    envelope_hash: Hash
    payload_hash: Hash


class Frame(Model):
    run_id: Id
    request_id: Id
    ordinal: Annotated[int, Field(ge=1, le=MAX_FRAMES)]
    approval_hash: Hash
    as_of: Time
    policies: mixed.MixedPreviewInput
    authority_hash: Hash
    scalars: dict[Id, ScalarRef]
    groups: tuple[groups.Frame, ...]
    reason: Literal["ready", "unknown"]
    discontinuity: bool = False


class MixedSequenceResult(Model):
    mode: Literal["committed_mixed_condition_sequence"] = "committed_mixed_condition_sequence"
    execution_allowed: Literal[False] = False
    run_id: Id
    request_id: Id
    ordinal: int
    as_of: Time
    reason: str
    frame_hash: Hash
    result_hash: Hash
    source_quality_ok: bool
    nodes: dict[Id, NodeResult]


def normalized(body: mixed.MixedPreviewInput, now: datetime) -> mixed.MixedPreviewInput:
    return mixed.MixedPreviewInput(
        policies=tuple(
            p.model_copy(update={"policy": p.policy.model_copy(update={"as_of": now})})
            for p in sorted(body.policies, key=lambda p: (p.group_id, p.version))
        )
    )


def authority(
    market: Connection[Any],
    payload: store.Imported,
    body: mixed.MixedPreviewInput,
) -> str:
    _, definitions, deps = mixed.contracts(payload, body)
    scalar_pins = {
        sid: ingress.binding(market, sid, unit) for sid, (unit, _) in sorted(deps.items())
    }
    group_pins = [
        [*key, {i: v["permission_version"] for i, v in groups.bindings(market, g).items()}]
        for key, g in sorted(definitions.items())
    ]
    return canonical_sha256([scalar_pins, group_pins])


def scalar_value(
    market: Connection[Any],
    ref: ScalarRef,
    unit: str,
    ttl: int,
    at: datetime,
    now: datetime,
) -> CommittedObservation:
    expected = ingress.binding(market, ref.series_id, unit)
    receipt = ref.model_dump(exclude={"payload_hash"})
    receipt.update(status="ready", reason="ready_reference")
    observation = scalar.resolve(market, receipt, expected, unit, ttl, at, now, current=False)
    row = market.execute(
        """SELECT e.payload_hash,o.value,o.source_event_at,o.quality,o.metadata,o.mapping_version
           FROM market.source_events e JOIN market.observations o
             ON (o.partition_at,o.observation_id)=(e.partition_at,e.observation_id)
           WHERE e.series_id=%s AND o.series_id=e.series_id AND e.observation_id=%s""",
        (ref.series_id, ref.observation_id),
    ).fetchone()
    if (
        observation is None
        or row is None
        or row[0] != ref.payload_hash
        or row[0]
        != canonical_sha256(
            {
                "value": decimal_string(row[1]),
                "source_event_at": utc_string(row[2]),
                "quality": row[3],
                "metadata": row[4],
                "mapping_version": row[5],
            }
        )
    ):
        raise store.Conflict("mixed original scalar payload mismatch")
    return observation


def resolve(
    market: Connection[Any],
    payload: store.Imported,
    frame: Frame,
    now: datetime,
) -> tuple[tuple[CommittedObservation, ...], tuple[CommittedGroupSnapshot, ...]]:
    policies, definitions, deps = mixed.contracts(payload, frame.policies)
    if (
        frame.as_of > now
        or frame.approval_hash != payload.graph.approval_hash()
        or normalized(frame.policies, frame.as_of) != frame.policies
        or frame.authority_hash != authority(market, payload, frame.policies)
    ):
        raise PermissionDenied("mixed frame authority or binding changed")
    if frame.reason == "unknown":
        if frame.scalars or frame.groups or frame.discontinuity:
            raise store.Conflict("unknown mixed frame contains references")
        return (), ()
    if frame.scalars.keys() != deps.keys() or len(frame.groups) != len(definitions):
        raise store.Conflict("mixed frame dependency mismatch")
    observations = []
    for sid, (unit, ttl) in sorted(deps.items()):
        ref = frame.scalars[sid]
        if sid != ref.series_id:
            raise store.Conflict("mixed scalar binding mismatch")
        observations.append(scalar_value(market, ref, unit, ttl, frame.as_of, now))
    snapshots = []
    for (key, definition), gframe in zip(sorted(definitions.items()), frame.groups, strict=True):
        if (
            gframe.run_id != frame.run_id
            or gframe.approval_hash != frame.approval_hash
            or gframe.policy != policies[key]
            or gframe.reason != "ready"
        ):
            raise store.Conflict("mixed group binding mismatch")
        snapshot = groups.resolve(
            market, definition, gframe, groups.bindings(market, definition), now
        )
        assert snapshot is not None
        snapshots.append(
            snapshot.model_copy(
                update={
                    "baseline_times": {
                        i: p.baseline.source_event_at for i, p in gframe.pairs.items()
                    }
                }
            )
        )
    return tuple(observations), tuple(snapshots)


def versions(frame: Frame) -> dict[str, tuple[int, datetime, str]]:
    result = {
        sid: (r.series_version, r.source_event_at, r.observation_id)
        for sid, r in frame.scalars.items()
    }
    for group in frame.groups:
        for pair in group.pairs.values():
            r = pair.current
            item = (r.series_version, r.source_event_at, r.observation_id)
            if r.series_id in result and result[r.series_id] != item:
                raise store.Conflict("inconsistent mixed source identity")
            result[r.series_id] = item
    return result


def step(
    market: Connection[Any],
    payload: store.Imported,
    state: RunState,
    frame: Frame,
    now: datetime,
) -> tuple[RunState, MixedSequenceResult]:
    observations, snapshots = resolve(market, payload, frame, now)
    if frame.discontinuity:
        state = state.model_copy(update={"memory": {}})
    digest = canonical_sha256(frame.model_dump(mode="json"))
    result = evaluate(
        payload.graph,
        state,
        CommittedMixedEvaluation(
            event_id=digest,
            evaluation_at=frame.as_of,
            observations=observations,
            snapshots=snapshots,
        ),
        groups={(g.group_id, g.version): g for g in payload.groups},
    )
    if (
        result.new_intents
        or result.refresh_requests
        or result.state.stopped
        or result.state.evaluation_seq != frame.ordinal
    ):
        raise store.Conflict("mixed condition side effect")
    return result.state, MixedSequenceResult(
        run_id=frame.run_id,
        request_id=frame.request_id,
        ordinal=frame.ordinal,
        as_of=frame.as_of,
        reason=frame.reason,
        frame_hash=digest,
        result_hash=canonical_sha256(result.model_dump(mode="json")),
        source_quality_ok=result.source_quality_ok,
        nodes={k: v.model_copy(update={"value": None}) for k, v in result.nodes.items()},
    )


def replay(
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    request_id: str,
    *,
    body: mixed.MixedPreviewInput | None = None,
) -> MixedSequenceResult:
    payload, fixture = store._run(mode, owner, run_id, digest)
    if body is not None and (fixture.stopped or fixture.evaluation_seq):
        raise store.Conflict("mixed sequence requires fresh active run")
    if mode.execute(
        "SELECT 1 FROM workflow.market_ingress_runs WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.committed_group_history WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.event_inbox WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.clock_schedules WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.market_captures WHERE run_id=%s LIMIT 1",
        (run_id,) * 5,
    ).fetchone():
        raise store.Conflict("mixed evaluation lane conflict")
    now = ingress.market_snapshot(market)
    rows = mode.execute(
        "SELECT ordinal,request_id,auth_version,as_of,frame,frame_hash,result_hash "
        "FROM workflow.committed_mixed_history WHERE run_id=%s ORDER BY ordinal",
        (run_id,),
    ).fetchall()
    state = RunState(run_id=run_id)
    previous = None
    last_ready = None
    found = None
    for ordinal, row in enumerate(rows, 1):
        frame = Frame.model_validate(row[4])
        if row[2] != auth_version:
            raise PermissionDenied("mixed sequence authority changed")
        if (
            (row[0], row[1], row[3]) != (ordinal, frame.request_id, frame.as_of)
            or frame.ordinal != ordinal
            or frame.run_id != run_id
            or frame.model_dump(mode="json") != row[4]
            or canonical_sha256(row[4]) != row[5]
            or (previous and frame.as_of <= previous.as_of)
        ):
            raise store.Conflict("mixed frame integrity")
        state, result = step(market, payload, state, frame, now)
        if result.result_hash != row[6]:
            raise store.Conflict("mixed result replay mismatch")
        if frame.request_id == request_id:
            found = result
        previous = frame
        if frame.reason == "ready":
            last_ready = frame
    if body is not None:
        mixed.contracts(payload, body)
    if found is not None:
        return found
    if body is None:
        raise KeyError("mixed request not found")
    if len(rows) >= MAX_FRAMES or (previous and now <= previous.as_of):
        raise store.Conflict("mixed capacity or non-increasing time")
    body = normalized(body, now)
    pin = authority(market, payload, body)
    captured = mixed.capture(market, payload, run_id, body, now)
    _, definitions, deps = mixed.contracts(payload, body)
    ready = len(captured.observations) == len(deps) and len(captured.snapshots) == len(definitions)
    refs = {}
    group_frames = []
    if ready:
        for ref in captured.evidence:
            if "pairs" in ref:
                group_frames.append(groups.Frame.model_validate(ref))
            else:
                refs[ref["series_id"]] = ScalarRef.model_validate(
                    {k: ref[k] for k in ScalarRef.model_fields}
                )
    frame = Frame(
        run_id=run_id,
        request_id=request_id,
        ordinal=len(rows) + 1,
        approval_hash=payload.graph.approval_hash(),
        as_of=now,
        policies=body,
        authority_hash=pin,
        scalars=refs,
        groups=tuple(group_frames),
        reason="ready" if ready else "unknown",
    )
    if last_ready and ready:
        old, new = versions(last_ready), versions(frame)
        if old.keys() != new.keys():
            raise store.Conflict("mixed source set changed")
        if old == new:
            raise store.Conflict("no new mixed observation")
        if any(new[k][0] < old[k][0] or new[k][1] < old[k][1] for k in old):
            raise store.Conflict("mixed source regressed")
        frame = frame.model_copy(
            update={
                "discontinuity": any(
                    new[k][0] - old[k][0] > 1 or (new[k] != old[k] and new[k][1] <= old[k][1])
                    for k in old
                )
            }
        )
    _, result = step(market, payload, state, frame, now)
    mode.execute(
        """INSERT INTO workflow.committed_mixed_history
           (run_id,ordinal,request_id,auth_version,as_of,frame,frame_hash,result_hash)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            run_id,
            frame.ordinal,
            request_id,
            auth_version,
            now,
            Jsonb(frame.model_dump(mode="json")),
            result.frame_hash,
            result.result_hash,
        ),
    )
    return result
