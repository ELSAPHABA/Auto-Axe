"""Bounded condition-only repeated invocations, with restart and deadline."""

import pytest
from test_workflow_core import child_graph, edge, event, graph_data, node

from autoaxe.domain.workflow_core import Graph, RunState, Truth, evaluate


def loop_graph(child, *, timeout=30, intent=False):
    data = graph_data()
    body = node(
        "loop",
        "controlled_loop",
        workflow_id=child.workflow_id,
        workflow_version=1,
        approval_hash=child.approval_hash(),
        iterations=2,
        timeout_seconds=timeout,
    )
    if intent:
        data["nodes"][0] = body
        data["edges"][0] = edge("loop", "intent")
    else:
        data["nodes"] = [body, node("out", "condition_result")]
        data["edges"] = [edge("loop", "out")]
    return Graph.model_validate(data)


def test_loop_dedup_restart_and_final_barrier():
    child = child_graph()
    graph = loop_graph(child, intent=True)
    deps = {(child.workflow_id, 1): child}
    first = evaluate(graph, RunState(run_id="loop"), event(0), workflows=deps)
    assert first.nodes["loop"].hits == 1 and not first.refresh_requests
    assert not first.state.children
    saved = RunState.model_validate_json(first.state.model_dump_json())
    duplicate = evaluate(graph, saved, event(1, stamp=0), workflows=deps)
    assert duplicate.nodes["loop"].hits == 1
    second = evaluate(graph, duplicate.state, event(2), workflows=deps)
    assert second.nodes["loop"].hits == 2 and len(second.refresh_requests) == 1
    assert second.state.memory["loop"].loop_invocation == first.state.memory["loop"].loop_invocation
    last_child = second.state.children["loop"]
    generation = second.refresh_requests[0].generation
    final = evaluate(
        graph,
        second.state,
        event(3, refresh={"generation": generation, "status": "completed"}),
        workflows=deps,
    )
    assert len(final.new_intents) == 1
    assert final.nodes["loop"].hits == 2
    assert final.state.children["loop"] == last_child
    repeated = evaluate(graph, final.state, event(4), workflows=deps)
    assert repeated.nodes["loop"].hits == 2 and not repeated.new_intents


def test_loop_timeout_and_reset():
    child = child_graph()
    graph = loop_graph(child, timeout=2)
    deps = {(child.workflow_id, 1): child}
    first = evaluate(graph, RunState(run_id="loop"), event(0), workflows=deps)
    expired = evaluate(graph, first.state, event(2), workflows=deps)
    assert expired.nodes["loop"].reason == "loop_timeout"
    assert expired.nodes["out"].effective == Truth.UNKNOWN
    assert expired.nodes["loop"].hits == 1
    later = evaluate(graph, expired.state, event(3), workflows=deps)
    assert later.nodes["loop"].reason == "loop_timeout"
    next_cycle = evaluate(graph, later.state, event(3 * 86400), workflows=deps)
    assert next_cycle.nodes["loop"].hits == 1
    assert (
        next_cycle.state.memory["loop"].loop_invocation
        != first.state.memory["loop"].loop_invocation
    )


def test_loop_cannot_execute_action_body():
    child = Graph.model_validate({**graph_data(), "workflow_id": "unsafe"})
    graph = loop_graph(child)
    with pytest.raises(ValueError, match="condition-only"):
        evaluate(
            graph, RunState(run_id="unsafe"), event(0), workflows={(child.workflow_id, 1): child}
        )
