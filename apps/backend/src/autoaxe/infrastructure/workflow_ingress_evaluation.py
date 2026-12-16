"""Consume committed ingress checkpoints with reference-only deterministic replay."""

from datetime import datetime
from typing import Annotated, Any, Literal

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import Field

from autoaxe.adapters.contracts import ObservationEvent
from autoaxe.domain import workflow_committed_clock as clock
from autoaxe.domain import workflow_path_audit as path_audit
from autoaxe.domain import workflow_reference_checkpoint as checkpoint
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.owner_access import is_configured_owner
from autoaxe.domain.stock_groups import Id, Model, Time, Version
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.workflow_calendar import Cycle, new_cycle
from autoaxe.domain.workflow_core import (
    CommittedObservation,
    CommittedSequenceEvaluation,
    EvaluationResult,
    Hash,
    NodeResult,
    RunState,
    Truth,
    evaluate,
)
from autoaxe.domain.workflow_refresh_scope import Trace
from autoaxe.infrastructure import workflow_ingress_readiness as readiness
from autoaxe.infrastructure import workflow_ingress_refresh as refresh
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_mixed_refresh as dispatch
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied

MAX_FRAMES = 32
MAX_CLOCK_FRAMES = 32
MAX_ADVANCE = 32
MAX_LEDGER_FRAMES = 65536
MAX_HISTORY_PAGE = 20
MAX_SEGMENT = MAX_FRAMES + MAX_CLOCK_FRAMES + 1
CHECKPOINT_INTERVAL = 32
MAX_CHECKPOINT_REFS = 128


class MergedDeadline(ValueError):
    """The pending generation expired during the atomic replay write."""


class FramePoint(Model):
    version: Annotated[int, Field(strict=True, ge=0)]
    observation_id: Id | None = None
    receipt_hash: Hash | None = None
    advanced_hashes: Annotated[tuple[Hash, ...], Field(max_length=MAX_ADVANCE)] = ()
    reason: Literal[
        "ready", "no_event", "coalesced_gap", "unknown", "no_longer_ready", "await_new_event"
    ]


class DeferredHitGroup(Model):
    ordinal: Annotated[int, Field(strict=True, ge=1, le=MAX_LEDGER_FRAMES)]
    frame_hash: Hash
    keys: Annotated[tuple[Hash, ...], Field(min_length=1, max_length=300)]
    targets: Annotated[tuple[Id, ...], Field(min_length=1, max_length=MAX_ADVANCE)]


class PreexistingReceipt(Model):
    series_id: Id
    version: Annotated[int, Field(strict=True, ge=1)]
    receipt_hash: Hash
    received_at: Time


class RefreshStart(Model):
    epoch: Annotated[int, Field(strict=True, ge=0)]
    keys: Annotated[tuple[Hash, ...], Field(min_length=1, max_length=300)]
    targets: Annotated[tuple[Id, ...], Field(min_length=1, max_length=MAX_ADVANCE)]
    preexisting: (
        Annotated[tuple[PreexistingReceipt, ...], Field(min_length=1, max_length=MAX_ADVANCE)]
        | None
    ) = Field(default=None, exclude_if=lambda v: v is None)


class Frame(Model):
    run_id: Id
    ordinal: int
    as_of: Time
    approval_hash: Hash
    points: dict[str, FramePoint]
    kind: Literal["clock"] | None = Field(default=None, exclude_if=lambda value: value is None)
    refresh_generation: Hash | None = Field(default=None, exclude_if=lambda v: v is None)
    refresh_rejected: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    # A separately accepted durable receipt, not an invented historical poll.
    receipt_merge: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    # Historical receipt replay inside a completed refresh barrier. This is
    # never the generation's single fresh followup evaluation.
    pending_refresh: Hash | None = Field(default=None, exclude_if=lambda v: v is None)
    collection_origin: refresh.CollectionOrigin | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    refresh_prefix: Literal[True] | None = Field(default=None, exclude_if=lambda v: v is None)
    refresh_start: RefreshStart | None = Field(default=None, exclude_if=lambda v: v is None)
    deferred_refresh: (
        Annotated[tuple[DeferredHitGroup, ...], Field(min_length=1, max_length=MAX_ADVANCE)] | None
    ) = Field(default=None, exclude_if=lambda v: v is None)


class HistoryAudit(Model):
    execution_allowed: Literal[False] = False
    run_id: Id
    ordinal: int
    as_of: Time
    approval_hash: Hash
    frame_hash: Hash
    frame_kind: Literal["market", "clock"]
    reset_epoch: int
    source_quality_ok: bool
    nodes: dict[str, NodeResult]
    paths: tuple[path_audit.InvocationAudit, ...]


HistoryOrdinal = Annotated[int, Field(strict=True, ge=1, le=MAX_LEDGER_FRAMES)]


class IngressHistoryRef(Model):
    ordinal: HistoryOrdinal
    as_of: Time
    frame_hash: Hash
    frame_kind: Literal["market", "clock"]


class IngressHistoryPage(Model):
    run_id: Id
    workflow_id: Id
    workflow_version: Version
    approval_hash: Hash
    data: Annotated[list[IngressHistoryRef], Field(max_length=MAX_HISTORY_PAGE)]
    next_cursor: HistoryOrdinal | None


class ResetAnchor(Model):
    run_id: Id
    ordinal: Annotated[int, Field(strict=True, ge=1, le=MAX_LEDGER_FRAMES)]
    reset_epoch: Annotated[int, Field(strict=True, ge=1)]
    cycle: Cycle
    previous_ordinal: Annotated[int, Field(strict=True, ge=0)]
    previous_hash: Hash | None
    segment_hash: Hash
    frame_hash: Hash
    result_hash: Hash
    projection_hash: Hash


class StateAnchor(ResetAnchor):
    kind: Literal["state"] = "state"
    reset_epoch: Annotated[int, Field(strict=True, ge=0)]
    reference_state: checkpoint.ReferenceState


Anchor = ResetAnchor | StateAnchor


def make_state_anchor(
    payload: store.Imported,
    state: RunState,
    frame: Frame,
    result_hash: str,
    projection: dict[str, Any],
    previous_ordinal: int,
    previous_hash: str | None,
    chain: str,
    pool: checkpoint.EvidencePool,
) -> StateAnchor:
    if state.cycle is None or state.evaluation_at != frame.as_of:
        raise store.Conflict("checkpoint state/frame mismatch")
    definitions = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    packed = checkpoint.pack(payload.graph, state, definitions, pool)
    used = {link.evidence for link in packed.values}
    if len(used) > MAX_CHECKPOINT_REFS:
        raise store.Conflict("checkpoint reference capacity")
    if checkpoint.restore(payload.graph, packed, definitions, {e: pool[e] for e in used}) != state:
        raise store.Conflict("checkpoint state roundtrip mismatch")
    return StateAnchor(
        run_id=frame.run_id,
        ordinal=frame.ordinal,
        reset_epoch=state.reset_epoch,
        cycle=state.cycle,
        previous_ordinal=previous_ordinal,
        previous_hash=previous_hash,
        segment_hash=chain,
        frame_hash=canonical_sha256(frame.model_dump(mode="json")),
        result_hash=result_hash,
        projection_hash=canonical_sha256(projection),
        reference_state=packed,
    )


def remember(
    pool: checkpoint.EvidencePool, frame: Frame, observations: list[CommittedObservation]
) -> None:
    for observation in observations:
        point = frame.points[observation.series_id]
        if (
            point.reason != "ready"
            or point.observation_id != observation.observation_id
            or point.receipt_hash is None
        ):
            raise store.Conflict("checkpoint frame evidence mismatch")
        evidence = checkpoint.Evidence(
            ordinal=frame.ordinal,
            series_id=observation.series_id,
            version=point.version,
            observation_id=observation.observation_id,
            receipt_hash=point.receipt_hash,
        )
        pool[evidence] = observation


def insert_anchor(mode: Connection[Any], anchor: Anchor) -> None:
    raw = anchor.model_dump(mode="json")
    mode.execute(
        """INSERT INTO workflow.market_ingress_anchors(run_id,ordinal,anchor,anchor_hash)
           VALUES (%s,%s,%s,%s)""",
        (anchor.run_id, anchor.ordinal, Jsonb(raw), canonical_sha256(raw)),
    )


def seed(previous_hash: str | None) -> str:
    return canonical_sha256(["committed-reset-segment-v1", previous_hash])


def extend(
    chain: str, ordinal: int, frame_hash: str, result_hash: str, projection: dict[str, Any]
) -> str:
    return canonical_sha256([chain, ordinal, frame_hash, result_hash, canonical_sha256(projection)])


def reset_state(payload: store.Imported, frame: Frame, anchor: ResetAnchor) -> RunState:
    """Only reconstruct a genuinely empty condition state at a clock reset."""
    if (
        frame.kind != "clock"
        or frame.run_id != anchor.run_id
        or frame.ordinal != anchor.ordinal
        or frame.approval_hash != payload.graph.approval_hash()
        or canonical_sha256(frame.model_dump(mode="json")) != anchor.frame_hash
        or any(p.reason == "ready" or p.advanced_hashes for p in frame.points.values())
        or frame.as_of >= anchor.cycle.last_close
        or new_cycle(
            anchor.cycle.first_open,
            payload.graph.reset_policy.business_days,
            payload.graph.reset_policy.calendar_version,
        )
        != anchor.cycle
    ):
        raise store.Conflict("invalid reset anchor binding")
    state = RunState(
        run_id=frame.run_id,
        evaluation_seq=frame.ordinal,
        evaluation_at=frame.as_of,
        reset_epoch=anchor.reset_epoch,
        cycle=anchor.cycle,
    )
    result = EvaluationResult(
        state=state,
        nodes={
            n.node_id: NodeResult(
                raw=Truth.UNEVALUATED, effective=Truth.UNEVALUATED, reason="clock_reset"
            )
            for n in payload.graph.nodes
        },
        refresh_requests=(),
        new_intents=(),
    )
    projection = {
        "execution_allowed": False,
        "reset_epoch": state.reset_epoch,
        "source_quality_ok": False,
        "nodes": {k: v.model_dump(mode="json") for k, v in result.nodes.items()},
    }
    if (
        canonical_sha256(result.model_dump(mode="json")) != anchor.result_hash
        or canonical_sha256(projection) != anchor.projection_hash
    ):
        raise store.Conflict("reset anchor state hash mismatch")
    return state


def make_anchor(
    payload: store.Imported,
    before: RunState,
    after: RunState,
    frame: Frame,
    result_hash: str,
    projection: dict[str, Any],
    previous_ordinal: int,
    previous_hash: str | None,
    chain: str,
) -> ResetAnchor | None:
    if frame.kind != "clock" or after.reset_epoch <= before.reset_epoch:
        return None
    if after.cycle is None:
        raise store.Conflict("reset anchor missing cycle")
    anchor = ResetAnchor(
        run_id=frame.run_id,
        ordinal=frame.ordinal,
        reset_epoch=after.reset_epoch,
        cycle=after.cycle,
        previous_ordinal=previous_ordinal,
        previous_hash=previous_hash,
        segment_hash=chain,
        frame_hash=canonical_sha256(frame.model_dump(mode="json")),
        result_hash=result_hash,
        projection_hash=canonical_sha256(projection),
    )
    if reset_state(payload, frame, anchor) != after:
        raise store.Conflict("reset anchor would discard condition state")
    return anchor


def load_anchor(
    mode: Connection[Any],
    payload: store.Imported,
    run_id: str,
    now: datetime,
    *,
    through: int = MAX_LEDGER_FRAMES,
    market: Connection[Any] | None = None,
) -> tuple[Anchor, str, Frame] | None:
    row = mode.execute(
        """SELECT ordinal,anchor,anchor_hash FROM workflow.market_ingress_anchors
           WHERE run_id=%s AND ordinal<=%s ORDER BY ordinal DESC LIMIT 1""",
        (run_id, through),
    ).fetchone()
    if row is None:
        return None
    ordinal, raw, digest = row
    anchor: Anchor = (
        StateAnchor.model_validate(raw)
        if raw.get("kind") == "state"
        else ResetAnchor.model_validate(raw)
    )
    previous = mode.execute(
        """SELECT ordinal,anchor_hash FROM workflow.market_ingress_anchors
           WHERE run_id=%s AND ordinal<%s ORDER BY ordinal DESC LIMIT 1""",
        (run_id, ordinal),
    ).fetchone()
    if (
        anchor.run_id != run_id
        or anchor.ordinal != ordinal
        or canonical_sha256(raw) != digest
        or anchor.model_dump(mode="json") != raw
        or (anchor.previous_ordinal, anchor.previous_hash) != (previous or (0, None))
        or not 1 <= ordinal - anchor.previous_ordinal <= MAX_SEGMENT
    ):
        raise store.Conflict("reset anchor chain mismatch")
    # Check bounded retained segment metadata. Original observations from
    # older segments are re-read only by the explicit segment audit.
    rows = mode.execute(
        """SELECT ordinal,as_of,frame,frame_hash,result_hash,projection
           FROM workflow.market_ingress_evaluations
           WHERE run_id=%s AND ordinal>%s AND ordinal<=%s ORDER BY ordinal""",
        (run_id, anchor.previous_ordinal, ordinal),
    ).fetchall()
    chain = seed(anchor.previous_hash)
    if len(rows) != ordinal - anchor.previous_ordinal:
        raise store.Conflict("reset anchor segment gap")
    for expected, item in enumerate(rows, anchor.previous_ordinal + 1):
        if item[0] != expected or canonical_sha256(item[2]) != item[3]:
            raise store.Conflict("reset anchor retained frame mismatch")
        refresh.verify_outcome(mode, Frame.model_validate(item[2]), market=market)
        chain = extend(chain, item[0], item[3], item[4], item[5])
    last = rows[-1]
    frame = Frame.model_validate(last[2])
    if (
        chain != anchor.segment_hash
        or last[1] != frame.as_of
        or frame.as_of > now
        or (last[3], last[4], canonical_sha256(last[5]))
        != (anchor.frame_hash, anchor.result_hash, anchor.projection_hash)
    ):
        raise store.Conflict("reset anchor segment hash mismatch")
    if (
        frame.run_id != run_id
        or frame.ordinal != anchor.ordinal
        or frame.approval_hash != payload.graph.approval_hash()
    ):
        raise store.Conflict("checkpoint anchor frame binding")
    if not isinstance(anchor, StateAnchor):
        reset_state(payload, frame, anchor)
    return anchor, str(digest), frame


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


def receipt_time(mode: Connection[Any], run_id: str, sid: str, version: int) -> datetime:
    row = mode.execute(
        "SELECT received_at FROM workflow.market_ingress_refs "
        "WHERE run_id=%s AND series_id=%s AND series_version=%s",
        (run_id, sid, version),
    ).fetchone()
    if row is None or not isinstance(row[0], datetime):
        raise store.Conflict("missing durable ingress receipt time")
    return row[0]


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
    receipt_merge: bool = False,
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
    if receipt_merge and ObservationEvent.model_validate(event[1]).committed_at > as_of:
        raise store.Conflict("merged ingress event was not committed at evaluation")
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
            """SELECT o.value,o.quality,o.metadata,e.payload_hash FROM market.source_events e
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
    if original["payload_hash"] != canonical_sha256(
        {
            "value": decimal_string(original["value"]),
            "source_event_at": utc_string(at),
            "quality": original["quality"],
            "metadata": metadata,
            "mapping_version": row["mapping_version"],
        }
    ):
        raise store.Conflict("ingress source payload hash mismatch")
    return CommittedObservation(
        series_id=sid,
        observation_id=row["observation_id"],
        unit=unit,
        value=original["value"],
        source_event_at=at,
        available_at=row["available_at"],
    )


def verify_merge_frame(
    mode: Connection[Any],
    frame: Frame,
    *,
    cursor: dict[str, int] | None = None,
    latest: dict[str, int] | None = None,
) -> None:
    """Bind a merged frame to exactly one durable, previously ready receipt.

    Ordinary historical frame hashes and receipt_hash are deliberately unchanged.
    The optional marker binds the new historical evaluation time to the immutable
    receipt timestamp, rather than claiming a prior consumer poll took place.
    """
    advanced = [(sid, p) for sid, p in frame.points.items() if p.advanced_hashes]
    if (
        frame.receipt_merge is not True
        or frame.kind
        or frame.refresh_generation
        or frame.refresh_rejected
        or len(advanced) != 1
        or len(advanced[0][1].advanced_hashes) != 1
        or advanced[0][1].reason != "ready"
    ):
        raise store.Conflict("invalid merged ingress frame")
    sid, point = advanced[0]
    if frame.collection_origin and (
        not frame.pending_refresh or frame.collection_origin.series_id != sid
    ):
        raise store.Conflict("collection origin advanced series mismatch")
    if receipt_time(mode, frame.run_id, sid, point.version) != frame.as_of:
        raise store.Conflict("merged ingress receipt time mismatch")
    for key, p in frame.points.items():
        if p.reason == "ready":
            saved = receipt(mode, frame.run_id, key, p.version)
            if (
                saved["status"] != "ready"
                or saved["reason"] != "ready_reference"
                or receipt_time(mode, frame.run_id, key, p.version) > frame.as_of
            ):
                raise store.Conflict("merged ingress future or unverified receipt")
    if cursor is not None and latest is not None:
        if point.version != cursor[sid] + 1:
            raise store.Conflict("merged ingress version mismatch")
        for key in sorted(cursor):
            if key != sid and cursor[key] < latest[key]:
                if receipt_time(mode, frame.run_id, key, cursor[key] + 1) <= frame.as_of:
                    raise store.Conflict("merged ingress receipt order mismatch")


def ordered_receipts(
    mode: Connection[Any],
    run_id: str,
    cursor: dict[str, int],
    latest: dict[str, int],
    after: datetime | None,
    now: datetime,
) -> list[tuple[datetime, str, int, dict[str, Any]]] | None:
    """Only reconstruct receipts independently witnessed as ready at ingestion."""
    if (
        cursor.keys() != latest.keys()
        or any(cursor[sid] > latest[sid] for sid in cursor)
        or sum(latest[sid] - cursor[sid] for sid in cursor) > MAX_ADVANCE
    ):
        raise store.Conflict("merged ingress receipt range or capacity")
    ordered = []
    for sid in sorted(cursor):
        for version in range(cursor[sid] + 1, latest[sid] + 1):
            saved = receipt(mode, run_id, sid, version)
            at = receipt_time(mode, run_id, sid, version)
            if (
                saved["status"] != "ready"
                or saved["reason"] != "ready_reference"
                or saved["source_event_at"] is None
                or not saved["source_event_at"]
                <= saved["available_at"]
                <= saved["ingested_at"]
                <= at
                or at > now
                or (after is not None and at <= after)
            ):
                return None
            ordered.append((at, sid, version, saved))
    ordered.sort(key=lambda item: (item[0], item[3]["event_id"]))
    # The current evaluator requires strictly increasing evaluation_at. Do not
    # invent microseconds or claim a total order for coincident receipt times.
    versions = dict(cursor)
    stamp = after
    for at, sid, version, _ in ordered:
        if (stamp is not None and at <= stamp) or version != versions[sid] + 1:
            return None
        stamp = at
        versions[sid] = version
    return ordered


def step(
    payload: store.Imported,
    state: RunState,
    frame: Frame,
    observations: tuple[CommittedObservation, ...],
    *,
    trace: Trace | None = None,
) -> tuple[RunState, str, dict[str, Any]]:
    if frame.run_id != state.run_id or frame.approval_hash != payload.graph.approval_hash():
        raise store.Conflict("ingress frame binding mismatch")
    if frame.pending_refresh and (
        not frame.receipt_merge or frame.kind or frame.refresh_generation or frame.refresh_rejected
    ):
        raise store.Conflict("invalid pending receipt merge")
    if frame.collection_origin and not frame.pending_refresh:
        raise store.Conflict("collection origin outside pending replay")
    if frame.refresh_prefix and (
        not frame.receipt_merge
        or frame.pending_refresh
        or frame.refresh_generation
        or frame.kind
        or frame.refresh_rejected
        or frame.deferred_refresh
    ):
        raise store.Conflict("invalid enrolled receipt prefix")
    if frame.refresh_start and not frame.refresh_prefix:
        raise store.Conflict("invalid refresh start evidence")
    if frame.deferred_refresh and (
        not frame.refresh_generation
        or frame.pending_refresh
        or frame.receipt_merge
        or frame.kind
        or frame.refresh_rejected
    ):
        raise store.Conflict("invalid deferred refresh evidence")
    workflows = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    if frame.refresh_rejected:
        if (
            frame.kind
            or not frame.refresh_generation
            or observations
            or any(p.reason == "ready" for p in frame.points.values())
        ):
            raise store.Conflict("rejected refresh cannot evaluate observations")
        result = evaluate(
            payload.graph,
            state.model_copy(update={"memory": {}, "children": {}}),
            CommittedSequenceEvaluation(
                event_id=canonical_sha256(frame.model_dump(mode="json")),
                evaluation_at=frame.as_of,
                observations=(),
            ),
            workflows=workflows,
        )
        result = result.model_copy(
            update={
                "state": result.state.model_copy(update={"memory": {}, "children": {}}),
                "source_quality_ok": False,
                "nodes": {
                    n.node_id: NodeResult(
                        raw=Truth.UNKNOWN, effective=Truth.UNKNOWN, reason="refresh_rejected"
                    )
                    for n in payload.graph.nodes
                },
            }
        )
    elif frame.kind == "clock":
        if frame.refresh_generation:
            raise store.Conflict("clock cannot be a refresh followup")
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
            invocation_trace=trace,
        )
    if (
        result.new_intents
        or result.refresh_requests
        or result.state.stopped
        or result.state.evaluation_seq != frame.ordinal
    ):
        raise store.Conflict("invalid committed condition transition")
    if frame.refresh_start and (
        result.state.reset_epoch != frame.refresh_start.epoch or not result.source_quality_ok
    ):
        raise store.Conflict("refresh start state binding")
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


MergedEntry = tuple[Frame, str, dict[str, Any], StateAnchor | None]


def build_merged_batch(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    state: RunState,
    prior_points: dict[str, FramePoint],
    cursor: dict[str, int],
    latest: dict[str, int],
    baseline: dict[str, int],
    bindings: dict[str, tuple[str, int, int]],
    deps: dict[str, tuple[str, int]],
    now: datetime,
    previous_ordinal: int,
    previous_hash: str | None,
    chain: str,
    pool: checkpoint.EvidencePool,
    *,
    generation: dispatch.Generation | None = None,
    enrolled: bool = False,
    previous_nodes: dict[str, NodeResult] | None = None,
    previous_trace: Trace | None = None,
) -> list[MergedEntry] | None:
    """Plan all frames before writing any: no partial replay on ambiguity.

    An enrolled prefix stops at the first independently witnessed achievement
    that needs a refresh. The pending-generation lane instead plans one fresh
    followup and collects independent achievements for the next generation.
    No historical evaluation dispatches provider IO or emits actions.
    """
    run_id = state.run_id
    if enrolled and generation is not None:
        raise store.Conflict("ambiguous merged refresh lane")
    order = ordered_receipts(mode, run_id, cursor, latest, state.evaluation_at, now)
    if not order or (len(order) < 2 and generation is None):
        return None
    workflows = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    if state.evaluation_seq + len(order) + int(generation is not None) > MAX_LEDGER_FRAMES:
        raise store.Conflict("consumer merged ledger capacity")
    if generation is not None and (
        generation.parent_ordinal != state.evaluation_seq
        or generation.epoch != state.reset_epoch
        or not prior_points
        or any(p.reason != "ready" for p in prior_points.values())
        or order[-1][0] >= now
    ):
        return None
    if clock.due(payload.graph, state, now, workflows):
        return None
    # Historical receipt acceptance is not a substitute for checking current
    # source health/head/grant before evaluating the backlog.
    for sid, version in sorted(latest.items()):
        if version > baseline[sid]:
            saved = receipt(mode, run_id, sid, version)
            if resolve(market, saved, bindings[sid], *deps[sid], now, now, current=True) is None:
                return None

    versions, points, evidence_pool = dict(cursor), dict(prior_points), dict(pool)
    entries: list[MergedEntry] = []
    hits: set[str] = set()
    targets: set[str] = set()
    hit_groups: list[DeferredHitGroup] = []
    preexisting = refresh.preexisting_receipts(mode, run_id, generation) if generation else {}
    origins = {
        (sid, version): refresh.collection_origin(market, generation, saved, now)
        for _, sid, version, saved in order
        if generation is not None and sid in generation.targets
    }
    if len(order) == 1:
        key = order[0][1], order[0][2]
        origin = origins.get(key)
        if key not in preexisting and not (origin and origin.classification == "independent"):
            return None

    def append(frame: Frame, observations: list[CommittedObservation]) -> dict[str, Any]:
        nonlocal state, chain, previous_ordinal, previous_hash, evidence_pool
        nonlocal previous_nodes, previous_trace
        before = state
        trace: Trace = {}
        state, result_hash, projection = step(
            payload, state, frame, tuple(observations), trace=trace
        )
        nodes = {k: NodeResult.model_validate(v) for k, v in projection["nodes"].items()}
        if (enrolled or generation is not None and frame.pending_refresh) and projection[
            "source_quality_ok"
        ]:
            selected, selected_targets = refresh.select_unseen(
                mode,
                payload,
                before,
                state,
                points,
                frame,
                nodes,
                trace,
                previous_nodes=previous_nodes,
                previous_trace=previous_trace,
                excluded=frozenset(
                    sid
                    for sid in generation.targets
                    if not refresh.independent_advance(frame, sid, preexisting)
                )
                if generation
                else frozenset(),
                seen_keys=frozenset(hits),
            )
            if selected and selected_targets:
                if enrolled:
                    if len(selected) > 300 or len(selected_targets) > MAX_ADVANCE:
                        raise store.Conflict("ingress refresh start capacity")
                    # The frame hash is the evaluation event ID. Bind the
                    # chosen generation in the frame before final evaluation.
                    frame = frame.model_copy(
                        update={
                            "refresh_start": RefreshStart(
                                epoch=state.reset_epoch,
                                keys=tuple(sorted(selected)),
                                targets=tuple(sorted(selected_targets)),
                                preexisting=tuple(
                                    PreexistingReceipt(
                                        series_id=sid,
                                        version=version,
                                        receipt_hash=receipt_hash(saved),
                                        received_at=at,
                                    )
                                    for at, sid, version, saved in order
                                    if at > frame.as_of and sid in selected_targets
                                )
                                or None,
                            )
                        }
                    )
                    trace = {}
                    state, result_hash, final_projection = step(
                        payload, before, frame, tuple(observations), trace=trace
                    )
                    if final_projection != projection:
                        raise store.Conflict("refresh start projection changed")
                else:
                    hits.update(selected)
                    targets.update(selected_targets)
                    hit_groups.append(
                        DeferredHitGroup(
                            ordinal=frame.ordinal,
                            frame_hash=canonical_sha256(frame.model_dump(mode="json")),
                            keys=tuple(sorted(selected)),
                            targets=tuple(sorted(selected_targets)),
                        )
                    )
        previous_nodes, previous_trace = nodes, trace
        raw = frame.model_dump(mode="json")
        chain = extend(chain, frame.ordinal, canonical_sha256(raw), result_hash, projection)
        remember(evidence_pool, frame, observations)
        anchor = None
        if frame.ordinal - previous_ordinal >= CHECKPOINT_INTERVAL:
            anchor = make_state_anchor(
                payload,
                state,
                frame,
                result_hash,
                projection,
                previous_ordinal,
                previous_hash,
                chain,
                evidence_pool,
            )
            previous_ordinal = anchor.ordinal
            previous_hash = canonical_sha256(anchor.model_dump(mode="json"))
            chain = seed(previous_hash)
            evidence_pool = {
                link.evidence: evidence_pool[link.evidence]
                for link in anchor.reference_state.values
            }
        entries.append((frame, result_hash, projection, anchor))
        return projection

    for at, changed, version, incoming in order:
        if clock.due(payload.graph, state, at, workflows):
            return None
        old_version = versions[changed]
        if old_version > baseline[changed]:
            old = receipt(mode, run_id, changed, old_version)
            if (
                old["source_event_at"] is None
                or incoming["source_event_at"] <= old["source_event_at"]
                or (
                    points[changed].reason == "ready"
                    and (at - old["source_event_at"]).total_seconds() > deps[changed][1]
                )
            ):
                return None
        versions[changed] = version
        next_points = {}
        observations = []
        for sid, current_version in sorted(versions.items()):
            if current_version == baseline[sid]:
                next_points[sid] = FramePoint(version=current_version, reason="no_event")
                continue
            saved = incoming if sid == changed else receipt(mode, run_id, sid, current_version)
            digest = receipt_hash(saved)
            if sid != changed and points[sid].reason != "ready":
                reason: Literal["ready", "await_new_event"] = "await_new_event"
            else:
                if receipt_time(mode, run_id, sid, current_version) > at:
                    return None
                observation = resolve(
                    market,
                    saved,
                    bindings[sid],
                    *deps[sid],
                    at,
                    now,
                    current=False,
                    receipt_merge=True,
                )
                if observation is None:
                    return None
                reason = "ready"
                observations.append(observation)
            next_points[sid] = FramePoint(
                version=current_version,
                observation_id=saved["observation_id"],
                receipt_hash=digest,
                advanced_hashes=(digest,) if sid == changed else (),
                reason=reason,
            )
        frame = Frame(
            run_id=run_id,
            ordinal=state.evaluation_seq + 1,
            as_of=at,
            approval_hash=payload.graph.approval_hash(),
            points=next_points,
            receipt_merge=True,
            pending_refresh=generation.generation if generation else None,
            collection_origin=origins.get((changed, version)),
            refresh_prefix=True if enrolled else None,
        )
        verify_merge_frame(mode, frame)
        projection = append(frame, observations)
        if generation is not None and not projection["source_quality_ok"]:
            return None
        points = next_points
        if entries[-1][0].refresh_start:
            # Leave every later receipt unconsumed. The generation is created
            # at actual persistence time, not at the historical receipt time.
            return None if clock.due(payload.graph, state, now, workflows) else entries
    # Do not jump an expiry/reset that would have needed a real Clock event
    # before the current snapshot. The caller keeps the conservative gap lane.
    if clock.due(payload.graph, state, now, workflows):
        return None
    if generation is not None:
        if len(hits) > 300 or len(targets) > 32:
            return None
        fresh = []
        for sid, point in sorted(points.items()):
            if point.reason != "ready":
                return None
            saved = receipt(mode, run_id, sid, point.version)
            observation = resolve(market, saved, bindings[sid], *deps[sid], now, now, current=True)
            if observation is None:
                return None
            fresh.append(observation)
        followup = Frame(
            run_id=run_id,
            ordinal=state.evaluation_seq + 1,
            as_of=now,
            approval_hash=payload.graph.approval_hash(),
            points={sid: p.model_copy(update={"advanced_hashes": ()}) for sid, p in points.items()},
            refresh_generation=generation.generation,
            deferred_refresh=tuple(hit_groups) or None,
        )
        if (
            not append(followup, fresh)["source_quality_ok"]
            or state.reset_epoch != generation.epoch
        ):
            return None
    return entries


def insert_merged_batch(
    mode: Connection[Any],
    entries: list[MergedEntry],
) -> None:
    for frame, result_hash, projection, anchor in entries:
        raw = frame.model_dump(mode="json")
        mode.execute(
            """INSERT INTO workflow.market_ingress_evaluations
               (run_id,ordinal,as_of,frame,frame_hash,result_hash,projection)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (
                frame.run_id,
                frame.ordinal,
                frame.as_of,
                Jsonb(raw),
                canonical_sha256(raw),
                result_hash,
                Jsonb(projection),
            ),
        )
        if anchor is not None:
            insert_anchor(mode, anchor)


def clock_can_defer_receipts(
    mode: Connection[Any],
    market: Connection[Any],
    state: RunState,
    cursor: dict[str, int],
    latest: dict[str, int],
    prior: dict[str, FramePoint],
    bindings: dict[str, tuple[str, int, int]],
    deps: dict[str, tuple[str, int]],
    now: datetime,
) -> bool:
    """A fully witnessed, still-fresh backlog needs an event poll, not a clock hit.

    Never advance a cursor or change memory on this path. The next event poll
    must still validate and replay the original receipts.
    """
    if (
        not prior
        or prior.keys() != deps.keys()
        or any(p.version <= 0 for p in prior.values())
        or any(p.reason != "ready" for p in prior.values())
        or not 0 < sum(latest[s] - cursor[s] for s in deps) <= MAX_ADVANCE
    ):
        return False
    ordered = ordered_receipts(mode, state.run_id, cursor, latest, state.evaluation_at, now)
    if not ordered:
        return False
    previous = {}
    for sid, version in sorted(cursor.items()):
        saved = receipt(mode, state.run_id, sid, version)
        if resolve(market, saved, bindings[sid], *deps[sid], now, now, current=False) is None:
            return False
        previous[sid] = saved["source_event_at"]
    for at, sid, _, saved in ordered:
        if (
            saved["source_event_at"] <= previous[sid]
            or resolve(
                market,
                saved,
                bindings[sid],
                *deps[sid],
                at,
                now,
                current=False,
                receipt_merge=True,
            )
            is None
        ):
            return False
        previous[sid] = saved["source_event_at"]
    for sid, version in sorted(latest.items()):
        saved = receipt(mode, state.run_id, sid, version)
        if resolve(market, saved, bindings[sid], *deps[sid], now, now, current=True) is None:
            return False
    return True


def recover_state_anchor(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    anchor: StateAnchor,
    frame: Frame,
    bindings: dict[str, tuple[str, int, int]],
    deps: dict[str, tuple[str, int]],
    baseline: dict[str, int],
    now: datetime,
) -> tuple[RunState, checkpoint.EvidencePool]:
    pool: checkpoint.EvidencePool = {}
    evidence_set = {link.evidence for link in anchor.reference_state.values}
    if len(evidence_set) > MAX_CHECKPOINT_REFS:
        raise store.Conflict("checkpoint reference capacity")
    frames: dict[int, Frame] = {frame.ordinal: frame}
    for evidence in sorted(evidence_set, key=checkpoint.evidence_order):
        sid = evidence.series_id
        if (
            sid not in deps
            or not 1 <= evidence.ordinal <= frame.ordinal
            or not baseline[sid] < evidence.version <= frame.points[sid].version
        ):
            raise store.Conflict("checkpoint reference outside consumed history")
        origin = frames.get(evidence.ordinal)
        if origin is None:
            row = mode.execute(
                """SELECT as_of,frame,frame_hash FROM workflow.market_ingress_evaluations
                   WHERE run_id=%s AND ordinal=%s""",
                (frame.run_id, evidence.ordinal),
            ).fetchone()
            if row is None or canonical_sha256(row[1]) != row[2]:
                raise store.Conflict("checkpoint evidence frame missing or corrupt")
            origin = Frame.model_validate(row[1])
            if (
                origin.ordinal != evidence.ordinal
                or origin.run_id != frame.run_id
                or origin.as_of != row[0]
                or origin.approval_hash != frame.approval_hash
                or origin.as_of > frame.as_of
            ):
                raise store.Conflict("checkpoint evidence frame binding")
            frames[evidence.ordinal] = origin
            if origin.pending_refresh or origin.refresh_prefix:
                refresh.verify_outcome(mode, origin, market=market)
        point = origin.points.get(sid)
        if point is None or (
            point.reason,
            point.version,
            point.observation_id,
            point.receipt_hash,
        ) != ("ready", evidence.version, evidence.observation_id, evidence.receipt_hash):
            raise store.Conflict("checkpoint evidence is not a historical ready reference")
        saved = receipt(mode, frame.run_id, sid, evidence.version)
        if receipt_hash(saved) != evidence.receipt_hash:
            raise store.Conflict("checkpoint evidence receipt hash mismatch")
        if origin.receipt_merge:
            verify_merge_frame(mode, origin)
        observation = resolve(
            market,
            saved,
            bindings[sid],
            *deps[sid],
            origin.as_of,
            now,
            current=False,
            receipt_merge=bool(origin.receipt_merge),
        )
        if observation is None or observation.observation_id != evidence.observation_id:
            raise store.Conflict("checkpoint evidence original unavailable")
        pool[evidence] = observation
    definitions = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    state = checkpoint.restore(payload.graph, anchor.reference_state, definitions, pool)
    if (
        state.run_id != frame.run_id
        or state.evaluation_seq != frame.ordinal
        or state.evaluation_at != frame.as_of
        or state.reset_epoch != anchor.reset_epoch
        or state.cycle != anchor.cycle
    ):
        raise store.Conflict("checkpoint restored state binding mismatch")
    return state, pool


def consume(
    app: Connection[Any],
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    *,
    clock_only: bool = False,
    audit_through: int | None = None,
    refresh_scope: str | None = None,
    dispatch_writer: Connection[Any] | None = None,
    refresh_series: frozenset[str] = frozenset(),
) -> str:
    result = _consume(
        app,
        mode,
        market,
        owner,
        run_id,
        digest,
        clock_only=clock_only,
        audit_through=audit_through,
        refresh_scope=refresh_scope,
        dispatch_writer=dispatch_writer,
        refresh_series=refresh_series,
    )
    assert isinstance(result, str)
    return result


def read_history(
    app: Connection[Any],
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    ordinal: int,
) -> HistoryAudit:
    """Read an exact historical frame; never append, dispatch or block the run."""
    result = _consume(
        app,
        mode,
        market,
        owner,
        run_id,
        digest,
        history_request=(ordinal, auth_version),
    )
    assert isinstance(result, HistoryAudit)
    return result


def _require_history_authority(
    app: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    enrolled_auth: int,
) -> None:
    grant = app.execute(
        "SELECT scopes,auth_version,revoked_at FROM identity.user_grants "
        "WHERE subject_ref=%s FOR SHARE",
        (owner,),
    ).fetchone()
    if (
        not is_configured_owner(owner)
        or enrolled_auth != auth_version
        or grant is None
        or grant[1:] != (auth_version, None)
        or not {"workflows:read", "indicators:read"} <= set(grant[0])
        or store.check_import(app, owner, run_id) != digest
    ):
        raise PermissionDenied("ingress history authority changed")


def _enrolled_rows(mode: Connection[Any], run_id: str) -> list[tuple[Any, ...]]:
    return mode.execute(
        """SELECT series_id,source_id,permission_version,mapping_version,
                  baseline_version,last_version
           FROM workflow.market_ingress_series WHERE run_id=%s ORDER BY series_id""",
        (run_id,),
    ).fetchall()


def _checked_source_heads(
    mode: Connection[Any],
    market: Connection[Any],
    run_id: str,
    deps: dict[str, tuple[str, int]],
    bindings: dict[str, tuple[str, int, int]],
    baseline: dict[str, int],
    latest: dict[str, int],
) -> dict[str, int]:
    heads: dict[str, int] = {}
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
        heads[sid] = int(version)
    return heads


def _history_size(mode: Connection[Any], run_id: str) -> int:
    totals = mode.execute(
        "SELECT count(*),COALESCE(max(ordinal),0) "
        "FROM workflow.market_ingress_evaluations WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    assert totals is not None
    if totals[0] != totals[1] or totals[1] > MAX_LEDGER_FRAMES:
        raise store.Conflict("consumer ledger ordinal gap")
    return int(totals[1])


def read_history_page(
    app: Connection[Any],
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    before: int | None,
    limit: int,
) -> IngressHistoryPage:
    """Return committed pointers, not observation, outcome or result replay."""
    if not 1 <= limit <= MAX_HISTORY_PAGE:
        raise ValueError("ingress history page capacity")
    config = mode.execute(
        "SELECT auth_version FROM workflow.market_ingress_runs WHERE run_id=%s", (run_id,)
    ).fetchone()
    if config is None:
        raise KeyError("ingress history not found")
    _require_history_authority(app, owner, run_id, digest, auth_version, config[0])
    payload, fixture = store._run(mode, owner, run_id, digest)
    if fixture.evaluation_seq or not ingress.clean_fixture_lane(mode, run_id):
        raise store.Conflict("ingress history fixture lane changed")
    deps = ingress.dependencies(payload)
    rows = _enrolled_rows(mode, run_id)
    if {r[0] for r in rows} != deps.keys():
        raise store.Conflict("ingress history dependency integrity")
    baseline = {r[0]: r[4] for r in rows}
    latest = {r[0]: r[5] for r in rows}
    now = ingress.market_snapshot(market)
    _checked_source_heads(
        mode, market, run_id, deps, {r[0]: r[1:4] for r in rows}, baseline, latest
    )
    maximum = _history_size(mode, run_id)
    if not maximum or (before is not None and not 1 <= before <= maximum):
        raise KeyError("ingress history cursor not found")

    # Validate the cursor row too, without emitting it or resolving its originals.
    through = maximum if before is None else before
    size = min(through, limit + int(before is not None))
    page = mode.execute(
        """SELECT ordinal,as_of,frame,frame_hash FROM workflow.market_ingress_evaluations
           WHERE run_id=%s AND ordinal<=%s ORDER BY ordinal DESC LIMIT %s""",
        (run_id, through, size),
    ).fetchall()
    if len(page) != size:
        raise store.Conflict("ingress history page gap")
    approval_hash = payload.graph.approval_hash()
    refs = []
    newer = None
    for index, (ordinal, at, raw, frame_hash) in enumerate(page):
        frame = Frame.model_validate(raw)
        if (
            (ordinal, frame.ordinal, frame.as_of) != (through - index, ordinal, at)
            or frame.run_id != run_id
            or frame.as_of > now
            or frame.approval_hash != approval_hash
            or frame.points.keys() != deps.keys()
            or canonical_sha256(raw) != frame_hash
            or (newer and frame.as_of >= newer.as_of)
        ):
            raise store.Conflict("ingress history frame integrity")
        for sid, point in frame.points.items():
            if (
                not baseline[sid] <= point.version <= latest[sid]
                or (newer and point.version > newer.points[sid].version)
                or (frame.kind == "clock" and point.advanced_hashes)
            ):
                raise store.Conflict("ingress history cursor integrity")
        newer = frame
        if ordinal != before:
            refs.append(
                IngressHistoryRef(
                    ordinal=ordinal,
                    as_of=at,
                    frame_hash=frame_hash,
                    frame_kind="clock" if frame.kind else "market",
                )
            )
    return IngressHistoryPage(
        run_id=run_id,
        workflow_id=payload.graph.workflow_id,
        workflow_version=payload.graph.workflow_version,
        approval_hash=approval_hash,
        data=refs,
        next_cursor=refs[-1].ordinal if refs and refs[-1].ordinal > 1 else None,
    )


def _consume(
    app: Connection[Any],
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    *,
    clock_only: bool = False,
    audit_through: int | None = None,
    refresh_scope: str | None = None,
    dispatch_writer: Connection[Any] | None = None,
    refresh_series: frozenset[str] = frozenset(),
    history_request: tuple[int, int] | None = None,
) -> str | HistoryAudit:
    if audit_through is not None and (clock_only or not 1 <= audit_through <= MAX_LEDGER_FRAMES):
        raise ValueError("invalid reset segment audit ordinal")
    config = mode.execute(
        "SELECT auth_version,refresh_scope FROM workflow.market_ingress_runs WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if config is None:
        if history_request is not None:
            raise KeyError("ingress history not found")
        raise store.Conflict("market ingress not enrolled")
    if (
        not clock_only
        and audit_through is None
        and history_request is None
        and (config[1] != refresh_scope or (refresh_scope is not None and dispatch_writer is None))
    ):
        raise store.Conflict("ingress refresh enrollment scope mismatch")
    history_ordinal = None
    if history_request is not None:
        history_ordinal, auth_version = history_request
        _require_history_authority(app, owner, run_id, digest, auth_version, config[0])
        allowed = True
    else:
        allowed = ingress.authority(app, owner, run_id, digest, config[0])
    payload, fixture = store._run(mode, owner, run_id, digest)
    current = mode.execute(
        "SELECT status FROM workflow.market_ingress_runs WHERE run_id=%s", (run_id,)
    ).fetchone()
    if current != ("active",) and history_request is None:
        return str(current[0]) if current else "blocked"
    if (
        not allowed
        or (fixture.stopped and history_request is None)
        or fixture.evaluation_seq
        or not ingress.clean_fixture_lane(mode, run_id)
    ):
        if history_request is not None:
            raise store.Conflict("ingress history fixture lane changed")
        return ingress.block(mode, run_id, "consumer_authority_or_fixture_changed")
    deps = ingress.dependencies(payload)
    rows = _enrolled_rows(mode, run_id)
    if {r[0] for r in rows} != deps.keys():
        if history_request is not None:
            raise store.Conflict("ingress history dependency integrity")
        return ingress.block(mode, run_id, "consumer_dependency_integrity")
    bindings = {r[0]: r[1:4] for r in rows}
    baseline = {r[0]: r[4] for r in rows}
    latest = {r[0]: r[5] for r in rows}
    now = ingress.market_snapshot(market)
    state = RunState(run_id=run_id)
    cursor = dict(baseline)
    prior_points: dict[str, FramePoint] = {}
    previous_nodes: dict[str, NodeResult] = {}
    previous_trace: Trace = {}
    workflows = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    market_frames = clock_frames = 0
    previous_ordinal = 0
    previous_hash: str | None = None
    chain = seed(None)
    audit_target: Anchor | None = None
    last_anchor: Anchor | None = None
    pool: checkpoint.EvidencePool = {}
    try:
        heads = _checked_source_heads(mode, market, run_id, deps, bindings, baseline, latest)
        ahead = any(heads[sid] > latest[sid] for sid in deps)
        maximum = _history_size(mode, run_id)
        if history_ordinal is not None:
            if not 1 <= history_ordinal <= maximum:
                raise KeyError("ingress history ordinal not found")
            target = load_anchor(mode, payload, run_id, now, through=history_ordinal, market=market)
            if target is not None and target[0].ordinal == history_ordinal:
                audit_target = target[0]
        if audit_through is not None:
            target = load_anchor(mode, payload, run_id, now, through=audit_through, market=market)
            if target is None or target[0].ordinal != audit_through:
                # A bad audit request does not block a valid run.
                return "audit_not_found"
            audit_target = target[0]
        base = load_anchor(
            mode,
            payload,
            run_id,
            now,
            market=market,
            through=(
                history_ordinal - 1
                if history_ordinal is not None
                else audit_through - 1
                if audit_through is not None
                else MAX_LEDGER_FRAMES
            ),
        )
        # Replay the preceding bounded segment when a ready tail is exactly
        # a state checkpoint, so composite/child transitions have a prior view.
        tail_anchor = None
        if (
            refresh_scope
            and audit_through is None
            and not clock_only
            and base
            and isinstance(base[0], StateAnchor)
            and base[0].ordinal == maximum
            and base[2].kind is None
        ):
            tail_anchor = base
            base = load_anchor(mode, payload, run_id, now, through=maximum - 1, market=market)
        if base:
            anchor, previous_hash, frame = base
            previous_ordinal = anchor.ordinal
            chain = seed(previous_hash)
            if frame.points.keys() != deps.keys():
                raise store.Conflict("reset anchor dependencies mismatch")
            if frame.receipt_merge:
                verify_merge_frame(mode, frame)
            for sid, point in sorted(frame.points.items()):
                if not baseline[sid] <= point.version <= latest[sid]:
                    raise store.Conflict("reset anchor cursor integrity")
                if point.version == baseline[sid]:
                    if point != FramePoint(version=point.version, reason="no_event"):
                        raise store.Conflict("reset anchor uses baseline observation")
                else:
                    saved = receipt(mode, run_id, sid, point.version)
                    if (point.observation_id, point.receipt_hash) != (
                        saved["observation_id"],
                        receipt_hash(saved),
                    ):
                        raise store.Conflict("reset anchor receipt hash mismatch")
                    resolve(
                        market,
                        saved,
                        bindings[sid],
                        *deps[sid],
                        frame.as_of,
                        now,
                        current=False,
                        receipt_merge=bool(frame.receipt_merge),
                    )
                cursor[sid] = point.version
            prior_points = frame.points
            if isinstance(anchor, StateAnchor):
                state, pool = recover_state_anchor(
                    mode, market, payload, anchor, frame, bindings, deps, baseline, now
                )
            else:
                state = reset_state(payload, frame, anchor)
        end = (
            history_ordinal
            if history_ordinal is not None
            else audit_through
            if audit_through is not None
            else maximum
        )
        if end - previous_ordinal > MAX_SEGMENT:
            raise store.Conflict("consumer replay segment capacity")
        history = mode.execute(
            """SELECT ordinal,as_of,frame,frame_hash,result_hash,projection
               FROM workflow.market_ingress_evaluations
               WHERE run_id=%s AND ordinal>%s AND ordinal<=%s ORDER BY ordinal""",
            (run_id, previous_ordinal, end),
        ).fetchall()
        if len(history) != end - previous_ordinal:
            raise store.Conflict("consumer replay segment gap")
        for ordinal, at, raw, frame_hash, result_hash, projection in history:
            frame = Frame.model_validate(raw)
            refresh.verify_outcome(mode, frame, market=market)
            if (
                frame.ordinal != ordinal
                or frame.as_of != at
                or frame.as_of > now
                or (state.evaluation_at is not None and frame.as_of <= state.evaluation_at)
                or frame.ordinal != state.evaluation_seq + 1
                or canonical_sha256(raw) != frame_hash
                or frame.points.keys() != deps.keys()
            ):
                raise store.Conflict("consumer frame integrity")
            observations = []
            advanced = 0
            if frame.receipt_merge:
                if (config[1] is not None) != bool(
                    frame.pending_refresh or frame.refresh_prefix
                ) or clock.due(payload.graph, state, at, workflows):
                    raise store.Conflict("merged ingress clock or refresh boundary")
                verify_merge_frame(mode, frame, cursor=cursor, latest=latest)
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
                    resolve(
                        market,
                        consumed,
                        bindings[sid],
                        *deps[sid],
                        at,
                        now,
                        current=False,
                        receipt_merge=bool(frame.receipt_merge),
                    )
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
                        market,
                        saved,
                        bindings[sid],
                        *deps[sid],
                        at,
                        now,
                        current=False,
                        receipt_merge=bool(frame.receipt_merge),
                    )
                    if point.reason == "ready":
                        if (
                            resolved is None
                            or delta > 1
                            or (delta == 0 and prior_points[sid].reason != "ready")
                        ):
                            raise store.Conflict("consumer ready reference invalid")
                        if frame.receipt_merge and delta and cursor[sid] > baseline[sid]:
                            older = receipt(mode, run_id, sid, cursor[sid])
                            if (
                                older["source_event_at"] is None
                                or saved["source_event_at"] <= older["source_event_at"]
                                or (
                                    prior_points[sid].reason == "ready"
                                    and (at - older["source_event_at"]).total_seconds()
                                    > deps[sid][1]
                                )
                            ):
                                raise store.Conflict("merged ingress source time regression")
                        observations.append(resolved)
                cursor[sid] = point.version
            if frame.kind == "clock":
                clock_frames += 1
                resetting, active, crossed = clock.boundary(payload.graph, state, at)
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
                    or clock_frames > MAX_CLOCK_FRAMES + int(resetting)
                ):
                    raise store.Conflict("consumer clock frame invalid")
                if (crossed or not active) and observations:
                    raise store.Conflict("clock frame retains input across session boundary")
            elif frame.receipt_merge and advanced != 1:
                raise store.Conflict("merged ingress advance invalid")
            elif not (0 if frame.refresh_generation else 1) <= advanced <= MAX_ADVANCE:
                raise store.Conflict("consumer frame advance invalid")
            else:
                market_frames += 1
                if market_frames > MAX_FRAMES:
                    raise store.Conflict("consumer event frame capacity")
            before = state
            previous_trace = {}
            state, computed, view = step(
                payload, state, frame, tuple(observations), trace=previous_trace
            )
            previous_nodes = {k: NodeResult.model_validate(v) for k, v in view["nodes"].items()}
            if (
                frame.refresh_generation
                and not frame.refresh_rejected
                and not view["source_quality_ok"]
            ):
                raise store.Conflict("applied refresh requires complete quality")
            if (computed, view) != (result_hash, projection):
                raise store.Conflict("consumer replay mismatch")
            chain = extend(chain, ordinal, frame_hash, result_hash, projection)
            remember(pool, frame, observations)
            if audit_target and ordinal == audit_target.ordinal:
                if isinstance(audit_target, StateAnchor):
                    last_anchor = make_state_anchor(
                        payload,
                        state,
                        frame,
                        result_hash,
                        projection,
                        previous_ordinal,
                        previous_hash,
                        chain,
                        pool,
                    )
                else:
                    last_anchor = make_anchor(
                        payload,
                        before,
                        state,
                        frame,
                        result_hash,
                        projection,
                        previous_ordinal,
                        previous_hash,
                        chain,
                    )
            prior_points = frame.points
            if ordinal == history_ordinal:
                if audit_target is not None and last_anchor != audit_target:
                    raise store.Conflict("ingress history anchor audit mismatch")
                paths = path_audit.build(
                    payload.graph, workflows, previous_nodes, previous_trace, state.reset_epoch
                )
                if frame.kind or frame.refresh_rejected:
                    # Clock/rejection projections update or invalidate state, not
                    # an actual market graph traversal. Never imply selected paths.
                    paths = tuple(
                        p.model_copy(
                            update={
                                "edges": tuple(
                                    e.model_copy(update={"status": "unevaluated"}) for e in p.edges
                                )
                            }
                        )
                        for p in paths
                    )
                return HistoryAudit(
                    run_id=run_id,
                    ordinal=ordinal,
                    as_of=frame.as_of,
                    approval_hash=frame.approval_hash,
                    frame_hash=frame_hash,
                    frame_kind="clock" if frame.kind else "market",
                    reset_epoch=state.reset_epoch,
                    source_quality_ok=view["source_quality_ok"],
                    nodes=previous_nodes,
                    paths=paths,
                )
        if history_request is not None:
            raise store.Conflict("ingress history replay incomplete")
        if tail_anchor:
            saved_tail, digest_at_tail, tail_frame = tail_anchor
            if not isinstance(saved_tail, StateAnchor):
                raise store.Conflict("ingress refresh prior anchor type")
            _, _, _, _, tail_result, tail_projection = history[-1]
            rebuilt = make_state_anchor(
                payload,
                state,
                tail_frame,
                tail_result,
                tail_projection,
                previous_ordinal,
                previous_hash,
                chain,
                pool,
            )
            if rebuilt != saved_tail:
                raise store.Conflict("ingress refresh prior checkpoint mismatch")
            previous_ordinal = saved_tail.ordinal
            previous_hash = digest_at_tail
            chain = seed(previous_hash)
            pool = {
                e: pool[e] for e in {link.evidence for link in saved_tail.reference_state.values}
            }
            market_frames = clock_frames = 0
            history = []
        if audit_target is not None:
            if last_anchor != audit_target:
                raise store.Conflict("reset segment audit mismatch")
            return "audited"
        # Pre-0043 histories may already have reached the old segment cap.
        # Seal the fully replayed tail atomically, without a synthetic frame.
        if len(history) >= CHECKPOINT_INTERVAL:
            _, _, raw, _, result_hash, projection = history[-1]
            legacy_frame = Frame.model_validate(raw)
            insert_anchor(
                mode,
                make_state_anchor(
                    payload,
                    state,
                    legacy_frame,
                    result_hash,
                    projection,
                    previous_ordinal,
                    previous_hash,
                    chain,
                    pool,
                ),
            )
            return "checkpointed"
        if ahead and not clock_only:
            return "waiting_ingress"
        if clock_only and not prior_points:
            return "idle"
        poll_evidence = readiness.polls(mode, run_id)
        poll_now = store.db_now(mode)
        gap = readiness.continuity_lost(poll_evidence, poll_now)
        if not clock_only:
            wait = readiness.barrier(poll_evidence, poll_now, latest)
            if wait is not None:
                return wait
        generation = refresh.pending(mode, run_id)
        # A refresh-enrolled condition-only run with fully witnessed pending
        # originals may wait for event replay. No clock transition or hit is
        # fabricated. Unreceived heads, expiry, reset, stale input, and worker
        # continuity loss still take the existing invalidation path.
        if (
            clock_only
            and config[1] is not None
            and not gap
            and not ahead
            and state.evaluation_at is not None
            and now > state.evaluation_at
            and clock.boundary(payload.graph, state, now)[1]
            and not clock.due(payload.graph, state, now, workflows)
            and (
                generation is None
                or (
                    generation.parent_ordinal == state.evaluation_seq
                    and generation.epoch == state.reset_epoch
                    and poll_now < generation.deadline_at
                )
            )
            and clock_can_defer_receipts(
                mode, market, state, cursor, latest, prior_points, bindings, deps, now
            )
        ):
            return "idle"
        if not clock_only and cursor == latest and generation is None:
            return "idle"
        resetting = bool(prior_points and clock.boundary(payload.graph, state, now)[0])
        if not clock_only and (
            resetting or market_frames >= MAX_FRAMES or clock_frames >= MAX_CLOCK_FRAMES
        ):
            return "waiting_checkpoint"
        if (
            not clock_only
            and generation is not None
            and clock.due(
                payload.graph,
                state,
                now,
                workflows,
            )
        ):
            return "waiting_clock_poll"
        # Process at most one bounded batch. If a series backlog exceeds the
        # budget, block instead of pretending that missing intermediates were
        # seen. A coalesced series is explicitly UNKNOWN for this frame.
        if not clock_only and sum(latest[s] - cursor[s] for s in deps) > MAX_ADVANCE:
            return ingress.block(mode, run_id, "consumer_backlog_capacity")
        if state.evaluation_at is not None and now <= state.evaluation_at:
            raise store.Conflict("consumer clock regression")
        if (
            not clock_only
            and not gap
            and generation is None
            and sum(latest[s] - cursor[s] for s in deps) > 1
        ):
            merged = build_merged_batch(
                mode,
                market,
                payload,
                state,
                prior_points,
                cursor,
                latest,
                baseline,
                bindings,
                deps,
                now,
                previous_ordinal,
                previous_hash,
                chain,
                pool,
                enrolled=refresh_scope is not None,
                previous_nodes=previous_nodes,
                previous_trace=previous_trace,
            )
            if merged is not None:
                # The surrounding consumer catches integrity errors to block
                # the run. A savepoint prevents that path committing half a batch.
                with mode.transaction():
                    insert_merged_batch(mode, merged)
                    tail = merged[-1][0]
                    if tail.refresh_start:
                        refresh.queue_selected(
                            mode,
                            tail.refresh_start.epoch,
                            tail,
                            set(tail.refresh_start.keys),
                            set(tail.refresh_start.targets),
                            store.db_now(mode),
                            payload.graph.risk.refresh_timeout_seconds,
                        )
                return "evaluated"
        refresh_status = None
        if generation is not None and not clock_only:
            if (
                generation.epoch != state.reset_epoch
                or generation.parent_ordinal != state.evaluation_seq
                or not prior_points
                or any(p.reason != "ready" for p in prior_points.values())
            ):
                refresh_status = "clock_or_input_discontinuity"
            else:
                refresh_status = dispatch.progress(
                    market,
                    dispatch_writer,
                    generation,
                    refresh_series,
                    deps,
                    now,
                    poll_now,
                )
                if refresh_status == "waiting":
                    return "waiting_refresh"
            if (
                refresh_status == "ready"
                and not gap
                and sum(latest[s] - cursor[s] for s in deps) > 0
            ):
                merged = build_merged_batch(
                    mode,
                    market,
                    payload,
                    state,
                    prior_points,
                    cursor,
                    latest,
                    baseline,
                    bindings,
                    deps,
                    now,
                    previous_ordinal,
                    previous_hash,
                    chain,
                    pool,
                    generation=generation,
                    previous_nodes=previous_nodes,
                    previous_trace=previous_trace,
                )
                if merged is not None and store.db_now(mode) < generation.deadline_at:
                    try:
                        with mode.transaction():
                            insert_merged_batch(mode, merged)
                            tail = merged[-1][0]
                            refresh.finish(
                                mode,
                                run_id,
                                generation,
                                "applied",
                                "one_followup_evaluation",
                                tail.ordinal,
                            )
                            refresh.queue_selected(
                                mode,
                                generation.epoch,
                                tail,
                                *refresh.deferred_selection(tail),
                                store.db_now(mode),
                                payload.graph.risk.refresh_timeout_seconds,
                            )
                            if store.db_now(mode) >= generation.deadline_at:
                                raise MergedDeadline("refresh expired during merged replay")
                    except MergedDeadline:
                        refresh_status = "deadline"
                    else:
                        return "evaluated"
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
                gap
                or crossed
                or not active
                or heads[sid] > version
                or prior_points[sid].reason != "ready"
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
            refresh_generation=generation.generation if generation and not clock_only else None,
        )
        if clock_only:
            lost_ready = any(
                prior_points[sid].reason == "ready" and point.reason != "ready"
                for sid, point in points.items()
            )
            if not lost_ready and not clock.due(payload.graph, state, now, workflows):
                return "idle"
            if clock_frames >= MAX_CLOCK_FRAMES and not resetting:
                return "waiting_checkpoint"
        if frame.ordinal > MAX_LEDGER_FRAMES:
            return ingress.block(mode, run_id, "consumer_ledger_capacity")
        if generation is not None and not clock_only:
            if store.db_now(mode) >= generation.deadline_at:
                refresh_status = "deadline"
            if refresh_status == "ready" and any(p.reason != "ready" for p in points.values()):
                refresh_status = "snapshot_incomplete_or_coalesced"
            if refresh_status != "ready":
                frame = frame.model_copy(
                    update={
                        "refresh_rejected": True,
                        "points": {
                            sid: p.model_copy(update={"reason": "await_new_event"})
                            if p.version > baseline[sid]
                            else p
                            for sid, p in points.items()
                        },
                    }
                )
                current_observations = []
        trace: Trace = {}
        after, result_hash, projection = step(
            payload,
            state,
            frame,
            tuple(current_observations),
            trace=trace,
        )
        if (
            generation is not None
            and not clock_only
            and not frame.refresh_rejected
            and (
                not projection["source_quality_ok"] or store.db_now(mode) >= generation.deadline_at
            )
        ):
            refresh_status = (
                "deadline"
                if store.db_now(mode) >= generation.deadline_at
                else "snapshot_incomplete"
            )
            frame = frame.model_copy(
                update={
                    "refresh_rejected": True,
                    "points": {
                        sid: p.model_copy(update={"reason": "await_new_event"})
                        if p.version > baseline[sid]
                        else p
                        for sid, p in points.items()
                    },
                }
            )
            current_observations = []
            after, result_hash, projection = step(payload, state, frame, ())
        raw = frame.model_dump(mode="json")
        chain = extend(chain, frame.ordinal, canonical_sha256(raw), result_hash, projection)
        new_anchor = make_anchor(
            payload,
            state,
            after,
            frame,
            result_hash,
            projection,
            previous_ordinal,
            previous_hash,
            chain,
        )
        if new_anchor is None and frame.ordinal - previous_ordinal >= CHECKPOINT_INTERVAL:
            remember(pool, frame, current_observations)
            new_anchor = make_state_anchor(
                payload,
                after,
                frame,
                result_hash,
                projection,
                previous_ordinal,
                previous_hash,
                chain,
                pool,
            )
    except PermissionDenied:
        if history_request is not None:
            raise
        return ingress.block(mode, run_id, "consumer_source_authority_changed")
    except ValueError:
        if history_request is not None:
            raise
        return ingress.block(mode, run_id, "consumer_reference_or_replay_integrity")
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
    if new_anchor:
        insert_anchor(mode, new_anchor)
    if generation is not None and not clock_only:
        refresh.finish(
            mode,
            run_id,
            generation,
            "rejected" if frame.refresh_rejected else "applied",
            str(refresh_status) if frame.refresh_rejected else "one_followup_evaluation",
            frame.ordinal,
        )
        if not frame.refresh_rejected and refresh_scope is not None:
            refresh.queue(
                mode,
                payload,
                state,
                after,
                prior_points,
                frame,
                {k: NodeResult.model_validate(v) for k, v in projection["nodes"].items()},
                trace,
                store.db_now(mode),
                previous_nodes=previous_nodes,
                previous_trace=previous_trace,
                excluded=frozenset(generation.targets),
            )
    elif clock_only and after.reset_epoch != state.reset_epoch:
        refresh.cancel(mode, run_id, "reset_epoch_changed")
    elif not clock_only and refresh_scope is not None and projection["source_quality_ok"]:
        refresh.queue(
            mode,
            payload,
            state,
            after,
            prior_points,
            frame,
            {k: NodeResult.model_validate(v) for k, v in projection["nodes"].items()},
            trace,
            store.db_now(mode),
            previous_nodes=previous_nodes,
            previous_trace=previous_trace,
        )
    return "clocked" if clock_only else "evaluated"
