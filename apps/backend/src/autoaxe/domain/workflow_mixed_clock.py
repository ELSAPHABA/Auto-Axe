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
    WorkflowConditionNode,
    mixed_sources,
    supports_committed_mixed,
    validate_dependencies,
)


def needed(
    graph: Graph,
    state: RunState,
    at: datetime,
    *,
    invalidate: bool,
    workflows: dict[tuple[str, int], Graph] | None = None,
) -> bool:
    if state.evaluation_at is None or state.stopped or at <= state.evaluation_at:
        return False
    return bool(
        (invalidate and (state.memory or state.children)) or due(graph, state, at, workflows or {})
    )


def transition(
    graph: Graph,
    state: RunState,
    at: datetime,
    *,
    invalidate: bool,
    workflows: dict[tuple[str, int], Graph] | None = None,
) -> EvaluationResult:
    definitions = workflows or {}
    referenced = validate_dependencies(graph, definitions)
    if (
        not supports_committed_mixed(graph)
        or any(not supports_committed_mixed(g) for g in referenced)
        or not state.children.keys()
        <= {n.node_id for n in graph.nodes if isinstance(n, WorkflowConditionNode)}
        or state.pending
        or state.emitted
        or state.refresh_attempted
        or state.action_activations
        or not needed(graph, state, at, invalidate=invalidate, workflows=definitions)
    ):
        raise ValueError("mixed clock requires due condition-only state")
    mixed_sources(graph, state, definitions)
    reset, active, crossed = boundary(graph, state, at)
    result = clock_transition(graph, state, at, fixture_temporal=False)
    if reset:
        return result
    memory = dict(result.state.memory)
    children = dict(result.state.children)
    nodes = dict(result.nodes)

    def report(node_id: str, reason: str) -> None:
        nodes[node_id] = NodeResult(raw=Truth.UNKNOWN, effective=Truth.UNKNOWN, reason=reason)

    if invalidate or crossed or not active:
        memory.clear()
        children.clear()
        for node in graph.nodes:
            report(node.node_id, "mixed_clock_input_invalidated")
    else:
        continuous = not breaks_continuity(graph, state, at, definitions)
        for node in graph.nodes:
            if isinstance(node, WorkflowConditionNode) and node.node_id in children:
                child = definitions[(node.config.workflow_id, node.config.workflow_version)]
                invocation = children[node.node_id]
                if needed(child, invocation, at, invalidate=False, workflows=definitions):
                    child_result = transition(
                        child, invocation, at, invalidate=False, workflows=definitions
                    )
                    children[node.node_id] = child_result.state
                    report(node.node_id, "mixed_clock_child_transition")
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
        update={
            "state": result.state.model_copy(update={"memory": memory, "children": children}),
            "nodes": nodes,
        }
    )
