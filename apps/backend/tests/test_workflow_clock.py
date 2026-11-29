"""Clock transitions never manufacture observations, hits or order intents."""

from datetime import timedelta

import pytest
from test_workflow_core import NOW, event, graph_data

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
