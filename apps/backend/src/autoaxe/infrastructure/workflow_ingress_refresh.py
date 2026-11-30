"""Run-locked ingress refresh journal. Only references cross the mode boundary."""

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from psycopg import Connection

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import IndicatorNode, NodeResult, RunState, Truth
from autoaxe.domain.workflow_refresh_scope import (
    Path,
    Trace,
    active_scope,
    composite_hits,
    refresh_targets,
)
from autoaxe.infrastructure.workflow_mixed_refresh import Generation, prior_memory

if TYPE_CHECKING:
    from autoaxe.infrastructure.workflow_ingress_evaluation import Frame, FramePoint
    from autoaxe.infrastructure.workflow_store import Imported


def select(
    payload: "Imported",
    before: RunState,
    after: RunState,
    previous: dict[str, "FramePoint"],
    frame: "Frame",
    nodes: dict[str, NodeResult],
    trace: Trace,
    *,
    previous_nodes: dict[str, NodeResult] | None = None,
    previous_trace: Trace | None = None,
    excluded: frozenset[str] = frozenset(),
    seen_keys: frozenset[str] = frozenset(),
) -> tuple[dict[Path, str], set[str]]:
    if (
        frame.kind
        or frame.refresh_rejected
        or before.reset_epoch != after.reset_epoch
        or not previous
        or any(p.reason != "ready" for p in previous.values())
        or any(p.reason != "ready" for p in frame.points.values())
    ):
        return {}, set()
    sources, links = active_scope(
        payload.graph,
        {(g.workflow_id, g.workflow_version): g for g in payload.children},
        nodes,
        trace,
    )
    advanced = {
        sid
        for sid, p in frame.points.items()
        if sid not in excluded and p.version == previous[sid].version + 1
    }
    hits = {}
    for path, node in sources.items():
        if not isinstance(node, IndicatorNode):
            continue
        sid = node.config.series_id
        point = frame.points[sid]
        result = trace[path[:-1]].nodes[path[-1]] if len(path) > 1 else nodes[path[-1]]
        memory = prior_memory(before, path)
        if (
            sid not in advanced
            or point.observation_id not in result.input_refs
            or result.raw != Truth.TRUE
            or result.effective != Truth.TRUE
            or (memory is not None and memory.last_raw == Truth.TRUE)
        ):
            continue
        hits[path] = canonical_sha256(
            ["ingress-refresh-hit-v1", frame.run_id, after.reset_epoch, path, result.input_refs]
        )
    for path, value in composite_hits(
        payload.graph,
        {(g.workflow_id, g.workflow_version): g for g in payload.children},
        nodes,
        trace,
        previous_nodes or {},
        previous_trace or {},
        links,
        set(hits),
        {
            p.observation_id
            for sid, p in frame.points.items()
            if sid in advanced and p.observation_id
        },
        excluded_refs=frozenset(
            p.observation_id
            for sid, p in frame.points.items()
            if sid in excluded and p.observation_id and p.version != previous[sid].version
        ),
    ).items():
        hits[path] = canonical_sha256(
            ["ingress-composite-hit-v1", frame.run_id, after.reset_epoch, path, value.input_refs]
        )
    series = {p: {n.config.series_id} for p, n in sources.items() if isinstance(n, IndicatorNode)}
    hits = {p: k for p, k in hits.items() if k not in seen_keys}
    return hits, refresh_targets(series, links, set(hits), advanced) if hits else set()


def queue(
    mode: Connection[Any],
    payload: "Imported",
    before: RunState,
    after: RunState,
    previous: dict[str, "FramePoint"],
    frame: "Frame",
    nodes: dict[str, NodeResult],
    trace: Trace,
    now: datetime,
    *,
    previous_nodes: dict[str, NodeResult] | None = None,
    previous_trace: Trace | None = None,
    excluded: frozenset[str] = frozenset(),
) -> None:
    hits, targets = select(
        payload,
        before,
        after,
        previous,
        frame,
        nodes,
        trace,
        previous_nodes=previous_nodes,
        previous_trace=previous_trace,
        excluded=excluded,
    )
    if not hits or not targets:
        return
    seen = mode.execute(
        "SELECT trigger_key FROM workflow.market_ingress_refresh_hits "
        "WHERE run_id=%s AND trigger_key=ANY(%s)",
        (frame.run_id, list(hits.values())),
    ).fetchall()
    if seen:
        hits, targets = select(
            payload,
            before,
            after,
            previous,
            frame,
            nodes,
            trace,
            previous_nodes=previous_nodes,
            previous_trace=previous_trace,
            excluded=excluded,
            seen_keys=frozenset(r[0] for r in seen),
        )
        if not hits or not targets:
            return
    keys = sorted(hits.values())
    targets_ordered = sorted(targets)
    digest = canonical_sha256(frame.model_dump(mode="json"))
    generation = canonical_sha256(
        ["ingress-refresh-v1", frame.run_id, after.reset_epoch, digest, keys, targets_ordered]
    )
    mode.execute(
        """INSERT INTO workflow.market_ingress_refresh
           (run_id,generation,parent_ordinal,frame_hash,epoch,trigger_keys,targets,
            created_at,deadline_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            frame.run_id,
            generation,
            frame.ordinal,
            digest,
            after.reset_epoch,
            keys,
            targets_ordered,
            now,
            now + timedelta(seconds=payload.graph.risk.refresh_timeout_seconds),
        ),
    )
    for key in keys:
        mode.execute(
            "INSERT INTO workflow.market_ingress_refresh_hits VALUES (%s,%s,%s)",
            (frame.run_id, key, generation),
        )


def pending(mode: Connection[Any], run_id: str) -> Generation | None:
    rows = mode.execute(
        """SELECT g.generation,g.parent_ordinal,g.frame_hash,g.epoch,g.targets,
                  g.created_at,g.deadline_at,h.frame_hash,g.trigger_keys,h.frame,h.projection
           FROM workflow.market_ingress_refresh g
           JOIN workflow.market_ingress_evaluations h
             ON (h.run_id,h.ordinal)=(g.run_id,g.parent_ordinal)
           LEFT JOIN workflow.market_ingress_refresh_outcomes o
             ON (o.run_id,o.generation)=(g.run_id,g.generation)
           WHERE g.run_id=%s AND o.generation IS NULL LIMIT 2""",
        (run_id,),
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("multiple ingress refresh generations")
    r = rows[0]
    if (
        r[2] != r[7]
        or r[2] != canonical_sha256(r[9])
        or r[10].get("reset_epoch") != r[3]
        or r[10].get("source_quality_ok") is not True
        or r[0]
        != canonical_sha256(
            [
                "ingress-refresh-v1",
                run_id,
                r[3],
                r[2],
                r[8],
                r[4],
            ]
        )
    ):
        raise ValueError("ingress refresh generation binding")
    return Generation(
        generation=r[0],
        parent_ordinal=r[1],
        frame_hash=r[2],
        epoch=r[3],
        targets=tuple(r[4]),
        created_at=r[5],
        deadline_at=r[6],
    )


def finish(
    mode: Connection[Any],
    run_id: str,
    generation: Generation,
    status: str,
    reason: str,
    ordinal: int,
) -> None:
    mode.execute(
        "INSERT INTO workflow.market_ingress_refresh_outcomes VALUES (%s,%s,%s,%s,%s)",
        (run_id, generation.generation, status, reason, ordinal),
    )


def cancel(mode: Connection[Any], run_id: str, reason: str) -> None:
    mode.execute(
        """INSERT INTO workflow.market_ingress_refresh_outcomes
           (run_id,generation,status,reason,ordinal)
           SELECT g.run_id,g.generation,'canceled',%s,NULL
           FROM workflow.market_ingress_refresh g
           LEFT JOIN workflow.market_ingress_refresh_outcomes o
             ON (o.run_id,o.generation)=(g.run_id,g.generation)
           WHERE g.run_id=%s AND o.generation IS NULL""",
        (reason, run_id),
    )


def verify_outcome(mode: Connection[Any], frame: "Frame") -> None:
    row = mode.execute(
        """SELECT o.generation,o.status,g.parent_ordinal,g.epoch,g.frame_hash,
                  g.trigger_keys,g.targets,h.frame_hash,h.frame,h.projection
           FROM workflow.market_ingress_refresh_outcomes o
           JOIN workflow.market_ingress_refresh g USING(run_id,generation)
           JOIN workflow.market_ingress_evaluations h
             ON (h.run_id,h.ordinal)=(g.run_id,g.parent_ordinal)
           WHERE o.run_id=%s AND o.ordinal=%s""",
        (frame.run_id, frame.ordinal),
    ).fetchone()
    if frame.refresh_generation is None:
        if row is not None or frame.refresh_rejected:
            raise ValueError("unexpected ingress refresh outcome")
    elif (
        row is None
        or row[0] != frame.refresh_generation
        or row[2] >= frame.ordinal
        or row[1] != ("rejected" if frame.refresh_rejected else "applied")
        or (row[1] == "applied" and row[2] != frame.ordinal - 1)
        or row[4] != row[7]
        or row[4] != canonical_sha256(row[8])
        or row[9].get("reset_epoch") != row[3]
        or row[9].get("source_quality_ok") is not True
        or row[0]
        != canonical_sha256(
            [
                "ingress-refresh-v1",
                frame.run_id,
                row[3],
                row[4],
                row[5],
                row[6],
            ]
        )
        or frame.kind is not None
    ):
        raise ValueError("ingress refresh outcome binding")
