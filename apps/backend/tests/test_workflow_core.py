"""Phase 3 fixture-only group and deterministic evaluation acceptance."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import product

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from autoaxe.adapters.schema import documents
from autoaxe.domain.stock_groups import GroupPolicy, PriceSample, StockGroup, aggregate
from autoaxe.domain.workflow_committed_clock import transition
from autoaxe.domain.workflow_core import (
    CommittedObservation,
    CommittedSequenceEvaluation,
    Evaluation,
    Graph,
    RunState,
    Truth,
    combine,
    evaluate,
)

NOW = datetime(2026, 11, 27, 15, 0, tzinfo=UTC)
BASE = NOW - timedelta(hours=1)


def group_definition():
    return StockGroup.model_validate(
        {
            "group_id": "fixture-group",
            "version": 1,
            "name": "Five stocks",
            "members": [
                {"instrument_id": f"fixture:{x}:equity", "exchange": "XNYS"}
                for x in ["A", "B", "C", "D", "E"]
            ],
        }
    )


def group_inputs(group):
    policy = GroupPolicy(as_of=NOW, reference_at=BASE, session_id="fixture-session")
    samples = tuple(
        PriceSample(
            instrument_id=m.instrument_id,
            observation_id=f"p{i}",
            baseline_id=f"b{i}",
            price=str(p),
            baseline="100",
            source_event_at=NOW,
            available_at=NOW,
            baseline_at=BASE,
            baseline_available_at=BASE,
            session_id="fixture-session",
            adjustment="unadjusted",
            quality="fixture",
        )
        for i, (m, p) in enumerate(zip(group.members, [102, 101, 97, 100, 105], strict=True))
    )
    return policy, samples


def node(id_, type_, **config):
    return {"node_id": id_, "node_type": type_, "config": config}


def edge(source, target, source_port="result", target_port="condition"):
    return {
        "edge_id": f"{source}-{target}-{source_port}-{target_port}",
        "source_node_id": source,
        "target_node_id": target,
        "source_port": source_port,
        "target_port": target_port,
    }


def graph_data():
    return {
        "workflow_id": "fixture-wf",
        "workflow_version": 1,
        "name": "Fixture",
        "reset_policy": {"calendar_version": "fixture-1"},
        "nodes": [
            node("c", "indicator", series_id="signal", unit="index", threshold="10"),
            node("stop-c", "indicator", series_id="halt", unit="index", threshold="1"),
            node("stop", "stop"),
            node(
                "intent",
                "intent",
                instrument_id="fixture:A:equity",
                price_series_id="price",
                side="BUY",
                quantity="2",
            ),
        ],
        "edges": [edge("c", "intent"), edge("stop-c", "stop")],
        "risk": {
            "instrument_ids": ["fixture:A:equity"],
            "max_quantity": "2",
            "max_notional_usd": "1000",
            "max_intents": 1,
        },
    }


def child_graph():
    return Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "child-wf",
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="10"),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "out")],
        }
    )


def test_pinned_child_condition():
    child = child_graph()
    ref = dict(
        workflow_id=child.workflow_id,
        workflow_version=child.workflow_version,
        approval_hash=child.approval_hash(),
    )
    data = {
        **graph_data(),
        "nodes": [
            node("a", "workflow_condition", **ref),
            node("b", "workflow_condition", **ref),
            node("both", "logic", operator="AND"),
            node("out", "condition_result"),
        ],
        "edges": [edge("a", "both"), edge("b", "both"), edge("both", "out")],
    }
    parent = Graph.model_validate(data)
    refs = {(child.workflow_id, child.workflow_version): child}
    first = evaluate(parent, RunState(run_id="root"), event(1), workflows=refs)
    assert first.nodes["out"].effective == Truth.TRUE
    assert first.state.children["a"].run_id != first.state.children["b"].run_id
    replay = RunState.model_validate(first.state.model_dump(mode="json"))
    second = evaluate(parent, replay, event(2, signal="0"), workflows=refs)
    assert second.nodes["out"].effective == Truth.FALSE
    assert second.state.children["a"].evaluation_seq == 2
    assert not second.new_intents
    with pytest.raises(ValueError, match="missing or mismatched"):
        evaluate(parent, RunState(run_id="root"), event(1))
    unsafe = Graph.model_validate(graph_data())
    with pytest.raises(ValidationError, match="self workflow reference"):
        Graph.model_validate({**data, "workflow_id": child.workflow_id})
    bad = Graph.model_validate(
        {
            **data,
            "workflow_id": "another-parent",
            "nodes": [
                node(
                    "a",
                    "workflow_condition",
                    workflow_id=unsafe.workflow_id,
                    workflow_version=1,
                    approval_hash=unsafe.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("a", "out")],
        }
    )
    with pytest.raises(ValueError, match="condition-only"):
        evaluate(
            bad, RunState(run_id="root"), event(1), workflows={(unsafe.workflow_id, 1): unsafe}
        )


def event(i, *, signal="11", halt="0", refresh=None, stamp=None, old_price=False):
    at = NOW + timedelta(seconds=i)
    stamp = stamp if stamp is not None else i
    seen = NOW + timedelta(seconds=stamp)
    return Evaluation.model_validate(
        {
            "event_id": f"e{i}",
            "evaluation_at": at,
            "observations": [
                {
                    "series_id": k,
                    "observation_id": f"{k}-{stamp}",
                    "unit": u,
                    "value": v,
                    "source_event_at": seen
                    if not (old_price and k == "price")
                    else NOW - timedelta(seconds=30),
                    "available_at": seen,
                    "quality": "fixture",
                }
                for k, u, v in [
                    ("signal", "index", signal),
                    ("halt", "index", halt),
                    ("price", "USD", "100"),
                ]
            ],
            "refresh": refresh,
        }
    )


def test_group_math_and_quality():
    group = group_definition()
    policy, samples = group_inputs(group)
    out = aggregate(group, policy, samples)
    assert out.quality == "fixture" and out.valid_count == 5
    expected = {
        "GROUP_AVG_RETURN": "1",
        "GROUP_MEDIAN_RETURN": "1",
        "GROUP_UP_PCT": "60",
        "GROUP_DOWN_PCT": "20",
        "GROUP_FLAT_PCT": "20",
        "GROUP_NET_BREADTH": "40",
        "GROUP_AVG_DOWN_RETURN": "-3",
        "GROUP_WEIGHTED_RETURN": "1",
    }
    assert {k: out.metrics[k] for k in expected} == expected
    assert abs(Decimal(out.metrics["GROUP_AVG_UP_RETURN"]) - Decimal(8) / 3) < Decimal("1e-25")
    missing = aggregate(group, policy, samples[:-1])
    assert missing.quality == "UNKNOWN" and missing.metrics["GROUP_AVG_RETURN"] is None
    assert missing.coverage == "80" and missing.excluded["fixture:E:equity"] == "missing"
    partial = policy.model_copy(
        update={"partial": True, "min_coverage": "80", "min_weight_coverage": "80"}
    )
    assert aggregate(group, partial, samples[:-1]).metrics["GROUP_AVG_RETURN"] == "0"
    assert (
        aggregate(
            group, policy.model_copy(update={"as_of": NOW + timedelta(seconds=61)}), samples
        ).quality
        == "UNKNOWN"
    )
    with pytest.raises(ValueError):
        aggregate(group, policy, samples + (samples[0],))
    invalid = group.model_dump(mode="json")
    invalid["members"].append(invalid["members"][0])
    with pytest.raises(ValidationError):
        StockGroup.model_validate(invalid)
    Draft202012Validator(documents()["stock-group/v1.schema.json"]).validate(
        group.model_dump(mode="json")
    )


def test_fixed_weights_and_asof():
    group = group_definition()
    policy, samples = group_inputs(group)
    data = group.model_dump(mode="json")
    data["weighting_method"] = "fixed"
    for m, w in zip(data["members"], ["2", "0", "1", "1", "1"], strict=True):
        m["weight"] = w
    weighted = StockGroup.model_validate(data)
    assert aggregate(weighted, policy, samples).metrics["GROUP_WEIGHTED_RETURN"] == "1.2"
    future = samples[0].model_copy(update={"available_at": NOW + timedelta(seconds=1)})
    bad = aggregate(group, policy, (future, *samples[1:]))
    assert bad.quality == "UNKNOWN" and bad.excluded[samples[0].instrument_id] == "not_available"
    skew = samples[0].model_copy(update={"source_event_at": NOW - timedelta(seconds=6)})
    assert aggregate(group, policy, (skew, *samples[1:])).reason == "observation_skew"


def test_logic_exhaustive():
    for values in product([Truth.TRUE, Truth.FALSE, Truth.UNKNOWN], repeat=3):
        possibilities = [[True, False] if v == Truth.UNKNOWN else [v == Truth.TRUE] for v in values]
        for n in range(1, 4):
            outcomes = {sum(p) >= n for p in product(*possibilities)}
            expect = (
                Truth.TRUE
                if outcomes == {True}
                else Truth.FALSE
                if outcomes == {False}
                else Truth.UNKNOWN
            )
            assert combine(values, n) == expect


def test_graph_schema_hash_and_validation():
    data = graph_data()
    graph = Graph.model_validate(data)
    Draft202012Validator(documents()["workflow/v2.schema.json"]).validate(
        graph.model_dump(mode="json")
    )
    assert (
        Graph.model_validate({**data, "presentation": {"c": {"x": 1, "y": 2}}}).approval_hash()
        == graph.approval_hash()
    )
    assert Graph.model_validate({**data, "priority": 51}).approval_hash() != graph.approval_hash()
    with pytest.raises(ValidationError):
        Graph.model_validate({**data, "mode": "LIVE"})
    with pytest.raises(ValidationError):
        Graph.model_validate(
            {**data, "edges": [*data["edges"], edge("intent", "c", target_port="activation")]}
        )
    cycle = {
        "nodes": [node("a", "fork"), node("b", "fork"), node("r", "condition_result")],
        "edges": [edge("a", "b"), edge("b", "a"), edge("a", "r")],
    }
    with pytest.raises(ValidationError, match="cycle"):
        Graph.model_validate({**data, **cycle})


def test_refresh_barrier_risk_stop_and_restart():
    graph = Graph.model_validate(graph_data())
    first = evaluate(graph, RunState(run_id="run"), event(0))
    assert not first.new_intents and first.nodes["intent"].reason == "refresh_requested"
    request = first.refresh_requests[0]
    persisted = RunState.model_validate_json(first.state.model_dump_json())
    waiting = evaluate(graph, persisted, event(1, stamp=0))
    assert not waiting.new_intents and not waiting.refresh_requests
    ack = {"generation": request.generation, "status": "completed"}
    complete = evaluate(graph, waiting.state, event(2, refresh=ack))
    assert len(complete.new_intents) == 1
    intent = complete.new_intents[0]
    assert intent.notional_usd == "200" and intent.external_order_allowed is False
    repeated = evaluate(graph, complete.state, event(3, refresh=ack))
    assert not repeated.new_intents
    stop = evaluate(graph, first.state, event(1, halt="1", refresh=ack))
    assert stop.state.stopped and not stop.new_intents and not stop.state.pending
    stale = evaluate(graph, first.state, event(1, old_price=True, refresh=ack))
    assert not stale.new_intents and stale.nodes["intent"].reason == "risk_or_quality"
    unknown = evaluate(graph, first.state, event(1, halt=None, refresh=ack))
    assert not unknown.new_intents and unknown.nodes["intent"].reason == "stop_gate"
    timeout = evaluate(graph, first.state, event(11, refresh=ack))
    assert not timeout.new_intents and not timeout.state.pending


def test_latch_counts_distinct_rearmed_events():
    data = graph_data()
    data["nodes"] = [
        node("c", "indicator", series_id="signal", unit="index", threshold="10"),
        node("l", "latch", hits=2, expires_seconds=30),
        node("r", "condition_result"),
    ]
    data["edges"] = [edge("c", "l"), edge("l", "r")]
    graph = Graph.model_validate(data)
    s = RunState(run_id="run")
    for i, val, stamp, hits in [
        (0, "11", 0, 1),
        (1, "11", 0, 1),
        (2, "11", 2, 1),
        (3, None, 3, 1),
        (4, "11", 4, 1),
        (5, "9", 5, 1),
        (6, "11", 6, 2),
    ]:
        result = evaluate(graph, s, event(i, signal=val, stamp=stamp))
        s = result.state
        assert result.nodes["l"].hits == hits
    assert result.nodes["r"].effective == Truth.TRUE
    expiry = evaluate(graph, s, event(36))
    assert expiry.nodes["l"].effective == Truth.FALSE


@pytest.mark.parametrize("required_hits", [1, 2])
@pytest.mark.parametrize("clock_expiry", [False, True])
def test_latch_saturated_rearm_does_not_count_repeated_true_after_expiry(
    required_hits, clock_expiry
):
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="10"),
                node("l", "latch", hits=required_hits, expires_seconds=10),
                node("r", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "r")],
        }
    )

    def committed(state, i, value, stamp=None):
        at = NOW + timedelta(seconds=i if stamp is None else stamp)
        return evaluate(
            graph,
            state,
            CommittedSequenceEvaluation(
                event_id=f"e{i}",
                evaluation_at=NOW + timedelta(seconds=i),
                observations=(
                    CommittedObservation(
                        series_id="signal",
                        observation_id=f"obs-{i if stamp is None else stamp}",
                        unit="index",
                        value=value,
                        source_event_at=at,
                        available_at=at,
                    ),
                ),
            ),
        )

    first = committed(RunState(run_id="run"), 0, "11")
    saturated = first
    if required_hits == 2:
        false = committed(first.state, 1, "9")
        saturated = committed(false.state, 2, "11")
    reached = 2 if required_hits == 2 else 0
    expiry = NOW + timedelta(seconds=reached + 10)
    assert saturated.nodes["l"].hits == required_hits
    assert saturated.state.memory["l"].expires == expiry
    rearmed = committed(saturated.state, reached + 1, "9")
    assert rearmed.state.memory["l"].armed
    true_again = committed(rearmed.state, reached + 2, "11")
    assert true_again.nodes["r"].effective == Truth.TRUE
    assert true_again.nodes["l"].hits == required_hits
    assert true_again.state.memory["l"].expires == expiry
    # Reload the actual serialized run state. Optional clock-only expiry
    # must not manufacture another achievement either.
    state = RunState.model_validate_json(true_again.state.model_dump_json())
    offset = reached + 10
    if clock_expiry:
        expired = transition(graph, state, expiry, {"signal"}, {}, all_ready=True)
        assert expired.state.memory["l"].hits == 0
        assert not expired.new_intents and not expired.refresh_requests
        state, offset = expired.state, offset + 1
    duplicate = committed(state, offset, "11", stamp=reached + 2)
    assert duplicate.nodes["l"].raw == Truth.TRUE
    assert duplicate.nodes["l"].effective == Truth.FALSE
    assert duplicate.nodes["l"].hits == 0
    assert duplicate.state.memory["l"].expires is None
    assert not duplicate.state.memory["l"].armed
    persistent_true = committed(duplicate.state, offset + 1, "11")
    assert persistent_true.nodes["l"].hits == 0
    assert not persistent_true.new_intents and not persistent_true.refresh_requests
    false_again = committed(persistent_true.state, offset + 2, "9")
    new_hit = committed(false_again.state, offset + 3, "11")
    assert new_hit.nodes["l"].hits == 1
    assert new_hit.nodes["l"].effective == (Truth.TRUE if required_hits == 1 else Truth.FALSE)


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize(
    "trigger,before,after", [("cross_up", "9", "11"), ("cross_down", "11", "9")]
)
def test_duplicate_unresolved_crossing_cannot_prove_false(committed, trigger, before, after):
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    threshold="10",
                    trigger=trigger,
                ),
                node("not", "logic", operator="NOT"),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "not"), edge("not", "out")],
        }
    )

    def step(state, i, value, stamp=None):
        fixture = event(i, signal=value, stamp=stamp)
        if not committed:
            return evaluate(graph, state, fixture)
        observation = fixture.observations[0]
        return evaluate(
            graph,
            state,
            CommittedSequenceEvaluation(
                event_id=fixture.event_id,
                evaluation_at=fixture.evaluation_at,
                observations=(
                    CommittedObservation.model_validate(
                        observation.model_dump(exclude={"quality"})
                    ),
                ),
            ),
        )

    first = step(RunState(run_id="cross"), 0, before)
    assert first.nodes["c"].effective == first.nodes["out"].effective == Truth.UNKNOWN
    saved = RunState.model_validate_json(first.state.model_dump_json())
    repeated = step(saved, 1, before, stamp=0)
    assert repeated.nodes["c"].effective == repeated.nodes["out"].effective == Truth.UNKNOWN
    assert repeated.state.memory["c"] == saved.memory["c"]
    crossed = step(repeated.state, 2, after)
    assert crossed.nodes["c"].effective == Truth.TRUE
    assert crossed.nodes["out"].effective == Truth.FALSE
    duplicate_crossing = step(crossed.state, 3, after, stamp=2)
    assert duplicate_crossing.nodes["c"].effective == Truth.FALSE
    assert duplicate_crossing.nodes["out"].effective == Truth.TRUE


def test_duplicate_unresolved_stop_crossing_cannot_open_refresh_gate():
    data = graph_data()
    data["nodes"][1]["config"]["trigger"] = "cross_up"
    graph = Graph.model_validate(data)
    first = evaluate(graph, RunState(run_id="stop-cross"), event(0))
    assert first.nodes["stop"].effective == Truth.UNKNOWN
    assert first.nodes["intent"].reason == "stop_gate"
    duplicate = evaluate(graph, first.state, event(1, stamp=0))
    assert duplicate.nodes["stop"].effective == Truth.UNKNOWN
    assert duplicate.nodes["intent"].reason == "stop_gate"
    assert not duplicate.refresh_requests and not duplicate.new_intents
    valid = evaluate(graph, duplicate.state, event(2))
    assert valid.nodes["stop"].effective == Truth.FALSE
    assert len(valid.refresh_requests) == 1
    assert not valid.new_intents


def test_latch_expiry_breaks_wait_before_dry_run_refresh():
    data = graph_data()
    data["nodes"] += [
        node("l", "latch", hits=1, expires_seconds=6),
        node("wait", "wait", seconds=8),
    ]
    data["edges"] = [
        edge("c", "l"),
        edge("l", "wait"),
        edge("wait", "intent"),
        edge("stop-c", "stop"),
    ]
    graph = Graph.model_validate(data)
    state = RunState(run_id="run")
    for i, value, stamp in [(0, "11", 0), (1, "9", 1), (2, "11", 2), (6, "11", 2)]:
        result = evaluate(graph, state, event(i, signal=value, stamp=stamp))
        state = RunState.model_validate_json(result.state.model_dump_json())
        assert not result.refresh_requests and not result.new_intents
    after_wait = evaluate(graph, state, event(8))
    assert after_wait.nodes["l"].hits == 0
    assert after_wait.nodes["wait"].effective == Truth.FALSE
    assert after_wait.state.memory["wait"].since is None
    assert not after_wait.state.pending
    assert not after_wait.refresh_requests and not after_wait.new_intents
    assert not after_wait.state.emitted


@pytest.mark.parametrize("committed", [False, True])
def test_continuous_wait_restarts_after_unobserved_source_ttl_gap(committed):
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    threshold="10",
                    freshness_seconds=5,
                ),
                node("wait", "wait", seconds=10),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "wait"), edge("wait", "out")],
        }
    )

    def step(state, i):
        fixture = event(i)
        if not committed:
            return evaluate(graph, state, fixture)
        return evaluate(
            graph,
            state,
            CommittedSequenceEvaluation(
                event_id=fixture.event_id,
                evaluation_at=fixture.evaluation_at,
                observations=(
                    CommittedObservation.model_validate(
                        fixture.observations[0].model_dump(exclude={"quality"})
                    ),
                ),
            ),
        )

    first = step(RunState(run_id="run"), 0)
    assert first.nodes["wait"].effective == Truth.FALSE
    saved = RunState.model_validate_json(first.state.model_dump_json())
    recovered = step(saved, 11)
    assert recovered.nodes["c"].effective == Truth.TRUE
    assert recovered.nodes["wait"].effective == Truth.FALSE
    assert recovered.state.memory["wait"].since == NOW + timedelta(seconds=11)
    continuous = step(recovered.state, 16)
    assert continuous.nodes["wait"].effective == Truth.FALSE
    completed = step(continuous.state, 21)
    assert completed.nodes["out"].effective == Truth.TRUE


@pytest.mark.parametrize(
    "trigger,before,after,extra",
    [
        ("cross_up", "9", "11", {}),
        ("cross_down", "11", "9", {}),
        ("reverse_down", "12", "10", {"reversal": "1"}),
        ("reverse_up", "8", "10", {"reversal": "1"}),
    ],
)
def test_scalar_edge_cannot_bridge_unobserved_ttl_gap(trigger, before, after, extra):
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    threshold="10",
                    freshness_seconds=5,
                    trigger=trigger,
                    **extra,
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "out")],
        }
    )
    first = evaluate(graph, RunState(run_id="run"), event(0, signal=before))
    saved = RunState.model_validate_json(first.state.model_dump_json())
    recovered = evaluate(graph, saved, event(6, signal=after))
    assert recovered.nodes["c"].effective != Truth.TRUE
    assert recovered.state.memory["c"].baseline == after
    assert recovered.state.memory["c"].extreme == after
    prepared = evaluate(graph, recovered.state, event(7, signal=before))
    crossed = evaluate(graph, prepared.state, event(8, signal=after))
    assert crossed.nodes["c"].effective == Truth.TRUE


def test_new_hit_at_latch_expiry_restarts_downstream_continuous_wait():
    graph = Graph.model_validate(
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
    first = evaluate(graph, RunState(run_id="run"), event(0))
    rearmed = evaluate(graph, first.state, event(1, signal="9"))
    assert rearmed.nodes["l"].effective == Truth.TRUE
    saved = RunState.model_validate_json(rearmed.state.model_dump_json())
    relatch = evaluate(graph, saved, event(10))
    assert relatch.nodes["l"].hits == 1
    assert relatch.nodes["l"].effective == Truth.TRUE
    assert relatch.state.memory["l"].expires == NOW + timedelta(seconds=20)
    assert relatch.nodes["wait"].effective == Truth.FALSE
    assert relatch.state.memory["wait"].since == NOW + timedelta(seconds=10)


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("missing", [False, True])
def test_live_latch_preserves_wait_across_condition_gap(committed, missing):
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    threshold="10",
                    freshness_seconds=5,
                ),
                node("l", "latch", hits=1, expires_seconds=30),
                node("wait", "wait", seconds=10),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "wait"), edge("wait", "out")],
        }
    )

    def step(state, i, absent=False):
        fixture = event(i)
        observations = () if absent else (fixture.observations[0],)
        if not committed:
            return evaluate(graph, state, fixture.model_copy(update={"observations": observations}))
        return evaluate(
            graph,
            state,
            CommittedSequenceEvaluation(
                event_id=fixture.event_id,
                evaluation_at=fixture.evaluation_at,
                observations=tuple(
                    CommittedObservation.model_validate(o.model_dump(exclude={"quality"}))
                    for o in observations
                ),
            ),
        )

    first = step(RunState(run_id="run"), 0)
    assert first.nodes["wait"].effective == Truth.FALSE
    saved = RunState.model_validate_json(first.state.model_dump_json())
    if missing:
        gap = step(saved, 6, absent=True)
        assert gap.nodes["l"].raw == Truth.UNKNOWN
        assert gap.nodes["l"].effective == Truth.TRUE
        assert not gap.source_quality_ok
        assert not gap.refresh_requests and not gap.new_intents
        assert gap.state.memory["wait"].since == NOW
        saved = RunState.model_validate_json(gap.state.model_dump_json())
    recovered = step(saved, 11)
    assert recovered.source_quality_ok
    assert recovered.nodes["out"].effective == Truth.TRUE
    assert recovered.state.memory["wait"].since == NOW
    assert recovered.state.memory["l"] == first.state.memory["l"]


def test_live_latch_does_not_mask_activation_gap():
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="10"),
                node(
                    "gate",
                    "indicator",
                    series_id="halt",
                    unit="index",
                    threshold="1",
                    freshness_seconds=5,
                ),
                node("l", "latch", hits=1, expires_seconds=30),
                node("wait", "wait", seconds=10),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("c", "l"),
                edge("gate", "l", target_port="activation"),
                edge("l", "wait"),
                edge("wait", "out"),
            ],
        }
    )
    first = evaluate(graph, RunState(run_id="run"), event(0, halt="1"))
    saved = RunState.model_validate_json(first.state.model_dump_json())
    recovered = evaluate(graph, saved, event(11, halt="1"))
    assert recovered.nodes["l"].effective == Truth.TRUE
    assert recovered.nodes["wait"].effective == Truth.FALSE
    assert recovered.state.memory["wait"].since == NOW + timedelta(seconds=11)


def nested_wait_graph(*, latched=True, parent_latch=False):
    child = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "nested-child",
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="signal",
                    unit="index",
                    threshold="10",
                    freshness_seconds=5,
                ),
                node("out", "condition_result"),
            ]
            + ([node("l", "latch", hits=1, expires_seconds=10)] if latched else []),
            "edges": [edge("c", "l"), edge("l", "out")] if latched else [edge("c", "out")],
        }
    )
    parent = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "nested-parent",
            "nodes": [
                node(
                    "child",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=child.workflow_version,
                    approval_hash=child.approval_hash(),
                ),
                node("wait", "wait", seconds=10),
                node("out", "condition_result"),
            ]
            + ([node("l", "latch", hits=1, expires_seconds=30)] if parent_latch else []),
            "edges": [edge("wait", "out")]
            + (
                [edge("child", "l"), edge("l", "wait")] if parent_latch else [edge("child", "wait")]
            ),
        }
    )
    return parent, {(child.workflow_id, child.workflow_version): child}


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("latched", [False, True])
@pytest.mark.parametrize("parent_latch", [False, True])
def test_nested_child_gap_parent_wait(committed, latched, parent_latch):
    parent, workflows = nested_wait_graph(latched=latched, parent_latch=parent_latch)

    def step(state, i, value="11"):
        fixture = event(i, signal=value)
        if not committed:
            return evaluate(parent, state, fixture, workflows=workflows)
        return evaluate(
            parent,
            state,
            CommittedSequenceEvaluation(
                event_id=fixture.event_id,
                evaluation_at=fixture.evaluation_at,
                observations=(
                    CommittedObservation.model_validate(
                        fixture.observations[0].model_dump(exclude={"quality"})
                    ),
                ),
            ),
            workflows=workflows,
        )

    first = step(RunState(run_id="run"), 0)
    assert first.nodes["child"].effective == Truth.TRUE
    state = step(first.state, 1, "9").state if latched else first.state
    restored = RunState.model_validate_json(state.model_dump_json())
    recovered = step(restored, 10 if latched else 11)
    assert recovered.nodes["child"].effective == Truth.TRUE
    assert recovered.nodes["wait"].effective == (Truth.TRUE if parent_latch else Truth.FALSE)
    assert recovered.state.memory["wait"].since == (
        NOW if parent_latch else recovered.state.evaluation_at
    )
    assert not recovered.refresh_requests and not recovered.new_intents


def test_group_condition_pins_both_group_and_policy():
    group = group_definition()
    policy, samples = group_inputs(group)
    data = graph_data()
    data["nodes"] = [
        node(
            "g",
            "group_condition",
            group_id=group.group_id,
            group_version=1,
            group_checksum=group.checksum(),
            policy_checksum=policy.checksum(),
            metric="GROUP_AVG_RETURN",
            threshold="1",
        ),
        node("r", "condition_result"),
    ]
    data["edges"] = [edge("g", "r")]
    graph = Graph.model_validate(data)
    frame = {"group_id": group.group_id, "version": 1, "policy": policy, "samples": samples}
    e = Evaluation.model_validate({"event_id": "g1", "evaluation_at": NOW, "groups": [frame]})
    assert (
        evaluate(graph, RunState(run_id="run"), e, {(group.group_id, 1): group})
        .nodes["r"]
        .effective
        == Truth.TRUE
    )
    frame["policy"] = policy.model_copy(update={"epsilon": "1"})
    e = Evaluation.model_validate({"event_id": "g2", "evaluation_at": NOW, "groups": [frame]})
    assert (
        evaluate(graph, RunState(run_id="run"), e, {(group.group_id, 1): group})
        .nodes["r"]
        .effective
        == Truth.UNKNOWN
    )
