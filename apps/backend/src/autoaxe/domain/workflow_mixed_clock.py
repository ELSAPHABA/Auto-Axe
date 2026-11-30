"""Time-only mixed condition transitions; no new observations or achievements."""

from datetime import datetime

from autoaxe.domain.workflow_clock import clock_transition
from autoaxe.domain.workflow_committed_clock import (
    boundary,
    breaks_continuity,
    due,
    timer_due,
)
from autoaxe.domain.workflow_core import (
    EvaluationResult,
    Graph,
    LatchNode,
    NodeResult,
    RunState,
    TimerNode,
    Truth,
    supports_committed_mixed,
)


def needed(graph: Graph, state: RunState, at: datetime, *, invalidate: bool) -> bool:
    if state.evaluation_at is None or state.stopped or at <= state.evaluation_at:
        return False
    return bool((invalidate and state.memory) or due(graph, state, at, {}))


def transition(
    graph: Graph, state: RunState, at: datetime, *, invalidate: bool
) -> EvaluationResult:
    if (
        not supports_committed_mixed(graph)
        or state.children
        or state.pending
        or state.emitted
        or state.refresh_attempted
        or state.action_activations
        or not needed(graph, state, at, invalidate=invalidate)
    ):
        raise ValueError("mixed clock requires due condition-only state")
    reset, active, crossed = boundary(graph, state, at)
    result = clock_transition(graph, state, at)
    if reset:
        return result
    memory = dict(result.state.memory)
    nodes = dict(result.nodes)

    def report(node_id: str, reason: str) -> None:
        nodes[node_id] = NodeResult(raw=Truth.UNKNOWN, effective=Truth.UNKNOWN, reason=reason)

    if invalidate or crossed or not active:
        memory.clear()
        for node in graph.nodes:
            report(node.node_id, "mixed_clock_input_invalidated")
    else:
        continuous = not breaks_continuity(graph, state, at, {})
        for node in graph.nodes:
            old = memory.get(node.node_id)
            if old is None:
                continue
            if isinstance(node, LatchNode) and old.expires and old.expires <= at:
                memory[node.node_id] = old.model_copy(update={"hits": 0, "expires": None})
                report(node.node_id, "mixed_clock_latch_expired")
            elif isinstance(node, TimerNode):
                if node.node_type == "wait" and not continuous:
                    memory[node.node_id] = old.model_copy(
                        update={"since": None, "last_raw": Truth.UNKNOWN}
                    )
                    report(node.node_id, "mixed_clock_wait_invalidated")
                elif timer_due(node, state, at):
                    report(node.node_id, "mixed_clock_" + node.node_type + "_due_requires_event")
    return result.model_copy(
        update={"state": result.state.model_copy(update={"memory": memory}), "nodes": nodes}
    )
