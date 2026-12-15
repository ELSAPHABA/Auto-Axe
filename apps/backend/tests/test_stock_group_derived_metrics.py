"""Fixture-only group speed: immutable observation identity across frames."""

from datetime import timedelta

import pytest
from test_workflow_core import NOW, edge, graph_data, group_definition, group_inputs, node
from test_workflow_groups import frame, pin, tick
from test_workflow_groups import graph as group_graph

from autoaxe.domain.stock_groups import aggregate
from autoaxe.domain.workflow_core import Evaluation, Graph, RunState, Truth, evaluate


@pytest.mark.parametrize("defect", ["retimed_id", "changed_value"])
@pytest.mark.parametrize("path", ["aggregate", "persisted_evaluation"])
def test_group_speed_does_not_use_rewritten_observation(defect, path):
    group = group_definition()
    policy, samples = group_inputs(group)
    current_at = NOW + timedelta(seconds=1)
    later = policy.model_copy(update={"as_of": current_at})
    # Member B is a legitimate new observation. Member A retains its old
    # identity but claims a new time or a new value for those immutable bytes.
    fresh = samples[1].model_copy(
        update={
            "observation_id": "new-b",
            "price": "102",
            "source_event_at": current_at,
            "available_at": current_at,
        }
    )
    tampered = samples[0].model_copy(
        update=(
            {"source_event_at": current_at, "available_at": current_at}
            if defect == "retimed_id"
            else {"price": "103"}
        )
    )
    current = (tampered, fresh, *samples[2:])
    if path == "aggregate":
        previous = aggregate(group, policy, samples)
        result = aggregate(group, later, current, previous=previous)
        assert result.metrics["GROUP_RETURN_SPEED"] is None
        return

    # The same defect must not create a TRUE predicate across two evaluations
    # with persisted state, even though one constituent really advanced.
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node(
                    "speed",
                    "group_condition",
                    group_id=group.group_id,
                    group_version=group.version,
                    group_checksum=group.checksum(),
                    policy_checksum=policy.checksum(),
                    metric="GROUP_RETURN_SPEED",
                    threshold="1",
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("speed", "out")],
        }
    )

    def event(id_, p, rows):
        return Evaluation(
            event_id=id_,
            evaluation_at=p.as_of,
            groups=(
                {
                    "group_id": group.group_id,
                    "version": group.version,
                    "policy": p,
                    "samples": rows,
                },
            ),
        )

    definitions = {(group.group_id, group.version): group}
    first = evaluate(graph, RunState(run_id="speed"), event("first", policy, samples), definitions)
    assert first.nodes["speed"].effective is Truth.UNKNOWN
    persisted = RunState.model_validate_json(first.state.model_dump_json())
    second = evaluate(graph, persisted, event("second", later, current), definitions)
    assert second.nodes["speed"].effective is Truth.UNKNOWN
    assert second.nodes["speed"].value is None
    assert second.state.memory["speed"].group_snapshot == first.state.memory["speed"].group_snapshot
    # A rejected frame must never become the next speed denominator.
    recovered_at = NOW + timedelta(seconds=2)
    recovered = tuple(
        sample.model_copy(
            update={
                "observation_id": f"recovered-{i}",
                "price": str(int(sample.price) + 1),
                "source_event_at": recovered_at,
                "available_at": recovered_at,
            }
        )
        for i, sample in enumerate(samples)
    )
    third = evaluate(
        graph,
        RunState.model_validate_json(second.state.model_dump_json()),
        event("third", policy.model_copy(update={"as_of": recovered_at}), recovered),
        definitions,
    )
    assert third.nodes["speed"].value == "30"
    assert third.nodes["speed"].effective is Truth.TRUE


def test_group_speed_accepts_unchanged_members_and_one_genuine_new_observation():
    group = group_definition()
    policy, samples = group_inputs(group)
    current_at = NOW + timedelta(seconds=1)
    later = policy.model_copy(update={"as_of": current_at})
    fresh = samples[1].model_copy(
        update={
            "observation_id": "new-b",
            "price": "102",
            "source_event_at": current_at,
            "available_at": current_at,
        }
    )
    previous = aggregate(group, policy, samples)
    result = aggregate(group, later, (samples[0], fresh, *samples[2:]), previous=previous)
    assert result.metrics["GROUP_RETURN_SPEED"] == "12"
    assert result.derived_inputs["GROUP_RETURN_SPEED"].input_refs == previous.input_refs


@pytest.mark.parametrize("defect", ["retimed_id", "changed_value"])
def test_rewritten_identical_frame_cannot_replay_prior_true_speed(defect):
    group = group_definition()
    policy, samples = group_inputs(group)
    wf = group_graph(
        "group_condition", **pin(group, policy), metric="GROUP_RETURN_SPEED", threshold="1"
    )
    definitions = {(group.group_id, group.version): group}
    first = evaluate(
        wf, RunState(run_id="speed"), tick(0, frame(group, policy, samples)), definitions
    )
    fresh = samples[1].model_copy(
        update={
            "observation_id": "new-b",
            "price": "102",
            "source_event_at": NOW + timedelta(seconds=1),
            "available_at": NOW + timedelta(seconds=1),
        }
    )
    good = (samples[0], fresh, *samples[2:])
    second = evaluate(wf, first.state, tick(1, frame(group, policy, good, 1)), definitions)
    assert second.nodes["g"].effective is Truth.TRUE
    unchanged = evaluate(wf, second.state, tick(2, frame(group, policy, good, 2)), definitions)
    assert unchanged.nodes["g"].effective is Truth.TRUE
    assert unchanged.nodes["g"].reason == "same_group_frame"
    tampered = samples[0].model_copy(
        update=(
            {
                "source_event_at": NOW + timedelta(seconds=3),
                "available_at": NOW + timedelta(seconds=3),
            }
            if defect == "retimed_id"
            else {"price": "103"}
        )
    )
    third = evaluate(
        wf,
        RunState.model_validate_json(unchanged.state.model_dump_json()),
        tick(3, frame(group, policy, (tampered, fresh, *samples[2:]), 3)),
        definitions,
    )
    assert third.nodes["g"].effective is Truth.UNKNOWN
    assert third.nodes["g"].value is None
    assert third.state.memory["g"].group_snapshot == second.state.memory["g"].group_snapshot
    assert third.state.memory["g"].last_value is None


def test_corrected_baseline_rearms_speed_without_treating_new_return_as_id_rewrite():
    group = group_definition()
    policy, samples = group_inputs(group)
    wf = group_graph(
        "group_condition", **pin(group, policy), metric="GROUP_RETURN_SPEED", threshold="1"
    )
    definitions = {(group.group_id, group.version): group}
    first = evaluate(
        wf, RunState(run_id="speed"), tick(0, frame(group, policy, samples)), definitions
    )
    corrected = tuple(
        sample.model_copy(update={"baseline": "90", "baseline_id": f"corrected-{i}"})
        for i, sample in enumerate(samples)
    )
    second = evaluate(wf, first.state, tick(1, frame(group, policy, corrected, 1)), definitions)
    assert second.nodes["g"].effective is Truth.UNKNOWN
    assert second.state.memory["g"].group_snapshot == aggregate(
        group, policy.model_copy(update={"as_of": NOW + timedelta(seconds=1)}), corrected
    )
    fresh = corrected[1].model_copy(
        update={
            "observation_id": "new-b",
            "price": "102",
            "source_event_at": NOW + timedelta(seconds=2),
            "available_at": NOW + timedelta(seconds=2),
        }
    )
    third = evaluate(
        wf,
        second.state,
        tick(2, frame(group, policy, (corrected[0], fresh, *corrected[2:]), 2)),
        definitions,
    )
    assert third.nodes["g"].effective is Truth.TRUE
