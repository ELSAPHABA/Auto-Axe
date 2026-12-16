"""Bounded condition-only repeated invocations, with restart and deadline."""

from datetime import timedelta

import pytest
from test_workflow_core import NOW, child_graph, edge, event, graph_data, node

from autoaxe.domain.workflow_clock import clock_transition, next_due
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


def test_clock_loop_deadline_without_live_child_breaks_downstream_wait():
    child = child_graph()
    deps = {(child.workflow_id, 1): child}
    data = loop_graph(child, timeout=2).model_dump(mode="json")
    data["nodes"] += [node("not", "logic", operator="NOT"), node("wait", "wait", seconds=3)]
    data["edges"] = [edge("loop", "not"), edge("not", "wait"), edge("wait", "out")]
    graph = Graph.model_validate(data)
    first = evaluate(graph, RunState(run_id="loop"), event(0), workflows=deps)
    assert first.state.memory["loop"].stage == 1 and not first.state.children
    assert first.state.memory["wait"].since == NOW
    state = RunState.model_validate_json(first.state.model_dump_json())
    deadline = NOW + timedelta(seconds=2)
    assert next_due(state, graph, workflows=deps) == deadline
    expired = clock_transition(graph, state, deadline, workflows=deps)
    assert expired.nodes["loop"].reason == "clock_loop_timeout"
    assert expired.state.memory["loop"] == state.memory["loop"]
    assert expired.state.memory["wait"].since is None
    assert not expired.new_intents and not expired.refresh_requests
    assert all(n.effective == Truth.UNEVALUATED for n in expired.nodes.values())
    assert next_due(expired.state, graph, workflows=deps) == state.cycle.last_close
    later = evaluate(graph, expired.state, event(3), workflows=deps)
    assert later.nodes["loop"].reason == "loop_timeout"
    assert later.nodes["out"].effective == Truth.UNKNOWN


def test_clock_active_loop_body_expiry_and_timeout_are_distinct():
    child = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "timed-body",
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="10"),
                node("l", "latch", hits=1, expires_seconds=10),
                node("wait", "wait", seconds=20),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "wait"), edge("wait", "out")],
        }
    )
    graph = loop_graph(child, timeout=30)
    deps = {(child.workflow_id, 1): child}
    first = evaluate(graph, RunState(run_id="loop"), event(0), workflows=deps)
    state = evaluate(graph, first.state, event(1, signal="9"), workflows=deps).state
    saved = RunState.model_validate_json(state.model_dump_json())
    assert saved.memory["loop"].stage == 0
    assert saved.children["loop"].memory["wait"].since == NOW
    deadline = NOW + timedelta(seconds=10)
    assert next_due(saved, graph, workflows=deps) == deadline
    with pytest.raises(ValueError, match="missing or mismatched child"):
        next_due(saved, graph)
    tick = clock_transition(graph, saved, deadline, workflows=deps)
    assert tick.nodes["loop"].reason == "clock_child_transition"
    assert tick.state.children["loop"].memory["l"].hits == 0
    assert tick.state.children["loop"].memory["wait"].since is None
    assert tick.state.memory["loop"] == saved.memory["loop"]
    assert not tick.new_intents and not tick.refresh_requests
    assert next_due(tick.state, graph, workflows=deps) == NOW + timedelta(seconds=30)
    expired = clock_transition(graph, tick.state, NOW + timedelta(seconds=30), workflows=deps)
    assert expired.nodes["loop"].reason == "clock_loop_timeout"
    assert "loop" not in expired.state.children
    assert next_due(expired.state, graph, workflows=deps) == saved.cycle.last_close


def test_clock_completed_loop_retains_frozen_body_and_ignores_timeout():
    child = child_graph()
    graph = loop_graph(child, timeout=5)
    deps = {(child.workflow_id, 1): child}
    first = evaluate(graph, RunState(run_id="loop"), event(0), workflows=deps)
    done = evaluate(graph, first.state, event(1), workflows=deps).state
    assert done.memory["loop"].stage == 2
    assert next_due(done, graph, workflows=deps) == done.cycle.last_close
    tick = clock_transition(graph, done, NOW + timedelta(seconds=5), workflows=deps)
    assert tick.state.memory == done.memory
    assert tick.state.children == done.children
    assert not tick.new_intents
