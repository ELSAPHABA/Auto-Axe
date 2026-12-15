"""Group source predicates, pinned relative metrics and observation replay fences."""

from datetime import timedelta

import pytest
from test_workflow_core import NOW, edge, event, graph_data, group_definition, group_inputs, node

from autoaxe.domain.workflow_core import Evaluation, Graph, RunState, Truth, evaluate


def pin(group, policy):
    return dict(
        group_id=group.group_id,
        group_version=group.version,
        group_checksum=group.checksum(),
        policy_checksum=policy.checksum(),
    )


def graph(kind, **cfg):
    return Graph.model_validate(
        {
            **graph_data(),
            "nodes": [node("g", kind, **cfg), node("out", "condition_result")],
            "edges": [edge("g", "out")],
        }
    )


def frame(group, policy, samples, offset=0):
    return {
        "group_id": group.group_id,
        "version": group.version,
        "policy": policy.model_copy(update={"as_of": NOW + timedelta(seconds=offset)}),
        "samples": samples,
    }


def tick(offset, *frames):
    return Evaluation(
        event_id=f"g-{offset}", evaluation_at=NOW + timedelta(seconds=offset), groups=frames
    )


@pytest.mark.parametrize(
    ("aggregation", "extra", "expected"),
    [
        ("ALL", {}, Truth.FALSE),
        ("ANY", {}, Truth.TRUE),
        ("N_OF_M", {"minimum": 3}, Truth.TRUE),
        ("N_OF_M", {"minimum": 4}, Truth.FALSE),
        ("PERCENT", {"percentage": "60"}, Truth.TRUE),
        ("PERCENT", {"percentage": "60.1"}, Truth.FALSE),
    ],
)
def test_member_conditions(aggregation, extra, expected):
    group = group_definition()
    policy, samples = group_inputs(group)
    wf = graph(
        "group_member_condition",
        **pin(group, policy),
        threshold="1",
        aggregation=aggregation,
        **extra,
    )
    out = evaluate(
        wf,
        RunState(run_id="members"),
        tick(0, frame(group, policy, samples)),
        {(group.group_id, 1): group},
    )
    assert out.nodes["g"].effective == expected
    assert out.nodes["g"].hits == 3
    assert len(out.state.memory["g"].members) == 5
    # Strict quality is independent of the known mathematical result.
    missing = evaluate(
        wf,
        RunState(run_id="missing"),
        tick(0, frame(group, policy, samples[:-1])),
        {(group.group_id, 1): group},
    )
    assert missing.nodes["g"].effective == Truth.UNKNOWN
    if aggregation == "ANY":
        assert missing.nodes["g"].raw == Truth.TRUE


def test_partial_member_unknown_and_crossing():
    group = group_definition()
    policy, samples = group_inputs(group)
    policy = policy.model_copy(
        update={"partial": True, "min_coverage": "80", "min_weight_coverage": "80"}
    )
    wf = graph(
        "group_member_condition",
        **pin(group, policy),
        threshold="1",
        aggregation="N_OF_M",
        minimum=3,
    )
    defs = {(group.group_id, 1): group}
    out = evaluate(
        wf, RunState(run_id="partial"), tick(0, frame(group, policy, samples[:-1])), defs
    )
    assert out.nodes["g"].raw == Truth.UNKNOWN and out.nodes["g"].effective == Truth.UNKNOWN
    wf = graph(
        "group_member_condition",
        **pin(group, policy),
        threshold="1",
        trigger="cross_up",
        aggregation="N_OF_M",
        minimum=3,
    )
    baseline = tuple(
        s.model_copy(update={"price": "100", "observation_id": f"first-{i}"})
        for i, s in enumerate(samples)
    )
    first = evaluate(wf, RunState(run_id="cross"), tick(0, frame(group, policy, baseline)), defs)
    assert first.nodes["g"].effective == Truth.UNKNOWN
    newer = tuple(
        s.model_copy(
            update={
                "source_event_at": NOW + timedelta(seconds=1),
                "available_at": NOW + timedelta(seconds=1),
            }
        )
        for s in samples
    )
    saved = RunState.model_validate_json(first.state.model_dump_json())
    second = evaluate(wf, saved, tick(1, frame(group, policy, newer, 1)), defs)
    assert second.nodes["g"].effective == Truth.TRUE
    again = evaluate(wf, second.state, tick(2, frame(group, policy, newer, 2)), defs)
    assert again.nodes["g"].effective == Truth.FALSE


def test_comparison_and_cross_group_skew():
    group = group_definition()
    benchmark = group.model_copy(update={"group_id": "benchmark"})
    policy, samples = group_inputs(group)
    flat = tuple(
        s.model_copy(update={"price": "100", "observation_id": f"bench-{i}"})
        for i, s in enumerate(samples)
    )
    wf = graph(
        "group_comparison",
        **pin(group, policy),
        benchmark=pin(benchmark, policy),
        metric="GROUP_AVG_RETURN",
        threshold="1",
    )
    defs = {(group.group_id, 1): group, (benchmark.group_id, 1): benchmark}
    out = evaluate(
        wf,
        RunState(run_id="compare"),
        tick(0, frame(group, policy, samples), frame(benchmark, policy, flat)),
        defs,
    )
    assert out.nodes["g"].effective == Truth.TRUE and out.nodes["g"].value == "1"
    # Each group independently satisfies its skew limit; the pair does not.
    earlier = tuple(
        s.model_copy(update={"source_event_at": NOW - timedelta(seconds=6)}) for s in flat
    )
    invalid = evaluate(
        wf,
        RunState(run_id="skew"),
        tick(0, frame(group, policy, samples), frame(benchmark, policy, earlier)),
        defs,
    )
    assert invalid.nodes["g"].effective == Truth.UNKNOWN
    missing = evaluate(wf, RunState(run_id="missing"), tick(0, frame(group, policy, samples)), defs)
    assert missing.nodes["g"].effective == Truth.UNKNOWN


def test_speed_uses_distinct_source_time_not_poll_time():
    group = group_definition()
    policy, samples = group_inputs(group)
    wf = graph("group_condition", **pin(group, policy), metric="GROUP_RETURN_SPEED", threshold="2")
    defs = {(group.group_id, 1): group}
    first = evaluate(wf, RunState(run_id="speed"), tick(0, frame(group, policy, samples)), defs)
    assert first.nodes["g"].effective == Truth.UNKNOWN
    duplicate = evaluate(wf, first.state, tick(5, frame(group, policy, samples, 5)), defs)
    assert duplicate.nodes["g"].reason == "same_group_frame"
    updated = tuple(
        s.model_copy(
            update={
                "price": str(int(s.price) + 1),
                "source_event_at": NOW + timedelta(seconds=30),
                "available_at": NOW + timedelta(seconds=30),
                "observation_id": f"new-{i}",
            }
        )
        for i, s in enumerate(samples)
    )
    second = evaluate(
        wf,
        RunState.model_validate_json(duplicate.state.model_dump_json()),
        tick(31, frame(group, policy, updated, 31)),
        defs,
    )
    assert second.nodes["g"].value == "2" and second.nodes["g"].effective == Truth.TRUE
    same = evaluate(wf, second.state, tick(32, frame(group, policy, updated, 32)), defs)
    assert same.nodes["g"].value == "2" and same.nodes["g"].reason == "same_group_frame"
    late = evaluate(wf, second.state, tick(32, frame(group, policy, samples, 32)), defs)
    assert late.nodes["g"].effective == Truth.UNKNOWN


def test_speed_duplicate_unresolved_crossing_remains_unknown():
    group = group_definition()
    policy, samples = group_inputs(group)
    wf = graph(
        "group_condition",
        **pin(group, policy),
        metric="GROUP_RETURN_SPEED",
        threshold="3",
        trigger="cross_up",
    )
    defs = {(group.group_id, 1): group}

    def advance(offset, increment):
        at = NOW + timedelta(seconds=offset)
        return tuple(
            s.model_copy(
                update={
                    "price": str(int(s.price) + increment),
                    "source_event_at": at,
                    "available_at": at,
                    "observation_id": f"{offset}-{i}",
                }
            )
            for i, s in enumerate(samples)
        )

    first = evaluate(wf, RunState(run_id="speed"), tick(0, frame(group, policy, samples)), defs)
    second_samples = advance(15, 0)
    second = evaluate(wf, first.state, tick(15, frame(group, policy, second_samples, 15)), defs)
    assert second.nodes["g"].value == "0"
    assert second.nodes["g"].effective == Truth.UNKNOWN
    saved = RunState.model_validate_json(second.state.model_dump_json())
    duplicate = evaluate(wf, saved, tick(16, frame(group, policy, second_samples, 16)), defs)
    assert duplicate.nodes["g"].effective == Truth.UNKNOWN
    assert duplicate.state.memory["g"] == saved.memory["g"]
    third_samples = advance(30, 1)
    crossed = evaluate(wf, duplicate.state, tick(30, frame(group, policy, third_samples, 30)), defs)
    assert crossed.nodes["g"].value == "4" and crossed.nodes["g"].effective == Truth.TRUE
    repeated = evaluate(wf, crossed.state, tick(31, frame(group, policy, third_samples, 31)), defs)
    assert repeated.nodes["g"].effective == Truth.FALSE


@pytest.mark.parametrize("kind", ["group_condition", "group_member_condition", "group_comparison"])
def test_group_crossing_cannot_bridge_stale_gap(kind):
    group = group_definition()
    bench = group.model_copy(update={"group_id": "benchmark"})
    policy, samples = group_inputs(group)
    policy = policy.model_copy(update={"max_age_seconds": 5})
    cfg = dict(pin(group, policy), freshness_seconds=5, threshold="1", trigger="cross_up")
    if kind == "group_member_condition":
        cfg.update(aggregation="ANY")
    else:
        cfg.update(metric="GROUP_AVG_RETURN")
    if kind == "group_comparison":
        cfg.update(benchmark=pin(bench, policy))
    wf = graph(kind, **cfg)
    defs = {(group.group_id, 1): group, (bench.group_id, 1): bench}

    def step(state, offset, price):
        stamp = NOW + timedelta(seconds=offset)
        current = tuple(
            s.model_copy(
                update={
                    "price": price,
                    "source_event_at": stamp,
                    "available_at": stamp,
                    "observation_id": f"{offset}-{i}",
                }
            )
            for i, s in enumerate(samples)
        )
        frames = [frame(group, policy, current, offset)]
        if kind == "group_comparison":
            flat = tuple(
                s.model_copy(update={"price": "100", "observation_id": f"bench-{offset}-{i}"})
                for i, s in enumerate(current)
            )
            frames.append(frame(bench, policy, flat, offset))
        return evaluate(wf, state, tick(offset, *frames), defs)

    first = step(RunState(run_id="gap"), 0, "100")
    saved = RunState.model_validate_json(first.state.model_dump_json())
    recovered = step(saved, 6, "103")
    assert recovered.nodes["out"].effective == Truth.UNKNOWN
    low = step(recovered.state, 7, "100")
    crossed = step(low.state, 8, "103")
    assert crossed.nodes["out"].effective == Truth.TRUE


def test_group_speed_cannot_bridge_stale_denominator():
    group = group_definition()
    policy, samples = group_inputs(group)
    policy = policy.model_copy(update={"max_age_seconds": 5})
    wf = graph(
        "group_condition",
        **pin(group, policy),
        freshness_seconds=5,
        metric="GROUP_RETURN_SPEED",
        threshold="2",
    )
    defs = {(group.group_id, 1): group}

    def step(state, offset, price):
        stamp = NOW + timedelta(seconds=offset)
        current = tuple(
            s.model_copy(
                update={
                    "price": price,
                    "source_event_at": stamp,
                    "available_at": stamp,
                    "observation_id": f"{offset}-{i}",
                }
            )
            for i, s in enumerate(samples)
        )
        return evaluate(wf, state, tick(offset, frame(group, policy, current, offset)), defs)

    first = step(RunState(run_id="gap"), 0, "100")
    saved = RunState.model_validate_json(first.state.model_dump_json())
    recovered = step(saved, 6, "103")
    assert recovered.nodes["g"].effective == Truth.UNKNOWN
    assert recovered.state.memory["g"].last_sample_at == NOW + timedelta(seconds=6)
    assert step(recovered.state, 7, "104").nodes["g"].effective == Truth.TRUE


@pytest.mark.parametrize("latched", [False, True])
def test_group_wait_stale_gap_respects_live_latch(latched):
    group = group_definition()
    policy, samples = group_inputs(group)
    policy = policy.model_copy(update={"max_age_seconds": 5})
    source = node(
        "g",
        "group_condition",
        **pin(group, policy),
        freshness_seconds=5,
        metric="GROUP_AVG_RETURN",
        threshold="1",
    )
    wf = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [source, node("wait", "wait", seconds=10), node("out", "condition_result")]
            + ([node("l", "latch", hits=1, expires_seconds=30)] if latched else []),
            "edges": [edge("wait", "out")]
            + ([edge("g", "l"), edge("l", "wait")] if latched else [edge("g", "wait")]),
        }
    )
    defs = {(group.group_id, 1): group}
    first = evaluate(wf, RunState(run_id="gap"), tick(0, frame(group, policy, samples)), defs)
    saved = RunState.model_validate_json(first.state.model_dump_json())
    at = NOW + timedelta(seconds=11)
    newer = tuple(
        s.model_copy(
            update={"source_event_at": at, "available_at": at, "observation_id": f"new-{i}"}
        )
        for i, s in enumerate(samples)
    )
    recovered = evaluate(wf, saved, tick(11, frame(group, policy, newer, 11)), defs)
    assert recovered.nodes["g"].effective == Truth.TRUE
    assert recovered.nodes["out"].effective == (Truth.TRUE if latched else Truth.FALSE)
    assert recovered.state.memory["wait"].since == (NOW if latched else at)


def test_same_epoch_late_and_equal_time_conflicting_observation():
    wf = Graph.model_validate(graph_data())
    a = evaluate(wf, RunState(run_id="replay"), event(0, signal="9"))
    b = evaluate(wf, a.state, event(1, signal="11"))
    assert b.nodes["c"].effective == Truth.TRUE
    restored = RunState.model_validate_json(b.state.model_dump_json())
    c = evaluate(wf, restored, event(2, stamp=0, signal="9"))
    assert c.nodes["c"].effective == Truth.UNKNOWN and not c.new_intents
    same = event(3, stamp=1)
    same = same.model_copy(
        update={
            "observations": tuple(
                o.model_copy(update={"observation_id": "replacement"})
                if o.series_id == "signal"
                else o
                for o in same.observations
            )
        }
    )
    d = evaluate(wf, c.state, same)
    assert d.nodes["c"].effective == Truth.UNKNOWN and not d.new_intents
    # A later legitimate event can be evaluated again.
    assert evaluate(wf, d.state, event(4)).nodes["c"].effective == Truth.TRUE


def test_reference_identity_change_cannot_prove_cross():
    group = group_definition()
    policy, samples = group_inputs(group)
    wf = graph(
        "group_condition",
        **pin(group, policy),
        metric="GROUP_AVG_RETURN",
        threshold="2",
        trigger="cross_up",
    )
    defs = {(group.group_id, 1): group}
    first = evaluate(wf, RunState(run_id="baseline"), tick(0, frame(group, policy, samples)), defs)
    changed = tuple(
        s.model_copy(
            update={
                "baseline": "90",
                "baseline_id": f"corrected-{i}",
                "source_event_at": NOW + timedelta(seconds=1),
                "available_at": NOW + timedelta(seconds=1),
                "observation_id": f"new-{i}",
            }
        )
        for i, s in enumerate(samples)
    )
    second = evaluate(wf, first.state, tick(1, frame(group, policy, changed, 1)), defs)
    assert second.nodes["g"].effective == Truth.UNKNOWN


def test_child_group_readiness_and_refresh_dependencies():
    group = group_definition()
    benchmark = group.model_copy(update={"group_id": "benchmark"})
    policy, samples = group_inputs(group)
    flat = tuple(
        s.model_copy(update={"price": "100", "observation_id": f"bench-{i}"})
        for i, s in enumerate(samples)
    )
    child = graph(
        "group_comparison",
        **pin(group, policy),
        benchmark=pin(benchmark, policy),
        metric="GROUP_AVG_RETURN",
        threshold="1",
    ).model_copy(update={"workflow_id": "child"})
    data = graph_data()
    data["nodes"][0] = node(
        "c",
        "workflow_condition",
        workflow_id=child.workflow_id,
        workflow_version=1,
        approval_hash=child.approval_hash(),
    )
    parent = Graph.model_validate(data)
    defs = {(group.group_id, 1): group, (benchmark.group_id, 1): benchmark}
    children = {(child.workflow_id, 1): child}

    def with_groups(offset, refresh=None, include_benchmark=True):
        e = event(offset, refresh=refresh)
        fs = [frame(group, policy, samples, offset)]
        if include_benchmark:
            fs.append(frame(benchmark, policy, flat, offset))
        return Evaluation.model_validate({**e.model_dump(mode="json"), "groups": fs})

    first = evaluate(parent, RunState(run_id="nested"), with_groups(0), defs, children)
    assert first.source_quality_ok and len(first.refresh_requests) == 1
    request = first.refresh_requests[0]
    assert set(request.dependencies) == {
        "group:fixture-group:1",
        "group:benchmark:1",
        "halt",
        "price",
    }
    ack = {"generation": request.generation, "status": "completed"}
    invalid = evaluate(parent, first.state, with_groups(1, ack, False), defs, children)
    assert not invalid.source_quality_ok and not invalid.new_intents
    valid = evaluate(parent, first.state, with_groups(1, ack), defs, children)
    assert len(valid.new_intents) == 1 and valid.source_quality_ok
