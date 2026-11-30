"""Condition-only replay retains state in RAM and discards market scalar outputs."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import child_graph, edge, graph_data, node

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.types import utc_string
from autoaxe.domain.workflow_core import Graph, RunState, Truth
from autoaxe.infrastructure.workflow_capture import CaptureManifest, PointRef
from autoaxe.infrastructure.workflow_committed_sequence import step, trigger
from autoaxe.infrastructure.workflow_market import MarketPoint
from autoaxe.infrastructure.workflow_store import Conflict, Imported

AT = datetime(2026, 11, 25, 16, tzinfo=UTC)


def evidence(payload, offset, value, ref=None, *, second=False, third=False):
    at = AT + timedelta(seconds=offset)
    source_at = AT + timedelta(seconds=ref if ref is not None else offset)
    p = MarketPoint(
        series_id="UST_10Y",
        expected_units=("percent",),
        unit="percent",
        status="ready" if value is not None else "unknown",
        reason="committed_scalar_preview" if value is not None else "stale_observation",
        source_id="yfinance",
        mapping_version=1,
        permission_version=1,
        observation_id=f"obs-{ref if ref is not None else offset}" if value is not None else None,
        series_version=1 if value is not None else None,
        revision=1 if value is not None else None,
        source_event_at=source_at if value is not None else None,
        available_at=source_at if value is not None else None,
        ingested_at=source_at if value is not None else None,
        value=value,
    )
    points = (p,)
    if second:
        points += (
            p.model_copy(
                update={
                    "series_id": "UST_5Y",
                    "observation_id": "second-" + str(offset),
                    "value": "3.1",
                    "status": "ready",
                    "reason": "committed_scalar_preview",
                    "source_event_at": at,
                    "available_at": at,
                    "ingested_at": at,
                    "series_version": 1,
                    "revision": 1,
                }
            ),
        )
    if third:
        points += (
            points[-1].model_copy(
                update={
                    "series_id": "UST_3M",
                    "observation_id": "third-" + str(offset),
                }
            ),
        )
    body = dict(
        run_id="run",
        approval_hash=payload.graph.approval_hash(),
        as_of=utc_string(at),
        points=[point.model_dump(mode="json") for point in points],
        unsupported=[],
    )
    manifest = CaptureManifest(
        run_id="run",
        approval_hash=body["approval_hash"],
        as_of=at,
        evaluation_seq=0,
        reset_epoch=0,
        complete=value is not None,
        snapshot_hash=canonical_sha256(body),
        points=tuple(
            PointRef.model_validate(point.model_dump(exclude={"value"})) for point in points
        ),
        unsupported=(),
    )
    return manifest, points


def test_crossing_latch_replay_duplicate_gap_and_digest():
    graph = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="UST_10Y",
                    unit="percent",
                    threshold="4",
                    trigger="cross_up",
                ),
                node("l", "latch", hits=2),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "out")],
        }
    )
    payload = Imported(graph=graph, groups=())
    inputs = [
        (0, "3.9", None),
        (1, "4.1", None),
        (2, "4.1", 1),
        (3, "3.8", None),
        (4, None, None),
        (5, "4.2", None),
        (6, "3.9", None),
        (7, "4.1", None),
    ]

    def replay():
        state = RunState(run_id="run")
        results = []
        for offset, value, ref in inputs:
            m, points = evidence(payload, offset, value, ref)
            state, r = step(payload, state, m, points, f"req-{offset}")
            assert r.execution_allowed is False
            assert all(n.value is None for n in r.nodes.values())
            assert not state.emitted and not state.pending
            results.append(r)
        return results

    results = replay()
    assert results[1].nodes["l"].hits == 1
    assert results[2].nodes["l"].hits == 1
    assert results[4].nodes["c"].raw == Truth.UNKNOWN
    assert results[5].nodes["c"].raw == Truth.UNKNOWN
    assert results[-1].nodes["out"].effective == Truth.TRUE
    assert results[-1].nodes["l"].hits == 2
    assert [r.result_hash for r in results] == [r.result_hash for r in replay()]
    m, points = evidence(payload, 0, "3.9")
    with pytest.raises(Conflict, match="hash mismatch"):
        step(
            payload,
            RunState(run_id="run"),
            m,
            (points[0].model_copy(update={"value": "99"}),),
            "bad",
        )
    unsafe = Imported(graph=Graph.model_validate(graph_data()), groups=())
    with pytest.raises(Conflict, match="scalar condition"):
        step(unsafe, RunState(run_id="run"), m, points, "bad")


def test_new_achievement_targets_other_series_and_rejects_repeated_or_old_evidence():
    graph = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node("c", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("other", "indicator", series_id="UST_5Y", unit="percent", threshold="4"),
                node("and", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "and"), edge("other", "and"), edge("and", "out")],
        }
    )
    payload = Imported(graph=graph, groups=())
    m, points = evidence(payload, 0, "3.9", second=True)
    state, first = step(payload, RunState(run_id="run"), m, points, "first")
    assert trigger(payload, None, first, m, AT) is None
    m, points = evidence(payload, 1, "4.1", second=True)
    state, second = step(payload, state, m, points, "second")
    assert second.nodes["c"].raw == Truth.TRUE
    hit = trigger(payload, first, second, m, m.as_of)
    assert hit is not None and hit[:2] == (("c",), ("UST_5Y",))
    assert trigger(payload, first, second, m, m.as_of + timedelta(seconds=16)) is None
    m, points = evidence(payload, 2, "4.1", ref=1, second=True)
    _, third = step(payload, state, m, points, "third")
    assert trigger(payload, second, third, m, m.as_of) is None


def test_child_achievement_refreshes_related_parent_not_disconnected_series():
    child = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node("c", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "out")],
        }
    )
    parent = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "scope-parent",
            "nodes": [
                node(
                    "call",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=child.workflow_version,
                    approval_hash=child.approval_hash(),
                ),
                node("other", "indicator", series_id="UST_5Y", unit="percent", threshold="4"),
                node("unrelated", "indicator", series_id="UST_3M", unit="percent", threshold="4"),
                node("and", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("call", "and"), edge("other", "and"), edge("and", "out")],
        }
    )
    payload = Imported(graph=parent, groups=(), children=(child,))
    a, b = {}, {}
    m, points = evidence(payload, 0, "3.9", second=True, third=True)
    state, first = step(payload, RunState(run_id="run"), m, points, "first", trace=a)
    m, points = evidence(payload, 1, "4.1", second=True, third=True)
    state, second = step(payload, state, m, points, "second", trace=b)
    assert b[("call",)].nodes["c"].effective == Truth.TRUE
    hit = trigger(payload, first, second, m, m.as_of, trace=b, previous_trace=a)
    assert hit is not None
    assert hit[:2] == (("child:" + canonical_sha256(("call", "c")),), ("UST_5Y",))
    c = {}
    m, points = evidence(payload, 2, "4.1", ref=1, second=True, third=True)
    _, third = step(payload, state, m, points, "third", trace=c)
    assert trigger(payload, second, third, m, m.as_of, trace=c, previous_trace=b) is None


def test_composite_not_achievement_requires_advanced_original_reference():
    graph = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node("c", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("not", "logic", operator="NOT"),
                node("target", "indicator", series_id="UST_5Y", unit="percent", threshold="4"),
                node("and", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("c", "not"),
                edge("not", "and"),
                edge("target", "and"),
                edge("and", "out"),
            ],
        }
    )
    payload = Imported(graph=graph, groups=())
    m, points = evidence(payload, 0, "4.2", second=True)
    state, first = step(payload, RunState(run_id="run"), m, points, "first")
    m, points = evidence(payload, 1, "3.9", second=True)
    state, second = step(payload, state, m, points, "second")
    assert second.nodes["c"].effective == Truth.FALSE
    assert second.nodes["not"].effective == Truth.TRUE
    hit = trigger(payload, first, second, m, m.as_of)
    assert hit and hit[:2] == (("not",), ("UST_5Y",))
    m, points = evidence(payload, 2, "3.9", ref=1, second=True)
    _, third = step(payload, state, m, points, "third")
    assert trigger(payload, second, third, m, m.as_of) is None


def test_scope_ignores_unselected_branch_and_later_switch_cases():
    from autoaxe.domain.workflow_core import NodeResult
    from autoaxe.domain.workflow_refresh_scope import active_scope, related

    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node("a", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("b", "indicator", series_id="UST_5Y", unit="percent", threshold="4"),
                node("switch", "switch", case_count=2),
                node("yes", "indicator", series_id="UST_2Y", unit="percent", threshold="4"),
                node("no", "indicator", series_id="UST_30Y", unit="percent", threshold="4"),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("a", "switch", target_port="case_1"),
                edge("b", "switch", target_port="case_2"),
                edge("switch", "yes", "case_1", "activation"),
                edge("switch", "no", "case_2", "activation"),
                edge("yes", "out"),
            ],
        }
    )

    def result(t, **kw):
        return NodeResult(raw=t, effective=t, reason="test", **kw)

    nodes = {
        "a": result(Truth.TRUE),
        "b": result(Truth.FALSE),
        "switch": result(Truth.TRUE, selected_port="case_1"),
        "yes": result(Truth.FALSE),
        "no": result(Truth.SKIPPED),
        "out": result(Truth.FALSE),
    }
    sources, links = active_scope(graph, {}, nodes, {})
    assert related(sources, links, {("a",)}) == {"UST_2Y"}
    assert related(sources, links, {("b",)}) == set()
    nodes["a"] = result(Truth.UNKNOWN)
    nodes["switch"] = result(Truth.UNKNOWN, selected_port="unknown")
    nodes["yes"] = result(Truth.SKIPPED)
    nodes["out"] = result(Truth.SKIPPED)
    sources, links = active_scope(graph, {}, nodes, {})
    assert related(sources, links, {("b",)}) == set()


def test_composite_evidence_must_be_on_an_admitted_path():
    from autoaxe.domain.workflow_core import NodeResult
    from autoaxe.domain.workflow_refresh_scope import active_scope, composite_hits

    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node("a", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("b", "indicator", series_id="UST_5Y", unit="percent", threshold="4"),
                node("switch", "switch", case_count=2),
                node("latch", "latch", hits=1),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("a", "switch", target_port="case_1"),
                edge("b", "switch", target_port="case_2"),
                edge("switch", "latch", "case_1"),
                edge("latch", "out"),
            ],
        }
    )

    def value(t, refs=(), **kw):
        return NodeResult(raw=t, effective=t, reason="test", input_refs=refs, **kw)

    current = {
        "a": value(Truth.TRUE, ("a",)),
        "b": value(Truth.FALSE, ("b-new",)),
        "switch": value(Truth.TRUE, ("a", "b-new"), selected_port="case_1"),
        "latch": value(Truth.TRUE, ("a", "b-new")),
        "out": value(Truth.TRUE, ("a", "b-new")),
    }
    prior = {**current, "latch": value(Truth.FALSE, ("a-old", "b-old"))}
    _, links = active_scope(graph, {}, current, {})
    assert not composite_hits(graph, {}, current, {}, prior, {}, links, set(), {"b-new"})
    assert set(composite_hits(graph, {}, current, {}, prior, {}, links, set(), {"a"})) == {
        ("latch",)
    }
    assert not composite_hits(
        graph,
        {},
        current,
        {},
        prior,
        {},
        links,
        set(),
        {"a"},
        excluded_refs=frozenset({"a"}),
    )
