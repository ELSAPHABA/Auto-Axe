"""Conservative clock-only condition transitions; no new market achievements."""

from datetime import datetime, timedelta

from autoaxe.domain.workflow_calendar import NY, advance, bounds
from autoaxe.domain.workflow_clock import clock_transition
from autoaxe.domain.workflow_core import (
    EvaluationResult,
    Graph,
    IndicatorNode,
    LatchNode,
    NodeResult,
    RunState,
    TimerNode,
    Truth,
    WorkflowConditionNode,
    supports_committed_sequence,
)

Definitions = dict[tuple[str, int], Graph]


def boundary(graph: Graph, state: RunState, at: datetime) -> tuple[bool, bool, bool]:
    """Return reset, regular session active, and session boundary crossed."""
    if state.evaluation_at is None:
        raise ValueError("committed clock requires a prior event")
    cycle, epoch, active = advance(
        state.cycle,
        state.reset_epoch,
        at,
        graph.reset_policy.business_days,
        graph.reset_policy.calendar_version,
    )
    previous_day = state.evaluation_at.astimezone(NY).date()
    previous_session = bounds(previous_day, graph.reset_policy.calendar_version)
    previous_active = bool(
        state.cycle
        and previous_session
        and state.cycle.first_open <= state.evaluation_at
        and previous_session[0] <= state.evaluation_at < previous_session[1]
    )
    reset = epoch != state.reset_epoch or state.cycle is None
    crossed = (
        reset
        or cycle != state.cycle
        or previous_active != active
        or (previous_active and previous_day != at.astimezone(NY).date())
    )
    return reset, active, crossed


def timer_due(node: TimerNode, state: RunState, at: datetime) -> bool:
    memory = state.memory.get(node.node_id)
    if memory is None or memory.since is None or state.evaluation_at is None:
        return False
    if node.node_type == "wait" and memory.last_raw != Truth.TRUE:
        return False
    due = memory.since + timedelta(seconds=node.config.seconds)
    return state.evaluation_at < due <= at


def due(graph: Graph, state: RunState, at: datetime, children: Definitions) -> bool:
    if state.stopped or state.evaluation_at is None or at <= state.evaluation_at:
        return False
    _, _, crossed = boundary(graph, state, at)
    if crossed:
        return True
    for node in graph.nodes:
        memory = state.memory.get(node.node_id)
        if isinstance(node, LatchNode) and memory and memory.expires and memory.expires <= at:
            return True
        if isinstance(node, TimerNode) and timer_due(node, state, at):
            return True
        if isinstance(node, WorkflowConditionNode) and node.node_id in state.children:
            child = children[(node.config.workflow_id, node.config.workflow_version)]
            if due(child, state.children[node.node_id], at, children):
                return True
    return False


def breaks_continuity(graph: Graph, state: RunState, at: datetime, children: Definitions) -> bool:
    """A time-only transition may invalidate a downstream continuous wait."""
    _, active, crossed = boundary(graph, state, at)
    if crossed or not active:
        return True
    for node in graph.nodes:
        memory = state.memory.get(node.node_id)
        if isinstance(node, LatchNode) and memory and memory.expires and memory.expires <= at:
            return True
        if (
            isinstance(node, TimerNode)
            and node.node_type == "timeout"
            and timer_due(node, state, at)
        ):
            return True
        if isinstance(node, WorkflowConditionNode) and node.node_id in state.children:
            child = children[(node.config.workflow_id, node.config.workflow_version)]
            if breaks_continuity(child, state.children[node.node_id], at, children):
                return True
    return False


def transition(
    graph: Graph,
    state: RunState,
    at: datetime,
    ready: set[str],
    children: Definitions,
    *,
    all_ready: bool,
) -> EvaluationResult:
    """Advance only time and invalidation, never count or promote an old observation.

    A completed wait is reported as awaiting market reevaluation, not TRUE.
    A clock result is never a fresh condition or execution signal.
    """
    if (
        not supports_committed_sequence(graph)
        or state.emitted
        or state.pending
        or state.refresh_attempted
        or state.action_activations
    ):
        raise ValueError("committed clock requires condition-only state")
    reset, active, crossed = boundary(graph, state, at)
    result = clock_transition(graph, state, at, fixture_temporal=False)
    if reset:
        return result
    memory = dict(result.state.memory)
    invocations = dict(result.state.children)
    nodes = dict(result.nodes)
    continuous = all_ready and not breaks_continuity(graph, state, at, children)

    def report(node_id: str, reason: str, *, hits: int = 0, unknown: bool = False) -> None:
        truth = Truth.UNKNOWN if unknown else Truth.UNEVALUATED
        nodes[node_id] = NodeResult(raw=truth, effective=truth, reason=reason, hits=hits)

    for node in graph.nodes:
        i = node.node_id
        old = memory.get(i)
        if isinstance(node, IndicatorNode):
            if crossed or not active or node.config.series_id not in ready:
                memory.pop(i, None)
                report(i, "clock_input_invalidated", unknown=True)
        elif isinstance(node, LatchNode) and old is not None:
            if old.expires is not None and old.expires <= at:
                memory[i] = old.model_copy(update={"hits": 0, "expires": None})
                report(i, "clock_latch_expired", unknown=True)
            else:
                report(i, "clock_latch_retained", hits=old.hits)
        elif isinstance(node, TimerNode) and old is not None:
            if node.node_type == "wait" and not continuous:
                memory[i] = old.model_copy(update={"since": None, "last_raw": Truth.UNKNOWN})
                report(i, "clock_wait_invalidated", unknown=True)
            elif timer_due(node, state, at):
                report(i, "clock_" + node.node_type + "_due_requires_event", unknown=True)
        elif isinstance(node, WorkflowConditionNode) and i in invocations:
            child = children[(node.config.workflow_id, node.config.workflow_version)]
            child_result = transition(
                child, invocations[i], at, ready, children, all_ready=continuous
            )
            invocations[i] = child_result.state
            report(i, "clock_child_transition")
    return result.model_copy(
        update={
            "state": result.state.model_copy(update={"memory": memory, "children": invocations}),
            "nodes": nodes,
        }
    )
