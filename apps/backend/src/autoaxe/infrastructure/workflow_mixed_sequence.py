"""Bounded mixed history: immutable original references, no persisted numeric state."""

from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from psycopg import Connection, Error
from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb
from pydantic import Field, ValidationError

from autoaxe.domain import workflow_mixed_checkpoint as checkpoint
from autoaxe.domain import workflow_mixed_clock as clock
from autoaxe.domain import workflow_path_audit as path_audit
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import GroupPolicy, Id, Model, Time
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.workflow_committed_actions import condition_graph, has_actions
from autoaxe.domain.workflow_committed_clock import boundary
from autoaxe.domain.workflow_core import (
    CommittedGroupSnapshot,
    CommittedMixedEvaluation,
    CommittedObservation,
    Graph,
    GroupCompareNode,
    GroupNode,
    Hash,
    NodeResult,
    RunState,
    Truth,
    committed_relative,
    evaluate,
)
from autoaxe.domain.workflow_refresh_scope import Trace, refresh_targets
from autoaxe.infrastructure import workflow_group_sequence as groups
from autoaxe.infrastructure import workflow_ingress_evaluation as scalar
from autoaxe.infrastructure import workflow_ingress_refresh as attribution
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
MAX_WITNESSES = 32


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


class WitnessHit(Model):
    path: Annotated[tuple[Id, ...], Field(min_length=1, max_length=32)]
    key: Hash
    kind: Literal["source", "composite"]
    input_refs: Annotated[tuple[str, ...], Field(min_length=1, max_length=8192)]


class WitnessSelection(Model):
    hits: Annotated[tuple[WitnessHit, ...], Field(max_length=300)] = ()
    targets: Annotated[tuple[Id, ...], Field(max_length=96)] = ()


class ClockTTLProof(Model):
    """Detached candidate pairs in the prior ready frame's pinned Group order."""

    schema_version: Literal[1]
    prior_ordinal: Annotated[int, Field(strict=True, ge=1, lt=MAX_FRAMES)]
    prior_frame_hash: Hash
    pairs: Annotated[
        tuple[Annotated[dict[Id, groups.PairRef], Field(min_length=1, max_length=100)], ...],
        Field(min_length=1, max_length=8),
    ]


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
    clock_ttl_proof: ClockTTLProof | None = Field(default=None, exclude_if=lambda v: v is None)
    refresh_generation: Hash | None = Field(default=None, exclude_if=lambda v: v is None)
    pending_refresh: Hash | None = Field(default=None, exclude_if=lambda v: v is None)
    witness_hash: Hash | None = Field(default=None, exclude_if=lambda v: v is None)
    witness_count: Annotated[int, Field(ge=1, le=MAX_WITNESSES)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    deferred_hits: Annotated[tuple[Hash, ...], Field(max_length=300)] = Field(
        default=(), exclude_if=lambda v: not v
    )
    deferred_targets: Annotated[tuple[Id, ...], Field(max_length=96)] = Field(
        default=(), exclude_if=lambda v: not v
    )
    witness_selection: WitnessSelection | None = Field(default=None, exclude_if=lambda v: v is None)
    collection_origins: (
        Annotated[tuple[attribution.CollectionOrigin, ...], Field(max_length=96)] | None
    ) = Field(default=None, exclude_if=lambda v: v is None)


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


def check_clock_ttl_shape(frame: Frame) -> None:
    if frame.clock_ttl_proof is not None and (
        frame.reason != "clock"
        or frame.scalars
        or frame.groups
        or frame.discontinuity
        or frame.invalidate is not None
        or frame.refresh_generation is not None
        or frame.pending_refresh is not None
        or frame.witness_hash is not None
        or frame.witness_count is not None
        or frame.deferred_hits
        or frame.deferred_targets
        or frame.witness_selection is not None
        or frame.collection_origins is not None
    ):
        raise store.Conflict("invalid mixed clock TTL proof shape")


def resolve(
    market: Connection[Any],
    payload: store.Imported,
    frame: Frame,
    now: datetime,
) -> tuple[tuple[CommittedObservation, ...], tuple[CommittedGroupSnapshot, ...]]:
    check_clock_ttl_shape(frame)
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


def continuity_gap(
    old: Frame,
    new: Frame,
    deps: dict[str, tuple[str, int]],
    *,
    include_group_ttl: bool = True,
) -> bool:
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
            or (
                include_group_ttl
                and not 0
                <= (new.as_of - pair.current.source_event_at).total_seconds()
                <= prior.policy.max_age_seconds
            )
            for i, pair in prior.pairs.items()
        ):
            return True
    return False


def classify_automatic_market_frame(
    old: Frame, new: Frame, deps: dict[str, tuple[str, int]]
) -> tuple[Frame, bool]:
    """Keep ordinary group TTL gaps source-local; retain admission barriers."""
    blocked = continuity_gap(old, new, deps)
    invalidate = blocked and continuity_gap(old, new, deps, include_group_ttl=False)
    return new.model_copy(update={"discontinuity": invalidate}), blocked


def quiet_mixed_group_replacement(
    previous: Frame,
    frame: Frame,
    deps: dict[str, tuple[str, int]],
    snapshots: Iterable[CommittedGroupSnapshot],
    graph: Graph,
    workflows: dict[tuple[str, int], Graph],
) -> bool:
    """Require complete, comparable Group inputs without running the evaluator."""
    if (
        previous.scalars != frame.scalars
        or continuity_gap(previous, frame, deps, include_group_ttl=False)
        or not groups.quiet_group_ttl_replacement(
            (
                (old.pairs, new.pairs, old.policy)
                for old, new in zip(previous.groups, frame.groups, strict=True)
            ),
            frame.as_of,
        )
    ):
        return False
    by_key = {(s.group_id, s.version): s for s in snapshots}
    for workflow in (graph, *workflows.values()):
        for node in workflow.nodes:
            if not isinstance(node, (GroupNode, GroupCompareNode)):
                continue
            cfg = node.config
            primary = by_key.get((cfg.group_id, cfg.group_version))
            if primary is None or cfg.metric == "GROUP_RETURN_SPEED":
                return False
            if isinstance(node, GroupCompareNode):
                benchmark = node.config.benchmark
                other = by_key.get((benchmark.group_id, benchmark.group_version))
                if other is None or committed_relative(primary, other, cfg.metric) is None:
                    return False
            elif primary.metrics.get(cfg.metric) is None:
                return False
    return True


def ordinary_clock_ttl_predecessor(frame: Frame) -> bool:
    return (
        frame.reason == "ready"
        and not frame.discontinuity
        and frame.refresh_generation is None
        and frame.pending_refresh is None
    )


def clock_ttl_candidate(
    payload: store.Imported, frame: Frame, previous: Frame | None
) -> Frame | None:
    check_clock_ttl_shape(frame)
    proof = frame.clock_ttl_proof
    if proof is None:
        return None
    if (
        previous is None
        or not ordinary_clock_ttl_predecessor(previous)
        or previous.ordinal != proof.prior_ordinal
        or previous.ordinal != frame.ordinal - 1
        or proof.prior_frame_hash != canonical_sha256(previous.model_dump(mode="json"))
        or previous.run_id != frame.run_id
        or previous.approval_hash != frame.approval_hash
        or frame.approval_hash != payload.graph.approval_hash()
        or previous.authority_hash != frame.authority_hash
        or previous.as_of >= frame.as_of
        or normalized(previous.policies, frame.as_of) != frame.policies
        or has_actions(payload.graph)
        or len(previous.groups) != len(proof.pairs)
    ):
        raise store.Conflict("mixed clock TTL proof binding")
    candidate = frame.model_copy(
        update={
            "reason": "ready",
            "scalars": previous.scalars,
            "groups": tuple(
                old.model_copy(
                    update={
                        "policy": old.policy.model_copy(update={"as_of": frame.as_of}),
                        "pairs": pairs,
                        "speed_prior": None,
                    }
                )
                for old, pairs in zip(previous.groups, proof.pairs, strict=True)
            ),
            "clock_ttl_proof": None,
        }
    )
    return candidate


def resolve_clock_ttl_proof(
    market: Connection[Any],
    payload: store.Imported,
    frame: Frame,
    previous: Frame | None,
    now: datetime,
) -> None:
    candidate = clock_ttl_candidate(payload, frame, previous)
    if candidate is None:
        return
    assert previous is not None
    workflows = mixed.workflows(payload)
    if not clock.supports_ttl_replacement_proof(payload.graph, workflows):
        raise store.Conflict("unsupported workflow for mixed clock TTL proof")
    # Historical authority and immutable originals at Clock as_of; never
    # seek today's head or add the candidate to the evaluation evidence pool.
    _, snapshots = resolve(market, payload, candidate, now)
    _, _, deps = mixed.contracts(payload, frame.policies)
    if not quiet_mixed_group_replacement(
        previous, candidate, deps, snapshots, payload.graph, workflows
    ):
        raise store.Conflict("mixed clock TTL proof original continuity mismatch")


def capture_frame(
    payload: store.Imported,
    run_id: str,
    request_id: str,
    ordinal: int,
    body: mixed.MixedPreviewInput,
    pin: str,
    captured: mixed.Capture | None,
    deps: dict[str, tuple[str, int]],
    definitions: dict[Any, Any],
    now: datetime,
) -> Frame:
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
    return Frame(
        run_id=run_id,
        request_id=request_id,
        ordinal=ordinal,
        approval_hash=payload.graph.approval_hash(),
        as_of=now,
        policies=body,
        authority_hash=pin,
        scalars=refs,
        groups=tuple(group_frames),
        reason="ready" if ready else "unknown",
    )


def original_vector(frame: Frame) -> tuple[Any, ...]:
    return (
        frame.reason,
        frame.scalars,
        tuple(
            (g.group_checksum, g.permissions, g.policy.checksum(), g.pairs) for g in frame.groups
        ),
    )


def witness_shape(frame: Frame, ordinal: int) -> Frame:
    if frame.clock_ttl_proof is not None:
        raise store.Conflict("mixed clock TTL proof cannot be a refresh witness")
    return frame.model_copy(
        update={
            "ordinal": ordinal,
            "request_id": "mixed-refresh-witness",
            "groups": tuple(g.model_copy(update={"speed_prior": None}) for g in frame.groups),
            "pending_refresh": None,
            "witness_hash": None,
            "witness_count": None,
            "refresh_generation": None,
            "discontinuity": False,
            "invalidate": None,
            "deferred_hits": (),
            "deferred_targets": (),
            "witness_selection": None,
            "collection_origins": None,
        }
    )


def read_witnesses(
    mode: Connection[Any],
    run_id: str,
    generation: refresh.Generation,
    parent: Frame,
) -> list[tuple[Frame, str]]:
    if (
        parent.run_id != run_id
        or parent.ordinal != generation.parent_ordinal
        or canonical_sha256(parent.model_dump(mode="json")) != generation.frame_hash
    ):
        raise store.Conflict("mixed refresh witness parent binding")
    rows = mode.execute(
        """SELECT ordinal,as_of,frame,frame_hash
           FROM workflow.committed_mixed_refresh_witnesses
           WHERE run_id=%s AND generation=%s ORDER BY ordinal""",
        (run_id, generation.generation),
    ).fetchall()
    result = []
    previous = parent
    for index, row in enumerate(rows, 1):
        frame = Frame.model_validate(row[2])
        if (
            row[0] != index
            or frame.reason not in {"ready", "unknown"}
            or frame != witness_shape(frame, index)
            or frame.run_id != run_id
            or frame.as_of != row[1]
            or frame.as_of <= previous.as_of
            or frame.approval_hash != parent.approval_hash
            or frame.authority_hash != parent.authority_hash
            or normalized(parent.policies, frame.as_of) != frame.policies
            or original_vector(previous) == original_vector(frame)
            or frame.model_dump(mode="json") != row[2]
            or canonical_sha256(row[2]) != row[3]
        ):
            raise store.Conflict("mixed refresh witness binding")
        result.append((frame, row[3]))
        previous = frame
    return result


def record_witness(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    generation: refresh.Generation,
    parent: Frame,
    captured: Frame,
) -> None:
    saved = read_witnesses(mode, parent.run_id, generation, parent)
    previous = saved[-1][0] if saved else parent
    if original_vector(previous) == original_vector(captured):
        return
    if captured.as_of <= previous.as_of:
        raise store.Conflict("mixed refresh witness time regression")
    # The 33rd distinct vector is a durable overflow fence. Never truncate
    # the first 32 and pretend the remaining stream is complete.
    if len(saved) > MAX_WITNESSES:
        return
    frame = witness_shape(captured, len(saved) + 1)
    if (
        frame.run_id != parent.run_id
        or frame.approval_hash != parent.approval_hash
        or frame.authority_hash != parent.authority_hash
        or normalized(parent.policies, frame.as_of) != frame.policies
    ):
        raise store.Conflict("mixed refresh witness capture binding")
    resolve(market, payload, frame, captured.as_of)
    raw = frame.model_dump(mode="json")
    mode.execute(
        """INSERT INTO workflow.committed_mixed_refresh_witnesses
           (run_id,generation,ordinal,as_of,frame,frame_hash)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (
            frame.run_id,
            generation.generation,
            frame.ordinal,
            frame.as_of,
            Jsonb(raw),
            canonical_sha256(raw),
        ),
    )


def with_speed(payload: store.Imported, frame: Frame, previous: Frame) -> Frame:
    previous_groups = {(g.group_checksum, g.policy.checksum()): g for g in previous.groups}
    definitions = {(g.group_id, g.version): g for g in payload.groups}
    clean = tuple(g.model_copy(update={"speed_prior": None}) for g in frame.groups)
    return frame.model_copy(
        update={
            "groups": tuple(
                groups.attach_speed(g, previous_groups.get((g.group_checksum, g.policy.checksum())))
                if groups.speed_required(payload, definition)
                else g
                for definition, g in zip(
                    (v for _, v in sorted(definitions.items())), clean, strict=True
                )
            )
        }
    )


def step(
    market: Connection[Any],
    payload: store.Imported,
    state: RunState,
    frame: Frame,
    now: datetime,
    *,
    evidence: checkpoint.Evidence | None = None,
    trace: Trace | None = None,
    previous: Frame | None = None,
) -> tuple[RunState, MixedSequenceResult]:
    check_clock_ttl_shape(frame)
    if (
        bool(frame.pending_refresh) != bool(frame.witness_hash)
        or (
            frame.pending_refresh
            and (
                frame.refresh_generation
                or frame.witness_count
                or frame.discontinuity
                or frame.reason != "ready"
            )
        )
        or (frame.witness_count and (not frame.refresh_generation or frame.reason != "ready"))
        or ((frame.deferred_hits or frame.deferred_targets) and not frame.witness_count)
        or (
            frame.witness_selection is not None
            and not (frame.pending_refresh or frame.witness_count)
        )
        or (
            frame.collection_origins is not None
            and not (frame.pending_refresh or frame.witness_count)
        )
    ):
        raise store.Conflict("invalid mixed witness replay frame")
    observations, snapshots = resolve(market, payload, frame, now) if evidence is None else evidence
    if frame.discontinuity:
        state = state.model_copy(update={"memory": {}, "children": {}})
    workflows = mixed.workflows(payload)
    graph = condition_graph(payload.graph)
    if frame.clock_ttl_proof is not None and (
        clock_ttl_candidate(payload, frame, previous) is None
        or previous is None
        or (state.evaluation_seq, state.evaluation_at) != (previous.ordinal, previous.as_of)
        or not clock.proven_latch_deadline(graph, state, frame.as_of, workflows)
    ):
        raise store.Conflict("mixed clock TTL proof requires a same-session latch deadline")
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


def hit_key(frame: Frame, epoch: int, hit: WitnessHit) -> str:
    domain = "mixed-refresh-hit-v1" if hit.kind == "source" else "mixed-composite-hit-v1"
    return canonical_sha256([domain, frame.run_id, epoch, hit.path, hit.input_refs])


def hit_result(nodes: dict[str, NodeResult], trace: Trace, path: tuple[str, ...]) -> NodeResult:
    try:
        return (nodes if len(path) == 1 else trace[path[:-1]].nodes)[path[-1]]
    except (KeyError, IndexError) as exc:
        raise store.Conflict("mixed witness hit path unavailable") from exc


def origin_selection(
    frame: Frame,
    epoch: int,
    selected: dict[tuple[str, ...], str],
    targets: set[str],
    nodes: dict[str, NodeResult],
    trace: Trace,
) -> WitnessSelection:
    if not selected or not targets:
        return WitnessSelection()
    hits = []
    for path, key in sorted(selected.items()):
        node = hit_result(nodes, trace, path)
        hit = WitnessHit(path=path, key=key, kind="source", input_refs=node.input_refs)
        if hit_key(frame, epoch, hit) != key:
            hit = hit.model_copy(update={"kind": "composite"})
        if hit_key(frame, epoch, hit) != key:
            raise store.Conflict("mixed witness selector key mismatch")
        hits.append(hit)
    return WitnessSelection(hits=tuple(hits), targets=tuple(sorted(targets)))


def collection_origins(
    market: Connection[Any],
    generation: refresh.Generation,
    previous: Frame,
    frame: Frame,
    followup_at: datetime,
) -> tuple[attribution.CollectionOrigin, ...]:
    """Only classify original scalar advances from a complete witnessed vector."""
    result = []
    for sid in sorted(set(generation.targets) & frame.scalars.keys()):
        ref = frame.scalars[sid]
        prior = previous.scalars.get(sid)
        if prior is None:
            raise store.Conflict("mixed collection origin prior missing")
        if ref == prior:
            continue
        if (
            ref.series_id != sid
            or ref.series_version != prior.series_version + 1
            or ref.observation_id == prior.observation_id
            or ref.source_event_at <= prior.source_event_at
        ):
            raise store.Conflict("mixed collection origin advance binding")
        origin = attribution.collection_origin(market, generation, ref.model_dump(), followup_at)
        if origin is not None:
            result.append(origin)
    return tuple(result)


def origin_excluded(frame: Frame, targets: frozenset[str]) -> frozenset[str]:
    origins = frame.collection_origins or ()
    if [o.series_id for o in origins] != sorted({o.series_id for o in origins}) or not {
        o.series_id for o in origins
    } <= targets & frame.scalars.keys():
        raise store.Conflict("mixed collection origin target binding")
    return targets - {o.series_id for o in origins if o.classification == "independent"}


def verify_origin(
    frame: Frame,
    previous: Frame,
    epoch: int,
    excluded: frozenset[str],
    *,
    nodes: dict[str, NodeResult] | None = None,
    trace: Trace | None = None,
) -> None:
    proof = frame.witness_selection
    if proof is None:  # Session 54 legacy frame
        return
    old, current = refresh.current_ids(previous), refresh.current_ids(frame)
    advanced = {sid for sid in current if current[sid] != old.get(sid) and sid not in excluded}
    refs = {current[sid] for sid in advanced}
    paths = [h.path for h in proof.hits]
    if (
        paths != sorted(set(paths))
        or len({h.key for h in proof.hits}) != len(proof.hits)
        or proof.targets != tuple(sorted(set(proof.targets)))
        or bool(proof.hits) != bool(proof.targets)
        or not set(proof.targets) <= current.keys() - advanced
    ):
        raise store.Conflict("mixed witness origin selection shape")
    for hit in proof.hits:
        if hit_key(frame, epoch, hit) != hit.key or not refs.intersection(hit.input_refs):
            raise store.Conflict("mixed witness origin key or advance binding")
        if nodes is not None:
            node = hit_result(nodes, trace or {}, hit.path)
            if (
                node.effective != Truth.TRUE
                or (hit.kind == "source" and node.raw != Truth.TRUE)
                or node.input_refs != hit.input_refs
            ):
                raise store.Conflict("mixed witness origin result binding")


def verify_replayed_selection(
    mode: Connection[Any],
    payload: store.Imported,
    prior: RunState,
    state: RunState,
    previous: Frame,
    frame: Frame,
    nodes: dict[str, NodeResult],
    trace: Trace,
    previous_nodes: dict[str, NodeResult],
    previous_trace: Trace,
) -> None:
    generation = frame.pending_refresh or frame.refresh_generation
    row = mode.execute(
        """SELECT parent_ordinal,epoch,targets FROM workflow.committed_mixed_refresh
           WHERE run_id=%s AND generation=%s""",
        (frame.run_id, generation),
    ).fetchone()
    if row is None or row[1] != state.reset_epoch:
        raise store.Conflict("mixed witness origin generation binding")
    excluded = origin_excluded(frame, frozenset(row[2]))
    verify_origin(frame, previous, row[1], excluded, nodes=nodes, trace=trace)
    proof = frame.witness_selection
    assert proof is not None
    selected, series, links = refresh.select(
        payload,
        prior,
        state,
        previous,
        frame,
        nodes,
        trace,
        previous_nodes=previous_nodes,
        previous_trace=previous_trace,
        excluded=excluded,
    )
    old, current = refresh.current_ids(previous), refresh.current_ids(frame)
    advanced = {sid for sid in current if current[sid] != old.get(sid) and sid not in excluded}
    if proof.targets != tuple(
        sorted(
            refresh_targets(
                series,
                links,
                {hit.path for hit in proof.hits},
                advanced,
            )
        )
    ):
        raise store.Conflict("mixed witness origin targets replay mismatch")
    if not previous_nodes:
        raise store.Conflict("mixed witness previous projection unavailable")
    if selected:
        seen = {
            r[0]
            for r in mode.execute(
                """SELECT h.trigger_key FROM workflow.committed_mixed_refresh_hits h
               JOIN workflow.committed_mixed_refresh g
                 ON (g.run_id,g.generation)=(h.run_id,h.generation)
               WHERE h.run_id=%s AND g.parent_ordinal<=%s AND h.trigger_key=ANY(%s)""",
                (frame.run_id, row[0], list(selected.values())),
            ).fetchall()
        }
        for (raw,) in mode.execute(
            """SELECT frame FROM workflow.committed_mixed_history
               WHERE run_id=%s AND ordinal>%s AND ordinal<%s ORDER BY ordinal""",
            (frame.run_id, row[0], frame.ordinal),
        ).fetchall():
            earlier = Frame.model_validate(raw)
            if earlier.witness_selection is None:
                raise store.Conflict("mixed witness prior origin missing")
            seen.update(h.key for h in earlier.witness_selection.hits)
        selected = {p: k for p, k in selected.items() if k not in seen}
    targets = refresh_targets(series, links, set(selected), advanced) if selected else set()
    if origin_selection(frame, row[1], selected, targets, nodes, trace) != proof:
        raise store.Conflict("mixed witness origin selector replay mismatch")


def chain_start(previous_hash: str | None) -> str:
    return canonical_sha256(["committed-mixed-segment-v1", previous_hash])


def checked_frame(row: tuple[Any, ...], run_id: str, auth_version: int) -> Frame:
    frame = Frame.model_validate(row[4])
    check_clock_ttl_shape(frame)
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


def verify_witness_merge(
    mode: Connection[Any], frame: Frame, *, market: Connection[Any] | None = None
) -> None:
    if not (frame.pending_refresh or frame.witness_count):
        return
    check_clock_ttl_shape(frame)
    generation_id = frame.pending_refresh or frame.refresh_generation
    row = mode.execute(
        """SELECT g.parent_ordinal,g.frame_hash,g.epoch,g.targets,g.created_at,g.deadline_at,
                  h.frame,h.frame_hash,o.ordinal,o.status,g.trigger_keys
           FROM workflow.committed_mixed_refresh g
           JOIN workflow.committed_mixed_history h
             ON (h.run_id,h.ordinal)=(g.run_id,g.parent_ordinal)
           JOIN workflow.committed_mixed_refresh_outcomes o
             ON (o.run_id,o.generation)=(g.run_id,g.generation)
           WHERE g.run_id=%s AND g.generation=%s""",
        (frame.run_id, generation_id),
    ).fetchone()
    if (
        row is None
        or row[9] != "applied"
        or row[1] != row[7]
        or row[1] != canonical_sha256(row[6])
        or generation_id
        != canonical_sha256(["mixed-refresh-v1", frame.run_id, row[2], row[1], row[10], row[3]])
    ):
        raise store.Conflict("mixed witness outcome binding")
    gen = refresh.Generation(
        generation=generation_id,
        parent_ordinal=row[0],
        frame_hash=row[1],
        epoch=row[2],
        targets=tuple(row[3]),
        created_at=row[4],
        deadline_at=row[5],
    )
    parent = Frame.model_validate(row[6])
    if (
        parent.run_id != frame.run_id
        or parent.ordinal != gen.parent_ordinal
        or parent.clock_ttl_proof is not None
    ):
        raise store.Conflict("mixed witness parent binding")
    saved = read_witnesses(mode, frame.run_id, gen, parent)
    if (
        not 1 <= len(saved) <= MAX_WITNESSES
        or row[8] != parent.ordinal + len(saved) + 1
        or not parent.ordinal < frame.ordinal <= row[8]
    ):
        raise store.Conflict("mixed witness merge span")
    if mode.execute(
        """SELECT 1 FROM workflow.committed_mixed_refresh
           WHERE run_id=%s AND parent_ordinal>%s AND parent_ordinal<%s LIMIT 1""",
        (frame.run_id, parent.ordinal, row[8]),
    ).fetchone():
        raise store.Conflict("mixed witness crossed refresh generation")
    span = mode.execute(
        """SELECT ordinal,frame,frame_hash FROM workflow.committed_mixed_history
           WHERE run_id=%s AND ordinal>%s AND ordinal<=%s ORDER BY ordinal""",
        (frame.run_id, parent.ordinal, row[8]),
    ).fetchall()
    if len(span) != len(saved) + 1:
        raise store.Conflict("mixed witness merge gap")
    previous = parent
    origin_keys: set[str] = set()
    origin_targets: set[str] = set()
    proven: bool | None = None
    attributed: bool | None = None
    followup_at = Frame.model_validate(span[-1][1]).as_of
    for index, (ordinal, raw, digest) in enumerate(span, 1):
        part = Frame.model_validate(raw)
        if (
            ordinal != parent.ordinal + index
            or part.ordinal != ordinal
            or part.as_of <= previous.as_of
            or part.run_id != frame.run_id
            or part.approval_hash != parent.approval_hash
            or part.authority_hash != parent.authority_hash
            or part.reason != "ready"
            or part.discontinuity
            or part.invalidate
            or part.clock_ttl_proof is not None
            or canonical_sha256(raw) != digest
            or (part.ordinal == frame.ordinal and part != frame)
        ):
            raise store.Conflict("mixed witness merge frame binding")
        if index <= len(saved):
            witness, witness_hash = saved[index - 1]
            if (
                part.pending_refresh != generation_id
                or part.witness_hash != witness_hash
                or part.request_id != "mixed-witness-" + witness_hash
                or witness_shape(part, index) != witness
                or part.refresh_generation
                or part.witness_count
                or part.deferred_hits
                or part.deferred_targets
            ):
                raise store.Conflict("mixed witness original binding")
        elif (
            part.refresh_generation != generation_id
            or part.pending_refresh
            or part.witness_hash
            or part.witness_count != len(saved)
        ):
            raise store.Conflict("mixed witness followup binding")
        marked = part.witness_selection is not None
        if proven is not None and marked != proven:
            raise store.Conflict("mixed witness partial origin evidence")
        proven = marked
        has_attribution = part.collection_origins is not None
        if attributed is not None and attributed != has_attribution:
            raise store.Conflict("mixed collection origin partial evidence")
        attributed = has_attribution
        if has_attribution and (
            not marked
            or market is None
            or collection_origins(market, gen, previous, part, followup_at)
            != part.collection_origins
        ):
            raise store.Conflict("mixed collection origin proof binding")
        if part.witness_selection is not None:
            verify_origin(part, previous, gen.epoch, origin_excluded(part, frozenset(gen.targets)))
            part_keys = {h.key for h in part.witness_selection.hits}
            if origin_keys.intersection(part_keys):
                raise store.Conflict("mixed witness duplicate origin hit")
            origin_keys.update(part_keys)
            origin_targets.update(part.witness_selection.targets)
        previous = part
    tail = previous
    keys, targets = list(tail.deferred_hits), list(tail.deferred_targets)
    if keys != sorted(set(keys)) or targets != sorted(set(targets)) or bool(keys) != bool(targets):
        raise store.Conflict("mixed witness deferred selection")
    if proven and (keys != sorted(origin_keys) or targets != sorted(origin_targets)):
        raise store.Conflict("mixed witness origin union binding")
    next_row = mode.execute(
        """SELECT generation,frame_hash,epoch,trigger_keys,targets
           FROM workflow.committed_mixed_refresh WHERE run_id=%s AND parent_ordinal=%s""",
        (frame.run_id, tail.ordinal),
    ).fetchone()
    if keys:
        digest = canonical_sha256(tail.model_dump(mode="json"))
        expected = canonical_sha256(
            ["mixed-refresh-v1", frame.run_id, gen.epoch, digest, keys, targets]
        )
        if next_row != (expected, digest, gen.epoch, keys, targets):
            raise store.Conflict("mixed witness next generation binding")
        indexed = mode.execute(
            """SELECT trigger_key FROM workflow.committed_mixed_refresh_hits
               WHERE run_id=%s AND generation=%s ORDER BY trigger_key""",
            (frame.run_id, expected),
        ).fetchall()
        if [r[0] for r in indexed] != keys:
            raise store.Conflict("mixed witness hit index binding")
    elif next_row is not None:
        raise store.Conflict("unexpected mixed witness next generation")


def history_rows(
    mode: Connection[Any],
    run_id: str,
    start: int,
    end: int,
    *,
    market: Connection[Any] | None = None,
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
    verified: set[str] = set()
    for row in rows:
        if row[4].get("collection_origins") is not None and not (
            row[4].get("pending_refresh") or row[4].get("witness_count")
        ):
            raise store.Conflict("mixed collection origin outside witness replay")
        if row[4].get("refresh_generation") != row[7] or (
            row[7] is not None
            and (
                row[9] is None
                or row[9] >= row[0]
                or (row[8], row[4]["reason"]) not in {("applied", "ready"), ("rejected", "unknown")}
            )
        ):
            raise store.Conflict("mixed refresh outcome binding")
        if row[4].get("pending_refresh") or row[4].get("witness_count"):
            generation = row[4].get("pending_refresh") or row[4].get("refresh_generation")
            if generation not in verified:
                verify_witness_merge(mode, Frame.model_validate(row[4]), market=market)
                verified.add(generation)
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
    rows = history_rows(mode, anchor.run_id, anchor.previous_ordinal, anchor.ordinal, market=market)
    prior_time = None
    preceding: Frame | None = None
    proof_priors: set[int] = set()
    for row in rows:
        frame = checked_frame(row, anchor.run_id, auth_version)
        if prior_time is not None and frame.as_of <= prior_time:
            raise store.Conflict("mixed checkpoint time regression")
        prior_time = frame.as_of
        if frame.clock_ttl_proof is not None:
            if preceding is None and previous is not None:
                prior_row = history_rows(
                    mode,
                    anchor.run_id,
                    anchor.previous_ordinal - 1,
                    anchor.previous_ordinal,
                    market=market,
                )[0]
                if prior_row[5:7] != (previous[0].frame_hash, previous[0].result_hash):
                    raise store.Conflict("mixed clock TTL proof previous checkpoint binding")
                preceding = checked_frame(prior_row, anchor.run_id, auth_version)
            resolve_clock_ttl_proof(market, payload, frame, preceding, now)
            proof_priors.add(frame.clock_ttl_proof.prior_ordinal)
        if frame.reason == "ready":
            last_ready, last_hash = frame.ordinal, row[5]
        chain = groups.chain_next(chain, row[0], row[5], row[6])
        preceding = frame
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
    for ordinal in sorted(
        ordinals | proof_priors | {anchor.ordinal} | ({last_ready} if last_ready else set())
    ):
        row = history_rows(mode, anchor.run_id, ordinal - 1, ordinal, market=market)[0]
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


def recover_anchor_projection(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    anchor: Anchor,
    expected: RunState,
    auth_version: int,
    now: datetime,
) -> tuple[dict[str, NodeResult], Trace]:
    """Rebuild the preceding projection/trace from one bounded segment.

    Checkpoints intentionally contain no stored invocation results. An audit
    of the first new witness frame after a checkpoint must not silently skip
    the previous composite condition transition or trust a cached projection.
    """
    state = RunState(run_id=anchor.run_id)
    previous = read_anchor(mode, anchor.run_id, anchor.ordinal - 1)
    if (anchor.previous_ordinal, anchor.previous_hash) != (
        (previous[0].ordinal, previous[1]) if previous else (0, None)
    ):
        raise store.Conflict("mixed witness projection anchor binding")
    preceding: Frame | None = None
    if previous:
        state, _, preceding, _ = restore_anchor(
            mode, market, payload, previous[0], auth_version, now
        )
    nodes: dict[str, NodeResult] = {}
    trace: Trace = {}
    for row in history_rows(
        mode, anchor.run_id, anchor.previous_ordinal, anchor.ordinal, market=market
    ):
        frame = checked_frame(row, anchor.run_id, auth_version)
        trace = {}
        resolve_clock_ttl_proof(market, payload, frame, preceding, now)
        state, result = step(market, payload, state, frame, now, trace=trace, previous=preceding)
        if result.result_hash != row[6]:
            raise store.Conflict("mixed witness projection replay mismatch")
        nodes = result.nodes
        preceding = frame
    if state != expected or not nodes:
        raise store.Conflict("mixed witness projection checkpoint mismatch")
    return nodes, trace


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


def plan_witness_merge(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    generation: refresh.Generation,
    state: RunState,
    parent: Frame,
    current: Frame,
    saved: list[tuple[Frame, str]],
    deps: dict[str, tuple[str, int]],
    previous_nodes: dict[str, NodeResult],
    previous_trace: Trace,
) -> tuple[list[tuple[Frame, MixedSequenceResult, RunState, checkpoint.Evidence]], Trace] | None:
    """Replay only witnessed complete snapshots, not inferred historical heads."""
    if (
        not saved
        or len(saved) > MAX_WITNESSES
        or current.reason != "ready"
        or state.reset_epoch != generation.epoch
        or parent.ordinal != generation.parent_ordinal
        or parent.reason != "ready"
        or state.evaluation_seq != parent.ordinal
        or parent.ordinal + len(saved) + 1 > MAX_FRAMES
    ):
        return None
    graph, workflows = condition_graph(payload.graph), mixed.workflows(payload)
    previous = parent
    entries = []
    hits: set[str] = set()
    targets: set[str] = set()
    trace: Trace = {}
    # The final fresh snapshot may contain a further contiguous advance. It
    # is evaluated exactly once, even when its vector matches the last witness.
    for index, (witness, digest) in enumerate([*saved, (current, "")], 1):
        final = index == len(saved) + 1
        if (
            witness.reason != "ready"
            or witness.as_of <= previous.as_of
            or continuity_gap(previous, witness, deps)
            or clock.needed(graph, state, witness.as_of, invalidate=False, workflows=workflows)
            or not boundary(graph, state, witness.as_of)[1]
        ):
            return None
        frame = witness.model_copy(
            update={
                "ordinal": parent.ordinal + index,
                "request_id": current.request_id if final else "mixed-witness-" + digest,
                "pending_refresh": None if final else generation.generation,
                "witness_hash": None if final else digest,
                "refresh_generation": generation.generation if final else None,
                "witness_count": len(saved) if final else None,
            }
        )
        frame = with_speed(payload, frame, previous)
        frame = frame.model_copy(
            update={
                "collection_origins": collection_origins(
                    market, generation, previous, frame, current.as_of
                ),
            }
        )
        excluded = origin_excluded(frame, frozenset(generation.targets))
        evidence = resolve(market, payload, frame, current.as_of)
        trace = {}
        next_state, result = step(
            market, payload, state, frame, current.as_of, evidence=evidence, trace=trace
        )
        if not result.source_quality_ok or next_state.reset_epoch != generation.epoch:
            return None
        selected, series, links = refresh.select(
            payload,
            state,
            next_state,
            previous,
            frame,
            result.nodes,
            trace,
            previous_nodes=previous_nodes,
            previous_trace=previous_trace,
            excluded=excluded,
        )
        chosen: set[str] = set()
        if selected:
            seen = {
                r[0]
                for r in mode.execute(
                    "SELECT trigger_key FROM workflow.committed_mixed_refresh_hits "
                    "WHERE run_id=%s AND trigger_key=ANY(%s)",
                    (frame.run_id, list(selected.values())),
                ).fetchall()
            }
            selected = {p: k for p, k in selected.items() if k not in hits | seen}
            old, new = refresh.current_ids(previous), refresh.current_ids(frame)
            advanced = {sid for sid in new if new[sid] != old.get(sid) and sid not in excluded}
            chosen = refresh_targets(series, links, set(selected), advanced) if selected else set()
            if chosen:
                hits.update(selected.values())
                targets.update(chosen)
        if len(hits) > 300 or len(targets) > 96:
            return None
        proof = origin_selection(frame, generation.epoch, selected, chosen, result.nodes, trace)
        frame = frame.model_copy(
            update={
                "witness_selection": proof,
                "deferred_hits": tuple(sorted(hits)) if final else (),
                "deferred_targets": tuple(sorted(targets)) if final else (),
            }
        )
        trace = {}
        next_state, marked = step(
            market, payload, state, frame, current.as_of, evidence=evidence, trace=trace
        )
        if marked.nodes != result.nodes or not marked.source_quality_ok:
            raise store.Conflict("mixed deferred witness result changed")
        verify_origin(
            frame,
            previous,
            generation.epoch,
            excluded,
            nodes=marked.nodes,
            trace=trace,
        )
        result = marked
        entries.append((frame, result, next_state, evidence))
        previous, state, previous_nodes, previous_trace = frame, next_state, result.nodes, trace
    return entries, trace


def persist_witness_merge(
    mode: Connection[Any],
    payload: store.Imported,
    generation: refresh.Generation,
    entries: list[tuple[Frame, MixedSequenceResult, RunState, checkpoint.Evidence]],
    auth_version: int,
    previous_ordinal: int,
    previous_hash: str | None,
    chain: str,
    pool: checkpoint.Pool,
) -> None:
    pool = dict(pool)
    for frame, result, state, evidence in entries:
        mode.execute(
            """INSERT INTO workflow.committed_mixed_history
               (run_id,ordinal,request_id,auth_version,as_of,frame,frame_hash,result_hash)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                frame.run_id,
                frame.ordinal,
                frame.request_id,
                auth_version,
                frame.as_of,
                Jsonb(frame.model_dump(mode="json")),
                result.frame_hash,
                result.result_hash,
            ),
        )
        pool[frame.ordinal] = evidence
        chain = groups.chain_next(chain, frame.ordinal, result.frame_hash, result.result_hash)
        if frame.ordinal - previous_ordinal == CHECKPOINT_INTERVAL:
            anchor = build_anchor(
                payload, state, pool, frame, result, previous_ordinal, previous_hash, chain, frame
            )
            insert_anchor(mode, anchor)
            previous_ordinal = anchor.ordinal
            previous_hash = canonical_sha256(anchor.model_dump(mode="json"))
            chain = chain_start(previous_hash)
            pool = {i: pool[i] for i in {link.ordinal for link in anchor.state.links}}
    tail = entries[-1][0]
    refresh.finish(
        mode, tail.run_id, generation, "applied", "one_followup_evaluation", tail.ordinal
    )
    refresh.queue_keys(
        mode,
        tail,
        generation.epoch,
        set(tail.deferred_hits),
        set(tail.deferred_targets),
        store.db_now(mode),
        payload.graph.risk.refresh_timeout_seconds,
    )


class WitnessDeadline(ValueError):
    """Rollback the batch if its generation expires during persistence."""


def check_interrupts(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    pin: str,
    captured: mixed.Capture | None,
    deps: dict[str, tuple[str, int]],
    policies: dict[tuple[str, int], GroupPolicy],
    now: datetime,
    *,
    initial_enrollment: bool = False,
    receipt_hash: str | None = None,
) -> tuple[bool, bool]:
    """Independent Stop evaluation, under the caller's mode run lock."""
    stops = actions.stop_results(payload, captured, now, defer_scalar_stateful=True)
    from autoaxe.infrastructure import workflow_scalar_interrupt

    journal_stops: dict[str, NodeResult] = {}
    # A proven stateless Stop wins even if a separate stateful lane has
    # unavailable or corrupt history. Never delay an already proven Stop.
    if not any(v.effective == Truth.TRUE for v in stops.values()):
        # Even a stateless level may have transiently achieved Stop
        # between two polls. Journal its nonterminal observations and
        # never let a detected coverage gap authorize a new action.
        journal_stops = workflow_scalar_interrupt.poll(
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
            include_stateless=True,
            initial_enrollment=initial_enrollment,
            receipt_hash=receipt_hash,
        )
        stops.update(journal_stops)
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
                mode, run_id, journal_stops, now
            ),
            receipt_hash=receipt_hash,
        )
        store.stop_run(mode, owner, run_id, digest, reason="interrupt")
        return False, True
    return all(v.effective == Truth.FALSE for v in stops.values()), False


def audit_multi_group_recovery(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
) -> tuple[int, int]:
    """Read-only historic receipt/outbox preflight; caller holds run row lock."""
    from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
    from autoaxe.infrastructure import workflow_scalar_interrupt

    now = ingress.market_snapshot(market)
    enrolled = workflow_scalar_interrupt.read_enrollment_seed(
        mode, payload, run_id, auth_version, now
    )
    if enrolled is None:
        raise store.Conflict("interrupt recovery requires immutable enrollment")
    proof, seed = enrolled
    body = normalized(seed.policies, now)
    if authority(market, payload, body) != proof.authority_hash:
        raise PermissionDenied("interrupt recovery authority changed")
    _, _, deps = mixed.contracts(payload, body)
    return receipts.audit_multi_group_recovery(mode, market, proof, seed, deps, now)


def enrolled_interrupt_snapshot(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    now: datetime,
    *,
    capture_only: bool = False,
    consume_receipts_only: bool = False,
    market_event_only: bool = False,
    publisher_event_only: bool = False,
    market_vector_only: bool = False,
    group_event_only: bool = False,
    mixed_event_only: bool = False,
    multi_group_event_only: bool = False,
) -> tuple[bool, bool, mixed.Capture | None, str] | None:
    """Evaluate Stop using its immutable enrollment, not ordinary replay state."""
    from autoaxe.infrastructure import workflow_interrupt_receipts as receipts
    from autoaxe.infrastructure import workflow_scalar_interrupt

    saved = workflow_scalar_interrupt.read_enrollment_seed(mode, payload, run_id, auth_version, now)
    if saved is None:
        return None  # Existing legacy lane retains its original contract.
    proof, seed = saved
    body = normalized(seed.policies, now)
    pin = authority(market, payload, body)
    if pin != proof.authority_hash:
        raise PermissionDenied("interrupt enrollment authority changed")
    policies, _, deps = mixed.contracts(payload, body)
    next_origin = None
    next_vector = None
    next_group = None
    next_mixed = None
    next_multi = None
    if (
        market_event_only
        or publisher_event_only
        or market_vector_only
        or group_event_only
        or mixed_event_only
        or multi_group_event_only
    ):
        if not capture_only:
            raise ValueError("committed event capture is receipt-only")
        if multi_group_event_only:
            next_multi = receipts.next_multi_group_event(mode, market, proof, seed, deps)
        elif mixed_event_only:
            next_mixed = receipts.next_mixed_event(mode, market, proof, seed, deps)
        elif group_event_only:
            if deps or len(seed.groups) != 1:
                raise store.Conflict("interrupt group event requires no scalar dependencies")
            next_group = receipts.next_group_event(mode, market, proof, seed)
        elif market_vector_only:
            next_vector = receipts.next_market_vector(mode, market, proof, seed, deps)
        else:
            next_origin = receipts.next_market_event(mode, market, proof, seed, deps)
        if (
            next_origin is None
            and next_vector is None
            and next_group is None
            and next_mixed is None
            and next_multi is None
        ):
            return False, False, None, pin
    latest_receipt = None
    latest_clear = False
    if not capture_only:
        # Replay only actually captured earlier vectors, in receipt order.
        # Never evaluate the current snapshot after a terminal prefix.
        for receipt in receipts.pending(mode, proof, now):
            earlier = receipts.resolve(market, payload, seed, receipt, now)
            clear, stopped = check_interrupts(
                mode,
                market,
                payload,
                owner,
                run_id,
                digest,
                auth_version,
                pin,
                earlier,
                deps,
                policies,
                receipt.as_of,
                receipt_hash=receipts.digest(receipt),
            )
            receipts.acknowledge(mode, receipt, clear, stopped)
            if stopped:
                return False, True, earlier, pin
            latest_receipt, latest_clear = receipt, clear
    if consume_receipts_only:
        # A Publisher-anchored Run may process only the saved FIFO. Its
        # current Market head is not an admitted receipt and must never be
        # treated as additional, unpinned Stop clearance.
        return latest_clear, False, None, pin
    active = receipts.active_at(payload, body, now)
    captured = mixed.capture(market, payload, run_id, body, now) if active else None
    if capture_only:
        event_ref = None
        group_origin = None
        if next_origin is not None:
            sid, version, event_id = next_origin
            refs, _ = receipts.vector(captured)
            event_ref = refs.get(sid)
            if (
                event_ref is None
                or len(refs) != 1
                or (event_ref.series_version, event_ref.event_id) != (version, event_id)
            ):
                raise store.Conflict("interrupt market ingress event not currently ready")
            if publisher_event_only:
                from autoaxe.infrastructure import workflow_publisher_capture as publisher_capture

                _, _, prior_receipt, _ = receipts.bounds(mode, proof)
                publisher_capture.verify_next(
                    mode,
                    market,
                    run_id=run_id,
                    candidate=(sid, version, event_id),
                    envelope_hash=event_ref.envelope_hash,
                    previous=prior_receipt,
                )
        if next_vector is not None:
            event_ref = receipts.verify_market_vector(captured, next_vector[1], next_vector[0])
        if next_group is not None:
            group_origin = receipts.verify_group_capture(market, captured, next_group, now)
        if next_mixed is not None:
            event_ref, group_origin = receipts.verify_mixed_event(market, captured, next_mixed, now)
        if next_multi is not None:
            event_ref, group_origin = receipts.verify_multi_group_event(
                market, captured, next_multi, now
            )
        receipts.append(
            mode,
            proof,
            captured,
            now,
            event_origin=event_ref,
            group_event_origin=group_origin,
            mixed_event_witness=True if next_mixed is not None else None,
            multi_group_event_witness=True if next_multi is not None else None,
        )
        return False, False, captured, pin
    if latest_receipt is not None and latest_receipt.as_of == now:
        receipts.verify_same_time(latest_receipt, captured)
        return latest_clear, False, captured, pin
    receipts.verify_current_time(mode, proof, now, captured)
    clear, stopped = check_interrupts(
        mode,
        market,
        payload,
        owner,
        run_id,
        digest,
        auth_version,
        pin,
        captured,
        deps,
        policies,
        now,
    )
    return clear, stopped, captured, pin


class IndependentObservationRetained(Exception):
    """Ordinary work rolled back; the caller may commit the independent journal."""

    def __init__(self, error: Exception) -> None:
        super().__init__("ordinary mixed evaluation failed after independent observation")
        self.error = error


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
    initial_enrollment_scope: str | None = None,
    retain_interrupt_observation: bool = False,
    dispatch_context: Callable[[], AbstractContextManager[Connection[Any] | None]] | None = None,
    interrupt_only: bool = False,
    capture_interrupt: bool = False,
    capture_market_event: bool = False,
    capture_publisher_event: bool = False,
    capture_market_vector: bool = False,
    capture_group_event: bool = False,
    capture_mixed_event: bool = False,
    capture_multi_group_event: bool = False,
    include_condition_counts: bool = False,
) -> MixedSequenceResult | None:
    if (
        sum(
            (
                clock_only,
                automatic,
                interrupt_only,
                capture_interrupt,
                capture_market_event,
                capture_publisher_event,
                capture_market_vector,
                capture_group_event,
                capture_mixed_event,
                capture_multi_group_event,
            )
        )
        > 1
        or (
            (
                clock_only
                or automatic
                or interrupt_only
                or capture_interrupt
                or capture_market_event
                or capture_publisher_event
                or capture_market_vector
                or capture_group_event
                or capture_mixed_event
                or capture_multi_group_event
            )
            and body is not None
        )
        or (dispatch_writer is not None and dispatch_context is not None)
        or (
            (
                interrupt_only
                or capture_interrupt
                or capture_market_event
                or capture_publisher_event
                or capture_market_vector
                or capture_group_event
                or capture_mixed_event
                or capture_multi_group_event
            )
            and (dispatch_writer is not None or dispatch_context is not None)
        )
    ):
        raise ValueError("mixed worker derives policies from committed history")
    payload, fixture = store._run(mode, owner, run_id, digest)
    append = (
        body is not None
        or clock_only
        or automatic
        or interrupt_only
        or capture_interrupt
        or capture_market_event
        or capture_publisher_event
        or capture_market_vector
        or capture_group_event
        or capture_mixed_event
        or capture_multi_group_event
    )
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
    publisher_armed = False
    if managed is not None and action_mode and append:
        from autoaxe.infrastructure import workflow_publisher_capture as publisher_capture

        publisher_armed = publisher_capture.enforce_lane(
            mode,
            run_id,
            publisher_event_only=capture_publisher_event,
            interrupt_only=interrupt_only,
        )
    now = ingress.market_snapshot(market)
    if publisher_armed and (capture_publisher_event or interrupt_only):
        from autoaxe.infrastructure import workflow_publisher_recovery as publisher_recovery

        verified = publisher_recovery.audit(mode, market, run_id=run_id, now=now)
        if capture_publisher_event and verified.receipts >= publisher_recovery.MAX_AUDIT:
            raise store.Conflict("publisher recovery capacity prohibits new receipt")
    target = mode.execute(
        "SELECT ordinal FROM workflow.committed_mixed_history WHERE run_id=%s AND request_id=%s",
        (run_id, request_id),
    ).fetchone()
    independent = None
    if (
        interrupt_only
        or capture_interrupt
        or capture_market_event
        or capture_publisher_event
        or capture_market_vector
        or capture_group_event
        or capture_mixed_event
        or capture_multi_group_event
    ) and (not action_mode or target is not None):
        raise store.Conflict("independent interrupt requires enrolled action run")
    if (
        action_mode
        and (
            automatic
            or clock_only
            or interrupt_only
            or capture_interrupt
            or capture_market_event
            or capture_publisher_event
            or capture_market_vector
            or capture_group_event
            or capture_mixed_event
            or capture_multi_group_event
        )
        and target is None
    ):
        # Terminal safety precedes even ordinary history integrity and clock
        # admission. A nonterminal observation does not bypass either gate.
        independent = enrolled_interrupt_snapshot(
            mode,
            market,
            payload,
            owner,
            run_id,
            digest,
            auth_version,
            now,
            consume_receipts_only=publisher_armed and interrupt_only,
            capture_only=(
                capture_interrupt
                or capture_market_event
                or capture_publisher_event
                or capture_market_vector
                or capture_group_event
                or capture_mixed_event
                or capture_multi_group_event
            ),
            market_event_only=capture_market_event,
            publisher_event_only=capture_publisher_event,
            market_vector_only=capture_market_vector,
            group_event_only=capture_group_event,
            mixed_event_only=capture_mixed_event,
            multi_group_event_only=capture_multi_group_event,
        )
        if independent is not None and independent[1]:
            return None
    if (
        interrupt_only
        or capture_interrupt
        or capture_market_event
        or capture_publisher_event
        or capture_market_vector
        or capture_group_event
        or capture_mixed_event
        or capture_multi_group_event
    ):
        if independent is None:
            raise store.Conflict("independent interrupt requires enrollment proof")
        return None

    # Only the managed worker owns the outer transaction and can preserve a
    # successfully evaluated independent observation on an ordinary failure.
    # Direct replay callers retain their existing all-or-nothing contract.
    def ordinary(writer: Connection[Any] | None) -> MixedSequenceResult | None:
        return replay_ordinary(
            mode,
            market,
            owner,
            run_id,
            digest,
            auth_version,
            request_id,
            payload=payload,
            fixture=fixture,
            append=append,
            managed=managed,
            action_mode=action_mode,
            now=now,
            target=target,
            independent=independent,
            body=body,
            clock_only=clock_only,
            automatic=automatic,
            dispatch_writer=writer,
            poll_scope=poll_scope,
            refresh_series=refresh_series,
            initial_enrollment_scope=initial_enrollment_scope,
            include_condition_counts=include_condition_counts,
        )

    waiting: Exception | None = None

    def dispatch() -> MixedSequenceResult | None:
        nonlocal waiting
        # Open the optional writer only after the independent observation.
        # A control-flow wait still commits intentional admission writes;
        # a real error must escape the writer context and roll them back.
        with dispatch_context() if dispatch_context else nullcontext(dispatch_writer) as writer:
            try:
                return ordinary(writer)
            except (
                readiness.ClockPollPending,
                readiness.ClockRecoveryPending,
                refresh.Waiting,
            ) as exc:
                waiting = exc
        return None

    if independent is None or not retain_interrupt_observation:
        result = dispatch()
        if waiting is not None:
            raise waiting
        return result
    try:
        with mode.transaction():
            result = dispatch()
    except (store.Conflict, PermissionDenied, ValidationError, Error) as exc:
        if mode.info.transaction_status != TransactionStatus.INTRANS:
            # A lost connection or failed savepoint rollback is not a
            # retainable observation; never claim the outer commit is safe.
            raise
        raise IndependentObservationRetained(exc) from exc
    if waiting is not None:
        raise waiting
    return result


def history_size(mode: Connection[Any], run_id: str, auth_version: int) -> int:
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
    return int(maximum)


def replay_ordinary(
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    request_id: str,
    *,
    payload: store.Imported,
    fixture: RunState,
    append: bool,
    managed: tuple[Any, ...] | None,
    action_mode: bool,
    now: datetime,
    target: tuple[Any, ...] | None,
    independent: tuple[bool, bool, mixed.Capture | None, str] | None,
    body: mixed.MixedPreviewInput | None,
    clock_only: bool,
    automatic: bool,
    dispatch_writer: Connection[Any] | None,
    poll_scope: str | None,
    refresh_series: frozenset[str],
    initial_enrollment_scope: str | None,
    include_condition_counts: bool = False,
) -> MixedSequenceResult | None:
    maximum = history_size(mode, run_id, auth_version)
    if body is not None:
        mixed.contracts(payload, body)
    if target is None and not append:
        raise KeyError("mixed request not found")
    end = target[0] if target else maximum
    if initial_enrollment_scope is not None and (
        append
        or managed is not None
        or fixture.stopped
        or fixture.evaluation_seq
        or target is None
        or end != maximum
        or not has_actions(payload.graph)
    ):
        raise store.Conflict("invalid initial interrupt enrollment")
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
    rows = history_rows(mode, run_id, previous_ordinal, end, market=market)
    if base and rows and rows[0][4].get("witness_selection") is not None:
        previous_nodes, previous_trace = recover_anchor_projection(
            mode,
            market,
            payload,
            base[0],
            state,
            auth_version,
            now,
        )
    for row in rows:
        frame = checked_frame(row, run_id, auth_version)
        if previous and frame.as_of <= previous.as_of:
            raise store.Conflict("mixed frame time regression")
        if frame.pending_refresh or frame.witness_count:
            _, _, witness_deps = mixed.contracts(payload, frame.policies)
            if (
                previous is None
                or previous.reason != "ready"
                or continuity_gap(previous, frame, witness_deps)
                or with_speed(payload, frame, previous) != frame
                or not boundary(condition_graph(payload.graph), state, frame.as_of)[1]
                or clock.needed(
                    condition_graph(payload.graph),
                    state,
                    frame.as_of,
                    invalidate=False,
                    workflows=mixed.workflows(payload),
                )
            ):
                raise store.Conflict("mixed witness replay continuity")
        resolve_clock_ttl_proof(market, payload, frame, previous, now)
        evidence = resolve(market, payload, frame, now)
        prior_state, prior_trace = state, previous_trace
        previous_trace = {}
        state, result = step(
            market,
            payload,
            state,
            frame,
            now,
            evidence=evidence,
            trace=previous_trace,
            previous=previous,
        )
        if frame.witness_selection is not None:
            assert previous is not None
            verify_replayed_selection(
                mode,
                payload,
                prior_state,
                state,
                previous,
                frame,
                result.nodes,
                previous_trace,
                previous_nodes,
                prior_trace,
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
            if initial_enrollment_scope is not None:
                current_body = normalized(frame.policies, now)
                pin = authority(market, payload, current_body)
                if pin != frame.authority_hash:
                    raise PermissionDenied("initial interrupt authority changed")
                policies, _, deps = mixed.contracts(payload, current_body)
                active = boundary(condition_graph(payload.graph), state, now)[1] and all(
                    now - timedelta(days=1) <= p.policy.reference_at < now
                    for p in current_body.policies
                )
                captured = (
                    mixed.capture(market, payload, run_id, current_body, now) if active else None
                )
                # The independent journal and terminal audit refer to the
                # worker row. Neither becomes visible before this transaction
                # commits; a failed initial proof rolls registration back too.
                mode.execute(
                    "INSERT INTO workflow.committed_mixed_workers "
                    "(run_id,auth_version,policy_hash,refresh_scope,intent_enabled,"
                    "interrupt_baseline_required) "
                    "VALUES (%s,%s,%s,%s,true,true)",
                    (
                        run_id,
                        auth_version,
                        readiness.policy_hash(frame.policies),
                        initial_enrollment_scope,
                    ),
                )
                _, stopped = check_interrupts(
                    mode,
                    market,
                    payload,
                    owner,
                    run_id,
                    digest,
                    auth_version,
                    pin,
                    captured,
                    deps,
                    policies,
                    now,
                    initial_enrollment=True,
                )
                from autoaxe.infrastructure import workflow_scalar_interrupt

                workflow_scalar_interrupt.record_enrollment(
                    mode,
                    payload,
                    frame,
                    auth_version,
                    initial_enrollment_scope,
                    now,
                    stopped=stopped,
                )
            result = result.model_copy(
                update={
                    "paths": path_audit.build(
                        payload.graph,
                        mixed.workflows(payload),
                        result.nodes,
                        previous_trace,
                        state.reset_epoch,
                        include_condition_counts=(
                            include_condition_counts
                            and not append
                            and initial_enrollment_scope is None
                            and frame.reason == "ready"
                        ),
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
    if independent is not None:
        if independent[3] != pin:
            raise PermissionDenied("interrupt and mixed authority mismatch")
        captured = independent[2] if can_capture else None
    else:
        captured = mixed.capture(market, payload, run_id, body, now) if can_capture else None
    stop_clear = True
    if independent is not None:
        stop_clear = independent[0]
    elif action_mode and (automatic or clock_only):
        stop_clear, stopped = check_interrupts(
            mode,
            market,
            payload,
            owner,
            run_id,
            digest,
            auth_version,
            pin,
            captured,
            deps,
            policies,
            now,
        )
        if stopped:
            return None
    if automatic and clock.needed(graph, state, now, invalidate=False, workflows=workflows):
        raise readiness.ClockPollPending("mixed clock transition due")
    generation = refresh.pending(mode, run_id) if automatic else None
    refresh_status = None
    frame = capture_frame(
        payload, run_id, request_id, maximum + 1, body, pin, captured, deps, definitions, now
    )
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
                if not action_mode:
                    record_witness(mode, market, payload, generation, previous, frame)
                raise refresh.Waiting("mixed refresh waiting for committed collection")
    ready = frame.reason == "ready"
    waiting: refresh.Generation | None = None
    quiet_clock = (
        clock_only
        and managed
        and not action_mode
        and recent
        and previous is not None
        and previous.reason == "ready"
        and ready
        and boundary(graph, state, now)[1]
        and not clock.needed(graph, state, now, invalidate=False, workflows=workflows)
    )
    if quiet_clock and previous is not None:
        waiting = refresh.pending(mode, run_id)
        if (
            waiting is not None
            and waiting.parent_ordinal == previous.ordinal
            and waiting.epoch == state.reset_epoch
            and store.db_now(mode) < waiting.deadline_at
        ):
            witnessed = read_witnesses(mode, run_id, waiting, previous)
            prior = previous
            continuous = len(witnessed) <= MAX_WITNESSES
            for candidate, _ in [*witnessed, (frame, "")]:
                if (
                    not continuous
                    or candidate.reason != "ready"
                    or candidate.as_of < prior.as_of
                    or continuity_gap(prior, candidate, deps)
                ):
                    continuous = False
                    break
                resolve(market, payload, candidate, now)
                prior = candidate
            if continuous:
                record_witness(mode, market, payload, waiting, previous, frame)
                # A witness is not a market evaluation or a clock hit.
                # Preserve the barrier only while the bounded prefix is intact.
                if len(read_witnesses(mode, run_id, waiting, previous)) <= MAX_WITNESSES:
                    return None
    if (
        generation is not None
        and not action_mode
        and refresh_status == "ready"
        and previous is not None
    ):
        witnessed = read_witnesses(mode, run_id, generation, previous)
        if witnessed:
            planned = plan_witness_merge(
                mode,
                market,
                payload,
                generation,
                state,
                previous,
                frame,
                witnessed,
                deps,
                previous_nodes,
                previous_trace,
            )
            if planned is None:
                refresh_status = "witness_discontinuity"
            elif store.db_now(mode) >= generation.deadline_at:
                refresh_status = "deadline"
            else:
                entries, final_trace = planned
                try:
                    with mode.transaction():
                        persist_witness_merge(
                            mode,
                            payload,
                            generation,
                            entries,
                            auth_version,
                            previous_ordinal,
                            previous_hash,
                            chain,
                            pool,
                        )
                        if store.db_now(mode) >= generation.deadline_at:
                            raise WitnessDeadline("mixed refresh expired during replay")
                except WitnessDeadline:
                    refresh_status = "deadline"
                else:
                    _, result, final_state, _ = entries[-1]
                    return result.model_copy(
                        update={
                            "paths": path_audit.build(
                                payload.graph,
                                workflows,
                                result.nodes,
                                final_trace,
                                final_state.reset_epoch,
                            )
                        }
                    )
    if generation is not None and stop_clear and store.db_now(mode) >= generation.deadline_at:
        refresh_status = "deadline"
    if (
        generation is not None
        and stop_clear
        # A proven expiry stays terminal even when the input also has a gap.
        and refresh_status != "deadline"
        and ready
        and last_ready
        and continuity_gap(last_ready, frame, deps)
    ):
        refresh_status = "input_discontinuity"
    if generation is not None and refresh_status != "ready":
        ready = False
        frame = frame.model_copy(update={"reason": "unknown", "scalars": {}, "groups": ()})
    if generation is not None:
        frame = frame.model_copy(update={"refresh_generation": generation.generation})
    gap_blocks_admission = False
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
        if (
            invalidate
            and quiet_clock
            and not automatic
            and waiting is None
            and ready
            and captured is not None
            and last_ready is not None
            and previous == last_ready
            and quiet_mixed_group_replacement(
                last_ready, frame, deps, captured.snapshots, graph, workflows
            )
        ):
            # No history row, witness or intent is created. The next ordinary
            # evaluation owns this replacement and still gates admission.
            return None
        proof: ClockTTLProof | None = None
        if (
            invalidate
            and managed
            and recent
            and not action_mode
            and stop_clear
            and not has_actions(payload.graph)
            and ready
            and captured is not None
            and last_ready is not None
            and previous is not None
        ):
            candidate_pairs = tuple(g.pairs for g in frame.groups)
            if (
                previous == last_ready
                and ordinary_clock_ttl_predecessor(previous)
                and clock.proven_latch_deadline(graph, state, now, workflows)
                and quiet_mixed_group_replacement(
                    last_ready, frame, deps, captured.snapshots, graph, workflows
                )
                and refresh.pending(mode, run_id) is None
            ):
                proof = ClockTTLProof(
                    schema_version=1,
                    prior_ordinal=last_ready.ordinal,
                    prior_frame_hash=canonical_sha256(last_ready.model_dump(mode="json")),
                    pairs=candidate_pairs,
                )
                invalidate = False
            elif (
                previous.clock_ttl_proof is not None
                and previous.clock_ttl_proof.prior_ordinal == last_ready.ordinal
                and previous.clock_ttl_proof.pairs == candidate_pairs
                and not clock.needed(graph, state, now, invalidate=False, workflows=workflows)
                and quiet_mixed_group_replacement(
                    last_ready, frame, deps, captured.snapshots, graph, workflows
                )
                and refresh.pending(mode, run_id) is None
            ):
                # Only the same still-fresh candidate may wait for ordinary
                # evaluation after a saved proof; no second deadline is deferred.
                return None
        if not clock.needed(graph, state, now, invalidate=invalidate, workflows=workflows):
            return None
        frame = frame.model_copy(
            update={
                "reason": "clock",
                "scalars": {},
                "groups": (),
                "invalidate": True if invalidate else None,
                "clock_ttl_proof": proof,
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
        if automatic and generation is None:
            frame, gap_blocks_admission = classify_automatic_market_frame(last_ready, frame, deps)
        else:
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
    state, result = step(
        market, payload, state, frame, now, evidence=evidence, trace=trace, previous=previous
    )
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
    elif (
        automatic
        and not gap_blocks_admission
        and poll_scope is not None
        and previous is not None
        and result.source_quality_ok
    ):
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
