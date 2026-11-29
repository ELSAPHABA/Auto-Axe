"""FR-530: nested expression projection and shared-input deduplication."""

from test_workflow_core import edge, graph_data, node

from autoaxe.domain.workflow_core import Graph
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
