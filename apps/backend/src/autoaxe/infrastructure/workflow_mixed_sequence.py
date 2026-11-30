"""Bounded mixed history: immutable original references, no persisted numeric state."""

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field

from autoaxe.domain import workflow_mixed_checkpoint as checkpoint
from autoaxe.domain import workflow_mixed_clock as clock
from autoaxe.domain import workflow_path_audit as path_audit
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.workflow_committed_actions import condition_graph, has_actions
from autoaxe.domain.workflow_committed_clock import boundary
from autoaxe.domain.workflow_core import (
    CommittedGroupSnapshot,
    CommittedMixedEvaluation,
    CommittedObservation,
    Hash,
    NodeResult,
    RunState,
    Truth,
    evaluate,
)
from autoaxe.domain.workflow_refresh_scope import Trace
from autoaxe.infrastructure import workflow_group_sequence as groups
from autoaxe.infrastructure import workflow_ingress_evaluation as scalar
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_actions as actions
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_readiness as readiness
from autoaxe.infrastructure import workflow_mixed_refresh as refresh
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied

MAX_FRAMES = 65536
CHECKPOINT_INTERVAL = 32
MAX_CHECKPOINT_REFS = 128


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
    reason: Literal["ready", "unknown", "clock"]
    discontinuity: bool = False
    invalidate: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    refresh_generation: Hash | None = Field(default=None, exclude_if=lambda v: v is None)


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
    action_decisions: tuple[actions.ActionDecision, ...] = Field(
        default=(),
        exclude_if=lambda v: not v,
    )
    paths: tuple[path_audit.InvocationAudit, ...] = Field(default=(), exclude_if=lambda v: not v)


class Anchor(Model):
    run_id: Id
    ordinal: int
    previous_ordinal: int
    previous_hash: Hash | None
    segment_hash: Hash
    frame_hash: Hash
    result_hash: Hash
    last_ready_ordinal: int | None
    last_ready_hash: Hash | None
    state: checkpoint.ReferenceState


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
    if frame.reason in {"unknown", "clock"}:
        if (
            frame.scalars
            or frame.groups
            or frame.discontinuity
            or (frame.reason == "unknown" and frame.invalidate is not None)
            or (frame.reason == "clock" and frame.refresh_generation is not None)
        ):
            raise store.Conflict("non-market mixed frame contains invalid evidence")
        return (), ()
    if (
        frame.invalidate is not None
        or frame.scalars.keys() != deps.keys()
        or len(frame.groups) != len(definitions)
    ):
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


def continuity_gap(old: Frame, new: Frame, deps: dict[str, tuple[str, int]]) -> bool:
    before, after = versions(old), versions(new)
    if before.keys() != after.keys():
        raise store.Conflict("mixed source set changed")
    if any(after[k][0] < before[k][0] or after[k][1] < before[k][1] for k in before):
        raise store.Conflict("mixed source regressed")
    if any(
        after[k][0] - before[k][0] > 1 or (after[k] != before[k] and after[k][1] <= before[k][1])
        for k in before
    ):
        return True
    if any(
        not 0 <= (new.as_of - ref.source_event_at).total_seconds() <= deps[sid][1]
        for sid, ref in old.scalars.items()
    ):
        return True
    for prior, current in zip(old.groups, new.groups, strict=True):
        if prior.pairs.keys() != current.pairs.keys():
            raise store.Conflict("mixed group member set changed")
        if any(
            pair.baseline != current.pairs[i].baseline
            or not 0
            <= (new.as_of - pair.current.source_event_at).total_seconds()
            <= prior.policy.max_age_seconds
            for i, pair in prior.pairs.items()
        ):
            return True
    return False


def step(
    market: Connection[Any],
    payload: store.Imported,
    state: RunState,
    frame: Frame,
    now: datetime,
    *,
    evidence: checkpoint.Evidence | None = None,
    trace: Trace | None = None,
) -> tuple[RunState, MixedSequenceResult]:
    observations, snapshots = resolve(market, payload, frame, now) if evidence is None else evidence
    if frame.discontinuity:
        state = state.model_copy(update={"memory": {}, "children": {}})
    workflows = mixed.workflows(payload)
    graph = condition_graph(payload.graph)
    digest = canonical_sha256(frame.model_dump(mode="json"))
    if frame.reason == "clock":
        if observations or snapshots:
            raise store.Conflict("mixed clock cannot contain observations")
        result = clock.transition(
            graph,
            state,
            frame.as_of,
            invalidate=frame.invalidate is True,
            workflows=workflows,
        )
    else:
        result = evaluate(
            graph,
            state,
            CommittedMixedEvaluation(
                event_id=digest,
                evaluation_at=frame.as_of,
                observations=observations,
                snapshots=snapshots,
            ),
            groups={(g.group_id, g.version): g for g in payload.groups},
            workflows=workflows,
            invocation_trace=trace,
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


def chain_start(previous_hash: str | None) -> str:
    return canonical_sha256(["committed-mixed-segment-v1", previous_hash])


def checked_frame(row: tuple[Any, ...], run_id: str, auth_version: int) -> Frame:
    frame = Frame.model_validate(row[4])
    if row[2] != auth_version:
        raise PermissionDenied("mixed sequence authority changed")
    if (
        (row[0], row[1], row[3]) != (frame.ordinal, frame.request_id, frame.as_of)
        or frame.run_id != run_id
        or frame.model_dump(mode="json") != row[4]
        or canonical_sha256(row[4]) != row[5]
    ):
        raise store.Conflict("mixed frame integrity")
    return frame


def history_rows(
    mode: Connection[Any],
    run_id: str,
    start: int,
    end: int,
) -> list[tuple[Any, ...]]:
    if not 0 <= end - start <= CHECKPOINT_INTERVAL:
        raise store.Conflict("mixed replay segment capacity")
    rows = mode.execute(
        """SELECT h.ordinal,h.request_id,h.auth_version,h.as_of,h.frame,h.frame_hash,h.result_hash,
                  o.generation,o.status,g.parent_ordinal
           FROM workflow.committed_mixed_history h
           LEFT JOIN workflow.committed_mixed_refresh_outcomes o
             ON (o.run_id,o.ordinal)=(h.run_id,h.ordinal)
           LEFT JOIN workflow.committed_mixed_refresh g
             ON (g.run_id,g.generation)=(o.run_id,o.generation)
           WHERE h.run_id=%s AND h.ordinal>%s AND h.ordinal<=%s ORDER BY h.ordinal""",
        (run_id, start, end),
    ).fetchall()
    if len(rows) != end - start or any(r[0] != i for i, r in enumerate(rows, start + 1)):
        raise store.Conflict("mixed history gap")
    for row in rows:
        if row[4].get("refresh_generation") != row[7] or (
            row[7] is not None
            and (
                row[9] is None
                or row[9] >= row[0]
                or (row[8], row[4]["reason"]) not in {("applied", "ready"), ("rejected", "unknown")}
            )
        ):
            raise store.Conflict("mixed refresh outcome binding")
    return rows


def read_anchor(mode: Connection[Any], run_id: str, through: int) -> tuple[Anchor, str] | None:
    row = mode.execute(
        "SELECT ordinal,anchor,anchor_hash FROM workflow.committed_mixed_anchors "
        "WHERE run_id=%s AND ordinal<=%s ORDER BY ordinal DESC LIMIT 1",
        (run_id, through),
    ).fetchone()
    if row is None:
        return None
    anchor = Anchor.model_validate(row[1])
    if (
        (anchor.run_id, anchor.ordinal) != (run_id, row[0])
        or anchor.ordinal % CHECKPOINT_INTERVAL
        or anchor.ordinal - anchor.previous_ordinal != CHECKPOINT_INTERVAL
        or anchor.previous_ordinal < 0
        or anchor.model_dump(mode="json") != row[1]
        or canonical_sha256(row[1]) != row[2]
        or (anchor.last_ready_ordinal is None) != (anchor.last_ready_hash is None)
        or (
            anchor.last_ready_ordinal is not None
            and not 1 <= anchor.last_ready_ordinal <= anchor.ordinal
        )
    ):
        raise store.Conflict("mixed checkpoint integrity")
    return anchor, str(row[2])


def restore_anchor(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    anchor: Anchor,
    auth_version: int,
    now: datetime,
) -> tuple[RunState, checkpoint.Pool, Frame, Frame | None]:
    previous = read_anchor(mode, anchor.run_id, anchor.ordinal - 1)
    if (anchor.previous_ordinal, anchor.previous_hash) != (
        (previous[0].ordinal, previous[1]) if previous else (0, None)
    ):
        raise store.Conflict("mixed checkpoint previous binding")
    chain = chain_start(anchor.previous_hash)
    last_ready = previous[0].last_ready_ordinal if previous else None
    last_hash = previous[0].last_ready_hash if previous else None
    rows = history_rows(mode, anchor.run_id, anchor.previous_ordinal, anchor.ordinal)
    prior_time = None
    for row in rows:
        frame = checked_frame(row, anchor.run_id, auth_version)
        if prior_time is not None and frame.as_of <= prior_time:
            raise store.Conflict("mixed checkpoint time regression")
        prior_time = frame.as_of
        if frame.reason == "ready":
            last_ready, last_hash = frame.ordinal, row[5]
        chain = groups.chain_next(chain, row[0], row[5], row[6])
    if (
        chain != anchor.segment_hash
        or (rows[-1][5], rows[-1][6]) != (anchor.frame_hash, anchor.result_hash)
        or (last_ready, last_hash) != (anchor.last_ready_ordinal, anchor.last_ready_hash)
    ):
        raise store.Conflict("mixed checkpoint segment mismatch")
    frame = checked_frame(rows[-1], anchor.run_id, auth_version)
    ordinals = {link.ordinal for link in anchor.state.links}
    if len(ordinals) > MAX_CHECKPOINT_REFS or any(i > anchor.ordinal for i in ordinals):
        raise store.Conflict("mixed checkpoint reference capacity")
    pool: checkpoint.Pool = {}
    ready_frame = None
    for ordinal in sorted(ordinals | {anchor.ordinal} | ({last_ready} if last_ready else set())):
        row = history_rows(mode, anchor.run_id, ordinal - 1, ordinal)[0]
        origin = checked_frame(row, anchor.run_id, auth_version)
        if origin.as_of > frame.as_of or origin.authority_hash != frame.authority_hash:
            raise store.Conflict("mixed checkpoint evidence binding")
        evidence = resolve(market, payload, origin, now)
        if ordinal in ordinals:
            if origin.reason != "ready":
                raise store.Conflict("mixed checkpoint evidence unavailable")
            pool[ordinal] = evidence
        if ordinal == last_ready:
            if origin.reason != "ready" or row[5] != last_hash:
                raise store.Conflict("mixed checkpoint last ready mismatch")
            ready_frame = origin
    definitions = {(g.group_id, g.version): g for g in payload.groups}
    state = checkpoint.unpack(
        condition_graph(payload.graph), definitions, anchor.state, pool, mixed.workflows(payload)
    )
    if (state.run_id, state.evaluation_seq, state.evaluation_at) != (
        anchor.run_id,
        anchor.ordinal,
        frame.as_of,
    ):
        raise store.Conflict("mixed checkpoint state binding")
    return state, pool, frame, ready_frame


def build_anchor(
    payload: store.Imported,
    state: RunState,
    pool: checkpoint.Pool,
    frame: Frame,
    result: MixedSequenceResult,
    previous_ordinal: int,
    previous_hash: str | None,
    chain: str,
    last_ready: Frame | None,
) -> Anchor:
    definitions = {(g.group_id, g.version): g for g in payload.groups}
    workflows = mixed.workflows(payload)
    graph = condition_graph(payload.graph)
    packed = checkpoint.pack(graph, definitions, state, pool, workflows)
    refs = {link.ordinal for link in packed.links}
    if (
        len(refs) > MAX_CHECKPOINT_REFS
        or checkpoint.unpack(graph, definitions, packed, {i: pool[i] for i in refs}, workflows)
        != state
    ):
        raise store.Conflict("mixed checkpoint roundtrip")
    return Anchor(
        run_id=frame.run_id,
        ordinal=frame.ordinal,
        previous_ordinal=previous_ordinal,
        previous_hash=previous_hash,
        segment_hash=chain,
        frame_hash=result.frame_hash,
        result_hash=result.result_hash,
        state=packed,
        last_ready_ordinal=last_ready.ordinal if last_ready else None,
        last_ready_hash=canonical_sha256(last_ready.model_dump(mode="json"))
        if last_ready
        else None,
    )


def insert_anchor(mode: Connection[Any], anchor: Anchor) -> None:
    raw = anchor.model_dump(mode="json")
    mode.execute(
        "INSERT INTO workflow.committed_mixed_anchors(run_id,ordinal,anchor,anchor_hash) "
        "VALUES (%s,%s,%s,%s)",
        (anchor.run_id, anchor.ordinal, Jsonb(raw), canonical_sha256(raw)),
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
    clock_only: bool = False,
    automatic: bool = False,
    dispatch_writer: Connection[Any] | None = None,
    poll_scope: str | None = None,
    refresh_series: frozenset[str] = frozenset(),
    intent_enabled: bool = False,
) -> MixedSequenceResult | None:
    if (clock_only and automatic) or ((clock_only or automatic) and body is not None):
        raise ValueError("mixed worker derives policies from committed history")
    payload, fixture = store._run(mode, owner, run_id, digest)
    append = body is not None or clock_only or automatic
    if append and (fixture.stopped or fixture.evaluation_seq):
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
    managed = mode.execute(
        "SELECT auth_version,policy_hash,refresh_scope,intent_enabled "
        "FROM workflow.committed_mixed_workers "
        "WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if automatic and managed is None:
        raise store.Conflict("mixed worker not enrolled")
    if (
        automatic
        and managed is not None
        and (managed[2], managed[3]) != (poll_scope, intent_enabled)
    ):
        raise store.Conflict("mixed refresh scope differs from enrollment")
    action_mode = bool(managed and managed[3])
    if managed and action_mode != has_actions(payload.graph):
        raise store.Conflict("mixed action enrollment mismatch")
    if managed is not None and append:
        if managed[0] != auth_version:
            raise PermissionDenied("mixed worker authority changed")
        if body is not None:
            raise store.Conflict("managed mixed run requires worker evaluation")
    now = ingress.market_snapshot(market)
    totals = mode.execute(
        "SELECT count(*),COALESCE(max(ordinal),0),min(auth_version),max(auth_version) "
        "FROM workflow.committed_mixed_history WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    assert totals is not None
    count, maximum, first_auth, last_auth = totals
    if count != maximum or maximum > MAX_FRAMES:
        raise store.Conflict("mixed ledger ordinal gap")
    if count and (first_auth, last_auth) != (auth_version, auth_version):
        raise PermissionDenied("mixed sequence authority changed")
    target = mode.execute(
        "SELECT ordinal FROM workflow.committed_mixed_history WHERE run_id=%s AND request_id=%s",
        (run_id, request_id),
    ).fetchone()
    if body is not None:
        mixed.contracts(payload, body)
    if target is None and not append:
        raise KeyError("mixed request not found")
    end = target[0] if target else maximum
    # Refresh selection needs the actual previous evaluation, including child
    # invocation results. Replay the last bounded segment at a boundary.
    base = read_anchor(mode, run_id, end - 1 if target or (automatic and poll_scope) else end)
    previous_ordinal = base[0].ordinal if base else 0
    previous_hash = base[1] if base else None
    chain = chain_start(previous_hash)
    state = RunState(run_id=run_id)
    previous = None
    previous_nodes: dict[str, NodeResult] = {}
    previous_trace: Trace = {}
    last_ready = None
    pool: checkpoint.Pool = {}
    if base:
        state, pool, previous, last_ready = restore_anchor(
            mode,
            market,
            payload,
            base[0],
            auth_version,
            now,
        )
    rows = history_rows(mode, run_id, previous_ordinal, end)
    for row in rows:
        frame = checked_frame(row, run_id, auth_version)
        if previous and frame.as_of <= previous.as_of:
            raise store.Conflict("mixed frame time regression")
        evidence = resolve(market, payload, frame, now)
        previous_trace = {}
        state, result = step(
            market, payload, state, frame, now, evidence=evidence, trace=previous_trace
        )
        previous_nodes = result.nodes
        if result.result_hash != row[6]:
            raise store.Conflict("mixed result replay mismatch")
        chain = groups.chain_next(chain, frame.ordinal, result.frame_hash, result.result_hash)
        if frame.reason == "ready":
            pool[frame.ordinal] = evidence
        previous = frame
        if frame.reason == "ready":
            last_ready = frame
        if frame.ordinal - previous_ordinal == CHECKPOINT_INTERVAL:
            anchor = build_anchor(
                payload,
                state,
                pool,
                frame,
                result,
                previous_ordinal,
                previous_hash,
                chain,
                last_ready,
            )
            saved = read_anchor(mode, run_id, frame.ordinal)
            if saved and saved[0].ordinal == frame.ordinal:
                if saved[0] != anchor:
                    raise store.Conflict("mixed checkpoint audit mismatch")
            elif target is None:
                insert_anchor(mode, anchor)
            previous_ordinal = frame.ordinal
            previous_hash = canonical_sha256(anchor.model_dump(mode="json"))
            chain = chain_start(previous_hash)
            pool = {i: pool[i] for i in {link.ordinal for link in anchor.state.links}}
        if frame.request_id == request_id:
            result = result.model_copy(
                update={
                    "paths": path_audit.build(
                        payload.graph,
                        mixed.workflows(payload),
                        result.nodes,
                        previous_trace,
                        state.reset_epoch,
                    ),
                }
            )
            return (
                result.model_copy(
                    update={
                        "action_decisions": actions.decisions_at(
                            mode, market, payload, frame, result
                        ),
                    }
                )
                if action_mode
                else result
            )
    if clock_only or automatic:
        if previous is None:
            return None
        body = previous.policies
        if managed is not None and managed[1] != readiness.policy_hash(body):
            raise store.Conflict("mixed worker policy changed")
    assert body is not None
    recent = readiness.clock_recent(mode, run_id, store.db_now(mode)) if managed else False
    if automatic and not recent:
        raise readiness.ClockPollPending("mixed clock poll missing or stale")
    if previous and now <= previous.as_of:
        if clock_only and managed and not recent:
            raise readiness.ClockRecoveryPending("mixed clock recovery requires increasing time")
        if clock_only or automatic:
            return None
        raise store.Conflict("mixed non-increasing time")
    # Event evaluation cannot bypass a time-only boundary or expired latch/timer.
    workflows = mixed.workflows(payload)
    graph = condition_graph(payload.graph)
    if (
        automatic
        and not action_mode
        and clock.needed(
            graph,
            state,
            now,
            invalidate=False,
            workflows=workflows,
        )
    ):
        raise readiness.ClockPollPending("mixed clock transition due")
    body = normalized(body, now)
    pin = authority(market, payload, body)
    policies, definitions, deps = mixed.contracts(payload, body)
    can_capture = not (clock_only or automatic) or (
        boundary(graph, state, now)[1]
        and all(now - timedelta(days=1) <= p.policy.reference_at < now for p in body.policies)
    )
    captured = mixed.capture(market, payload, run_id, body, now) if can_capture else None
    stop_clear = True
    if action_mode and (automatic or clock_only):
        stops = actions.stop_results(payload, captured, now, defer_scalar_stateful=True)
        from autoaxe.infrastructure import workflow_scalar_interrupt

        stateful_stops: dict[str, NodeResult] = {}
        # A proven stateless Stop wins even if a separate stateful lane has
        # unavailable or corrupt history. Never delay an already proven Stop.
        if not any(v.effective == Truth.TRUE for v in stops.values()):
            stateful_stops = workflow_scalar_interrupt.poll(
                mode,
                market,
                payload,
                run_id,
                auth_version,
                pin,
                captured,
                deps,
                now,
                policies=policies,
            )
            stops.update(stateful_stops)
        if any(v.effective == Truth.TRUE for v in stops.values()):
            assert captured is not None
            actions.record_interrupt(
                mode,
                payload,
                run_id,
                now,
                pin,
                captured,
                stops,
                scalar_history=workflow_scalar_interrupt.terminal_links(
                    mode, run_id, stateful_stops, now
                ),
            )
            store.stop_run(mode, owner, run_id, digest, reason="interrupt")
            return None
        stop_clear = all(v.effective == Truth.FALSE for v in stops.values())
    if automatic and clock.needed(graph, state, now, invalidate=False, workflows=workflows):
        raise readiness.ClockPollPending("mixed clock transition due")
    generation = refresh.pending(mode, run_id) if automatic else None
    refresh_status = None
    if generation is not None:
        if generation.epoch != state.reset_epoch:
            refresh.finish(mode, run_id, generation, "canceled", "reset_epoch_changed", None)
            if action_mode:
                actions.cancel(mode, run_id, "reset_epoch_changed")
            generation = None
        elif not stop_clear:
            refresh_status = "stop_uncertain"
        elif (
            previous is None
            or previous.reason != "ready"
            or previous.ordinal != generation.parent_ordinal
        ):
            refresh_status = "clock_or_input_discontinuity"
        else:
            refresh_status = refresh.progress(
                market,
                dispatch_writer,
                generation,
                refresh_series,
                deps,
                now,
                store.db_now(mode),
            )
            if refresh_status == "waiting":
                raise refresh.Waiting("mixed refresh waiting for committed collection")
    ready = (
        captured is not None
        and len(captured.observations) == len(deps)
        and len(captured.snapshots) == len(definitions)
    )
    refs = {}
    group_frames = []
    if ready:
        assert captured is not None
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
        ordinal=maximum + 1,
        approval_hash=payload.graph.approval_hash(),
        as_of=now,
        policies=body,
        authority_hash=pin,
        scalars=refs,
        groups=tuple(group_frames),
        reason="ready" if ready else "unknown",
    )
    if generation is not None and store.db_now(mode) >= generation.deadline_at:
        refresh_status = "deadline"
    if generation is not None and ready and last_ready and continuity_gap(last_ready, frame, deps):
        refresh_status = "input_discontinuity"
    if generation is not None and refresh_status != "ready":
        ready = False
        frame = frame.model_copy(update={"reason": "unknown", "scalars": {}, "groups": ()})
    if generation is not None:
        frame = frame.model_copy(update={"refresh_generation": generation.generation})
    if clock_only:
        # Revalidate current quality and the entire original pair identity.
        # Never adopt new data or promote a previous condition on a clock.
        invalidate = (
            not ready
            or last_ready is None
            or frame.scalars != last_ready.scalars
            or tuple(g.pairs for g in frame.groups) != tuple(g.pairs for g in last_ready.groups)
        )
        if managed and recent and ready and last_ready is not None:
            # Keep continuity only for contiguous fresh inputs with unchanged
            # baselines. No new observation is admitted by this clock frame.
            invalidate = continuity_gap(last_ready, frame, deps)
        if managed and not recent:
            invalidate = True
        if not clock.needed(graph, state, now, invalidate=invalidate, workflows=workflows):
            return None
        frame = frame.model_copy(
            update={
                "reason": "clock",
                "scalars": {},
                "groups": (),
                "invalidate": True if invalidate else None,
            }
        )
    elif last_ready and ready:
        old, new = versions(last_ready), versions(frame)
        if old.keys() != new.keys():
            raise store.Conflict("mixed source set changed")
        if old == new:
            if automatic and generation is None:
                return None
            if not automatic:
                raise store.Conflict("no new mixed observation")
        if any(new[k][0] < old[k][0] or new[k][1] < old[k][1] for k in old):
            raise store.Conflict("mixed source regressed")
        frame = frame.model_copy(
            update={
                "discontinuity": any(
                    new[k][0] - old[k][0] > 1 or (new[k] != old[k] and new[k][1] <= old[k][1])
                    for k in old
                )
                or (automatic and continuity_gap(last_ready, frame, deps))
            }
        )
    if (
        automatic
        and generation is None
        and not ready
        and previous
        and (previous.reason == "unknown" or previous.invalidate is True)
    ):
        return None
    if (
        frame.reason == "ready"
        and not frame.discontinuity
        and previous
        and previous.reason == "ready"
    ):
        previous_groups = {(g.group_checksum, g.policy.checksum()): g for g in previous.groups}
        frame = frame.model_copy(
            update={
                "groups": tuple(
                    groups.attach_speed(
                        g, previous_groups.get((g.group_checksum, g.policy.checksum()))
                    )
                    if groups.speed_required(payload, definition)
                    else g
                    for definition, g in zip(
                        (v for _, v in sorted(definitions.items())), frame.groups, strict=True
                    )
                )
            }
        )
    if maximum >= MAX_FRAMES:
        raise store.Conflict("mixed sequence capacity")
    evidence = resolve(market, payload, frame, now)
    prior_state = state
    trace: Trace = {}
    state, result = step(market, payload, state, frame, now, evidence=evidence, trace=trace)
    if (
        generation is not None
        and frame.reason == "ready"
        and (not result.source_quality_ok or store.db_now(mode) >= generation.deadline_at)
    ):
        refresh_status = (
            "deadline" if store.db_now(mode) >= generation.deadline_at else "snapshot_incomplete"
        )
        frame = frame.model_copy(
            update={
                "reason": "unknown",
                "scalars": {},
                "groups": (),
                "discontinuity": False,
            }
        )
        evidence = resolve(market, payload, frame, now)
        trace = {}
        state, result = step(
            market, payload, prior_state, frame, now, evidence=evidence, trace=trace
        )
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
    if frame.ordinal - previous_ordinal == CHECKPOINT_INTERVAL:
        if frame.reason == "ready":
            pool[frame.ordinal] = evidence
        chain = groups.chain_next(chain, frame.ordinal, result.frame_hash, result.result_hash)
        insert_anchor(
            mode,
            build_anchor(
                payload,
                state,
                pool,
                frame,
                result,
                previous_ordinal,
                previous_hash,
                chain,
                frame if frame.reason == "ready" else last_ready,
            ),
        )
    if generation is not None:
        applied = refresh_status == "ready" and result.source_quality_ok
        refresh.finish(
            mode,
            run_id,
            generation,
            "applied" if applied else "rejected",
            "one_followup_evaluation"
            if applied
            else "snapshot_incomplete"
            if refresh_status == "ready"
            else str(refresh_status),
            frame.ordinal,
        )
        if action_mode:
            actions.complete(
                mode,
                market,
                payload,
                state,
                frame,
                result,
                generation,
                applied=applied,
                stop_clear=stop_clear,
                now=store.db_now(mode),
            )
        if applied and poll_scope is not None and previous is not None and stop_clear:
            queued = refresh.queue(
                mode,
                payload,
                prior_state,
                state,
                previous,
                frame,
                result.nodes,
                trace,
                result.frame_hash,
                store.db_now(mode),
                previous_nodes=previous_nodes,
                previous_trace=previous_trace,
                excluded=frozenset(generation.targets),
                action_mode=action_mode,
            )
            if action_mode:
                actions.observe(
                    mode,
                    payload,
                    state,
                    previous,
                    frame,
                    result,
                    queued,
                    excluded=frozenset(generation.targets),
                )
    elif clock_only and state.reset_epoch != prior_state.reset_epoch:
        canceled = refresh.pending(mode, run_id)
        if canceled is not None:
            refresh.finish(mode, run_id, canceled, "canceled", "reset_epoch_changed", None)
            if action_mode:
                actions.cancel(mode, run_id, "reset_epoch_changed")
    elif automatic and poll_scope is not None and previous is not None and result.source_quality_ok:
        queued = (
            refresh.queue(
                mode,
                payload,
                prior_state,
                state,
                previous,
                frame,
                result.nodes,
                trace,
                result.frame_hash,
                store.db_now(mode),
                previous_nodes=previous_nodes,
                previous_trace=previous_trace,
                action_mode=action_mode,
            )
            if stop_clear
            else None
        )
        if action_mode and stop_clear:
            actions.observe(mode, payload, state, previous, frame, result, queued)
    result = result.model_copy(
        update={
            "paths": path_audit.build(
                payload.graph, workflows, result.nodes, trace, state.reset_epoch
            ),
        }
    )
    return (
        result.model_copy(
            update={
                "action_decisions": actions.decisions_at(mode, market, payload, frame, result),
            }
        )
        if action_mode
        else result
    )
