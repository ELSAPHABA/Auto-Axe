"""Clock-only transitions: no input observations, no condition hits or intents."""

from datetime import datetime

from autoaxe.domain.workflow_calendar import NY, advance, bounds
from autoaxe.domain.workflow_core import EvaluationResult, Graph, NodeResult, RunState, Truth


def next_due(state: RunState, graph: Graph) -> datetime | None:
    if state.stopped:
        return None
    if state.cycle is None:
        return state.evaluation_at
    deadlines = [state.cycle.last_close, *(r.deadline_at for r in state.pending.values())]
    if state.pending and state.evaluation_at is not None:
        session = bounds(
            state.evaluation_at.astimezone(NY).date(), graph.reset_policy.calendar_version
        )
        if session and state.evaluation_at < session[1]:
            deadlines.append(session[1])
    return min(deadlines)


def clock_transition(graph: Graph, state: RunState, at: datetime) -> EvaluationResult:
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
    nodes = {
        n.node_id: NodeResult(
            raw=Truth.UNEVALUATED,
            effective=Truth.UNEVALUATED,
            reason="clock_reset"
            if reset
            else "clock_refresh_expired"
            if n.node_id in state.pending and n.node_id not in pending
            else "clock_only",
        )
        for n in graph.nodes
    }
    return EvaluationResult(
        state=state.model_copy(update=update), nodes=nodes, refresh_requests=(), new_intents=()
    )
