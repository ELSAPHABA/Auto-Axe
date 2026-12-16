"""Old source TTL is checked at evaluation time, not only at new source time."""

from datetime import timedelta

import pytest
from test_workflow_core import edge, graph_data, node
from test_workflow_intraday_market import NOW
from test_workflow_mixed_preview import definitions, event, policy

from autoaxe.domain.workflow_core import (
    CommittedGroupEvaluation,
    CommittedMixedEvaluation,
    Graph,
    RunState,
    Truth,
    evaluate,
)


def pinned_graph(group, p, *, trigger="level"):
    return Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "pinned-gap",
            "nodes": [
                node(
                    "g",
                    "group_condition",
                    group_id=group.group_id,
                    group_version=group.version,
                    group_checksum=group.checksum(),
                    policy_checksum=p.checksum(),
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                    trigger=trigger,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("g", "out")],
        }
    )


def snapshot(gs, p, seq, value, stamp):
    s = event(gs, p, seq, value, "0").snapshots[0]
    return s.model_copy(
        update={"source_times": {k: NOW + timedelta(seconds=stamp) for k in s.source_times}}
    )


@pytest.mark.parametrize("at,expected", [(10, Truth.TRUE), (11, Truth.UNKNOWN)])
def test_single_group_crossing_requires_prior_source_valid_at_new_evaluation(at, expected):
    gs, p = definitions(), policy()
    group = gs[0]
    g = pinned_graph(group, p, trigger="cross_up")
    groups = {(group.group_id, group.version): group}

    def tick(state, seq, value, stamp):
        s = snapshot(gs, p, seq, value, stamp)
        return evaluate(
            g,
            state,
            CommittedGroupEvaluation(
                event_id=f"e{seq}", evaluation_at=s.policy.as_of, observations=(), snapshot=s
            ),
            groups,
        )

    first = tick(RunState(run_id="group"), 8, "0", 0)
    assert first.nodes["g"].effective == Truth.UNKNOWN
    saved = RunState.model_validate_json(first.state.model_dump_json())
    later = tick(saved, at, "2", 5)
    assert later.nodes["out"].effective == expected
    assert not later.new_intents and not later.refresh_requests
    assert later == tick(saved, at, "2", 5)


@pytest.mark.parametrize("nested", [False, True])
def test_mixed_group_wait_cannot_bridge_prior_source_ttl_even_with_new_fresh_frame(nested):
    gs, p = definitions(), policy()
    child = pinned_graph(gs[0], p)
    data = child.model_dump(mode="json")
    deps = {}
    if nested:
        data["workflow_id"] = "parent-gap"
        data["nodes"][0] = node(
            "g",
            "workflow_condition",
            workflow_id=child.workflow_id,
            workflow_version=child.workflow_version,
            approval_hash=child.approval_hash(),
        )
        deps[(child.workflow_id, child.workflow_version)] = child
    data["nodes"].append(node("wait", "wait", seconds=2))
    data["edges"] = [edge("g", "wait"), edge("wait", "out")]
    g = Graph.model_validate(data)
    groups = {(gs[0].group_id, gs[0].version): gs[0]}

    def tick(state, seq, stamp):
        s = snapshot(gs, p, seq, "2", stamp)
        e = CommittedMixedEvaluation(
            event_id=f"e{seq}", evaluation_at=s.policy.as_of, observations=(), snapshots=(s,)
        )
        return evaluate(g, state, e, groups, deps)

    first = tick(RunState(run_id="mixed-gap"), 8, 0)
    assert first.state.memory["wait"].since == NOW + timedelta(seconds=8)
    saved = RunState.model_validate_json(first.state.model_dump_json())
    later = tick(saved, 11, 5)
    assert later.nodes["out"].effective == Truth.FALSE
    assert later.state.memory["wait"].since == NOW + timedelta(seconds=11)
    assert not later.new_intents and not later.refresh_requests
    assert later == tick(saved, 11, 5)


@pytest.mark.parametrize("mixed", [False, True])
def test_valid_new_frame_after_ttl_gap_does_not_rearm_level_latch(mixed):
    gs, p = definitions(), policy()
    raw = pinned_graph(gs[0], p).model_dump(mode="json")
    raw["nodes"].append(node("l", "latch", hits=2))
    raw["edges"] = [edge("g", "l"), edge("l", "out")]
    g = Graph.model_validate(raw)
    groups = {(gs[0].group_id, gs[0].version): gs[0]}

    def tick(state, seq, value, stamp):
        s = snapshot(gs, p, seq, value, stamp)
        args = dict(event_id=f"e{seq}", evaluation_at=s.policy.as_of, observations=())
        e = (
            CommittedMixedEvaluation(**args, snapshots=(s,))
            if mixed
            else CommittedGroupEvaluation(**args, snapshot=s)
        )
        return evaluate(g, state, e, groups)

    first = tick(RunState(run_id="latch-gap"), 8, "2", 0)
    assert first.nodes["l"].hits == 1
    later = tick(first.state, 11, "2", 5)
    assert later.nodes["l"].hits == 1
    assert later.state.memory["l"].last_ref == first.state.memory["l"].last_ref
    assert not later.state.memory["l"].armed
    rearmed = tick(later.state, 12, "0", 12)
    done = tick(rearmed.state, 13, "2", 13)
    assert done.nodes["l"].hits == 2 and done.nodes["out"].effective == Truth.TRUE
    assert not done.new_intents and not done.refresh_requests
