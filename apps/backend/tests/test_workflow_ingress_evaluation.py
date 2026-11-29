"""Session-time condition transitions, gaps and reference-only result projection."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import child_graph, edge, graph_data, node

from autoaxe.domain.workflow_core import CommittedObservation, Graph, RunState, Truth
from autoaxe.infrastructure.workflow_ingress_evaluation import Frame, FramePoint, step
from autoaxe.infrastructure.workflow_store import Imported


def test_ingress_condition_replay_crossing_gap_and_no_side_effect():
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
    base = datetime(2026, 11, 25, 16, tzinfo=UTC)

    def replay():
        state = RunState(run_id="run")
        results = []
        for i, value in enumerate(("3.8", "4.1", "3.8", None, "4.1", "3.8", "4.2"), 1):
            at = base + timedelta(seconds=i)
            observations = (
                ()
                if value is None
                else (
                    CommittedObservation(
                        series_id="UST_10Y",
                        observation_id=f"obs-{i}",
                        unit="percent",
                        value=value,
                        source_event_at=at,
                        available_at=at,
                    ),
                )
            )
            frame = Frame(
                run_id="run",
                ordinal=i,
                as_of=at,
                approval_hash=graph.approval_hash(),
                points={
                    "UST_10Y": FramePoint(
                        version=i, reason="coalesced_gap" if value is None else "ready"
                    )
                },
            )
            state, digest, projection = step(payload, state, frame, observations)
            assert not projection["execution_allowed"]
            assert not state.emitted and not state.pending
            assert all(n["value"] is None for n in projection["nodes"].values())
            results.append((digest, projection))
        return results

    first = replay()
    assert first == replay()
    assert first[1][1]["nodes"]["l"]["hits"] == 1
    assert first[3][1]["nodes"]["c"]["raw"] == Truth.UNKNOWN
    assert first[4][1]["nodes"]["c"]["raw"] == Truth.UNKNOWN
    assert first[-1][1]["nodes"]["out"]["effective"] == Truth.TRUE
    unsafe = Imported(graph=Graph.model_validate(graph_data()), groups=())
    frame = Frame(
        run_id="run", ordinal=1, as_of=base, approval_hash=unsafe.graph.approval_hash(), points={}
    )
    with pytest.raises(ValueError, match="condition-only"):
        step(unsafe, RunState(run_id="run"), frame, ())
