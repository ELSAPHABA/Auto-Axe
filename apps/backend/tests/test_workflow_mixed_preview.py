"""Unified committed evaluation without fixture price samples or orders."""

from datetime import timedelta

import pytest
from test_workflow_core import edge, graph_data, node
from test_workflow_intraday_market import NOW, REFERENCE, group

from autoaxe.domain.stock_groups import GroupPolicy, StockGroup
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import (
    CommittedGroupSnapshot,
    CommittedMixedEvaluation,
    CommittedObservation,
    Graph,
    RunState,
    Truth,
    evaluate,
    supports_committed_mixed,
)


def definitions():
    original = group()
    result = []
    for name, member in zip(("mixed-nvda", "mixed-qld"), original.members, strict=True):
        result.append(
            StockGroup.model_validate(
                {
                    **original.model_dump(mode="json"),
                    "group_id": name,
                    "name": name,
                    "members": [member.model_dump(mode="json")],
                }
            )
        )
    return tuple(result)


def policy():
    return GroupPolicy(
        as_of=NOW,
        reference_at=REFERENCE,
        session_id="2026-11-25",
        max_age_seconds=10,
        max_skew_seconds=5,
    )


def mixed_graph(groups, p, *, trigger="level"):
    pins = [
        dict(
            group_id=g.group_id,
            group_version=g.version,
            group_checksum=g.checksum(),
            policy_checksum=p.checksum(),
        )
        for g in groups
    ]
    return Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "mixed-conditions",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("scalar", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node(
                    "relative",
                    "group_comparison",
                    **pins[0],
                    benchmark=pins[1],
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                    trigger=trigger,
                ),
                node(
                    "members", "group_member_condition", **pins[1], threshold="0", aggregation="ALL"
                ),
                node("both", "logic", operator="AND"),
                node("latch", "latch", hits=2, expires_seconds=60),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("scalar", "both"),
                edge("relative", "both"),
                edge("members", "both"),
                edge("both", "latch"),
                edge("latch", "out"),
            ],
        }
    )


def event(groups, p, seq, left, right, *, missing=False, baseline_shift=0, baseline_revision=0):
    now = NOW + timedelta(seconds=seq)
    snapshots = []
    for index, (g, value) in enumerate(zip(groups, (left, right), strict=True)):
        ident = g.members[0].instrument_id
        snapshots.append(
            CommittedGroupSnapshot(
                group_id=g.group_id,
                version=g.version,
                group_checksum=g.checksum(),
                policy=p.model_copy(update={"as_of": now}),
                input_refs={ident: (f"p-{index}-{seq}", f"b-{index}-{baseline_revision}")},
                source_times={ident: now},
                returns={ident: value},
                metrics={"GROUP_AVG_RETURN": value},
                baseline_times={
                    ident: REFERENCE - timedelta(seconds=baseline_shift if index else 0)
                },
            )
        )
    return CommittedMixedEvaluation(
        event_id=f"mixed-{seq}",
        evaluation_at=now,
        observations=()
        if missing
        else (
            CommittedObservation(
                series_id="UST_10Y",
                observation_id=f"scalar-{seq}",
                unit="percent",
                value="4.2",
                source_event_at=now,
                available_at=now,
            ),
        ),
        snapshots=tuple(snapshots),
    )


def test_mixed_stateful_relative_and_scalar_gap():
    groups = definitions()
    p = policy()
    graph = mixed_graph(groups, p, trigger="cross_up")
    assert supports_committed_mixed(graph)
    state = RunState(run_id="mixed")
    mapping = {(g.group_id, g.version): g for g in groups}

    def tick(seq, left, right, **kw):
        nonlocal state
        e = event(groups, p, seq, left, right, **kw)
        result = evaluate(graph, state, e, groups=mapping)
        assert result == evaluate(graph, state, e, groups=mapping)
        assert not result.new_intents and not result.refresh_requests
        state = result.state
        return result

    assert tick(1, "0", "0").nodes["relative"].effective == Truth.UNKNOWN
    crossing = tick(2, "3", "1")
    assert crossing.source_quality_ok
    assert crossing.nodes["relative"].value == "2"
    assert crossing.nodes["latch"].hits == 1
    tick(3, "0", "0")
    assert tick(4, "3", "1").nodes["out"].effective == Truth.TRUE
    corrected = tick(5, "3", "1", baseline_revision=1)
    assert corrected.nodes["relative"].effective == Truth.UNKNOWN
    assert corrected.nodes["latch"].hits == 0
    gap = tick(6, "3", "1", missing=True)
    assert not gap.source_quality_ok and not gap.state.memory
    assert all(n.effective == Truth.UNKNOWN for n in gap.nodes.values())
    assert tick(7, "3", "1").nodes["relative"].effective == Truth.UNKNOWN
    skew = tick(8, "3", "1", baseline_shift=6)
    assert not skew.source_quality_ok and not skew.state.memory
    # Fixture and old group-only lanes cannot silently accept this event type.
    action_graph = Graph.model_validate(graph_data())
    with pytest.raises(ValueError, match="condition-only"):
        evaluate(
            action_graph, RunState(run_id="mixed"), event(groups, p, 9, "3", "1"), groups=mapping
        )
