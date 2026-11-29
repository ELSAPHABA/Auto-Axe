"""The shared evaluator accepts committed evidence only in isolated stateless checks."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import child_graph, graph_data

from autoaxe.domain.workflow_core import (
    CommittedEvaluation,
    CommittedObservation,
    Evaluation,
    Graph,
    RunState,
    Truth,
    evaluate,
)


def test_committed_evidence_cannot_enter_fixture_contract():
    at = datetime(2026, 11, 25, 16, tzinfo=UTC)
    obs = CommittedObservation(
        series_id="signal",
        observation_id="committed-1",
        unit="index",
        value="12",
        source_event_at=at - timedelta(seconds=1),
        available_at=at,
    )
    event = CommittedEvaluation(event_id="committed-check", evaluation_at=at, observations=(obs,))
    with pytest.raises(ValueError):
        Evaluation.model_validate(event.model_dump(mode="json"))
    state = RunState(run_id="check")
    graph = child_graph()
    result = evaluate(graph, state, event)
    assert result.nodes["out"].effective == Truth.TRUE
    assert result.source_quality_ok and not result.new_intents and not result.refresh_requests
    assert state.evaluation_seq == 0
    with pytest.raises(ValueError):
        evaluate(Graph.model_validate(graph_data()), state, event)
    with pytest.raises(ValueError):
        evaluate(graph, result.state, event)
    stale = event.model_copy(update={"evaluation_at": at + timedelta(seconds=120)})
    assert evaluate(graph, state, stale).nodes["out"].effective == Truth.UNKNOWN
