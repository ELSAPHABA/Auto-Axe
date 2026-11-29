"""Opt-in activation lifecycle without changing legacy run identities."""

from test_workflow_core import NOW, event, graph_data

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_clock import clock_transition
from autoaxe.domain.workflow_core import Graph, RunState, evaluate


def activation_graph():
    data = graph_data()
    data["execution_policy"] = "repeat_per_activation"
    data["risk"]["max_intents"] = 2
    return Graph.model_validate(data)


def test_repeat_requires_valid_false_and_different_refs():
    graph = activation_graph()
    first = evaluate(graph, RunState(run_id="run"), event(0))
    req = first.refresh_requests[0]
    assert req.activation_id and req.action_ordinal == 0
    assert first.state.action_activations["intent"].activation_id == req.activation_id
    restored = RunState.model_validate_json(first.state.model_dump_json())
    ack = {"generation": req.generation, "status": "completed"}
    one = evaluate(graph, restored, event(1, refresh=ack))
    intent = one.new_intents[0]
    assert intent.activation_id == req.activation_id
    assert intent.action_ordinal == 0 and not intent.external_order_allowed
    assert intent.intent_id == canonical_sha256(
        ["DRY_RUN", None, graph.workflow_id, 1, "run", 0, req.activation_id, "intent", 0]
    )
    repeated = evaluate(graph, one.state, event(2))
    assert not repeated.refresh_requests and not repeated.new_intents
    missing = event(3).model_copy(update={"observations": ()})
    unknown = evaluate(graph, repeated.state, missing)
    assert not unknown.state.action_activations["intent"].armed
    recovered = evaluate(graph, unknown.state, event(4))
    assert not recovered.refresh_requests
    rearmed = evaluate(graph, recovered.state, event(5, signal="0"))
    assert rearmed.state.action_activations["intent"].armed
    second = evaluate(graph, rearmed.state, event(6))
    req2 = second.refresh_requests[0]
    assert req2.activation_id != req.activation_id
    assert req2.generation != req.generation
    two = evaluate(
        graph,
        second.state,
        event(7, refresh={"generation": req2.generation, "status": "completed"}),
    )
    assert two.new_intents[0].intent_id != intent.intent_id
    assert two.new_intents[0].reset_epoch == intent.reset_epoch == 0
    assert len(two.state.emitted) == 2
    false = evaluate(graph, two.state, event(8, signal="0"))
    blocked = evaluate(graph, false.state, event(9))
    assert not blocked.refresh_requests and blocked.nodes["intent"].reason == "risk_or_quality"
    reset = clock_transition(graph, blocked.state, NOW.replace(hour=18))
    assert not reset.state.action_activations
    assert reset.state.emitted == two.state.emitted


def test_unknown_cancels_pending_without_rearm_and_refresh_failure_cannot_rearm():
    graph = activation_graph()
    first = evaluate(graph, RunState(run_id="run"), event(0))
    req = first.refresh_requests[0]
    canceled = evaluate(graph, first.state, event(1).model_copy(update={"observations": ()}))
    assert not canceled.state.pending
    assert not canceled.state.action_activations["intent"].armed
    recovered = evaluate(graph, canceled.state, event(2))
    assert not recovered.refresh_requests
    rearmed = evaluate(graph, recovered.state, event(3, signal="0"))
    next_request = evaluate(graph, rearmed.state, event(4))
    next_gen = next_request.refresh_requests[0]
    assert next_gen.activation_id != req.activation_id
    fail = evaluate(
        graph,
        next_request.state,
        event(5, signal="0", refresh={"generation": next_gen.generation, "status": "failed"}),
    )
    assert not fail.state.action_activations["intent"].armed
    assert not evaluate(graph, fail.state, event(6)).refresh_requests
    stop = evaluate(graph, next_request.state, event(5, halt="1"))
    assert stop.state.stopped and not stop.state.pending and not stop.new_intents
    assert not evaluate(graph, stop.state, event(6)).refresh_requests


def test_legacy_serialization_has_no_activation_fields():
    graph = Graph.model_validate(graph_data())
    first = evaluate(graph, RunState(run_id="run"), event(0))
    req = first.refresh_requests[0]
    assert "action_activations" not in first.state.model_dump(mode="json")
    assert "activation_id" not in req.model_dump(mode="json")
    completed = evaluate(
        graph, first.state, event(1, refresh={"generation": req.generation, "status": "completed"})
    )
    intent = completed.new_intents[0]
    assert intent.intent_id == canonical_sha256(["run", graph.approval_hash(), "intent"])
    assert "activation_id" not in intent.model_dump(mode="json")
    assert "action_ordinal" not in intent.model_dump(mode="json")
