"""Run-locked ingress refresh journal. Only references cross the mode boundary."""

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from psycopg import Connection

from autoaxe.application.workflow_refresh import Dispatch
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import Hash, IndicatorNode, NodeResult, RunState, Truth
from autoaxe.domain.workflow_refresh_scope import (
    Path,
    Trace,
    active_scope,
    composite_hits,
    refresh_targets,
)
from autoaxe.infrastructure import collection_provenance as provenance
from autoaxe.infrastructure.workflow_mixed_refresh import Generation, prior_memory

if TYPE_CHECKING:
    from autoaxe.infrastructure.workflow_ingress_evaluation import (
        Frame,
        FramePoint,
        PreexistingReceipt,
    )
    from autoaxe.infrastructure.workflow_store import Imported


class CollectionOrigin(Model):
    series_id: Id
    job_id: Id
    admission_hash: Hash
    admission_at: Time
    result_hash: Hash
    classification: Literal["response", "independent"]


def collection_origin(
    market: Connection[Any],
    generation: Generation,
    saved: dict[str, Any],
    followup_at: datetime,
) -> CollectionOrigin | None:
    """Classify only the exact original of a completed admitted job.

    A cadence admission or an unmarked job proves nothing about attribution.
    A marked proof missing or mismatched is an integrity error, not legacy.
    """
    sid = saved["series_id"]
    if sid not in generation.targets:
        return None
    request = canonical_sha256(["mixed-refresh-admission-v1", generation.generation, sid])
    row = market.execute(
        "SELECT receipt,created_at FROM ops.workflow_refresh_admissions WHERE request_hash=%s",
        (request,),
    ).fetchone()
    if row is None:
        return None
    ref = Dispatch.model_validate(row[0])
    if ref.model_dump(mode="json") != row[0] or ref.series_id != sid:
        raise ValueError("collection origin admission binding")
    if ref.decision not in {"scheduled", "coalesced"}:
        return None
    if not ref.job_id:
        raise ValueError("collection origin admission job missing")
    proof = provenance.read(market, ref.job_id)
    if proof is None:
        return None
    if (
        (proof.series_id, proof.source_id, proof.permission_version, proof.mapping_version)
        != (sid, ref.source_id, ref.permission_version, ref.mapping_version)
        or (proof.permission_version, proof.mapping_version)
        != (saved["permission_version"], saved["mapping_version"])
        or proof.owner_ref != "poll:" + ref.source_id
        or not generation.created_at <= row[1] <= proof.finished_at <= followup_at
        or not followup_at < generation.deadline_at
    ):
        raise ValueError("collection origin job or generation binding")
    original = provenance.Original(
        series_version=saved["series_version"],
        event_id=saved["event_id"],
        observation_id=saved["observation_id"],
        envelope_hash=saved["envelope_hash"],
    )
    return CollectionOrigin(
        series_id=sid,
        job_id=ref.job_id,
        admission_hash=canonical_sha256(row[0]),
        admission_at=row[1],
        result_hash=canonical_sha256(proof.model_dump(mode="json")),
        classification=provenance.classify(market, proof, original),
    )


def independent_advance(
    frame: "Frame", sid: str, witnesses: dict[tuple[str, int], "PreexistingReceipt"]
) -> bool:
    origin = frame.collection_origin
    preexisting = preexisting_advance(frame, sid, witnesses)
    if origin and origin.series_id == sid:
        if preexisting and origin.classification == "response":
            raise ValueError("collection origin conflicts with preexisting receipt")
        return origin.classification == "independent"
    return preexisting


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


def select_unseen(
    mode: Connection[Any],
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
) -> tuple[set[str], set[str]]:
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
        seen_keys=seen_keys,
    )
    if not hits or not targets:
        return set(), set()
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
            seen_keys=seen_keys | frozenset(r[0] for r in seen),
        )
        if not hits or not targets:
            return set(), set()
    return set(hits.values()), targets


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
    hits, targets = select_unseen(
        mode,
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
    queue_selected(
        mode,
        after.reset_epoch,
        frame,
        hits,
        targets,
        now,
        payload.graph.risk.refresh_timeout_seconds,
    )


def deferred_selection(frame: "Frame") -> tuple[set[str], set[str]]:
    hits: set[str] = set()
    targets: set[str] = set()
    ordinal = 0
    for group in frame.deferred_refresh or ():
        if (
            not ordinal < group.ordinal < frame.ordinal
            or tuple(sorted(set(group.keys))) != group.keys
            or tuple(sorted(set(group.targets))) != group.targets
            or hits.intersection(group.keys)
        ):
            raise ValueError("deferred refresh evidence order or duplicate")
        ordinal = group.ordinal
        hits.update(group.keys)
        targets.update(group.targets)
    if len(hits) > 300 or len(targets) > 32:
        raise ValueError("ingress refresh deferred capacity")
    return hits, targets


def queue_selected(
    mode: Connection[Any],
    epoch: int,
    frame: "Frame",
    hits: set[str],
    targets: set[str],
    now: datetime,
    timeout: int,
) -> None:
    if frame.deferred_refresh and (hits, targets) != deferred_selection(frame):
        raise ValueError("deferred refresh selection mismatch")
    if frame.refresh_start and (
        epoch != frame.refresh_start.epoch
        or tuple(sorted(hits)) != frame.refresh_start.keys
        or tuple(sorted(targets)) != frame.refresh_start.targets
    ):
        raise ValueError("refresh start selection mismatch")
    if frame.refresh_start:
        verify_preexisting(mode, frame, now)
    if not hits or not targets:
        return
    if len(hits) > 300 or len(targets) > 32:
        raise ValueError("ingress refresh deferred capacity")
    keys = sorted(hits)
    targets_ordered = sorted(targets)
    digest = canonical_sha256(frame.model_dump(mode="json"))
    generation = canonical_sha256(
        ["ingress-refresh-v1", frame.run_id, epoch, digest, keys, targets_ordered]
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
            epoch,
            keys,
            targets_ordered,
            now,
            now + timedelta(seconds=timeout),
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


def verify_preexisting(
    mode: Connection[Any], frame: "Frame", created_at: datetime
) -> dict[tuple[str, int], "PreexistingReceipt"]:
    from autoaxe.infrastructure.workflow_ingress_evaluation import (
        receipt,
        receipt_hash,
        receipt_time,
    )

    start = frame.refresh_start
    if start is None:
        return {}
    versions = {sid: frame.points[sid].version for sid in start.targets}
    result = {}
    previous = frame.as_of
    for item in start.preexisting or ():
        sid, version = item.series_id, item.version
        if (
            sid not in versions
            or version != versions[sid] + 1
            or not previous < item.received_at <= created_at
        ):
            raise ValueError("preexisting refresh receipt order or boundary")
        saved = receipt(mode, frame.run_id, sid, version)
        if (
            saved["status"] != "ready"
            or saved["reason"] != "ready_reference"
            or receipt_hash(saved) != item.receipt_hash
            or receipt_time(mode, frame.run_id, sid, version) != item.received_at
        ):
            raise ValueError("preexisting refresh receipt binding")
        result[(sid, version)] = item
        versions[sid] = version
        previous = item.received_at
    return result


def preexisting_receipts(
    mode: Connection[Any], run_id: str, generation: Generation
) -> dict[tuple[str, int], "PreexistingReceipt"]:
    from autoaxe.infrastructure.workflow_ingress_evaluation import Frame

    row = mode.execute(
        "SELECT frame FROM workflow.market_ingress_evaluations WHERE run_id=%s AND ordinal=%s",
        (run_id, generation.parent_ordinal),
    ).fetchone()
    if row is None or canonical_sha256(row[0]) != generation.frame_hash:
        raise ValueError("preexisting refresh parent binding")
    parent = Frame.model_validate(row[0])
    verify_prefix(mode, parent)
    return verify_preexisting(mode, parent, generation.created_at)


def preexisting_advance(
    frame: "Frame", sid: str, witnesses: dict[tuple[str, int], "PreexistingReceipt"]
) -> bool:
    point = frame.points[sid]
    witness = witnesses.get((sid, point.version))
    return bool(
        witness
        and frame.receipt_merge
        and frame.pending_refresh
        and point.advanced_hashes == (witness.receipt_hash,)
        and point.receipt_hash == witness.receipt_hash
        and frame.as_of == witness.received_at
    )


def verify_prefix(mode: Connection[Any], frame: "Frame") -> None:
    """The first-hit prefix must end at its own durable generation boundary."""
    if not frame.refresh_prefix:
        if frame.refresh_start:
            raise ValueError("refresh start without prefix")
        return
    if (
        not frame.receipt_merge
        or frame.pending_refresh
        or frame.refresh_generation
        or frame.kind
        or frame.refresh_rejected
        or frame.deferred_refresh
    ):
        raise ValueError("invalid refresh prefix")
    crossing = mode.execute(
        """SELECT 1 FROM workflow.market_ingress_refresh g
           LEFT JOIN workflow.market_ingress_refresh_outcomes o USING(run_id,generation)
           WHERE g.run_id=%s AND g.parent_ordinal<%s
             AND (o.generation IS NULL OR o.ordinal >= %s) LIMIT 1""",
        (frame.run_id, frame.ordinal, frame.ordinal),
    ).fetchone()
    if crossing is not None:
        raise ValueError("refresh prefix crossed a pending generation")
    row = mode.execute(
        """SELECT generation,frame_hash,epoch,trigger_keys,targets,created_at
           FROM workflow.market_ingress_refresh WHERE run_id=%s AND parent_ordinal=%s""",
        (frame.run_id, frame.ordinal),
    ).fetchone()
    start = frame.refresh_start
    if start is None:
        if row is not None:
            raise ValueError("unexpected refresh prefix generation")
        return
    keys, targets = list(start.keys), list(start.targets)
    if (
        keys != sorted(set(keys))
        or targets != sorted(set(targets))
        or not targets
        or not set(targets) <= frame.points.keys()
        or any(p.reason != "ready" for p in frame.points.values())
        or any(frame.points[sid].advanced_hashes for sid in targets)
    ):
        raise ValueError("invalid refresh start selection")
    digest = canonical_sha256(frame.model_dump(mode="json"))
    generation = canonical_sha256(
        ["ingress-refresh-v1", frame.run_id, start.epoch, digest, keys, targets]
    )
    if row is None or row[:5] != (generation, digest, start.epoch, keys, targets):
        raise ValueError("refresh start generation binding")
    verify_preexisting(mode, frame, row[5])
    indexed = mode.execute(
        """SELECT trigger_key FROM workflow.market_ingress_refresh_hits
           WHERE run_id=%s AND generation=%s ORDER BY trigger_key""",
        (frame.run_id, generation),
    ).fetchall()
    if [r[0] for r in indexed] != keys:
        raise ValueError("refresh start hit index binding")


def verify_outcome(
    mode: Connection[Any], frame: "Frame", *, market: Connection[Any] | None = None
) -> None:
    verify_prefix(mode, frame)
    if frame.collection_origin and not frame.pending_refresh:
        raise ValueError("collection origin outside pending replay")
    rows = mode.execute(
        """SELECT o.generation,o.status,g.parent_ordinal,g.epoch,g.frame_hash,
                  g.trigger_keys,g.targets,h.frame_hash,h.frame,h.projection,o.ordinal,g.created_at,
                  g.deadline_at
           FROM workflow.market_ingress_refresh_outcomes o
           JOIN workflow.market_ingress_refresh g USING(run_id,generation)
           JOIN workflow.market_ingress_evaluations h
             ON (h.run_id,h.ordinal)=(g.run_id,g.parent_ordinal)
           WHERE o.run_id=%s AND
             (o.ordinal=%s OR o.generation=%s)""",
        (frame.run_id, frame.ordinal, frame.pending_refresh),
    ).fetchall()
    if len(rows) > 1:
        raise ValueError("ambiguous ingress refresh outcome")
    row = rows[0] if rows else None
    if frame.pending_refresh:
        if (
            not frame.receipt_merge
            or frame.kind
            or frame.refresh_generation
            or frame.refresh_rejected
            or row is None
            or row[0] != frame.pending_refresh
            or row[1] != "applied"
            or not row[2] < frame.ordinal < row[10]
            or not 1 <= row[10] - row[2] - 1 <= 32
        ):
            raise ValueError("pending receipt merge outcome binding")
        generation = frame.pending_refresh
    elif frame.refresh_generation is None:
        if row is not None or frame.refresh_rejected or frame.deferred_refresh:
            raise ValueError("unexpected ingress refresh outcome")
        return
    else:
        generation = frame.refresh_generation
    if (
        row is None
        or row[0] != generation
        or row[2] >= frame.ordinal
        or row[1] != ("rejected" if frame.refresh_rejected else "applied")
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
    if frame.deferred_refresh and (row[1] != "applied" or row[10] == row[2] + 1):
        raise ValueError("unexpected deferred refresh evidence")
    if row[1] == "applied" and row[10] != row[2] + 1:
        # An applied generation may span only its own verified receipt replay
        # prefix and a single, fresh, zero-advance followup. No unrelated clock,
        # generation, or normal evaluation may cross the barrier.
        if not 1 <= row[10] - row[2] - 1 <= 32:
            raise ValueError("ingress refresh merge span")
        from autoaxe.infrastructure.workflow_ingress_evaluation import Frame

        span = mode.execute(
            """SELECT ordinal,frame,frame_hash,projection FROM workflow.market_ingress_evaluations
               WHERE run_id=%s AND ordinal>%s AND ordinal<=%s ORDER BY ordinal""",
            (frame.run_id, row[2], row[10]),
        ).fetchall()
        if len(span) != row[10] - row[2]:
            raise ValueError("ingress refresh merge gap")
        previous = Frame.model_validate(row[8])
        if (
            previous.run_id != frame.run_id
            or previous.ordinal != row[2]
            or previous.approval_hash != frame.approval_hash
        ):
            raise ValueError("ingress refresh merge parent binding")
        verify_prefix(mode, previous)
        witnesses = verify_preexisting(mode, previous, row[11])
        completed = Generation(
            generation=generation,
            parent_ordinal=row[2],
            frame_hash=row[4],
            epoch=row[3],
            targets=tuple(row[6]),
            created_at=row[11],
            deadline_at=row[12],
        )
        followup_at = Frame.model_validate(span[-1][1]).as_of
        independent: dict[int, str] = {}
        for index, (ordinal, raw, digest, projection) in enumerate(span, row[2] + 1):
            part = Frame.model_validate(raw)
            if (
                ordinal != index
                or part.ordinal != index
                or part.run_id != frame.run_id
                or canonical_sha256(raw) != digest
                or part.approval_hash != frame.approval_hash
                or part.as_of <= previous.as_of
                or part.points.keys() != previous.points.keys()
                or projection.get("reset_epoch") != row[3]
                or projection.get("source_quality_ok") is not True
                or projection.get("execution_allowed") is not False
                or any(p.reason != "ready" for p in part.points.values())
                or (index == frame.ordinal and part != frame)
            ):
                raise ValueError("ingress refresh merge frame binding")
            if index != row[10]:
                if (
                    part.pending_refresh != generation
                    or not part.receipt_merge
                    or part.kind
                    or part.refresh_generation
                    or part.refresh_rejected
                    or part.deferred_refresh
                    or sum(len(p.advanced_hashes) for p in part.points.values()) != 1
                    or any(
                        p.version != previous.points[sid].version + len(p.advanced_hashes)
                        or (
                            not p.advanced_hashes
                            and p.observation_id != previous.points[sid].observation_id
                        )
                        for sid, p in part.points.items()
                    )
                ):
                    raise ValueError("ingress refresh merge prefix binding")
                if part.collection_origin:
                    from autoaxe.infrastructure.workflow_ingress_evaluation import (
                        receipt,
                        receipt_hash,
                        receipt_time,
                    )

                    sid = part.collection_origin.series_id
                    point = part.points.get(sid)
                    if (
                        market is None
                        or sid not in completed.targets
                        or point is None
                        or not point.receipt_hash
                        or point.advanced_hashes != (point.receipt_hash,)
                    ):
                        raise ValueError("collection origin advanced receipt binding")
                    saved = receipt(mode, part.run_id, sid, point.version)
                    if (
                        receipt_hash(saved) != point.receipt_hash
                        or receipt_time(mode, part.run_id, sid, point.version) != part.as_of
                        or saved["observation_id"] != point.observation_id
                        or saved["status"] != "ready"
                        or saved["reason"] != "ready_reference"
                        or collection_origin(market, completed, saved, followup_at)
                        != part.collection_origin
                    ):
                        raise ValueError("collection origin proof binding")
                if any(
                    p.advanced_hashes
                    and (sid not in row[6] or independent_advance(part, sid, witnesses))
                    for sid, p in part.points.items()
                ):
                    independent[index] = digest
            elif (
                part.refresh_generation != generation
                or part.pending_refresh
                or part.receipt_merge
                or part.kind
                or part.refresh_rejected
                or part.collection_origin
                or part.points
                != {
                    sid: p.model_copy(update={"advanced_hashes": ()})
                    for sid, p in previous.points.items()
                }
            ):
                raise ValueError("ingress refresh merged followup binding")
            previous = part
        final = previous
        keys, targets = deferred_selection(final)
        for group in final.deferred_refresh or ():
            if independent.get(group.ordinal) != group.frame_hash:
                raise ValueError("deferred refresh origin binding")
        next_row = mode.execute(
            """SELECT generation,frame_hash,epoch,trigger_keys,targets
               FROM workflow.market_ingress_refresh WHERE run_id=%s AND parent_ordinal=%s""",
            (frame.run_id, final.ordinal),
        ).fetchone()
        if keys:
            digest = canonical_sha256(final.model_dump(mode="json"))
            expected = canonical_sha256(
                ["ingress-refresh-v1", frame.run_id, row[3], digest, sorted(keys), sorted(targets)]
            )
            if next_row != (expected, digest, row[3], sorted(keys), sorted(targets)):
                raise ValueError("deferred refresh next generation binding")
            indexed = mode.execute(
                """SELECT trigger_key FROM workflow.market_ingress_refresh_hits
                   WHERE run_id=%s AND generation=%s ORDER BY trigger_key""",
                (frame.run_id, expected),
            ).fetchall()
            if [r[0] for r in indexed] != sorted(keys):
                raise ValueError("deferred refresh hit index binding")
        elif next_row is not None:
            raise ValueError("unexpected deferred refresh generation")
