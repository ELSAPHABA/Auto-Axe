"""Time-only group transitions; never synthesize market achievements."""

from datetime import datetime

from autoaxe.domain.workflow_clock import clock_transition
from autoaxe.domain.workflow_committed_clock import boundary, due
from autoaxe.domain.workflow_core import (
    EvaluationResult,
    Graph,
    LatchNode,
    NodeResult,
    RunState,
    Truth,
    supports_committed_group,
)


def needed(graph: Graph, state: RunState, at: datetime, *, invalidate: bool) -> bool:
    if state.evaluation_at is None or state.stopped or at <= state.evaluation_at:
        return False
    return bool((invalidate and state.memory) or due(graph, state, at, {}))


def transition(
    graph: Graph, state: RunState, at: datetime, *, invalidate: bool
) -> EvaluationResult:
    if (
        not supports_committed_group(graph)
        or state.children
        or state.pending
        or state.emitted
        or state.refresh_attempted
        or state.action_activations
        or not needed(graph, state, at, invalidate=invalidate)
    ):
        raise ValueError("group clock requires due condition-only state")
    reset, active, crossed = boundary(graph, state, at)
    result = clock_transition(graph, state, at, fixture_temporal=False)
    if reset:
        return result
    memory = dict(result.state.memory)
    nodes = dict(result.nodes)
    if invalidate or crossed or not active:
        memory.clear()
        nodes = {
            n.node_id: NodeResult(
                raw=Truth.UNKNOWN, effective=Truth.UNKNOWN, reason="group_clock_input_invalidated"
            )
            for n in graph.nodes
        }
    else:
        for node in graph.nodes:
            old = memory.get(node.node_id)
            if isinstance(node, LatchNode) and old and old.expires and old.expires <= at:
                memory[node.node_id] = old.model_copy(update={"hits": 0, "expires": None})
                nodes[node.node_id] = NodeResult(
                    raw=Truth.UNKNOWN, effective=Truth.UNKNOWN, reason="group_clock_latch_expired"
                )
    return result.model_copy(
        update={
            "state": result.state.model_copy(update={"memory": memory}),
            "nodes": nodes,
        }
    )
