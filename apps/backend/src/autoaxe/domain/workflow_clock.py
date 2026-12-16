"""Clock-only transitions: no input observations, no condition hits or intents."""

from datetime import datetime, timedelta

from autoaxe.domain.workflow_calendar import NY, advance, bounds, in_regular_session
from autoaxe.domain.workflow_core import (
    EvaluationResult,
    Graph,
    IndicatorNode,
    LatchNode,
    LoopNode,
    Memory,
    NodeResult,
    RunState,
    TimerNode,
    Truth,
    WorkflowConditionNode,
    validate_dependencies,
)


def _loop_deadline(node: LoopNode, memory: Memory | None) -> datetime | None:
    if memory is None or memory.since is None or memory.stage >= node.config.iterations:
        return None
    return memory.since + timedelta(seconds=node.config.timeout_seconds)


def next_due(
    state: RunState, graph: Graph, *, workflows: dict[tuple[str, int], Graph] | None = None
) -> datetime | None:
    if state.stopped:
        return None
    if state.cycle is None:
        return state.evaluation_at
    definitions = workflows or {}
    if workflows is not None or any(
        isinstance(n, (WorkflowConditionNode, LoopNode)) and n.node_id in state.children
        for n in graph.nodes
    ):
        validate_dependencies(graph, definitions)
    deadlines = [state.cycle.last_close, *(r.deadline_at for r in state.pending.values())]
    for node in graph.nodes:
        if isinstance(node, LatchNode):
            memory = state.memory.get(node.node_id)
            if memory is not None and memory.expires is not None:
                deadlines.append(memory.expires)
        elif isinstance(node, LoopNode):
            deadline = _loop_deadline(node, state.memory.get(node.node_id))
            if deadline is not None and (
                state.evaluation_at is None
                or deadline > state.evaluation_at
                or node.node_id in state.children
            ):
                deadlines.append(deadline)
                # A completed loop retains its final body for non-mutating
                # verification; only an unfinished active invocation is ticked.
                if node.node_id in state.children:
                    child = definitions[(node.config.workflow_id, node.config.workflow_version)]
                    due = next_due(state.children[node.node_id], child, workflows=definitions)
                    if due is not None:
                        deadlines.append(due)
        elif isinstance(node, WorkflowConditionNode) and node.node_id in state.children:
            child = definitions[(node.config.workflow_id, node.config.workflow_version)]
            due = next_due(state.children[node.node_id], child, workflows=definitions)
            if due is not None:
                deadlines.append(due)
    if state.pending and state.evaluation_at is not None:
        session = bounds(
            state.evaluation_at.astimezone(NY).date(), graph.reset_policy.calendar_version
        )
        if session and state.evaluation_at < session[1]:
            deadlines.append(session[1])
    return min(deadlines)


def clock_transition(
    graph: Graph,
    state: RunState,
    at: datetime,
    *,
    fixture_temporal: bool = True,
    workflows: dict[tuple[str, int], Graph] | None = None,
    discontinuity_out: set[str] | None = None,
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
        if discontinuity_out is not None:
            discontinuity_out.update(n.node_id for n in graph.nodes)
    reasons: dict[str, str] = {}
    # The committed clock wrappers retain their own original-reference proof
    # and transition reporting; this branch serves only the fixture clock.
    if fixture_temporal and not reset:
        memory = dict(state.memory)
        invocations = dict(state.children)
        child_defs = workflows or {}
        if workflows is not None or any(
            isinstance(n, (WorkflowConditionNode, LoopNode)) and n.node_id in invocations
            for n in graph.nodes
        ):
            validate_dependencies(graph, child_defs)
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
            loop_due = _loop_deadline(node, old) if isinstance(node, LoopNode) else None
            if loop_due is not None and loop_due <= at:
                if (
                    i in invocations
                    or state.evaluation_at is None
                    or state.evaluation_at < loop_due
                ):
                    invocations.pop(i, None)
                    discontinuous.add(i)
                    reasons[i] = "clock_loop_timeout"
            elif (
                isinstance(node, WorkflowConditionNode)
                or isinstance(node, LoopNode)
                and loop_due is not None
            ) and i in invocations:
                child = child_defs[(node.config.workflow_id, node.config.workflow_version)]
                child_state = invocations[i]
                due = next_due(child_state, child, workflows=child_defs)
                if due is not None and due <= at:
                    child_discontinuous: set[str] = set()
                    child_tick = clock_transition(
                        child,
                        child_state,
                        at,
                        workflows=child_defs,
                        discontinuity_out=child_discontinuous,
                    )
                    invocations[i] = child_tick.state
                    result_id = next(
                        n.node_id for n in child.nodes if n.node_type == "condition_result"
                    )
                    if result_id in child_discontinuous:
                        discontinuous.add(i)
                    reasons[i] = "clock_child_transition"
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
                discontinuous.add(i)
                reasons[i] = "clock_wait_invalidated"
            elif isinstance(node, IndicatorNode) and node.config.trigger != "level" and crossed:
                memory.pop(i)
                discontinuous.add(i)
                reasons[i] = "clock_input_invalidated"
        update["memory"] = memory
        update["children"] = invocations
        if discontinuity_out is not None:
            discontinuity_out.update(discontinuous)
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
