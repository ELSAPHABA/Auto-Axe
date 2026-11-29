"""Ordered, exclusive CASE selection and fail-closed refresh reassessment."""

from itertools import product

import pytest
from pydantic import ValidationError
from test_workflow_core import edge, event, graph_data, node

from autoaxe.domain.workflow_core import Graph, RunState, Truth, evaluate


def definition():
    data = graph_data()
    data["nodes"] = [
        node("a", "indicator", series_id="signal", unit="index", threshold="10"),
        node("b", "indicator", series_id="halt", unit="index", threshold="1"),
        node("switch", "switch", case_count=2),
        node("one", "condition_result"),
        node("two", "condition_result"),
        node("default", "condition_result"),
        node("uncertain", "condition_result"),
    ]
    data["edges"] = [
        edge("b", "switch", target_port="case_2"),
        edge("a", "switch", target_port="case_1"),
        edge("switch", "one", "case_1"),
        edge("switch", "two", "case_2"),
        edge("switch", "default", "default"),
        edge("switch", "uncertain", "unknown"),
    ]
    return data


def inputs(i, a, b, refresh=None):
    e = event(
        i,
        signal="11" if a == Truth.TRUE else "0",
        halt="1" if b == Truth.TRUE else "0",
        refresh=refresh,
    )
    return e.model_copy(
        update={
            "observations": tuple(
                o
                for o in e.observations
                if not (o.series_id == "signal" and a == Truth.UNKNOWN)
                and not (o.series_id == "halt" and b == Truth.UNKNOWN)
            )
        }
    )


@pytest.mark.parametrize(
    ("a", "b"), list(product((Truth.TRUE, Truth.FALSE, Truth.UNKNOWN), repeat=2))
)
def test_priority_and_unknown(a, b):
    graph = Graph.model_validate(definition())
    result = evaluate(graph, RunState(run_id="switch"), inputs(0, a, b))
    selected = (
        "case_1"
        if a == Truth.TRUE
        else "unknown"
        if a == Truth.UNKNOWN
        else "case_2"
        if b == Truth.TRUE
        else "unknown"
        if b == Truth.UNKNOWN
        else "default"
    )
    assert result.nodes["switch"].selected_port == selected
    for port, terminal in (
        ("case_1", "one"),
        ("case_2", "two"),
        ("default", "default"),
        ("unknown", "uncertain"),
    ):
        assert result.nodes[terminal].effective == (
            Truth.TRUE if port == selected else Truth.SKIPPED
        )
    assert not result.new_intents


def test_switch_ports_and_cycle_validation():
    for change in ("missing", "duplicate", "result", "outside", "wrong_target", "cycle"):
        data = definition()
        if change == "missing":
            data["edges"].pop(0)
        elif change == "duplicate":
            data["edges"][0]["target_port"] = "case_1"
        elif change == "result":
            data["edges"][2]["source_port"] = "result"
        elif change == "outside":
            data["edges"][2]["source_port"] = "case_3"
        elif change == "wrong_target":
            data["edges"][2]["target_port"] = "case_1"
        else:
            data["edges"][0] = edge("switch", "switch", "case_2", "case_2")
        with pytest.raises(ValidationError):
            Graph.model_validate(data)


def test_branch_state_and_refresh_cannot_follow_changed_case():
    data = definition()
    data["nodes"] = [
        n for n in data["nodes"] if n["node_id"] not in {"one", "two", "default", "uncertain"}
    ]
    data["nodes"] += [
        node("gate", "latch", hits=1),
        node(
            "intent",
            "intent",
            instrument_id="fixture:A:equity",
            price_series_id="price",
            side="BUY",
            quantity="1",
        ),
        node("alternate", "condition_result"),
    ]
    data["edges"] = data["edges"][:2] + [
        edge("switch", "gate", "case_1"),
        edge("gate", "intent"),
        edge("switch", "alternate", "case_2"),
    ]
    graph = Graph.model_validate(data)
    first = evaluate(graph, RunState(run_id="branch"), inputs(0, Truth.TRUE, Truth.TRUE))
    assert first.nodes["gate"].hits == 1 and len(first.refresh_requests) == 1
    ack = {"generation": first.refresh_requests[0].generation, "status": "completed"}
    restored = RunState.model_validate_json(first.state.model_dump_json())
    changed = evaluate(graph, restored, inputs(1, Truth.FALSE, Truth.TRUE, ack))
    assert changed.nodes["switch"].selected_port == "case_2"
    assert changed.nodes["gate"].effective == Truth.SKIPPED
    assert "gate" not in changed.state.memory and not changed.state.pending
    assert not changed.new_intents
    reentered = evaluate(graph, changed.state, inputs(2, Truth.TRUE, Truth.TRUE))
    assert len(reentered.refresh_requests) == 1
    assert reentered.refresh_requests[0].generation != ack["generation"]
    committed = evaluate(
        graph,
        reentered.state,
        inputs(
            3,
            Truth.TRUE,
            Truth.FALSE,
            {"generation": reentered.refresh_requests[0].generation, "status": "completed"},
        ),
    )
    assert (
        len(committed.new_intents) == 1 and committed.new_intents[0].external_order_allowed is False
    )


def test_nested_unselected_logic_and_join():
    data = definition()
    data["nodes"] += [
        node("not", "logic", operator="NOT"),
        node("join", "join", policy="ALL"),
        node("joined", "condition_result"),
    ]
    data["edges"] += [
        edge("switch", "not", "case_2"),
        edge("not", "join"),
        edge("switch", "join", "case_1"),
        edge("join", "joined"),
    ]
    graph = Graph.model_validate(data)
    result = evaluate(graph, RunState(run_id="nested"), inputs(0, Truth.TRUE, Truth.TRUE))
    assert result.nodes["not"].effective == Truth.SKIPPED
    assert result.nodes["joined"].effective == Truth.TRUE
