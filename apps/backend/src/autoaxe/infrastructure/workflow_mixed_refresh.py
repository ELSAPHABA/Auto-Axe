"""Mixed refresh barrier. Market admission is idempotent and DB-only."""

from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import TYPE_CHECKING, Any

from psycopg import Connection

from autoaxe.application import workflow_refresh as dispatch
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import (
    GroupMemberNode,
    Hash,
    IndicatorNode,
    IntentNode,
    Memory,
    NodeResult,
    RunState,
    Truth,
    group_pins,
)
from autoaxe.domain.workflow_refresh_scope import (
    Path,
    Source,
    Trace,
    active_scope,
    composite_hits,
    refresh_targets,
    related_paths,
)
from autoaxe.infrastructure import workflow_market as market_view

if TYPE_CHECKING:
    from autoaxe.infrastructure.workflow_mixed_sequence import Frame
    from autoaxe.infrastructure.workflow_store import Imported


class Waiting(ValueError):
    """A pending generation fences normal event evaluation."""


class Generation(Model):
    generation: Hash
    parent_ordinal: int
    frame_hash: Hash
    epoch: int
    targets: tuple[Id, ...]
    created_at: Time
    deadline_at: Time


def source_series(node: Source, frame: "Frame") -> set[str]:
    if isinstance(node, IndicatorNode):
        return {node.config.series_id}
    return {
        pair.current.series_id
        for pin in group_pins(node)
        for g in frame.groups
        if g.group_checksum == pin.group_checksum and g.policy.checksum() == pin.policy_checksum
        for pair in g.pairs.values()
    }


def current_ids(frame: "Frame") -> dict[str, str]:
    return {
        **{k: v.observation_id for k, v in frame.scalars.items()},
        **{
            p.current.series_id: p.current.observation_id
            for g in frame.groups
            for p in g.pairs.values()
        },
    }


def prior_memory(state: RunState, path: Path) -> Memory | None:
    current = state
    for call in path[:-1]:
        child = current.children.get(call)
        if child is None:
            return None
        current = child
    return current.memory.get(path[-1])


def was_true(node: Source, memory: Memory | None, member_count: int) -> bool:
    if memory is None:
        return False
    if not isinstance(node, GroupMemberNode):
        return memory.last_raw == Truth.TRUE
    cfg = node.config
    if len(memory.members) != member_count or not member_count:
        return False
    minimum = (
        member_count
        if cfg.aggregation == "ALL"
        else 1
        if cfg.aggregation == "ANY"
        else cfg.minimum
        if cfg.aggregation == "N_OF_M"
        else int(
            (Decimal(cfg.percentage) * member_count / 100).to_integral_value(rounding=ROUND_CEILING)
        )
    )
    return sum(m.last_raw == Truth.TRUE for m in memory.members.values()) >= minimum


def select(
    payload: "Imported",
    prior: RunState,
    state: RunState,
    previous: "Frame",
    frame: "Frame",
    nodes: dict[str, NodeResult],
    trace: Trace,
    *,
    previous_nodes: dict[str, NodeResult] | None = None,
    previous_trace: Trace | None = None,
    excluded: frozenset[str] = frozenset(),
) -> tuple[dict[Path, str], dict[Path, set[str]], dict[Path, set[Path]]]:
    if (
        previous.reason != "ready"
        or frame.reason != "ready"
        or frame.discontinuity
        or prior.reset_epoch != state.reset_epoch
    ):
        return {}, {}, {}
    old, current = current_ids(previous), current_ids(frame)
    advanced = {s for s in current if current[s] != old.get(s) and s not in excluded}
    # When processing a collection response, only original advances outside
    # the parent request can be independent achievements.
    if not advanced:
        return {}, {}, {}
    sources, links = active_scope(
        payload.graph,
        {(g.workflow_id, g.workflow_version): g for g in payload.children},
        nodes,
        trace,
    )
    series = {p: source_series(n, frame) for p, n in sources.items()}
    hits = {}
    for path in sources:
        result = trace[path[:-1]].nodes[path[-1]] if len(path) > 1 else nodes[path[-1]]
        memory = prior_memory(prior, path)
        if (
            result.raw != Truth.TRUE
            or result.effective != Truth.TRUE
            or not result.input_refs
            or not series[path]
            or not any(s in advanced and current.get(s) in result.input_refs for s in series[path])
            or was_true(sources[path], memory, len(series[path]))
        ):
            continue
        hits[path] = canonical_sha256(
            [
                "mixed-refresh-hit-v1",
                frame.run_id,
                state.reset_epoch,
                path,
                result.input_refs,
            ]
        )
    for path, result in composite_hits(
        payload.graph,
        {(g.workflow_id, g.workflow_version): g for g in payload.children},
        nodes,
        trace,
        previous_nodes or {},
        previous_trace or {},
        links,
        set(hits),
        {current[s] for s in advanced},
        excluded_refs=frozenset(
            current[s] for s in excluded if s in current and current[s] != old.get(s)
        ),
    ).items():
        hits[path] = canonical_sha256(
            ["mixed-composite-hit-v1", frame.run_id, state.reset_epoch, path, result.input_refs]
        )
    return hits, series, links


def queue(
    mode: Connection[Any],
    payload: "Imported",
    prior: RunState,
    state: RunState,
    previous: "Frame",
    frame: "Frame",
    nodes: dict[str, NodeResult],
    trace: Trace,
    frame_hash: str,
    now: datetime,
    *,
    previous_nodes: dict[str, NodeResult] | None = None,
    previous_trace: Trace | None = None,
    excluded: frozenset[str] = frozenset(),
    action_mode: bool = False,
) -> tuple[str, set[Path]] | None:
    hits, series, links = select(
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
    if not hits:
        return None
    seen = {
        r[0]
        for r in mode.execute(
            "SELECT trigger_key FROM workflow.committed_mixed_refresh_hits "
            "WHERE run_id=%s AND trigger_key=ANY(%s)",
            (frame.run_id, list(hits.values())),
        ).fetchall()
    }
    hits = {p: k for p, k in hits.items() if k not in seen}
    if not hits:
        return None
    relevant = related_paths(links, set(hits))
    old, current = current_ids(previous), current_ids(frame)
    advanced = {s for s in current if current[s] != old.get(s) and s not in excluded}
    targets = sorted(refresh_targets(series, links, set(hits), advanced))
    if not targets and not (
        action_mode
        and any(
            isinstance(n, IntentNode)
            and (n.node_id,) in relevant
            and nodes[n.node_id].effective == Truth.TRUE
            for n in payload.graph.nodes
        )
    ):
        return None
    if frame_hash != canonical_sha256(frame.model_dump(mode="json")):
        raise ValueError("mixed refresh frame hash mismatch")
    generation = queue_keys(
        mode,
        frame,
        state.reset_epoch,
        set(hits.values()),
        set(targets),
        now,
        payload.graph.risk.refresh_timeout_seconds,
        allow_empty=action_mode,
    )
    assert generation is not None
    return generation, relevant


def queue_keys(
    mode: Connection[Any],
    frame: "Frame",
    epoch: int,
    hits: set[str],
    target_set: set[str],
    now: datetime,
    timeout: int,
    *,
    allow_empty: bool = False,
) -> str | None:
    if not hits or (not target_set and not allow_empty):
        return None
    if len(hits) > 300 or len(target_set) > 96:
        raise ValueError("mixed deferred refresh capacity")
    keys, targets = sorted(hits), sorted(target_set)
    frame_hash = canonical_sha256(frame.model_dump(mode="json"))
    generation = canonical_sha256(
        ["mixed-refresh-v1", frame.run_id, epoch, frame_hash, keys, targets]
    )
    mode.execute(
        """INSERT INTO workflow.committed_mixed_refresh
           (run_id,generation,parent_ordinal,frame_hash,epoch,trigger_keys,targets,created_at,deadline_at)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            frame.run_id,
            generation,
            frame.ordinal,
            frame_hash,
            epoch,
            keys,
            targets,
            now,
            now + timedelta(seconds=timeout),
        ),
    )
    for key in keys:
        mode.execute(
            "INSERT INTO workflow.committed_mixed_refresh_hits VALUES (%s,%s,%s)",
            (frame.run_id, key, generation),
        )
    return generation


def pending(mode: Connection[Any], run_id: str) -> Generation | None:
    rows = mode.execute(
        """SELECT g.generation,g.parent_ordinal,g.frame_hash,g.epoch,g.targets,
                  g.created_at,g.deadline_at,h.frame_hash,g.trigger_keys,h.frame,w.intent_enabled
           FROM workflow.committed_mixed_refresh g
           JOIN workflow.committed_mixed_workers w ON w.run_id=g.run_id
           JOIN workflow.committed_mixed_history h
             ON (h.run_id,h.ordinal)=(g.run_id,g.parent_ordinal)
           LEFT JOIN workflow.committed_mixed_refresh_outcomes o
             ON (o.run_id,o.generation)=(g.run_id,g.generation)
           WHERE g.run_id=%s AND o.generation IS NULL LIMIT 2""",
        (run_id,),
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("multiple mixed refresh generations")
    r = rows[0]
    if (
        r[2] != canonical_sha256(r[9])
        or (not r[4] and not r[10])
        or r[2] != r[7]
        or r[0]
        != canonical_sha256(
            [
                "mixed-refresh-v1",
                run_id,
                r[3],
                r[2],
                r[8],
                r[4],
            ]
        )
    ):
        raise ValueError("mixed refresh binding mismatch")
    return Generation(
        generation=r[0],
        parent_ordinal=r[1],
        frame_hash=r[2],
        epoch=r[3],
        targets=tuple(r[4]),
        created_at=r[5],
        deadline_at=r[6],
    )


def progress(
    market: Connection[Any],
    writer: Connection[Any] | None,
    generation: Generation,
    scope: frozenset[str],
    deps: dict[str, tuple[str, int]],
    as_of: datetime,
    now: datetime,
) -> str:
    if now >= generation.deadline_at:
        return "deadline"
    if not generation.targets:
        # Still requires an independent followup capture and action risk gate.
        return "ready"
    if writer is None:
        raise Waiting("mixed refresh dispatch configuration unavailable")
    if not set(generation.targets) <= scope & deps.keys():
        return "unsupported_target"
    points = [
        market_view.read_point(market, sid, {deps[sid][0]}, deps[sid][1], as_of)
        for sid in generation.targets
    ]
    if not all(dispatch.eligible(p, scope, refresh_ready=True) for p in points):
        return "unsupported_or_denied"
    receipts = [
        dispatch.admit(
            writer,
            p,
            scope,
            canonical_sha256(["mixed-refresh-admission-v1", generation.generation, p.series_id]),
            refresh_ready=True,
        )
        for p in points
    ]
    if any(r.decision == "blocked" for r in receipts):
        return "dispatch_blocked"
    if any(dispatch.waiting(writer, r, as_of, snapshot=market) for r in receipts):
        return "waiting"
    return (
        "ready"
        if all(dispatch.completed(writer, r, as_of, snapshot=market) for r in receipts)
        else "dispatch_failed"
    )


def finish(
    mode: Connection[Any],
    run_id: str,
    generation: Generation,
    status: str,
    reason: str,
    ordinal: int | None,
) -> None:
    mode.execute(
        "INSERT INTO workflow.committed_mixed_refresh_outcomes VALUES (%s,%s,%s,%s,%s)",
        (run_id, generation.generation, status, reason, ordinal),
    )
