"""Private, bounded, reference-replayed regular-price condition history."""

from datetime import datetime
from decimal import Decimal, localcontext
from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.equity_calendar import load_calendar
from autoaxe.domain.equity_price import MAPPING, SOURCE, session
from autoaxe.domain.stock_groups import GroupPolicy, Id, Model, StockGroup, Time, calculate_metrics
from autoaxe.domain.types import decimal_string
from autoaxe.domain.volume import NEW_YORK
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import (
    CommittedGroupEvaluation,
    CommittedGroupSnapshot,
    GroupMemberNode,
    GroupNode,
    Hash,
    NodeResult,
    RunState,
    evaluate,
    group_pins,
    supports_committed_group,
)
from autoaxe.infrastructure import workflow_intraday_market as price
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied, gate
from autoaxe.infrastructure.workflow_market_ingress import market_snapshot

MAX_FRAMES = 32


class PairRef(Model):
    current: price.PriceRef
    baseline: price.PriceRef


class Frame(Model):
    run_id: Id
    request_id: Id
    ordinal: int
    approval_hash: Hash
    group_checksum: Hash
    policy: GroupPolicy
    permissions: dict[Id, int]
    pairs: dict[Id, PairRef]
    reason: Literal["ready", "unknown"]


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


def resolve(
    market: Connection[Any],
    group: StockGroup,
    frame: Frame,
    info: dict[str, dict[str, Any]],
    now: datetime,
) -> CommittedGroupSnapshot | None:
    if frame.permissions != {i: v["permission_version"] for i, v in info.items()}:
        raise PermissionDenied("group source permission version changed")
    at = frame.policy.as_of
    if at > now or frame.group_checksum != group.checksum():
        raise store.Conflict("group frame binding mismatch")
    if frame.reason == "unknown":
        if frame.pairs:
            raise store.Conflict("unknown group frame contains references")
        return None
    if frame.pairs.keys() != info.keys():
        raise store.Conflict("incomplete group frame")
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
    return CommittedGroupSnapshot(
        group_id=group.group_id,
        version=group.version,
        group_checksum=group.checksum(),
        policy=frame.policy,
        input_refs=refs,
        source_times=times,
        returns=returns,
        metrics=metrics,
    )


def step(
    payload: store.Imported,
    group: StockGroup,
    state: RunState,
    frame: Frame,
    snapshot: CommittedGroupSnapshot | None,
) -> tuple[RunState, GroupSequenceResult]:
    check_policy(payload, group, frame.policy)
    if frame.approval_hash != payload.graph.approval_hash() or frame.run_id != state.run_id:
        raise store.Conflict("group frame graph binding mismatch")
    digest = canonical_sha256(frame.model_dump(mode="json"))
    event = CommittedGroupEvaluation(
        event_id=digest, evaluation_at=frame.policy.as_of, observations=(), snapshot=snapshot
    )
    result = evaluate(payload.graph, state, event, groups={(group.group_id, group.version): group})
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
    policy: GroupPolicy | None = None,
) -> GroupSequenceResult:
    payload, fixture = store._run(mode, owner, run_id, digest)
    group = definition(payload)
    append = policy is not None
    if append and (fixture.stopped or fixture.evaluation_seq):
        raise store.Conflict("group sequence requires fresh active run")
    if mode.execute(
        "SELECT 1 FROM workflow.market_ingress_runs WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.event_inbox WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.clock_schedules WHERE run_id=%s "
        "UNION ALL SELECT 1 FROM workflow.market_captures WHERE run_id=%s LIMIT 1",
        (run_id, run_id, run_id, run_id),
    ).fetchone():
        raise store.Conflict("mixed group evaluation lane")
    if policy is not None:
        check_policy(payload, group, policy)
    now = market_snapshot(market)
    info = bindings(market, group)
    rows = mode.execute(
        "SELECT ordinal,request_id,auth_version,as_of,frame,frame_hash,result_hash "
        "FROM workflow.committed_group_history WHERE run_id=%s ORDER BY ordinal",
        (run_id,),
    ).fetchall()
    state = RunState(run_id=run_id)
    previous = None
    last_ready = None
    found = None
    for expected, row in enumerate(rows, 1):
        frame = Frame.model_validate(row[4])
        if row[2] != auth_version:
            raise PermissionDenied("group sequence authority changed")
        if (row[0], row[1], row[3]) != (expected, frame.request_id, frame.policy.as_of):
            raise store.Conflict("group sequence ordinal mismatch")
        if frame.ordinal != expected or canonical_sha256(row[4]) != row[5]:
            raise store.Conflict("group sequence frame hash mismatch")
        snapshot = resolve(market, group, frame, info, now)
        state, result = step(payload, group, state, frame, snapshot)
        if (result.frame_hash, result.result_hash) != (row[5], row[6]):
            raise store.Conflict("group sequence replay mismatch")
        if frame.request_id == request_id:
            found = result
        previous = frame
        if frame.pairs:
            last_ready = frame
    if found is not None:
        return found
    if policy is None:
        raise KeyError("group sequence request not found")
    if len(rows) >= MAX_FRAMES:
        raise store.Conflict("group sequence capacity")
    if previous and now <= previous.policy.as_of:
        raise store.Conflict("group evaluation time must increase")
    policy = policy.model_copy(update={"as_of": now})
    view = price.preview_at(market, group, policy.reference_at, now)
    pairs = (
        {i: PairRef(current=p.current, baseline=p.baseline) for i, p in view.pairs.items()}
        if view.quality == "committed_regular_prices"
        else {}
    )
    if last_ready and pairs and last_ready.pairs == pairs:
        if previous == last_ready:
            raise store.Conflict("no new group observation")
        # After a gap, the identical old pair cannot restore readiness.
        pairs = {}
    frame = Frame(
        run_id=run_id,
        request_id=request_id,
        ordinal=len(rows) + 1,
        approval_hash=payload.graph.approval_hash(),
        group_checksum=group.checksum(),
        policy=policy,
        permissions={i: v["permission_version"] for i, v in info.items()},
        pairs=pairs,
        reason="ready" if pairs else "unknown",
    )
    snapshot = resolve(market, group, frame, info, now)
    _, result = step(payload, group, state, frame, snapshot)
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
    return result
