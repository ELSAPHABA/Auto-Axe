"""Reference-only committed DRY_RUN action journal, under the mode run lock."""

from datetime import datetime
from decimal import Decimal, localcontext
from typing import TYPE_CHECKING, Any, Literal

from psycopg import Connection
from psycopg.types.json import Jsonb

from autoaxe.domain import workflow_committed_actions as action
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_calendar import load_calendar
from autoaxe.domain.stock_groups import Id, Model
from autoaxe.domain.volume import NEW_YORK
from autoaxe.domain.workflow_core import (
    CommittedMixedEvaluation,
    Hash,
    IndicatorNode,
    IntentNode,
    NodeResult,
    RunState,
    Truth,
    evaluate,
    group_pins,
    validate_dependencies,
)
from autoaxe.domain.workflow_refresh_scope import Path
from autoaxe.infrastructure import workflow_intraday_market as price
from autoaxe.infrastructure.market_store import PermissionDenied, gate

if TYPE_CHECKING:
    from autoaxe.infrastructure.workflow_mixed_preview import Capture
    from autoaxe.infrastructure.workflow_mixed_refresh import Generation
    from autoaxe.infrastructure.workflow_mixed_sequence import Frame, MixedSequenceResult
    from autoaxe.infrastructure.workflow_store import Imported


def stop_results(
    payload: "Imported",
    capture: "Capture | None",
    at: datetime,
    *,
    defer_scalar_stateful: bool = False,
) -> dict[str, NodeResult]:
    results = {}
    children = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    for key, graph in action.stop_graphs(
        payload.graph,
        children,
        allow_scalar_stateful=defer_scalar_stateful,
        allow_group_stateful=defer_scalar_stateful,
        allow_temporal=defer_scalar_stateful,
    ).items():
        if action.stateful_stop(graph, children):
            results[key] = NodeResult(
                raw=Truth.UNKNOWN,
                effective=Truth.UNKNOWN,
                reason="stateful_interrupt_replay_required",
            )
            continue
        referenced = validate_dependencies(graph, children)
        workflows = {(g.workflow_id, g.workflow_version): g for g in referenced}
        nodes = tuple(n for g in (graph, *referenced) for n in g.nodes)
        series = {n.config.series_id for n in nodes if isinstance(n, IndicatorNode)}
        groups = {(p.group_id, p.group_version) for n in nodes for p in group_pins(n)}
        result = evaluate(
            graph,
            RunState(run_id="interrupt"),
            CommittedMixedEvaluation(
                event_id="interrupt",
                evaluation_at=at,
                observations=tuple(o for o in capture.observations if o.series_id in series)
                if capture
                else (),
                snapshots=tuple(s for s in capture.snapshots if (s.group_id, s.version) in groups)
                if capture
                else (),
            ),
            groups={
                (g.group_id, g.version): g
                for g in payload.groups
                if (g.group_id, g.version) in groups
            },
            workflows=workflows,
        )
        results[key] = result.nodes[key]
    return results


def record_interrupt(
    mode: Connection[Any],
    payload: "Imported",
    run_id: str,
    at: datetime,
    authority: str,
    capture: "Capture",
    results: dict[str, NodeResult],
    *,
    scalar_history: dict[str, dict[str, Any]] | None = None,
    receipt_hash: str | None = None,
) -> None:
    evidence = {
        "refs": capture.evidence,
        "stops": {k: v.model_dump(mode="json", exclude={"value"}) for k, v in results.items()},
    }
    if scalar_history:
        evidence["scalar_history"] = scalar_history
    if receipt_hash is not None:
        evidence["interrupt_receipt_hash"] = receipt_hash
    mode.execute(
        """INSERT INTO workflow.committed_mixed_interrupts
           (run_id,as_of,approval_hash,authority_hash,evidence,evidence_hash)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        (
            run_id,
            at,
            payload.graph.approval_hash(),
            authority,
            Jsonb(evidence),
            canonical_sha256(evidence),
        ),
    )


def nodes(payload: "Imported") -> dict[str, IntentNode]:
    return {n.node_id: n for n in payload.graph.nodes if isinstance(n, IntentNode)}


def observe(
    mode: Connection[Any],
    payload: "Imported",
    state: RunState,
    previous: "Frame",
    frame: "Frame",
    result: "MixedSequenceResult",
    queued: tuple[str, set[Path]] | None,
    *,
    excluded: frozenset[str] = frozenset(),
) -> None:
    """Only independent original advances can arm or rearm an action."""
    if frame.reason != "ready" or frame.discontinuity or not result.source_quality_ok:
        return
    from autoaxe.infrastructure.workflow_mixed_refresh import current_ids

    old_ids, new_ids = current_ids(previous), current_ids(frame)
    advanced = {
        ref for sid, ref in new_ids.items() if ref != old_ids.get(sid) and sid not in excluded
    }
    for key, node in nodes(payload).items():
        condition = result.nodes[key]
        if not advanced.intersection(condition.input_refs):
            continue
        refs_hash = canonical_sha256(sorted(set(condition.input_refs)))
        old = mode.execute(
            """SELECT a.activation_id,a.epoch,a.trigger_refs_hash,r.ordinal
               FROM workflow.committed_mixed_action_attempts a
               LEFT JOIN workflow.committed_mixed_action_rearms r
                 ON (r.run_id,r.activation_id)=(a.run_id,a.activation_id)
               WHERE a.run_id=%s AND a.node_id=%s ORDER BY a.parent_ordinal DESC LIMIT 1""",
            (frame.run_id, key),
        ).fetchone()
        if condition.effective == Truth.FALSE:
            if old and old[1] == state.reset_epoch and old[2] != refs_hash and old[3] is None:
                mode.execute(
                    "INSERT INTO workflow.committed_mixed_action_rearms VALUES (%s,%s,%s)",
                    (frame.run_id, old[0], frame.ordinal),
                )
            continue
        if condition.effective != Truth.TRUE or queued is None or (key,) not in queued[1]:
            continue
        if old and old[1] == state.reset_epoch and (old[3] is None or old[2] == refs_hash):
            continue
        policy = payload.graph.execution_policy or "once"
        if (
            policy != "repeat_per_activation"
            and mode.execute(
                """SELECT 1 FROM workflow.committed_mixed_action_outcomes o
               JOIN workflow.committed_mixed_action_attempts a USING(run_id,generation,node_id)
               WHERE o.run_id=%s AND o.node_id=%s AND o.status='intent'
                 AND (%s OR a.epoch=%s) LIMIT 1""",
                (frame.run_id, key, policy == "once", state.reset_epoch),
            ).fetchone()
        ):
            continue
        activation_id = canonical_sha256(
            [
                frame.run_id,
                payload.graph.approval_hash(),
                state.reset_epoch,
                key,
                result.frame_hash,
                refs_hash,
            ]
        )
        mode.execute(
            """INSERT INTO workflow.committed_mixed_action_attempts
               (run_id,generation,node_id,activation_id,epoch,trigger_refs_hash,parent_ordinal)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (
                frame.run_id,
                queued[0],
                node.node_id,
                activation_id,
                state.reset_epoch,
                refs_hash,
                frame.ordinal,
            ),
        )


def resolve_price(
    market: Connection[Any],
    node: IntentNode,
    ref: price.PriceRef,
    at: datetime,
    *,
    latest: bool,
) -> action.PriceEvidence | None:
    symbol = action.mapped_symbol(node)
    if ref.series_id != node.config.price_series_id:
        return None
    info = gate(market, ref.series_id, "storage")
    gate(market, ref.series_id, "trading")
    gate(market, ref.series_id, "fetch")
    calendar = load_calendar(as_of=at.astimezone(NEW_YORK).date())
    resolved = price.read_price(market, symbol, at, at, calendar, info, require_latest=latest)
    if resolved is None or resolved[0] != ref:
        return None
    return action.PriceEvidence(
        instrument_id=node.config.instrument_id,
        series_id=ref.series_id,
        observation_id=ref.observation_id,
        value=resolved[1],
        source_event_at=ref.source_event_at,
        available_at=ref.available_at,
        ingested_at=ref.ingested_at,
    )


def price_ref(frame: "Frame", node: IntentNode) -> price.PriceRef | None:
    refs = [
        p.current
        for g in frame.groups
        for i, p in g.pairs.items()
        if i == node.config.instrument_id and p.current.series_id == node.config.price_series_id
    ]
    return refs[0] if refs and all(r == refs[0] for r in refs) else None


def activation(row: tuple[Any, ...]) -> action.Activation:
    return action.Activation(
        activation_id=row[0],
        node_id=row[1],
        epoch=row[2],
        trigger_refs_hash=row[3],
        generation=row[4],
        parent_ordinal=row[5],
    )


def exposure(
    mode: Connection[Any],
    market: Connection[Any],
    payload: "Imported",
    run_id: str,
) -> tuple[int, Decimal]:
    rows = mode.execute(
        """SELECT a.activation_id,a.node_id,a.epoch,a.trigger_refs_hash,
                  a.generation,a.parent_ordinal,
                  o.price_ref,h.as_of,o.intent_id,o.intent_hash
           FROM workflow.committed_mixed_action_outcomes o
           JOIN workflow.committed_mixed_action_attempts a USING(run_id,generation,node_id)
           JOIN workflow.committed_mixed_history h ON (h.run_id,h.ordinal)=(o.run_id,o.ordinal)
           WHERE o.run_id=%s AND o.status='intent' LIMIT 101""",
        (run_id,),
    ).fetchall()
    if len(rows) > 100:
        raise ValueError("committed intent ledger capacity")
    total = Decimal(0)
    with localcontext() as ctx:
        ctx.prec = 64
        for row in rows:
            a = activation(row)
            node = nodes(payload)[a.node_id]
            evidence = resolve_price(
                market, node, price.PriceRef.model_validate(row[6]), row[7], latest=False
            )
            if evidence is None:
                raise ValueError("committed prior intent price unavailable")
            intent = action.build_intent(payload.graph, node, run_id, a, evidence)
            if (intent.intent_id, canonical_sha256(intent.model_dump(mode="json"))) != row[8:10]:
                raise ValueError("committed prior intent integrity mismatch")
            total += Decimal(intent.notional_usd)
    return len(rows), total


def complete(
    mode: Connection[Any],
    market: Connection[Any],
    payload: "Imported",
    state: RunState,
    frame: "Frame",
    result: "MixedSequenceResult",
    generation: "Generation",
    *,
    applied: bool,
    stop_clear: bool,
    now: datetime,
) -> None:
    rows = mode.execute(
        """SELECT activation_id,node_id,epoch,trigger_refs_hash,generation,parent_ordinal
           FROM workflow.committed_mixed_action_attempts WHERE run_id=%s AND generation=%s
           ORDER BY node_id""",
        (frame.run_id, generation.generation),
    ).fetchall()
    for row in rows:
        a = activation(row)
        node = nodes(payload)[a.node_id]
        if a.parent_ordinal != generation.parent_ordinal or a.activation_id != canonical_sha256(
            [
                frame.run_id,
                payload.graph.approval_hash(),
                a.epoch,
                a.node_id,
                generation.frame_hash,
                a.trigger_refs_hash,
            ]
        ):
            raise ValueError("committed action parent mismatch")
        ref = price_ref(frame, node)
        authorized = True
        evidence = None
        count, total = 0, Decimal(0)
        if applied and stop_clear and result.nodes[a.node_id].effective == Truth.TRUE:
            try:
                # Group preview grants must never become trading grants.
                for sid in set(frame.scalars) | {
                    p.current.series_id for g in frame.groups for p in g.pairs.values()
                }:
                    gate(market, sid, "trading")
                if ref is not None:
                    evidence = resolve_price(market, node, ref, frame.as_of, latest=True)
                count, total = exposure(mode, market, payload, frame.run_id)
            except PermissionDenied:
                authorized = False
        intent, reason = action.admit(
            payload.graph,
            node,
            frame.run_id,
            a,
            result.nodes[a.node_id],
            epoch=state.reset_epoch,
            at=now,
            deadline=generation.deadline_at,
            source_quality_ok=result.source_quality_ok
            and (not authorized or fresh_at(payload, frame, now)),
            refresh_completed=applied,
            stopped=state.stopped,
            stop_clear=stop_clear,
            source_authorized=authorized,
            price=evidence,
            prior_count=count,
            prior_notional=total,
        )
        mode.execute(
            """INSERT INTO workflow.committed_mixed_action_outcomes
               (run_id,generation,node_id,status,reason,ordinal,intent_id,intent_hash,price_ref)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (
                frame.run_id,
                a.generation,
                a.node_id,
                "intent" if intent else "rejected",
                reason,
                frame.ordinal,
                intent.intent_id if intent else None,
                canonical_sha256(intent.model_dump(mode="json")) if intent else None,
                Jsonb(ref.model_dump(mode="json")) if intent and ref else None,
            ),
        )


def fresh_at(payload: "Imported", frame: "Frame", now: datetime) -> bool:
    from autoaxe.domain.workflow_calendar import bounds
    from autoaxe.infrastructure.workflow_mixed_preview import contracts

    _, _, deps = contracts(payload, frame.policies)
    session = bounds(now.astimezone(NEW_YORK).date(), payload.graph.reset_policy.calendar_version)
    # Independent admission time, not a new observation or refreshed timestamp.
    return (
        frame.as_of <= now
        and frame.scalars.keys() == deps.keys()
        and all(
            0 <= (now - ref.source_event_at).total_seconds() <= deps[sid][1]
            for sid, ref in frame.scalars.items()
        )
        and all(
            0 <= (now - p.current.source_event_at).total_seconds() <= g.policy.max_age_seconds
            for g in frame.groups
            for p in g.pairs.values()
        )
        and session is not None
        and session[0] <= frame.as_of <= now < session[1]
    )


def cancel(mode: Connection[Any], run_id: str, reason: str) -> None:
    mode.execute(
        """INSERT INTO workflow.committed_mixed_action_outcomes
           (run_id,generation,node_id,status,reason)
           SELECT a.run_id,a.generation,a.node_id,'canceled',%s
           FROM workflow.committed_mixed_action_attempts a
           LEFT JOIN workflow.committed_mixed_action_outcomes o USING(run_id,generation,node_id)
           WHERE a.run_id=%s AND o.run_id IS NULL""",
        (reason, run_id),
    )


class ActionDecision(Model):
    node_id: Id
    activation_id: Hash
    action_ordinal: Literal[0] = 0
    generation: Hash
    parent_ordinal: int
    status: Literal["awaiting_refresh", "intent", "rejected"]
    reason: str
    intent_id: Hash | None = None
    external_order_allowed: Literal[False] = False


def decisions_at(
    mode: Connection[Any],
    market: Connection[Any],
    payload: "Imported",
    frame: "Frame",
    result: "MixedSequenceResult",
) -> tuple[ActionDecision, ...]:
    """Explicit historical detail; successful intents re-resolve the original quote."""
    rows = mode.execute(
        """SELECT a.activation_id,a.node_id,a.epoch,a.trigger_refs_hash,a.generation,
                  a.parent_ordinal,g.frame_hash,g.epoch,g.parent_ordinal,
                  o.status,o.reason,o.intent_id,o.intent_hash,o.price_ref,o.ordinal,
                  r.status,r.ordinal
           FROM workflow.committed_mixed_action_attempts a
           JOIN workflow.committed_mixed_refresh g USING(run_id,generation)
           LEFT JOIN workflow.committed_mixed_action_outcomes o USING(run_id,generation,node_id)
           LEFT JOIN workflow.committed_mixed_refresh_outcomes r USING(run_id,generation)
           WHERE a.run_id=%s AND (a.parent_ordinal=%s OR o.ordinal=%s) ORDER BY a.node_id""",
        (frame.run_id, frame.ordinal, frame.ordinal),
    ).fetchall()
    decisions = []
    for row in rows:
        a = activation(row)
        node = nodes(payload)[a.node_id]
        if (a.epoch, a.parent_ordinal) != (row[7], row[8]) or a.activation_id != canonical_sha256(
            [
                frame.run_id,
                payload.graph.approval_hash(),
                a.epoch,
                a.node_id,
                row[6],
                a.trigger_refs_hash,
            ]
        ):
            raise ValueError("committed action journal binding")
        if a.parent_ordinal == frame.ordinal:
            condition = result.nodes[a.node_id]
            if (
                row[6] != result.frame_hash
                or condition.effective != Truth.TRUE
                or canonical_sha256(sorted(set(condition.input_refs))) != a.trigger_refs_hash
            ):
                raise ValueError("committed action trigger replay mismatch")
            status, reason, intent_id = "awaiting_refresh", "activation_recorded", None
        else:
            status, reason, intent_id = row[9:12]
            if (
                row[14] != frame.ordinal
                or row[16] != frame.ordinal
                or frame.refresh_generation != a.generation
                or status not in {"intent", "rejected"}
            ):
                raise ValueError("committed action outcome binding")
            if status == "intent":
                if row[15] != "applied" or result.nodes[a.node_id].effective != Truth.TRUE:
                    raise ValueError("committed action intent without valid followup")
                ref = price.PriceRef.model_validate(row[13])
                if ref != price_ref(frame, node):
                    raise ValueError("committed intent original price binding")
                for sid in set(frame.scalars) | {
                    p.current.series_id for g in frame.groups for p in g.pairs.values()
                }:
                    gate(market, sid, "trading")
                evidence = resolve_price(market, node, ref, frame.as_of, latest=False)
                if evidence is None:
                    raise ValueError("committed intent historical quote unavailable")
                intent = action.build_intent(payload.graph, node, frame.run_id, a, evidence)
                if (intent.intent_id, canonical_sha256(intent.model_dump(mode="json"))) != (
                    intent_id,
                    row[12],
                ):
                    raise ValueError("committed intent historical hash mismatch")
        decisions.append(
            ActionDecision(
                node_id=a.node_id,
                activation_id=a.activation_id,
                generation=a.generation,
                parent_ordinal=a.parent_ordinal,
                status=status,
                reason=reason,
                intent_id=intent_id,
            )
        )
    return tuple(decisions)
