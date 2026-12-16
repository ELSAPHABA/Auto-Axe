"""Private, bounded, reference-replayed regular-price condition history."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from typing import Annotated, Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb
from pydantic import Field

from autoaxe.domain import workflow_group_checkpoint as checkpoint
from autoaxe.domain import workflow_group_clock as clock
from autoaxe.domain import workflow_path_audit as path_audit
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.equity_calendar import load_calendar
from autoaxe.domain.equity_price import MAPPING, SOURCE, session
from autoaxe.domain.stock_groups import GroupPolicy, Id, Model, StockGroup, Time, calculate_metrics
from autoaxe.domain.types import decimal_string
from autoaxe.domain.volume import NEW_YORK
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_committed_clock import boundary
from autoaxe.domain.workflow_core import (
    CommittedGroupEvaluation,
    CommittedGroupSnapshot,
    GroupMemberNode,
    GroupNode,
    Hash,
    NodeResult,
    RunState,
    Truth,
    evaluate,
    group_pins,
    supports_committed_group,
)
from autoaxe.infrastructure import workflow_group_readiness as readiness
from autoaxe.infrastructure import workflow_group_refresh as refresh
from autoaxe.infrastructure import workflow_intraday_market as price
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied, gate
from autoaxe.infrastructure.workflow_market_ingress import market_snapshot as market_snapshot

MAX_FRAMES = 65536
CHECKPOINT_INTERVAL = 32
MAX_CHECKPOINT_REFS = 128


class PairRef(Model):
    current: price.PriceRef
    baseline: price.PriceRef


class SpeedPrior(Model):
    as_of: Time
    pairs: dict[Id, PairRef]


class ClockTTLProof(Model):
    """Versioned, reference-only evidence; never an evaluated market input."""

    schema_version: Literal[1]
    prior_ordinal: Annotated[int, Field(strict=True, ge=1, lt=MAX_FRAMES)]
    prior_frame_hash: Hash
    pairs: Annotated[dict[Id, PairRef], Field(min_length=1, max_length=100)]


class Frame(Model):
    run_id: Id
    request_id: Id
    ordinal: int
    approval_hash: Hash
    group_checksum: Hash
    policy: GroupPolicy
    permissions: dict[Id, int]
    pairs: dict[Id, PairRef]
    reason: Literal["ready", "unknown", "clock"]
    invalidate: Literal[True] | None = Field(default=None, exclude_if=lambda value: value is None)
    discontinuity: Literal[True] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    speed_prior: SpeedPrior | None = Field(default=None, exclude_if=lambda v: v is None)
    clock_ttl_proof: ClockTTLProof | None = Field(default=None, exclude_if=lambda v: v is None)
    refresh_generation: Hash | None = Field(default=None, exclude_if=lambda v: v is None)
    refresh_reason: (
        Literal["unsupported_group_transport", "deadline", "clock_or_input_discontinuity"] | None
    ) = Field(default=None, exclude_if=lambda v: v is None)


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


class GroupSequenceResult(Model):
    execution_allowed: Literal[False] = False
    mode: Literal["committed_group_condition_sequence"] = "committed_group_condition_sequence"
    run_id: Id
    request_id: Id
    ordinal: int
    as_of: Time
    reason: str
    frame_hash: Hash
    result_hash: Hash
    source_quality_ok: bool
    nodes: dict[Id, NodeResult]
    refresh_generation: Hash | None = Field(default=None, exclude_if=lambda v: v is None)
    refresh_reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    paths: tuple[path_audit.InvocationAudit, ...] = Field(default=(), exclude_if=lambda v: not v)


def quiet_group_ttl_replacement(
    views: Iterable[tuple[dict[str, PairRef], dict[str, PairRef], GroupPolicy]], at: datetime
) -> bool:
    """Prove a pure old-age lapse, without accepting new market observations."""
    expired = False
    for old, new, pinned in views:
        ttl = min(pinned.max_age_seconds, price.TTL)
        if not old or old.keys() != new.keys():
            return False
        if any(
            (max(times) - min(times)).total_seconds() > pinned.max_skew_seconds
            for times in (
                [p.current.source_event_at for p in new.values()],
                [p.baseline.source_event_at for p in new.values()],
            )
        ):
            return False
        for member, pair in old.items():
            after = new[member]
            a, b = pair.current, after.current
            age_before = (at - a.source_event_at).total_seconds()
            age_after = (at - b.source_event_at).total_seconds()
            if (
                pair.baseline != after.baseline
                or age_before < 0
                or not 0 <= age_after <= ttl
                or b.available_at > at
                or b.ingested_at > at
                or (a.series_id, a.permission_version, a.mapping_version, a.calendar_version)
                != (b.series_id, b.permission_version, b.mapping_version, b.calendar_version)
            ):
                return False
            if a != b and (
                b.series_version != a.series_version + 1
                or b.source_event_at <= a.source_event_at
                or b.observation_id == a.observation_id
                or max(b.available_at, b.ingested_at) <= pinned.as_of
                or b.revision != 1
            ):
                return False
            if age_before > ttl:
                if a == b:
                    return False
                expired = True
    return expired


def supports_group_ttl_replacement(payload: store.Imported) -> bool:
    # Only always-defined ordinary averages and member conditions qualify.
    return all(
        not isinstance(n, GroupNode) or n.config.metric == "GROUP_AVG_RETURN"
        for n in payload.graph.nodes
    )


def check_clock_ttl_shape(frame: Frame) -> None:
    if frame.clock_ttl_proof is not None and (
        frame.reason != "clock"
        or frame.invalidate is not None
        or frame.discontinuity is not None
        or frame.pairs
        or frame.speed_prior is not None
        or frame.refresh_generation is not None
        or frame.refresh_reason is not None
    ):
        raise store.Conflict("invalid group clock TTL proof shape")


def check_clock_ttl_binding(payload: store.Imported, frame: Frame, previous: Frame | None) -> None:
    check_clock_ttl_shape(frame)
    proof = frame.clock_ttl_proof
    if proof is not None and (
        previous is None
        or previous.reason != "ready"
        or previous.ordinal != proof.prior_ordinal
        or previous.ordinal != frame.ordinal - 1
        or proof.prior_frame_hash != canonical_sha256(previous.model_dump(mode="json"))
        or previous.run_id != frame.run_id
        or previous.approval_hash != frame.approval_hash
        or previous.group_checksum != frame.group_checksum
        or previous.permissions != frame.permissions
        or previous.policy.checksum() != frame.policy.checksum()
        or previous.policy.as_of >= frame.policy.as_of
        or not supports_group_ttl_replacement(payload)
        or not quiet_group_ttl_replacement(
            ((previous.pairs, proof.pairs, previous.policy),), frame.policy.as_of
        )
    ):
        raise store.Conflict("group clock TTL proof binding")


def definition(payload: store.Imported) -> StockGroup:
    if (
        payload.children
        or not supports_committed_group(payload.graph)
        or payload.graph.reset_policy.calendar_version != XNYS_VERSION
    ):
        raise store.Conflict("unsupported committed group graph")
    pin = next(p for n in payload.graph.nodes for p in group_pins(n))
    group = next(
        (
            g
            for g in payload.groups
            if (g.group_id, g.version, g.checksum())
            == (pin.group_id, pin.group_version, pin.group_checksum)
        ),
        None,
    )
    if group is None or len(payload.groups) != 1:
        raise store.Conflict("committed group binding mismatch")
    return group


def check_policy(payload: store.Imported, group: StockGroup, policy: GroupPolicy) -> None:
    if (
        policy.partial
        or policy.adjustment != "unadjusted"
        or policy.max_age_seconds != price.TTL
        or policy.max_skew_seconds != price.MAX_SKEW
        or policy.min_count > len(group.members)
        or policy.session_id != policy.reference_at.astimezone(NEW_YORK).date().isoformat()
        or any(
            p.policy_checksum != policy.checksum()
            for n in payload.graph.nodes
            for p in group_pins(n)
        )
        or any(
            n.config.freshness_seconds < price.TTL
            for n in payload.graph.nodes
            if isinstance(n, (GroupNode, GroupMemberNode))
        )
    ):
        raise store.Conflict("unsupported or unpinned committed group policy")


def bindings(market: Connection[Any], group: StockGroup) -> dict[str, dict[str, Any]]:
    result = {}
    for m in group.members:
        symbol = MAPPING.get((m.instrument_id, m.exchange, m.instrument_type))
        if symbol is None:
            raise store.Conflict("unsupported group instrument")
        sid = f"{symbol}_REGULAR_PRICE"
        info = gate(market, sid, "storage")
        gate(market, sid, "fetch")
        if (info["source_id"], info["mapping_version"], info["unit"], info["ttl_seconds"]) != (
            SOURCE,
            catalog()[sid].mapping_version,
            "USD",
            price.TTL,
        ):
            raise PermissionDenied("price mapping changed")
        result[m.instrument_id] = info
    return result


def speed_required(payload: store.Imported, group: StockGroup) -> bool:
    return any(
        isinstance(n, GroupNode)
        and n.config.metric == "GROUP_RETURN_SPEED"
        and (n.config.group_id, n.config.group_version) == (group.group_id, group.version)
        for g in (payload.graph, *payload.children)
        for n in g.nodes
    )


def comparable_speed(frame: Frame, prior: SpeedPrior) -> bool:
    if (
        frame.reason != "ready"
        or frame.discontinuity is not None
        or not prior.as_of < frame.policy.as_of
        or not prior.pairs
        or prior.pairs.keys() != frame.pairs.keys()
    ):
        return False
    advanced = False
    for i, new in frame.pairs.items():
        old = prior.pairs[i]
        if (
            new.baseline != old.baseline
            or new.current.series_id != old.current.series_id
            or not 0
            <= (frame.policy.as_of - old.current.source_event_at).total_seconds()
            <= frame.policy.max_age_seconds
        ):
            return False
        if new.current != old.current:
            if (
                new.current.series_version != old.current.series_version + 1
                or new.current.source_event_at <= old.current.source_event_at
            ):
                return False
            advanced = True
    return advanced and max(p.current.source_event_at for p in frame.pairs.values()) > max(
        p.current.source_event_at for p in prior.pairs.values()
    )


def attach_speed(frame: Frame, previous: Frame | None) -> Frame:
    if (
        previous is None
        or previous.reason != "ready"
        or (
            previous.policy.checksum() != frame.policy.checksum()
            or previous.group_checksum != frame.group_checksum
            or previous.permissions != frame.permissions
        )
    ):
        return frame
    prior = (
        previous.speed_prior
        if previous.pairs == frame.pairs
        else SpeedPrior(as_of=previous.policy.as_of, pairs=previous.pairs)
    )
    if prior is not None and comparable_speed(frame, prior):
        return frame.model_copy(update={"speed_prior": prior})
    return frame


def check_frame_shape(
    group: StockGroup,
    frame: Frame,
    info: dict[str, dict[str, Any]],
    now: datetime,
) -> None:
    check_clock_ttl_shape(frame)
    if frame.permissions != {i: v["permission_version"] for i, v in info.items()}:
        raise PermissionDenied("group source permission version changed")
    if frame.policy.as_of > now or frame.group_checksum != group.checksum():
        raise store.Conflict("group frame binding mismatch")
    if frame.reason in {"unknown", "clock"}:
        if frame.pairs or frame.speed_prior is not None:
            raise store.Conflict("unknown group frame contains references")
    elif frame.invalidate is not None or frame.pairs.keys() != info.keys():
        raise store.Conflict("incomplete group frame")


def resolve(
    market: Connection[Any],
    group: StockGroup,
    frame: Frame,
    info: dict[str, dict[str, Any]],
    now: datetime,
) -> CommittedGroupSnapshot | None:
    check_frame_shape(group, frame, info, now)
    if frame.reason in {"unknown", "clock"}:
        return None
    at = frame.policy.as_of
    calendar = load_calendar(as_of=at.astimezone(NEW_YORK).date())
    returns = {}
    refs = {}
    times = {}
    base_times = []
    for member in group.members:
        ident = member.instrument_id
        symbol = MAPPING[(ident, member.exchange, member.instrument_type)]
        saved = frame.pairs[ident]
        current = price.read_price(
            market, symbol, at, at, calendar, info[ident], require_latest=False
        )
        baseline = price.read_price(
            market,
            symbol,
            frame.policy.reference_at,
            at,
            calendar,
            info[ident],
            require_latest=False,
        )
        if (
            current is None
            or baseline is None
            or (current[0], baseline[0]) != (saved.current, saved.baseline)
            or current[0].source_event_at <= baseline[0].source_event_at
            or session(symbol, at, calendar) is None
            or session(symbol, at, calendar) != session(symbol, frame.policy.reference_at, calendar)
        ):
            raise store.Conflict("group original reference changed")
        with localcontext() as ctx:
            ctx.prec = 28
            returns[ident] = decimal_string((Decimal(current[1]) / Decimal(baseline[1]) - 1) * 100)
        refs[ident] = current[0].observation_id, baseline[0].observation_id
        times[ident] = current[0].source_event_at
        base_times.append(baseline[0].source_event_at)
    if any(
        (max(t) - min(t)).total_seconds() > price.MAX_SKEW
        for t in (list(times.values()), base_times)
    ):
        raise store.Conflict("group frame skew")
    metrics = calculate_metrics(
        {i: Decimal(v) for i, v in returns.items()},
        {m.instrument_id: Decimal(m.weight) for m in group.members},
        frame.policy.epsilon,
        frame.policy.threshold,
        frame.policy.threshold_operator,
    )
    metrics["GROUP_COVERAGE"] = "100"
    snapshot = CommittedGroupSnapshot(
        group_id=group.group_id,
        version=group.version,
        group_checksum=group.checksum(),
        policy=frame.policy,
        input_refs=refs,
        source_times=times,
        returns=returns,
        metrics=metrics,
    )
    if frame.speed_prior is not None:
        prior = frame.speed_prior
        if not comparable_speed(frame, prior):
            raise store.Conflict("invalid group speed evidence")
        previous = resolve(
            market,
            group,
            frame.model_copy(
                update={
                    "policy": frame.policy.model_copy(update={"as_of": prior.as_of}),
                    "pairs": prior.pairs,
                    "speed_prior": None,
                }
            ),
            info,
            now,
        )
        assert previous is not None
        current_avg = snapshot.metrics.get("GROUP_AVG_RETURN")
        prior_avg = previous.metrics.get("GROUP_AVG_RETURN")
        if current_avg is None or prior_avg is None:
            raise store.Conflict("missing group speed mean")
        elapsed = (
            max(snapshot.source_times.values()) - max(previous.source_times.values())
        ).total_seconds()
        with localcontext() as ctx:
            ctx.prec = 28
            speed = decimal_string(
                (Decimal(current_avg) - Decimal(prior_avg)) * 60 / Decimal(str(elapsed))
            )
        snapshot = snapshot.model_copy(
            update={
                "metrics": {**snapshot.metrics, "GROUP_RETURN_SPEED": speed},
                "speed_refs": tuple(
                    r for i in sorted(previous.input_refs) for r in previous.input_refs[i]
                ),
            }
        )
    return snapshot


def resolve_clock_ttl_proof(
    market: Connection[Any],
    payload: store.Imported,
    group: StockGroup,
    frame: Frame,
    previous: Frame | None,
    info: dict[str, dict[str, Any]],
    now: datetime,
) -> None:
    check_clock_ttl_binding(payload, frame, previous)
    proof = frame.clock_ttl_proof
    if proof is not None:
        check_policy(payload, group, frame.policy)
        if frame.approval_hash != payload.graph.approval_hash():
            raise store.Conflict("group clock TTL proof graph binding")
        # Re-check the immutable candidate at Clock as_of, not the live
        # head or collector-health table. Only admission checks live state.
        candidate = frame.model_copy(
            update={"reason": "ready", "pairs": proof.pairs, "clock_ttl_proof": None}
        )
        if resolve(market, group, candidate, info, now) is None:
            raise store.Conflict("group clock TTL proof originals unavailable")


def step(
    payload: store.Imported,
    group: StockGroup,
    state: RunState,
    frame: Frame,
    snapshot: CommittedGroupSnapshot | None,
    *,
    previous: Frame | None = None,
) -> tuple[RunState, GroupSequenceResult]:
    check_policy(payload, group, frame.policy)
    if frame.approval_hash != payload.graph.approval_hash() or frame.run_id != state.run_id:
        raise store.Conflict("group frame graph binding mismatch")
    check_clock_ttl_binding(payload, frame, previous)
    if frame.clock_ttl_proof is not None and (
        previous is None
        or (state.evaluation_seq, state.evaluation_at) != (previous.ordinal, previous.policy.as_of)
        or boundary(payload.graph, state, frame.policy.as_of) != (False, True, False)
        or not clock.needed(payload.graph, state, frame.policy.as_of, invalidate=False)
    ):
        raise store.Conflict("group clock TTL proof requires a same-session latch deadline")
    digest = canonical_sha256(frame.model_dump(mode="json"))
    if (frame.refresh_generation is None) != (frame.refresh_reason is None) or (
        frame.refresh_generation
        and (
            frame.reason != "unknown"
            or snapshot is not None
            or frame.pairs
            or frame.speed_prior
            or frame.discontinuity
            or frame.invalidate
        )
    ):
        raise store.Conflict("invalid group refresh frame")
    if frame.discontinuity is not None:
        if frame.reason != "ready" or snapshot is None:
            raise store.Conflict("discontinuity requires a ready market frame")
        state = state.model_copy(update={"memory": {}})
    if frame.reason == "clock":
        if snapshot is not None or frame.pairs:
            raise store.Conflict("clock cannot contain new observations")
        result = clock.transition(
            payload.graph, state, frame.policy.as_of, invalidate=frame.invalidate is True
        )
    else:
        if frame.invalidate is not None:
            raise store.Conflict("market frame has clock-only flag")
        event = CommittedGroupEvaluation(
            event_id=digest, evaluation_at=frame.policy.as_of, observations=(), snapshot=snapshot
        )
        result = evaluate(
            payload.graph, state, event, groups={(group.group_id, group.version): group}
        )
        if frame.refresh_generation:
            result = result.model_copy(
                update={
                    "state": result.state.model_copy(update={"memory": {}}),
                    "source_quality_ok": False,
                    "nodes": {
                        n.node_id: NodeResult(
                            raw=Truth.UNKNOWN, effective=Truth.UNKNOWN, reason="refresh_rejected"
                        )
                        for n in payload.graph.nodes
                    },
                }
            )
    if (
        result.new_intents
        or result.refresh_requests
        or result.state.stopped
        or result.state.evaluation_seq != frame.ordinal
    ):
        raise store.Conflict("group condition side effect")
    return result.state, GroupSequenceResult(
        run_id=frame.run_id,
        request_id=frame.request_id,
        ordinal=frame.ordinal,
        as_of=frame.policy.as_of,
        reason=frame.reason,
        frame_hash=digest,
        result_hash=canonical_sha256(result.model_dump(mode="json")),
        source_quality_ok=result.source_quality_ok,
        nodes={k: v.model_copy(update={"value": None}) for k, v in result.nodes.items()},
        refresh_generation=frame.refresh_generation,
        refresh_reason=frame.refresh_reason,
    )


def chain_start(previous_hash: str | None) -> str:
    return canonical_sha256(["committed-group-segment-v1", previous_hash])


def chain_next(chain: str, ordinal: int, frame_hash: str, result_hash: str) -> str:
    return canonical_sha256([chain, ordinal, frame_hash, result_hash])


def checked_frame(row: tuple[Any, ...], run_id: str, auth_version: int) -> Frame:
    frame = Frame.model_validate(row[4])
    check_clock_ttl_shape(frame)
    if row[2] != auth_version:
        raise PermissionDenied("group sequence authority changed")
    if (
        (row[0], row[1], row[3]) != (frame.ordinal, frame.request_id, frame.policy.as_of)
        or frame.run_id != run_id
        or canonical_sha256(row[4]) != row[5]
        or frame.model_dump(mode="json") != row[4]
    ):
        raise store.Conflict("group sequence frame integrity")
    return frame


def history_rows(mode: Connection[Any], run_id: str, start: int, end: int) -> list[tuple[Any, ...]]:
    if not 0 <= end - start <= CHECKPOINT_INTERVAL:
        raise store.Conflict("group replay segment capacity")
    rows = mode.execute(
        "SELECT ordinal,request_id,auth_version,as_of,frame,frame_hash,result_hash "
        "FROM workflow.committed_group_history WHERE run_id=%s AND ordinal>%s AND ordinal<=%s "
        "ORDER BY ordinal",
        (run_id, start, end),
    ).fetchall()
    if len(rows) != end - start or any(r[0] != i for i, r in enumerate(rows, start + 1)):
        raise store.Conflict("group history gap")
    for row in rows:
        refresh.verify_outcome(mode, Frame.model_validate(row[4]))
    return rows


def read_anchor(mode: Connection[Any], run_id: str, through: int) -> tuple[Anchor, str] | None:
    row = mode.execute(
        "SELECT ordinal,anchor,anchor_hash FROM workflow.committed_group_anchors "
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
        or anchor.model_dump(mode="json") != row[1]
        or canonical_sha256(row[1]) != row[2]
        or (anchor.last_ready_ordinal is None) != (anchor.last_ready_hash is None)
        or (
            anchor.last_ready_ordinal is not None
            and not 1 <= anchor.last_ready_ordinal <= anchor.ordinal
        )
    ):
        raise store.Conflict("group checkpoint integrity")
    return anchor, str(row[2])


def restore_anchor(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    group: StockGroup,
    anchor: Anchor,
    auth_version: int,
    info: dict[str, dict[str, Any]],
    now: datetime,
) -> tuple[RunState, checkpoint.Pool, Frame, Frame | None]:
    previous = read_anchor(mode, anchor.run_id, anchor.ordinal - 1)
    if (anchor.previous_ordinal, anchor.previous_hash) != (
        (previous[0].ordinal, previous[1]) if previous else (0, None)
    ):
        raise store.Conflict("group checkpoint previous binding")
    chain = chain_start(anchor.previous_hash)
    last_ready = previous[0].last_ready_ordinal if previous else None
    last_ready_hash = previous[0].last_ready_hash if previous else None
    rows = history_rows(mode, anchor.run_id, anchor.previous_ordinal, anchor.ordinal)
    preceding: Frame | None = None
    proof_priors: set[int] = set()
    for row in rows:
        frame = checked_frame(row, anchor.run_id, auth_version)
        if frame.clock_ttl_proof is not None:
            if preceding is None and previous is not None:
                # The proof can start a segment, immediately after a ready
                # frame that sealed the preceding checkpoint.
                prior_row = history_rows(
                    mode, anchor.run_id, anchor.previous_ordinal - 1, anchor.previous_ordinal
                )[0]
                if prior_row[5:7] != (previous[0].frame_hash, previous[0].result_hash):
                    raise store.Conflict("group clock TTL proof previous checkpoint binding")
                preceding = checked_frame(prior_row, anchor.run_id, auth_version)
            resolve_clock_ttl_proof(market, payload, group, frame, preceding, info, now)
            proof_priors.add(frame.clock_ttl_proof.prior_ordinal)
        if frame.pairs:
            last_ready, last_ready_hash = frame.ordinal, row[5]
        chain = chain_next(chain, row[0], row[5], row[6])
        preceding = frame
    if (
        chain != anchor.segment_hash
        or (rows[-1][5], rows[-1][6]) != (anchor.frame_hash, anchor.result_hash)
        or (last_ready, last_ready_hash) != (anchor.last_ready_ordinal, anchor.last_ready_hash)
    ):
        raise store.Conflict("group checkpoint segment mismatch")
    frame = checked_frame(rows[-1], anchor.run_id, auth_version)
    check_policy(payload, group, frame.policy)
    if frame.approval_hash != payload.graph.approval_hash():
        raise store.Conflict("group checkpoint graph mismatch")
    ordinals = {link.ordinal for link in anchor.state.links}
    if len(ordinals) > MAX_CHECKPOINT_REFS or any(i > anchor.ordinal for i in ordinals):
        raise store.Conflict("group checkpoint reference capacity")
    pool: checkpoint.Pool = {}
    ready_frame = None
    for ordinal in sorted(
        ordinals | proof_priors | {anchor.ordinal} | ({last_ready} if last_ready else set())
    ):
        row = history_rows(mode, anchor.run_id, ordinal - 1, ordinal)[0]
        origin = checked_frame(row, anchor.run_id, auth_version)
        check_policy(payload, group, origin.policy)
        if origin.approval_hash != frame.approval_hash or origin.policy.as_of > frame.policy.as_of:
            raise store.Conflict("group checkpoint evidence binding")
        snapshot = resolve(market, group, origin, info, now)
        if ordinal in ordinals:
            if snapshot is None:
                raise store.Conflict("group checkpoint evidence unavailable")
            pool[ordinal] = snapshot
        if ordinal == last_ready:
            if snapshot is None or row[5] != last_ready_hash:
                raise store.Conflict("group checkpoint last ready mismatch")
            ready_frame = origin
    state = checkpoint.unpack(payload.graph, group, anchor.state, pool)
    if (state.run_id, state.evaluation_seq, state.evaluation_at) != (
        anchor.run_id,
        anchor.ordinal,
        frame.policy.as_of,
    ):
        raise store.Conflict("group checkpoint state binding")
    return state, pool, frame, ready_frame


def build_anchor(
    payload: store.Imported,
    group: StockGroup,
    state: RunState,
    pool: checkpoint.Pool,
    frame: Frame,
    result: GroupSequenceResult,
    previous_ordinal: int,
    previous_hash: str | None,
    chain: str,
    last_ready: Frame | None,
) -> Anchor:
    packed = checkpoint.pack(payload.graph, group, state, pool)
    refs = {link.ordinal for link in packed.links}
    if (
        len(refs) > MAX_CHECKPOINT_REFS
        or checkpoint.unpack(payload.graph, group, packed, {i: pool[i] for i in refs}) != state
    ):
        raise store.Conflict("group checkpoint roundtrip")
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
        "INSERT INTO workflow.committed_group_anchors(run_id,ordinal,anchor,anchor_hash) "
        "VALUES (%s,%s,%s,%s)",
        (anchor.run_id, anchor.ordinal, Jsonb(raw), canonical_sha256(raw)),
    )


def require_group_lane(mode: Connection[Any], run_id: str) -> None:
    if mode.execute(
        "SELECT 1 FROM workflow.market_ingress_runs WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.event_inbox WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.clock_schedules WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.market_captures WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.committed_mixed_history WHERE run_id=%s LIMIT 1",
        (run_id, run_id, run_id, run_id, run_id),
    ).fetchone():
        raise store.Conflict("mixed group evaluation lane")


def history_size(mode: Connection[Any], run_id: str, auth_version: int) -> int:
    totals = mode.execute(
        "SELECT count(*),COALESCE(max(ordinal),0),min(auth_version),max(auth_version) "
        "FROM workflow.committed_group_history WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    assert totals is not None
    count, maximum, first_auth, last_auth = totals
    if count != maximum or maximum > MAX_FRAMES:
        raise store.Conflict("group ledger ordinal gap")
    if count and (first_auth, last_auth) != (auth_version, auth_version):
        raise PermissionDenied("group sequence authority changed")
    return int(maximum)


def replay(
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    auth_version: int,
    request_id: str,
    *,
    policy: GroupPolicy | None = None,
    clock_only: bool = False,
    automatic: bool = False,
    refresh_audit: bool = False,
) -> GroupSequenceResult | None:
    if (clock_only and automatic) or ((clock_only or automatic) and policy is not None):
        raise ValueError("worker derives its policy from committed history")
    payload, fixture = store._run(mode, owner, run_id, digest)
    group = definition(payload)
    append = policy is not None or clock_only or automatic
    if append and (fixture.stopped or fixture.evaluation_seq):
        raise store.Conflict("group sequence requires fresh active run")
    require_group_lane(mode, run_id)
    if policy is not None:
        check_policy(payload, group, policy)
    managed = mode.execute(
        "SELECT auth_version,policy_hash,refresh_audit FROM workflow.committed_group_workers "
        "WHERE run_id=%s",
        (run_id,),
    ).fetchone()
    if automatic and managed is None:
        raise store.Conflict("group worker not enrolled")
    if automatic and managed is not None and managed[2] != refresh_audit:
        raise store.Conflict("group refresh enrollment mismatch")
    if managed is not None and append:
        if managed[0] != auth_version:
            raise PermissionDenied("group worker authority changed")
        if policy is not None:
            raise store.Conflict("managed group requires worker evaluation")
    now = market_snapshot(market)
    info = bindings(market, group)
    maximum = history_size(mode, run_id, auth_version)
    target = mode.execute(
        "SELECT ordinal FROM workflow.committed_group_history WHERE run_id=%s AND request_id=%s",
        (run_id, request_id),
    ).fetchone()
    if target is None and not append:
        raise KeyError("group sequence request not found")
    end = target[0] if target else maximum
    base = read_anchor(mode, run_id, end - 1 if target or (automatic and refresh_audit) else end)
    previous_ordinal = base[0].ordinal if base else 0
    previous_hash = base[1] if base else None
    chain = chain_start(previous_hash)
    state = RunState(run_id=run_id)
    previous = None
    previous_result: GroupSequenceResult | None = None
    last_ready = None
    pool: checkpoint.Pool = {}
    if base:
        state, pool, previous, last_ready = restore_anchor(
            mode, market, payload, group, base[0], auth_version, info, now
        )
    rows = history_rows(mode, run_id, previous_ordinal, end)
    for row in rows:
        frame = checked_frame(row, run_id, auth_version)
        resolve_clock_ttl_proof(market, payload, group, frame, previous, info, now)
        snapshot = resolve(market, group, frame, info, now)
        state, result = step(payload, group, state, frame, snapshot, previous=previous)
        previous_result = result
        if (result.frame_hash, result.result_hash) != (row[5], row[6]):
            raise store.Conflict("group sequence replay mismatch")
        chain = chain_next(chain, frame.ordinal, result.frame_hash, result.result_hash)
        if snapshot is not None:
            pool[frame.ordinal] = snapshot
        previous = frame
        if frame.pairs:
            last_ready = frame
        if frame.ordinal - previous_ordinal == CHECKPOINT_INTERVAL:
            anchor = build_anchor(
                payload,
                group,
                state,
                pool,
                frame,
                result,
                previous_ordinal,
                previous_hash,
                chain,
                last_ready,
            )
            saved_anchor = read_anchor(mode, run_id, frame.ordinal)
            if saved_anchor and saved_anchor[0].ordinal == frame.ordinal:
                if saved_anchor[0] != anchor:
                    raise store.Conflict("group checkpoint audit mismatch")
            elif target is None:
                # Seal a fully replayed legacy 0046 segment without changing its frames.
                insert_anchor(mode, anchor)
            previous_ordinal = frame.ordinal
            previous_hash = canonical_sha256(anchor.model_dump(mode="json"))
            chain = chain_start(previous_hash)
            pool = {i: pool[i] for i in {link.ordinal for link in anchor.state.links}}
        if frame.request_id == request_id:
            return result.model_copy(
                update={
                    "paths": path_audit.build(
                        payload.graph, {}, result.nodes, {}, state.reset_epoch
                    ),
                }
            )
    if clock_only or automatic:
        if previous is None:
            return None
        policy = previous.policy
        if managed is not None and managed[1] != policy.checksum():
            raise store.Conflict("group worker policy changed")
    assert policy is not None
    clock_recent = readiness.clock_recent(mode, run_id, store.db_now(mode)) if managed else False
    if previous and now <= previous.policy.as_of:
        if clock_only and managed and not clock_recent:
            raise readiness.ClockRecoveryPending("clock recovery requires increasing market time")
        if clock_only or automatic:
            return None
        raise store.Conflict("group evaluation time must increase")
    generation = refresh.pending(mode, run_id) if managed and managed[2] else None
    policy = policy.model_copy(update={"as_of": now})
    pairs: dict[str, PairRef] = {}
    if not (clock_only or automatic) or now - timedelta(days=1) <= policy.reference_at < now:
        view = price.preview_at(market, group, policy.reference_at, now)
        if view.quality == "committed_regular_prices":
            pairs = {
                i: PairRef(current=p.current, baseline=p.baseline) for i, p in view.pairs.items()
            }
    if managed and any(
        market.execute(
            "SELECT version FROM market.series_versions WHERE series_id=%s",
            (pair.current.series_id,),
        ).fetchone()
        != (pair.current.series_version,)
        for pair in pairs.values()
    ):
        # A committed late revision can advance the series ledger without
        # advancing the latest pointer. Do not admit that older current pair.
        pairs = {}
    invalidate = False
    discontinuity = False
    clock_ttl_proof: ClockTTLProof | None = None
    if last_ready and pairs:
        discontinuity = any(
            new.baseline != last_ready.pairs[i].baseline
            or not 0 <= new.current.series_version - last_ready.pairs[i].current.series_version <= 1
            or (
                new.current != last_ready.pairs[i].current
                and new.current.source_event_at <= last_ready.pairs[i].current.source_event_at
            )
            for i, new in pairs.items()
        )
    if clock_only:
        # Clock must not adopt a newer price; require the last evaluated pair
        # to still be current and usable, otherwise invalidate continuity.
        invalidate = not last_ready or not pairs or pairs != last_ready.pairs
        if managed and last_ready and pairs and not discontinuity and clock_recent:
            # A new contiguous quote is not a gap while every old input is fresh.
            invalidate = any(
                not 0 <= (now - p.current.source_event_at).total_seconds() <= price.TTL
                for p in last_ready.pairs.values()
            )
        if managed and not clock_recent:
            invalidate = True
        if (
            invalidate
            and managed
            and clock_recent
            and generation is None
            and last_ready is not None
            and not discontinuity
            and supports_group_ttl_replacement(payload)
            and boundary(payload.graph, state, now) == (False, True, False)
        ):
            due = clock.needed(payload.graph, state, now, invalidate=False)
            if previous == last_ready and quiet_group_ttl_replacement(
                ((last_ready.pairs, pairs, last_ready.policy),), now
            ):
                if not due:
                    # The market lane owns this proven replacement.
                    return None
                clock_ttl_proof = ClockTTLProof(
                    schema_version=1,
                    prior_ordinal=last_ready.ordinal,
                    prior_frame_hash=canonical_sha256(last_ready.model_dump(mode="json")),
                    pairs=pairs,
                )
                invalidate = False
            elif (
                not due
                and previous is not None
                and previous.clock_ttl_proof is not None
                and previous.clock_ttl_proof.prior_ordinal == last_ready.ordinal
                and previous.clock_ttl_proof.pairs == pairs
            ):
                # An already verified proof can wait for the market lane
                # only while that exact still-fresh candidate remains current.
                return None
        if not clock.needed(payload.graph, state, now, invalidate=invalidate):
            return None
        pairs = {}
    elif automatic and not clock_recent:
        return None
    elif automatic and generation is not None:
        # No group price transport is approved. Never substitute an old quote
        # or claim successful collection. Produce one auditable rejection.
        if clock.needed(payload.graph, state, now, invalidate=False):
            return None
        pairs = {}
    elif last_ready and pairs and last_ready.pairs == pairs:
        if automatic:
            return None
        if previous == last_ready:
            raise store.Conflict("no new group observation")
        # After a gap, the identical old pair cannot restore readiness.
        pairs = {}
    if (
        automatic
        and not clock_only
        and generation is None
        and not pairs
        and previous
        and (previous.reason == "unknown" or previous.invalidate is True)
    ):
        return None
    if maximum >= MAX_FRAMES:
        raise store.Conflict("group sequence capacity")
    frame = Frame(
        run_id=run_id,
        request_id=request_id,
        ordinal=maximum + 1,
        approval_hash=payload.graph.approval_hash(),
        group_checksum=group.checksum(),
        policy=policy,
        permissions={i: v["permission_version"] for i, v in info.items()},
        pairs=pairs,
        reason="clock" if clock_only else "ready" if pairs else "unknown",
        invalidate=True if clock_only and invalidate else None,
        discontinuity=True if not clock_only and pairs and discontinuity else None,
        clock_ttl_proof=clock_ttl_proof,
        refresh_generation=generation.generation if automatic and generation else None,
        refresh_reason=(
            "deadline"
            if store.db_now(mode) >= generation.deadline_at
            else "clock_or_input_discontinuity"
            if generation.parent_ordinal != state.evaluation_seq
            or generation.epoch != state.reset_epoch
            else "unsupported_group_transport"
        )
        if automatic and generation
        else None,
    )
    if speed_required(payload, group) and not discontinuity:
        frame = attach_speed(frame, previous)
    # Admission already verified these refs against the latest/head and
    # original payloads in this Market snapshot. Replay re-dereferences them.
    snapshot = resolve(market, group, frame, info, now)
    before = state
    state, result = step(payload, group, state, frame, snapshot, previous=previous)
    mode.execute(
        """INSERT INTO workflow.committed_group_history
           (run_id,request_id,ordinal,auth_version,as_of,frame,frame_hash,result_hash)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            run_id,
            request_id,
            frame.ordinal,
            auth_version,
            now,
            Jsonb(frame.model_dump(mode="json")),
            result.frame_hash,
            result.result_hash,
        ),
    )
    if frame.ordinal - previous_ordinal == CHECKPOINT_INTERVAL:
        if snapshot is not None:
            pool[frame.ordinal] = snapshot
        chain = chain_next(chain, frame.ordinal, result.frame_hash, result.result_hash)
        insert_anchor(
            mode,
            build_anchor(
                payload,
                group,
                state,
                pool,
                frame,
                result,
                previous_ordinal,
                previous_hash,
                chain,
                frame if frame.pairs else last_ready,
            ),
        )
    if frame.refresh_generation:
        refresh.reject(mode, frame)
    elif clock_only and state.reset_epoch != before.reset_epoch:
        refresh.cancel(mode, run_id, "reset_epoch_changed")
    elif automatic and refresh_audit and previous is not None:
        refresh.queue(
            mode,
            payload,
            before,
            state,
            previous,
            frame,
            result,
            store.db_now(mode),
            previous_result,
        )
    return result.model_copy(
        update={
            "paths": path_audit.build(payload.graph, {}, result.nodes, {}, state.reset_epoch),
        }
    )
