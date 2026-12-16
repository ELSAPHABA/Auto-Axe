"""Fail-closed group generation journal. No transport is registered or dispatched."""

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from psycopg import Connection

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import GroupMemberNode, GroupNode, RunState, Truth
from autoaxe.domain.workflow_refresh_scope import active_scope, composite_hits, related_paths
from autoaxe.infrastructure.workflow_intraday_market import TTL
from autoaxe.infrastructure.workflow_mixed_refresh import Generation, was_true

if TYPE_CHECKING:
    from autoaxe.infrastructure.workflow_group_sequence import Frame, GroupSequenceResult
    from autoaxe.infrastructure.workflow_store import Imported


def select(
    payload: "Imported",
    before: RunState,
    after: RunState,
    previous: "Frame",
    frame: "Frame",
    result: "GroupSequenceResult",
    previous_result: "GroupSequenceResult | None" = None,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if (
        previous.reason != "ready"
        or frame.reason != "ready"
        or frame.discontinuity
        or frame.refresh_generation
        or before.reset_epoch != after.reset_epoch
        or not result.source_quality_ok
        or previous.pairs.keys() != frame.pairs.keys()
        or (frame.policy.as_of - previous.policy.as_of).total_seconds()
        > frame.policy.max_age_seconds
        # Adjacent evaluation timestamps are not proof that the underlying
        # original observations remained fresh across the trigger.
        or any(
            not 0
            <= (frame.policy.as_of - p.current.source_event_at).total_seconds()
            <= min(previous.policy.max_age_seconds, TTL)
            for p in previous.pairs.values()
        )
    ):
        return (), ()
    advanced = {
        p.current.observation_id
        for i, p in frame.pairs.items()
        if p.current != previous.pairs[i].current
    }
    if not advanced:
        return (), ()
    sources, links = active_scope(payload.graph, {}, result.nodes, {})
    hits = {}
    for path, node in sources.items():
        if not isinstance(node, (GroupNode, GroupMemberNode)):
            continue
        value = result.nodes[node.node_id]
        if (
            value.raw != Truth.TRUE
            or value.effective != Truth.TRUE
            or not advanced.intersection(value.input_refs)
            or was_true(node, before.memory.get(node.node_id), len(frame.pairs))
        ):
            continue
        hits[path] = canonical_sha256(
            [
                "group-refresh-hit-v1",
                frame.run_id,
                after.reset_epoch,
                path,
                value.input_refs,
            ]
        )
    if previous_result is not None and previous_result.source_quality_ok:
        for path, value in composite_hits(
            payload.graph,
            {},
            result.nodes,
            {},
            previous_result.nodes,
            {},
            links,
            set(hits),
            advanced,
        ).items():
            hits[path] = canonical_sha256(
                ["group-composite-hit-v1", frame.run_id, after.reset_epoch, path, value.input_refs]
            )
    if not hits:
        return (), ()
    # All conditions share one pinned group's atomic price vector. Never
    # subtract the triggering member and thereby make a partial snapshot.
    relevant = related_paths(links, set(hits))
    if not relevant.intersection(sources):
        return (), ()
    return tuple(sorted(hits.values())), tuple(
        sorted({p.current.series_id for p in frame.pairs.values()})
    )


def queue(
    mode: Connection[Any],
    payload: "Imported",
    before: RunState,
    after: RunState,
    previous: "Frame",
    frame: "Frame",
    result: "GroupSequenceResult",
    now: datetime,
    previous_result: "GroupSequenceResult | None" = None,
) -> None:
    keys, targets = select(payload, before, after, previous, frame, result, previous_result)
    if not keys or not targets:
        return
    seen = mode.execute(
        "SELECT trigger_key FROM workflow.committed_group_refresh_hits "
        "WHERE run_id=%s AND trigger_key=ANY(%s)",
        (frame.run_id, list(keys)),
    ).fetchall()
    existing = {r[0] for r in seen}
    keys = tuple(k for k in keys if k not in existing)
    if not keys:
        return
    generation = canonical_sha256(
        [
            "group-refresh-v1",
            frame.run_id,
            after.reset_epoch,
            result.frame_hash,
            list(keys),
            list(targets),
        ]
    )
    mode.execute(
        """INSERT INTO workflow.committed_group_refresh
           (run_id,generation,parent_ordinal,frame_hash,epoch,trigger_keys,targets,
            created_at,deadline_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            frame.run_id,
            generation,
            frame.ordinal,
            result.frame_hash,
            after.reset_epoch,
            list(keys),
            list(targets),
            now,
            now + timedelta(seconds=payload.graph.risk.refresh_timeout_seconds),
        ),
    )
    for key in keys:
        mode.execute(
            "INSERT INTO workflow.committed_group_refresh_hits VALUES (%s,%s,%s)",
            (frame.run_id, key, generation),
        )


def verify_binding(run_id: str, row: tuple[Any, ...]) -> None:
    generation, parent, digest, epoch, keys, targets, raw, stored = row
    if (
        digest != stored
        or digest != canonical_sha256(raw)
        or raw.get("run_id") != run_id
        or raw.get("ordinal") != parent
        or raw.get("reason") != "ready"
        or raw.get("refresh_generation") is not None
        or sorted({p["current"]["series_id"] for p in raw["pairs"].values()}) != targets
        or generation
        != canonical_sha256(["group-refresh-v1", run_id, epoch, digest, keys, targets])
    ):
        raise ValueError("group refresh parent binding")


def pending(mode: Connection[Any], run_id: str) -> Generation | None:
    rows = mode.execute(
        """SELECT g.generation,g.parent_ordinal,g.frame_hash,g.epoch,g.trigger_keys,g.targets,
                  h.frame,h.frame_hash,g.created_at,g.deadline_at
           FROM workflow.committed_group_refresh g
           JOIN workflow.committed_group_history h
             ON (h.run_id,h.ordinal)=(g.run_id,g.parent_ordinal)
           LEFT JOIN workflow.committed_group_refresh_outcomes o
             ON (o.run_id,o.generation)=(g.run_id,g.generation)
           WHERE g.run_id=%s AND o.generation IS NULL LIMIT 2""",
        (run_id,),
    ).fetchall()
    if not rows:
        return None
    if len(rows) != 1:
        raise ValueError("multiple group refresh generations")
    r = rows[0]
    verify_binding(run_id, r[:8])
    return Generation(
        generation=r[0],
        parent_ordinal=r[1],
        frame_hash=r[2],
        epoch=r[3],
        targets=tuple(r[5]),
        created_at=r[8],
        deadline_at=r[9],
    )


def verify_outcome(mode: Connection[Any], frame: "Frame") -> None:
    row = mode.execute(
        """SELECT g.generation,g.parent_ordinal,g.frame_hash,g.epoch,g.trigger_keys,g.targets,
                  h.frame,h.frame_hash,o.status,o.reason
           FROM workflow.committed_group_refresh_outcomes o
           JOIN workflow.committed_group_refresh g USING(run_id,generation)
           JOIN workflow.committed_group_history h
             ON (h.run_id,h.ordinal)=(g.run_id,g.parent_ordinal)
           WHERE o.run_id=%s AND o.ordinal=%s""",
        (frame.run_id, frame.ordinal),
    ).fetchone()
    if frame.refresh_generation is None:
        if row is not None or frame.refresh_reason is not None:
            raise ValueError("unexpected group refresh outcome")
        return
    if (
        row is None
        or row[0] != frame.refresh_generation
        or row[1] >= frame.ordinal
        or row[8] != "rejected"
        or row[9] != frame.refresh_reason
        or frame.reason != "unknown"
    ):
        raise ValueError("group refresh outcome binding")
    verify_binding(frame.run_id, row[:8])


def reject(mode: Connection[Any], frame: "Frame") -> None:
    mode.execute(
        "INSERT INTO workflow.committed_group_refresh_outcomes VALUES (%s,%s,'rejected',%s,%s)",
        (frame.run_id, frame.refresh_generation, frame.refresh_reason, frame.ordinal),
    )


def cancel(mode: Connection[Any], run_id: str, reason: str) -> None:
    mode.execute(
        """INSERT INTO workflow.committed_group_refresh_outcomes
           (run_id,generation,status,reason,ordinal)
           SELECT g.run_id,g.generation,'canceled',%s,NULL
           FROM workflow.committed_group_refresh g
           LEFT JOIN workflow.committed_group_refresh_outcomes o
             ON (o.run_id,o.generation)=(g.run_id,g.generation)
           WHERE g.run_id=%s AND o.generation IS NULL""",
        (reason, run_id),
    )
