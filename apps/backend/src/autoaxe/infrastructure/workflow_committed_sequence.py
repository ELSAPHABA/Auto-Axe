"""Stateful condition lane: persist only references and hashes, replay in RAM."""

from datetime import datetime
from typing import Any, Literal

from psycopg import Connection
from pydantic import Field

from autoaxe.domain import workflow_path_audit as path_audit
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.stock_groups import Id, Model, Time
from autoaxe.domain.workflow_core import (
    CommittedSequenceEvaluation,
    Hash,
    IndicatorNode,
    NodeResult,
    RunState,
    Truth,
    evaluate,
    supports_committed_sequence,
)
from autoaxe.domain.workflow_refresh_scope import Trace, active_scope, composite_hits, related
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied, verify_connection
from autoaxe.infrastructure.workflow_capture import (
    AUTO_PREFIX,
    CaptureLease,
    CaptureManifest,
    enqueue,
    receipt,
)
from autoaxe.infrastructure.workflow_committed_check import resolve_event, resolve_point
from autoaxe.infrastructure.workflow_market import MarketPoint

MAX_EVENTS = 32
MAX_POINTS = 1024


class Generation(Model):
    generation: Hash
    followup_request_id: Id
    trigger_nodes: tuple[Id, ...]
    target_series: tuple[Id, ...]
    status: str
    reason: str | None


class SequenceResult(Model):
    mode: Literal["committed_condition_sequence"] = "committed_condition_sequence"
    execution_allowed: Literal[False] = False
    run_id: Id
    request_id: Id
    ordinal: int
    as_of: Time
    snapshot_hash: Hash
    approval_hash: Hash
    reset_epoch: int
    source_quality_ok: bool
    nodes: dict[str, NodeResult]
    result_hash: Hash
    auto_refresh_requested: bool = False
    generation: Generation | None = None
    paths: tuple[path_audit.InvocationAudit, ...] = Field(default=(), exclude_if=lambda v: not v)


def generation_status(mode: Connection[Any], run_id: str, request_id: str) -> Generation | None:
    row = mode.execute(
        """SELECT g.generation,g.followup_request_id,g.trigger_nodes,g.target_series,
                  COALESCE(o.status,c.status),COALESCE(o.reason,c.reason)
           FROM workflow.committed_condition_generations g
           JOIN workflow.market_captures c
             ON c.run_id=g.run_id AND c.request_id=g.followup_request_id
           LEFT JOIN workflow.committed_condition_generation_outcomes o
             ON o.run_id=g.run_id AND o.parent_request_id=g.parent_request_id
           WHERE g.run_id=%s AND g.parent_request_id=%s""",
        (run_id, request_id),
    ).fetchone()
    return (
        Generation(
            generation=row[0],
            followup_request_id=row[1],
            trigger_nodes=tuple(row[2]),
            target_series=tuple(row[3]),
            status=row[4],
            reason=row[5],
        )
        if row
        else None
    )


def trigger(
    payload: store.Imported,
    previous: SequenceResult | None,
    result: SequenceResult,
    manifest: CaptureManifest,
    now: datetime,
    *,
    trace: Trace | None = None,
    previous_trace: Trace | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], str] | None:
    """New valid achievements in evaluated invocations, scoped to active paths."""
    if not 0 <= (now - result.as_of).total_seconds() <= 15:
        return None
    points = {p.series_id: p for p in manifest.points}
    hits = []
    paths = set()
    advanced: dict[str, str] = {}
    current = trace or {}
    prior = previous_trace or {}
    sources, links = active_scope(
        payload.graph,
        {(g.workflow_id, g.workflow_version): g for g in payload.children},
        result.nodes,
        current,
    )
    for path, n in sources.items():
        if not isinstance(n, IndicatorNode):
            continue
        invocation = current.get(path[:-1])
        old_invocation = prior.get(path[:-1])
        node = (invocation.nodes if invocation else result.nodes)[n.node_id]
        old = (
            (
                old_invocation.nodes.get(n.node_id)
                if old_invocation
                and invocation
                and previous is not None
                and previous.reset_epoch == result.reset_epoch
                and old_invocation.state.reset_epoch == invocation.state.reset_epoch
                else None
            )
            if len(path) > 1
            else previous.nodes.get(n.node_id)
            if previous and previous.reset_epoch == result.reset_epoch
            else None
        )
        p = points.get(n.config.series_id)
        series = catalog().get(n.config.series_id)
        if (
            p is None
            or p.status != "ready"
            or p.observation_id is None
            or p.observation_id not in node.input_refs
            or p.source_event_at is None
            or series is None
            or series.ttl is None
            or not 0
            <= (now - p.source_event_at).total_seconds()
            <= min(series.ttl, n.config.freshness_seconds)
        ):
            continue
        if old is not None and p.observation_id not in old.input_refs:
            advanced[p.observation_id] = p.series_id
        if (
            node.raw != Truth.TRUE
            or node.effective != Truth.TRUE
            or (old and (old.raw == Truth.TRUE or old.input_refs == node.input_refs))
        ):
            continue
        ident = n.node_id if len(path) == 1 else "child:" + canonical_sha256(path)
        hits.append((ident, n.config.series_id, p.observation_id))
        paths.add(path)
    composite_series: set[str] = set()
    if (
        previous
        and previous.reset_epoch == result.reset_epoch
        and (previous.source_quality_ok and result.source_quality_ok)
    ):
        for path, value in composite_hits(
            payload.graph,
            {(g.workflow_id, g.workflow_version): g for g in payload.children},
            result.nodes,
            current,
            previous.nodes,
            prior,
            links,
            paths,
            set(advanced),
        ).items():
            ident = path[0] if len(path) == 1 else "child:" + canonical_sha256(path)
            hits.append((ident, "composite", canonical_sha256(value.input_refs)))
            paths.add(path)
            composite_series.update(advanced[r] for r in value.input_refs if r in advanced)
    if not hits:
        return None
    hits.sort()
    targets = tuple(sorted((related(sources, links, paths) & set(points)) - composite_series))
    if not targets:
        return None
    return tuple(h[0] for h in hits), targets, canonical_sha256([result.reset_epoch, hits])


def queue_generation(
    mode: Connection[Any],
    payload: store.Imported,
    owner: str,
    digest: str,
    auth_version: int,
    previous: SequenceResult | None,
    result: SequenceResult,
    manifest: CaptureManifest,
    *,
    trace: Trace | None = None,
    previous_trace: Trace | None = None,
) -> None:
    selected = trigger(
        payload,
        previous,
        result,
        manifest,
        store.db_now(mode),
        trace=trace,
        previous_trace=previous_trace,
    )
    if selected is None or result.ordinal >= MAX_EVENTS:
        return
    nodes, targets, key = selected
    if mode.execute(
        """SELECT 1 FROM workflow.market_captures c WHERE c.run_id=%s
            AND c.requested_at>(SELECT requested_at FROM workflow.market_captures
                                 WHERE run_id=%s AND request_id=%s)
            UNION ALL SELECT 1 FROM workflow.committed_condition_generations
            WHERE run_id=%s AND trigger_key=%s LIMIT 1""",
        (result.run_id, result.run_id, result.request_id, result.run_id, key),
    ).fetchone():
        return
    generation = canonical_sha256(
        ["condition-generation-v1", result.run_id, result.reset_epoch, result.snapshot_hash, key]
    )
    followup = AUTO_PREFIX + generation
    enqueue(
        mode,
        owner,
        result.run_id,
        digest,
        auth_version,
        followup,
        refresh_requested=True,
        automatic=True,
    )
    mode.execute(
        """INSERT INTO workflow.committed_condition_generations
           (run_id,parent_request_id,followup_request_id,generation,trigger_key,trigger_nodes,target_series)
           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (result.run_id, result.request_id, followup, generation, key, list(nodes), list(targets)),
    )


def step(
    payload: store.Imported,
    state: RunState,
    manifest: CaptureManifest,
    points: tuple[MarketPoint, ...],
    request_id: str,
    *,
    trace: Trace | None = None,
) -> tuple[RunState, SequenceResult]:
    if any(not supports_committed_sequence(g) for g in (payload.graph, *payload.children)):
        raise store.Conflict("committed sequence supports scalar condition graphs only")
    if state.run_id != manifest.run_id:
        raise store.Conflict("committed sequence run mismatch")
    event = CommittedSequenceEvaluation.model_validate(
        resolve_event(payload, manifest, points).model_dump()
    )
    result = evaluate(
        payload.graph,
        state,
        event,
        workflows={(g.workflow_id, g.workflow_version): g for g in payload.children},
        invocation_trace=trace,
    )
    if result.new_intents or result.refresh_requests or result.state.stopped:
        raise store.Conflict("committed condition side effect")
    # Include hidden in-memory state in the digest, but never copy it to mode DB.
    digest = canonical_sha256(result.model_dump(mode="json"))
    return result.state, SequenceResult(
        run_id=manifest.run_id,
        request_id=request_id,
        ordinal=result.state.evaluation_seq,
        as_of=manifest.as_of,
        snapshot_hash=manifest.snapshot_hash,
        approval_hash=manifest.approval_hash,
        reset_epoch=result.state.reset_epoch,
        source_quality_ok=result.source_quality_ok,
        nodes={k: v.model_copy(update={"value": None}) for k, v in result.nodes.items()},
        result_hash=digest,
    )


def replay(
    mode: Connection[Any],
    market: Connection[Any],
    owner: str,
    run_id: str,
    digest: str,
    request_id: str,
    *,
    append: bool,
    auto_refresh: bool = False,
    auth_version: int | None = None,
    automatic: bool = False,
) -> SequenceResult:
    if append and request_id.startswith(AUTO_PREFIX) != automatic:
        raise store.Conflict("reserved automatic sequence namespace")
    # Serialize appends with Stop and fixture mutations, but do not alter them.
    payload, fixture_state = store._run(mode, owner, run_id, digest)
    if append:
        store.require_fixture_lane(mode, run_id)
    rows = mode.execute(
        "SELECT request_id,ordinal,snapshot_hash,result_hash,as_of,auto_refresh_requested "
        "FROM workflow.committed_condition_history WHERE run_id=%s ORDER BY ordinal",
        (run_id,),
    ).fetchall()
    existing = next((r for r in rows if r[0] == request_id), None)
    if existing is not None:
        if append and existing[5] != auto_refresh:
            raise store.Conflict("sequence refresh option changed")
        rows = rows[: existing[1]]
    else:
        if not append:
            raise KeyError("committed condition sequence entry not found")
        if request_id.startswith(AUTO_PREFIX) != automatic or (automatic and auto_refresh):
            raise store.Conflict("reserved automatic sequence namespace")
        if auto_refresh and auth_version is None:
            raise store.Conflict("automatic refresh requires current authority")
        if fixture_state.stopped or len(rows) >= MAX_EVENTS:
            raise store.Conflict("stopped run or sequence capacity reached")
        # Do not skip a committed capture (including incomplete snapshots).
        # A rejected/canceled earlier request also represents an unknown gap:
        # refuse the append rather than invent a crossing across missing data.
        earlier = rows[-1][4] if rows else None
        candidate = receipt(mode, owner, run_id, digest, request_id)
        if candidate.manifest is None:
            raise store.Conflict("capture not committed")
        if earlier is not None and candidate.manifest.as_of <= earlier:
            raise store.Conflict("capture order must increase")
        previous_id = rows[-1][0] if rows else None
        gap = mode.execute(
            """SELECT 1 FROM workflow.market_captures c
               WHERE c.run_id=%s AND c.request_id<>%s
                 AND c.requested_at < %s
                 AND (%s::text IS NULL OR c.requested_at >
                   (SELECT requested_at FROM workflow.market_captures
                    WHERE run_id=c.run_id AND request_id=%s))
               LIMIT 1""",
            (run_id, request_id, candidate.requested_at, previous_id, previous_id),
        ).fetchone()
        if gap:
            raise store.Conflict("capture sequence contains a missing predecessor")
        rows.append(
            (
                request_id,
                len(rows) + 1,
                candidate.manifest.snapshot_hash,
                None,
                candidate.manifest.as_of,
                auto_refresh,
            )
        )
    manifests = []
    for row in rows:
        saved = receipt(mode, owner, run_id, digest, row[0])
        if saved.manifest is None or (saved.manifest.snapshot_hash, saved.manifest.as_of) != (
            row[2],
            row[4],
        ):
            raise store.Conflict("committed sequence reference mismatch")
        manifests.append(saved.manifest)
    if sum(len(m.points) for m in manifests) > MAX_POINTS:
        raise store.Conflict("committed sequence point capacity reached")
    market.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
    market.execute("SET LOCAL statement_timeout='5s'")
    market.execute("SET LOCAL transaction_timeout='10s'")
    verify_connection(market, write=False)
    if market.execute("SELECT current_database()").fetchone() != ("autoaxe_market",):
        raise PermissionDenied("wrong market database")
    state = RunState(run_id=run_id)
    previous: SequenceResult | None = None
    result: SequenceResult | None = None
    trace: Trace = {}
    previous_trace: Trace = {}
    for row, manifest in zip(rows, manifests, strict=True):
        points = tuple(resolve_point(market, p) for p in manifest.points)
        previous = result
        previous_trace, trace = trace, {}
        state, result = step(payload, state, manifest, points, row[0], trace=trace)
        if result.ordinal != row[1] or (row[3] is not None and row[3] != result.result_hash):
            raise store.Conflict("committed sequence replay mismatch")
    assert result is not None
    if existing is None:
        mode.execute(
            """INSERT INTO workflow.committed_condition_history
               (run_id,request_id,ordinal,snapshot_hash,result_hash,as_of,auto_refresh_requested)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (
                run_id,
                request_id,
                result.ordinal,
                result.snapshot_hash,
                result.result_hash,
                result.as_of,
                auto_refresh,
            ),
        )
        if auto_refresh:
            assert auth_version is not None
            queue_generation(
                mode,
                payload,
                owner,
                digest,
                auth_version,
                previous,
                result,
                manifests[-1],
                trace=trace,
                previous_trace=previous_trace,
            )
    return result.model_copy(
        update={
            "auto_refresh_requested": rows[-1][5],
            "generation": generation_status(mode, run_id, request_id),
            "paths": path_audit.build(
                payload.graph,
                {(g.workflow_id, g.workflow_version): g for g in payload.children},
                result.nodes,
                trace,
                result.reset_epoch,
            ),
        }
    )


def apply_followup(
    mode: Connection[Any], market: Connection[Any], lease: CaptureLease, *, refresh_ok: bool
) -> None:
    """Called after capture finish in the same mode transaction. Never chain."""
    row = mode.execute(
        """SELECT g.parent_request_id,c.deadline_at FROM workflow.committed_condition_generations g
           JOIN workflow.market_captures c
             ON c.run_id=g.run_id AND c.request_id=g.followup_request_id
           WHERE g.run_id=%s AND g.followup_request_id=%s""",
        (lease.run_id, lease.request_id),
    ).fetchone()
    if row is None:
        raise store.Conflict("automatic capture missing generation")
    status, reason = "applied", "one_followup_evaluation"
    if not refresh_ok:
        status, reason = "rejected", "refresh_failed_or_unsupported"
    else:
        try:
            with mode.transaction():
                if store.db_now(mode) >= row[1]:
                    raise store.Conflict("generation deadline expired")
                replay(
                    mode,
                    market,
                    lease.owner,
                    lease.run_id,
                    lease.digest,
                    lease.request_id,
                    append=True,
                    automatic=True,
                )
                if store.db_now(mode) >= row[1]:
                    raise store.Conflict("generation deadline expired")
        except (ValueError, KeyError, PermissionError):
            status, reason = "rejected", "followup_authority_or_integrity"
    mode.execute(
        "INSERT INTO workflow.committed_condition_generation_outcomes VALUES (%s,%s,%s,%s)",
        (lease.run_id, row[0], status, reason),
    )
