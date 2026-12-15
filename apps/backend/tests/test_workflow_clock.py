"""Clock transitions never manufacture observations, hits or order intents."""

from datetime import timedelta

import pytest
from test_workflow_core import NOW, edge, event, graph_data, nested_wait_graph, node

from autoaxe.domain.workflow_clock import clock_transition, next_due
from autoaxe.domain.workflow_core import Graph, RunState, Truth, evaluate


def test_clock_expiry_and_reset_preserve_risk_history():
    graph = Graph.model_validate(graph_data())
    before = evaluate(graph, RunState(run_id="clock"), event(0))
    request = before.refresh_requests[0]
    assert next_due(before.state, graph) == request.deadline_at
    expired = clock_transition(graph, before.state, request.deadline_at)
    assert not expired.state.pending and not expired.new_intents
    assert expired.state.memory == before.state.memory
    assert expired.state.refresh_attempted == before.state.refresh_attempted
    assert expired.nodes["intent"].reason == "clock_refresh_expired"
    assert all(n.effective == Truth.UNEVALUATED for n in expired.nodes.values())
    ack = {"generation": request.generation, "status": "completed"}
    filled = evaluate(graph, before.state, event(1, refresh=ack))
    assert len(filled.new_intents) == 1
    boundary = clock_transition(graph, filled.state, NOW + timedelta(hours=3))
    assert boundary.state.reset_epoch == 1
    assert not boundary.state.memory and not boundary.state.watermarks
    assert boundary.state.emitted == filled.state.emitted
    assert not boundary.new_intents
    caught = clock_transition(graph, boundary.state, NOW + timedelta(days=5))
    assert caught.state.reset_epoch == 3
    assert caught.state.emitted == filled.state.emitted
    assert next_due(caught.state, graph) > caught.state.evaluation_at
    with pytest.raises(ValueError):
        clock_transition(graph, caught.state, caught.state.evaluation_at)
    with pytest.raises(ValueError):
        clock_transition(
            graph, caught.state.model_copy(update={"stopped": True}), NOW + timedelta(days=6)
        )


def test_multi_session_cycle_cancels_pending_at_daily_close():
    data = graph_data()
    data["reset_policy"]["business_days"] = 5
    data["risk"]["refresh_timeout_seconds"] = 300
    graph = Graph.model_validate(data)
    before = evaluate(graph, RunState(run_id="clock"), event(3 * 3600 - 10))
    assert before.refresh_requests
    due = next_due(before.state, graph)
    assert due == NOW + timedelta(hours=3)
    tick = clock_transition(graph, before.state, due)
    assert tick.state.reset_epoch == 0 and not tick.state.pending
    assert tick.state.memory == before.state.memory
    assert next_due(tick.state, graph) == tick.state.cycle.last_close


def latch_graph():
    return Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="10"),
                node("l", "latch", hits=1, expires_seconds=10),
                node("wait", "wait", seconds=10),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "wait"), edge("wait", "out")],
        }
    )


def test_fixture_clock_schedules_latch_expiry_and_breaks_wait_after_restart():
    graph = latch_graph()
    first = evaluate(graph, RunState(run_id="clock"), event(0))
    rearmed = evaluate(graph, first.state, event(1, signal="9"))
    unknown = evaluate(graph, rearmed.state, event(2).model_copy(update={"observations": ()}))
    assert unknown.nodes["l"].raw == Truth.UNKNOWN
    assert unknown.nodes["l"].effective == Truth.TRUE
    state = RunState.model_validate_json(unknown.state.model_dump_json())
    deadline = NOW + timedelta(seconds=10)
    assert next_due(state, graph) == deadline
    expired = clock_transition(graph, state, deadline)
    assert expired.state.memory["l"].hits == 0
    assert expired.state.memory["l"].expires is None
    assert expired.state.memory["l"].armed
    assert expired.state.memory["wait"].since is None
    assert expired.nodes["l"].reason == "clock_latch_expired"
    assert all(result.effective == Truth.UNEVALUATED for result in expired.nodes.values())
    assert not expired.refresh_requests and not expired.new_intents
    assert next_due(expired.state, graph) == state.cycle.last_close
    restored = RunState.model_validate_json(expired.state.model_dump_json())
    relatch = evaluate(graph, restored, event(11))
    assert relatch.nodes["l"].effective == Truth.TRUE
    assert relatch.nodes["wait"].effective == Truth.FALSE
    assert relatch.state.memory["wait"].since == NOW + timedelta(seconds=11)


def test_fixture_clock_cycle_close_takes_precedence_over_equal_latch_expiry():
    graph = latch_graph()
    first = evaluate(graph, RunState(run_id="clock"), event(3 * 3600 - 10))
    close = NOW + timedelta(hours=3)
    assert first.state.memory["l"].expires == close
    assert next_due(first.state, graph) == close
    saved = RunState.model_validate_json(first.state.model_dump_json())
    reset = clock_transition(graph, saved, close)
    assert reset.state.reset_epoch == 1
    assert not reset.state.memory and not reset.state.watermarks
    assert reset.nodes["l"].reason == "clock_reset"
    assert not reset.refresh_requests and not reset.new_intents
    caught_up = clock_transition(graph, reset.state, NOW + timedelta(days=5))
    assert caught_up.state.reset_epoch == 3
    assert not caught_up.state.memory


@pytest.mark.parametrize("activation", [False, True])
def test_fixture_clock_live_latch_barrier(activation):
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="10"),
                node("l1", "latch", hits=1, expires_seconds=10),
                node("l2", "latch", hits=1, expires_seconds=30),
                node("wait", "wait", seconds=20),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l1"), edge("l2", "wait"), edge("wait", "out")]
            + (
                [edge("c", "l2"), edge("l1", "l2", target_port="activation")]
                if activation
                else [edge("l1", "l2")]
            ),
        }
    )
    first = evaluate(graph, RunState(run_id="clock"), event(0))
    assert first.nodes["l2"].effective == Truth.TRUE
    saved = RunState.model_validate_json(first.state.model_dump_json())
    tick = clock_transition(graph, saved, NOW + timedelta(seconds=10))
    assert tick.state.memory["l1"].hits == 0
    assert tick.state.memory["l2"] == saved.memory["l2"]
    assert tick.state.memory["wait"].since == (None if activation else NOW)
    assert not tick.new_intents and not tick.refresh_requests
    assert all(result.effective == Truth.UNEVALUATED for result in tick.nodes.values())
    if not activation:
        restored = RunState.model_validate_json(tick.state.model_dump_json())
        completed = evaluate(graph, restored, event(20))
        assert completed.nodes["out"].effective == Truth.TRUE
        expired = clock_transition(graph, completed.state, NOW + timedelta(seconds=30))
        assert expired.state.memory["l2"].hits == 0
        assert expired.state.memory["wait"].since is None


@pytest.mark.parametrize("parent_latch", [False, True])
def test_nested_child_clock_expiry_parent_continuity(parent_latch):
    graph, workflows = nested_wait_graph(parent_latch=parent_latch)
    first = evaluate(graph, RunState(run_id="clock"), event(0), workflows=workflows)
    state = evaluate(graph, first.state, event(1, signal="9"), workflows=workflows).state
    saved = RunState.model_validate_json(state.model_dump_json())
    deadline = NOW + timedelta(seconds=10)
    assert next_due(saved, graph, workflows=workflows) == deadline
    tick = clock_transition(graph, saved, deadline, workflows=workflows)
    child = tick.state.children["child"]
    assert child.memory["l"].hits == 0 and child.memory["l"].expires is None
    assert child.memory["l"].armed
    assert tick.state.memory["wait"].since == (NOW if parent_latch else None)
    assert not tick.refresh_requests and not tick.new_intents
    assert all(n.effective == Truth.UNEVALUATED for n in tick.nodes.values())
    restored = RunState.model_validate_json(tick.state.model_dump_json())
    recovered = evaluate(graph, restored, event(11), workflows=workflows)
    assert recovered.nodes["wait"].effective == (Truth.TRUE if parent_latch else Truth.FALSE)
    assert recovered.state.children["child"].memory["l"].hits == 1


def test_nested_child_clock_deep_reset_and_pinned_definitions():
    parent, workflows = nested_wait_graph()
    leaf = next(iter(workflows.values()))
    raw = parent.model_dump(mode="json")
    raw["reset_policy"]["business_days"] = 5
    middle = Graph.model_validate({**raw, "workflow_id": "middle"})
    raw["nodes"] = [
        node(
            "child",
            "workflow_condition",
            workflow_id=middle.workflow_id,
            workflow_version=middle.workflow_version,
            approval_hash=middle.approval_hash(),
        )
        if n["node_id"] == "child"
        else n
        for n in raw["nodes"]
    ]
    parent = Graph.model_validate(raw)
    workflows[(middle.workflow_id, middle.workflow_version)] = middle
    start = 3 * 3600 - 10
    first = evaluate(parent, RunState(run_id="clock"), event(start), workflows=workflows)
    saved = RunState.model_validate_json(first.state.model_dump_json())
    close = NOW + timedelta(hours=3)
    assert next_due(saved, parent, workflows=workflows) == close
    with pytest.raises(ValueError, match="missing or mismatched child"):
        next_due(saved, parent)
    bad = dict(workflows)
    bad[(leaf.workflow_id, leaf.workflow_version)] = leaf.model_copy(update={"name": "tampered"})
    with pytest.raises(ValueError, match="missing or mismatched child"):
        clock_transition(parent, saved, close, workflows=bad)
    reset = clock_transition(parent, saved, close, workflows=workflows)
    assert reset.state.reset_epoch == 0
    middle_state = reset.state.children["child"]
    assert middle_state.reset_epoch == 0
    leaf_state = middle_state.children["child"]
    assert leaf_state.reset_epoch == 1 and not leaf_state.memory
    assert reset.state.memory["wait"].since is None
    assert not reset.refresh_requests and not reset.new_intents
    assert next_due(reset.state, parent, workflows=workflows) == leaf_state.cycle.last_close
