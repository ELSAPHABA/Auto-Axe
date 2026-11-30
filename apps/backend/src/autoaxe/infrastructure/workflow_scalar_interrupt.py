"""Bounded independent original-reference replay for scalar stateful Stop paths.

No persisted numerical memory. A full bounded prefix is verified under the
mode run lock before admitting another observation. Capacity is fail-closed.
"""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_committed_actions import stateful_stop, stop_graphs
from autoaxe.domain.workflow_committed_clock import boundary
from autoaxe.domain.workflow_core import (
    CommittedMixedEvaluation,
    Graph,
    Hash,
    IndicatorNode,
    NodeResult,
    RunState,
    Truth,
    evaluate,
    validate_dependencies,
)
from autoaxe.infrastructure import workflow_mixed_preview as mixed
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied

MAX_FRAMES = 64


class Frame(Model):
    run_id: Id
    stop_id: Id
    ordinal: int
    as_of: Time
    approval_hash: Hash
    authority_hash: Hash
    auth_version: int
    refs: dict[Id, sequence.ScalarRef]
    reason: Literal["ready", "unknown"]
    previous_hash: Hash | None


def advance(
    market: Connection[Any],
    graph: Graph,
    workflows: dict[tuple[str, int], Graph],
    deps: dict[str, tuple[str, int]],
    state: RunState,
    previous: Frame | None,
    frame: Frame,
    now: datetime,
) -> tuple[RunState, NodeResult, str]:
    if (
        frame.as_of > now
        or (frame.reason == "ready" and frame.refs.keys() != deps.keys())
        or (frame.reason == "unknown" and frame.refs)
        or (previous is not None and frame.as_of <= previous.as_of)
    ):
        raise store.Conflict("scalar interrupt frame integrity")
    observations = tuple(
        sequence.scalar_value(market, ref, *deps[sid], frame.as_of, now)
        for sid, ref in sorted(frame.refs.items())
        if ref.series_id == sid
    )
    if len(observations) != len(frame.refs):
        raise store.Conflict("scalar interrupt source binding")
    if previous is not None:
        gap = previous.reason != "ready" or frame.reason != "ready"
        if not gap:
            for sid, old in previous.refs.items():
                new = frame.refs[sid]
                if (
                    new.series_version < old.series_version
                    or new.source_event_at < old.source_event_at
                    or (new.series_version == old.series_version and new != old)
                ):
                    raise store.Conflict("scalar interrupt source regression")
                gap |= (
                    new.series_version - old.series_version > 1
                    or (new != old and new.source_event_at <= old.source_event_at)
                    or (frame.as_of - old.source_event_at).total_seconds() > deps[sid][1]
                )
        gap |= boundary(graph, state, frame.as_of)[2]
        if gap:
            state = state.model_copy(update={"memory": {}, "children": {}})
    digest = canonical_sha256(frame.model_dump(mode="json"))
    result = evaluate(
        graph,
        state,
        CommittedMixedEvaluation(
            event_id=digest,
            evaluation_at=frame.as_of,
            observations=observations,
            snapshots=(),
        ),
        workflows=workflows,
    )
    if (
        result.new_intents
        or result.refresh_requests
        or result.state.stopped
        or result.state.evaluation_seq != frame.ordinal
    ):
        raise store.Conflict("scalar interrupt replay side effect")
    node = result.nodes[frame.stop_id]
    return result.state, node, canonical_sha256(result.model_dump(mode="json"))


def poll(
    mode: Connection[Any],
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    auth_version: int,
    authority: str,
    capture: mixed.Capture | None,
    deps: dict[str, tuple[str, int]],
    now: datetime,
) -> dict[str, NodeResult]:
    children = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    results = {}
    for stop_id, graph in stop_graphs(payload.graph, children, allow_scalar_stateful=True).items():
        if not stateful_stop(graph, children):
            continue
        referenced = validate_dependencies(graph, children)
        workflows = {(g.workflow_id, g.workflow_version): g for g in referenced}
        series = {
            n.config.series_id
            for g in (graph, *referenced)
            for n in g.nodes
            if isinstance(n, IndicatorNode)
        }
        required = {sid: deps[sid] for sid in series}
        rows = mode.execute(
            "SELECT ordinal,as_of,frame,frame_hash,result_hash "
            "FROM workflow.committed_scalar_interrupt_history "
            "WHERE run_id=%s AND stop_id=%s ORDER BY ordinal LIMIT %s",
            (run_id, stop_id, MAX_FRAMES + 1),
        ).fetchall()
        if len(rows) > MAX_FRAMES:
            raise store.Conflict("scalar interrupt history capacity")
        state = RunState(run_id=canonical_sha256([run_id, "scalar-interrupt", stop_id]))
        previous = None
        last_hash = None
        last_node = None
        for ordinal, row in enumerate(rows, 1):
            frame = Frame.model_validate(row[2])
            if (
                (frame.run_id, frame.stop_id, frame.ordinal, frame.as_of)
                != (run_id, stop_id, ordinal, row[1])
                or row[0] != ordinal
                or frame.previous_hash != last_hash
                or frame.model_dump(mode="json") != row[2]
                or canonical_sha256(row[2]) != row[3]
            ):
                raise store.Conflict("scalar interrupt ledger integrity")
            if (frame.approval_hash, frame.authority_hash, frame.auth_version) != (
                payload.graph.approval_hash(),
                authority,
                auth_version,
            ):
                raise PermissionDenied("scalar interrupt authority changed")
            state, last_node, result_hash = advance(
                market, graph, workflows, required, state, previous, frame, now
            )
            if result_hash != row[4] or last_node.effective == Truth.TRUE:
                raise store.Conflict("scalar interrupt historical result mismatch or unstopped run")
            previous, last_hash = frame, row[3]
        refs = {}
        if capture is not None:
            ready_ids = {o.series_id for o in capture.observations}
            for ref in capture.evidence:
                sid = ref.get("series_id")
                if sid in required and sid in ready_ids:
                    refs[sid] = sequence.ScalarRef.model_validate(
                        {k: ref[k] for k in sequence.ScalarRef.model_fields}
                    )
        reason: Literal["ready", "unknown"] = "ready" if refs.keys() == series else "unknown"
        if reason == "unknown":
            refs = {}
        if previous is not None:
            if now < previous.as_of:
                raise store.Conflict("scalar interrupt time regression")
            if now == previous.as_of or (
                previous.refs == refs
                and previous.reason == reason
                and not boundary(graph, state, now)[2]
            ):
                assert last_node is not None
                if now == previous.as_of and (previous.refs != refs or previous.reason != reason):
                    raise store.Conflict("scalar interrupt conflicting same-time snapshot")
                results[stop_id] = last_node
                continue
        if len(rows) >= MAX_FRAMES:
            raise store.Conflict("scalar interrupt history capacity; checkpoint required")
        current = Frame(
            run_id=run_id,
            stop_id=stop_id,
            ordinal=len(rows) + 1,
            as_of=now,
            approval_hash=payload.graph.approval_hash(),
            authority_hash=authority,
            auth_version=auth_version,
            refs=refs,
            reason=reason,
            previous_hash=last_hash,
        )
        _, node, result_hash = advance(
            market, graph, workflows, required, state, previous, current, now
        )
        raw = current.model_dump(mode="json")
        mode.execute(
            "INSERT INTO workflow.committed_scalar_interrupt_history "
            "(run_id,stop_id,ordinal,as_of,frame,frame_hash,result_hash) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (run_id, stop_id, current.ordinal, now, Jsonb(raw), canonical_sha256(raw), result_hash),
        )
        results[stop_id] = node
        if node.effective == Truth.TRUE:
            # The remaining paths need not advance once this run must stop.
            break
    return results


def terminal_links(
    mode: Connection[Any], run_id: str, results: dict[str, NodeResult], now: datetime
) -> dict[str, dict[str, Any]]:
    """Bind a newly achieved stateful Stop to its immutable terminal frame."""
    links = {}
    for stop_id, node in results.items():
        if node.effective != Truth.TRUE:
            continue
        row = mode.execute(
            "SELECT ordinal,as_of,frame_hash,result_hash "
            "FROM workflow.committed_scalar_interrupt_history "
            "WHERE run_id=%s AND stop_id=%s ORDER BY ordinal DESC LIMIT 1",
            (run_id, stop_id),
        ).fetchone()
        if row is None or row[1] != now:
            raise store.Conflict("scalar interrupt terminal evidence missing")
        links[stop_id] = {"ordinal": row[0], "frame_hash": row[2], "result_hash": row[3]}
    return links
