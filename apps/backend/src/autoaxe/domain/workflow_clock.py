"""Clock-only transitions: no input observations, no condition hits or intents."""

from datetime import datetime

from autoaxe.domain.workflow_calendar import NY, advance, bounds, in_regular_session
from autoaxe.domain.workflow_core import (
    EvaluationResult,
    Graph,
    IndicatorNode,
    LatchNode,
    NodeResult,
    RunState,
    TimerNode,
    Truth,
)


def next_due(state: RunState, graph: Graph) -> datetime | None:
    if state.stopped:
        return None
    if state.cycle is None:
        return state.evaluation_at
    deadlines = [state.cycle.last_close, *(r.deadline_at for r in state.pending.values())]
    for node in graph.nodes:
        if isinstance(node, LatchNode):
            memory = state.memory.get(node.node_id)
            if memory is not None and memory.expires is not None:
                deadlines.append(memory.expires)
    if state.pending and state.evaluation_at is not None:
        session = bounds(
            state.evaluation_at.astimezone(NY).date(), graph.reset_policy.calendar_version
        )
        if session and state.evaluation_at < session[1]:
            deadlines.append(session[1])
    return min(deadlines)


def clock_transition(
    graph: Graph, state: RunState, at: datetime, *, fixture_temporal: bool = True
) -> EvaluationResult:
    if state.stopped or (state.evaluation_at is not None and at <= state.evaluation_at):
        raise ValueError("clock transition requires an active run and increasing time")
    cycle, epoch, active = advance(
        state.cycle,
        state.reset_epoch,
        at,
        graph.reset_policy.business_days,
        graph.reset_policy.calendar_version,
    )
    reset = epoch != state.reset_epoch or (state.cycle is None and state.evaluation_at is not None)
    pending = {
        key: req
        for key, req in state.pending.items()
        if not reset and active and at < req.deadline_at
    }
    update = dict(
        cycle=cycle,
        reset_epoch=epoch,
        pending=pending,
        evaluation_at=at,
        evaluation_seq=state.evaluation_seq + 1,
    )
    if reset:
        update.update(
            memory={}, children={}, refresh_attempted=(), watermarks={}, action_activations={}
        )
    reasons: dict[str, str] = {}
    # The committed clock wrappers retain their own original-reference proof
    # and transition reporting; this branch serves only the fixture clock.
    if fixture_temporal and not reset:
        memory = dict(state.memory)
        definitions = {n.node_id: n for n in graph.nodes}
        version = graph.reset_policy.calendar_version
        crossed = bool(
            not active
            or state.evaluation_at is not None
            and (
                state.evaluation_at.astimezone(NY).date() != at.astimezone(NY).date()
                or not in_regular_session(state.evaluation_at, version)
            )
        )
        discontinuous: set[str] = set()
        for i in graph.order():
            node = definitions[i]
            old = memory.get(i)
            if any(
                edge.target_node_id == i and edge.source_node_id in discontinuous
                for edge in graph.edges
            ):
                discontinuous.add(i)
            if old is None:
                continue
            if isinstance(node, LatchNode) and old.expires and old.expires <= at:
                memory[i] = old.model_copy(update={"hits": 0, "expires": None})
                discontinuous.add(i)
                reasons[i] = "clock_latch_expired"
            elif (
                isinstance(node, LatchNode)
                and old.hits >= node.config.hits
                and not any(
                    edge.target_node_id == i
                    and edge.target_port == "activation"
                    and edge.source_node_id in discontinuous
                    for edge in graph.edges
                )
            ):
                # An unexpired latch shields its effective result from
                # condition-input expiry, but not from loss of activation.
                discontinuous.discard(i)
            elif (
                isinstance(node, TimerNode)
                and node.node_type == "wait"
                and (crossed or i in discontinuous)
                and old.since is not None
            ):
                memory[i] = old.model_copy(update={"since": None, "last_raw": Truth.UNKNOWN})
                reasons[i] = "clock_wait_invalidated"
            elif isinstance(node, IndicatorNode) and node.config.trigger != "level" and crossed:
                memory.pop(i)
                discontinuous.add(i)
                reasons[i] = "clock_input_invalidated"
        update["memory"] = memory
    nodes = {
        n.node_id: NodeResult(
            raw=Truth.UNEVALUATED,
            effective=Truth.UNEVALUATED,
            reason="clock_reset"
            if reset
            else "clock_refresh_expired"
            if n.node_id in state.pending and n.node_id not in pending
            else reasons.get(n.node_id, "clock_only"),
        )
        for n in graph.nodes
    }
    return EvaluationResult(
        state=state.model_copy(update=update), nodes=nodes, refresh_requests=(), new_intents=()
    )
