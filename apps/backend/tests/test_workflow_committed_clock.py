"""Clock frames never manufacture an observation or a new achievement."""

from datetime import UTC, datetime, timedelta

from test_workflow_core import child_graph, edge, node

from autoaxe.domain.workflow_committed_clock import due, transition
from autoaxe.domain.workflow_core import (
    CommittedObservation,
    CommittedSequenceEvaluation,
    Graph,
    RunState,
    Truth,
    evaluate,
)
from autoaxe.infrastructure.workflow_ingress_evaluation import Frame, FramePoint, step
from autoaxe.infrastructure.workflow_store import Imported

BASE = datetime(2026, 11, 25, 16, tzinfo=UTC)
SID = "UST_10Y"


def graph() -> Graph:
    return Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node("c", "indicator", series_id=SID, unit="percent", threshold="4"),
                node("l", "latch", hits=1, expires_seconds=10),
                node("wait", "wait", seconds=5),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "wait"), edge("wait", "out")],
        }
    )


def observation(at=BASE):
    return CommittedObservation(
        series_id=SID,
        observation_id="first",
        unit="percent",
        value="4.2",
        source_event_at=at,
        available_at=at,
    )


def initial(g):
    return evaluate(
        g,
        RunState(run_id="run"),
        CommittedSequenceEvaluation(
            event_id="initial",
            evaluation_at=BASE,
            observations=(observation(),),
        ),
    ).state


def test_wait_due_does_not_count_or_promote_and_latch_expiry():
    g = graph()
    state = initial(g)
    assert state.memory["l"].hits == 1
    assert not due(g, state, BASE + timedelta(seconds=4), {})
    at = BASE + timedelta(seconds=5)
    assert due(g, state, at, {})
    waited = transition(g, state, at, {SID}, {}, all_ready=True)
    assert waited.nodes["wait"].reason == "clock_wait_due_requires_event"
    assert waited.nodes["out"].effective == Truth.UNEVALUATED
    assert waited.state.memory["l"].hits == 1
    assert waited.state.memory["wait"].since == BASE
    assert not waited.source_quality_ok
    assert not due(g, waited.state, at + timedelta(seconds=1), {})
    at = BASE + timedelta(seconds=10)
    assert due(g, waited.state, at, {})
    expired = transition(g, waited.state, at, {SID}, {}, all_ready=True)
    assert expired.state.memory["l"].hits == 0
    assert expired.state.memory["l"].expires is None
    assert expired.nodes["l"].reason == "clock_latch_expired"
    assert expired.state.memory["wait"].since is None
    assert expired.nodes["wait"].reason == "clock_wait_invalidated"
    assert not expired.state.memory["l"].armed
    assert not due(g, expired.state, at + timedelta(seconds=1), {})
    assert all(n.effective != Truth.TRUE for n in expired.nodes.values())
    assert not expired.new_intents and not expired.refresh_requests


def test_input_loss_clears_crossing_memory_and_continuous_wait():
    g = graph()
    state = initial(g)
    at = BASE + timedelta(seconds=1)
    lost = transition(g, state, at, set(), {}, all_ready=False)
    assert "c" not in lost.state.memory
    assert lost.state.memory["wait"].since is None
    assert lost.nodes["wait"].reason == "clock_wait_invalidated"
    assert lost.state.memory["l"].hits == 1
    assert lost.nodes["c"].effective == Truth.UNKNOWN
    assert not lost.source_quality_ok


def test_missed_session_reset_and_clock_frame_replay_hash():
    g = graph()
    state = initial(g)
    at = datetime(2026, 11, 30, 15, tzinfo=UTC)
    assert due(g, state, at, {})
    payload = Imported(graph=g, groups=())
    frame = Frame(
        run_id="run",
        ordinal=2,
        as_of=at,
        approval_hash=g.approval_hash(),
        points={SID: FramePoint(version=1, reason="await_new_event")},
        kind="clock",
    )
    first = step(payload, state, frame, ())
    second = step(payload, state, Frame.model_validate(frame.model_dump(mode="json")), ())
    assert first == second
    assert first[0].reset_epoch == 2  # Wed and Fri (early close), Thursday holiday.
    assert not first[0].memory and not first[0].watermarks
    assert first[2]["nodes"]["out"]["reason"] == "clock_reset"
    assert not first[2]["execution_allowed"]
    legacy = frame.model_copy(update={"kind": None})
    assert "kind" not in legacy.model_dump(mode="json")
