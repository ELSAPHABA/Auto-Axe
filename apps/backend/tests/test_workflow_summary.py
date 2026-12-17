"""FR-530: nested expression projection and shared-input deduplication."""

import pytest
from pydantic import ValidationError
from test_workflow_core import edge, graph_data, node

from autoaxe.domain.workflow_core import Graph, NodeResult, Truth
from autoaxe.domain.workflow_path_audit import ConditionCounts, direct_condition_counts
from autoaxe.domain.workflow_summary import condition_summary


def test_nested_and_or_shared_input_and_independent_predicate():
    data = graph_data()
    data["nodes"] = [
        node("a", "indicator", series_id="a", unit="index", threshold="1"),
        node("b", "indicator", series_id="b", unit="index", threshold="1"),
        node("c", "indicator", series_id="c", unit="index", threshold="1"),
        node("d", "indicator", series_id="d", unit="index", threshold="1"),
        node("inner", "logic", operator="AND"),
        node("latched", "latch", hits=2),
        node("outer", "logic", operator="OR"),
        node("other", "logic", operator="AND"),
        node("result", "condition_result"),
    ]
    data["edges"] = [
        edge("a", "inner"),
        edge("b", "inner"),
        edge("inner", "latched"),
        edge("latched", "outer"),
        edge("a", "outer"),
        edge("b", "other"),
        edge("c", "other"),
        edge("outer", "result"),
    ]
    graph = Graph.model_validate(data)
    before = graph.approval_hash()
    rows = {r.node_id: r for r in condition_summary(graph)}
    assert set(rows) == {"outer", "other", "d"}
    assert set(rows["outer"].inputs) == {"a", "b", "inner", "latched"}
    assert len(rows["outer"].inputs) == 4
    assert len(rows["outer"].edges) == 5
    assert set(rows["other"].inputs) == {"b", "c"}
    assert rows["d"].inputs == ()
    assert graph.approval_hash() == before


def test_direct_condition_counts_use_outer_expression_and_complete_invocation():
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node("input", "indicator", series_id="a", unit="index", threshold="1"),
                node("latched", "latch", hits=1, expires_seconds=60),
                node("other", "indicator", series_id="b", unit="index", threshold="1"),
                node("out", "condition_result"),
            ],
            "edges": [edge("input", "latched"), edge("latched", "out")],
        }
    )
    yes = NodeResult(raw=Truth.TRUE, effective=Truth.TRUE, reason="test")
    unknown = NodeResult(raw=Truth.UNKNOWN, effective=Truth.UNKNOWN, reason="test")
    results = {"input": yes, "latched": unknown, "other": unknown, "out": yes}
    zero = direct_condition_counts(graph, results)
    assert zero == ConditionCounts(fulfilled=0, total=2)
    for truth in Truth:
        results["latched"] = unknown.model_copy(update={"effective": truth})
        assert direct_condition_counts(graph, results) == ConditionCounts(
            fulfilled=int(truth is Truth.TRUE), total=2
        )
    for missing in ("latched", "out"):
        assert (
            direct_condition_counts(
                graph,
                {id_: result for id_, result in results.items() if id_ != missing},
            )
            is None
        )
    assert direct_condition_counts(graph, {**results, "foreign": yes}) is None
    assert (
        direct_condition_counts(
            graph,
            {**results, "latched": yes.model_copy(update={"effective": "TRUE"})},
        )
        is None
    )

    for malformed in (
        {"fulfilled": 2, "total": 1},
        {"fulfilled": True, "total": 1},
        {"fulfilled": 0, "total": 0},
    ):
        with pytest.raises(ValidationError):
            ConditionCounts.model_validate(malformed)
