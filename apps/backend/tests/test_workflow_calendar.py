"""Regular-session boundary, restart, late input and repeat intent tests."""

from datetime import UTC, date, datetime, timedelta

import pytest
from test_workflow_core import NOW, edge, event, graph_data, node

from autoaxe.domain.workflow_calendar import XNYS_VERSION, advance, bounds, new_cycle
from autoaxe.domain.workflow_core import (
    CommittedObservation,
    CommittedSequenceEvaluation,
    Graph,
    RunState,
    Truth,
    evaluate,
)


@pytest.mark.parametrize(
    ("days", "close"),
    [
        (1, "2026-11-27T18:00:00+00:00"),
        (5, "2026-12-03T21:00:00+00:00"),
        (7, "2026-12-07T21:00:00+00:00"),
        (20, "2026-12-24T18:00:00+00:00"),
    ],
)
def test_preset_cycles(days, close):
    cycle = new_cycle(NOW, days, XNYS_VERSION)
    assert cycle.first_open == datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
    assert cycle.last_close == datetime.fromisoformat(close)


def test_dst_holidays_weekend_and_future_version():
    assert bounds(date(2026, 3, 6), XNYS_VERSION)[0].hour == 14
    assert bounds(date(2026, 3, 9), XNYS_VERSION)[0].hour == 13
    assert bounds(date(2025, 1, 9), XNYS_VERSION) is None
    assert bounds(date(2027, 1, 1), XNYS_VERSION) is None
    assert bounds(date(2028, 7, 3), XNYS_VERSION)[1].hour == 17
    assert bounds(date(2028, 1, 3), XNYS_VERSION) is not None
    with pytest.raises(ValueError):
        bounds(date(2027, 1, 4), "fixture-1")
    with pytest.raises(ValueError):
        bounds(date(2029, 1, 2), XNYS_VERSION)
    close = new_cycle(NOW, 1, XNYS_VERSION).last_close
    cycle, epoch, active = advance(None, 0, close, 1, XNYS_VERSION)
    assert epoch == 0 and not active
    assert cycle.first_open == datetime(2026, 11, 30, 14, 30, tzinfo=UTC)


def test_reset_catchup_and_repeat_intent_preserves_budget():
    data = graph_data()
    data["execution_policy"] = "repeat_per_cycle"
    data["risk"]["max_intents"] = 2
    graph = Graph.model_validate(data)
    initial = evaluate(graph, RunState(run_id="run"), event(0))
    ack = {"generation": initial.refresh_requests[0].generation, "status": "completed"}
    one = evaluate(graph, initial.state, event(1, refresh=ack))
    assert one.new_intents[0].reset_epoch == 0
    # Exact early close: no evaluation and no carry-over condition state.
    boundary = evaluate(graph, one.state, event(3 * 3600))
    assert boundary.state.reset_epoch == 1 and not boundary.state.memory
    assert boundary.nodes["c"].effective == Truth.UNEVALUATED
    assert boundary.state.emitted == one.state.emitted
    weekend = evaluate(graph, boundary.state, event(86400))
    assert weekend.state.reset_epoch == 1
    restored = RunState.model_validate_json(weekend.state.model_dump_json())
    monday = evaluate(graph, restored, event(3 * 86400))
    assert monday.state.reset_epoch == 1 and len(monday.refresh_requests) == 1
    ack2 = {"generation": monday.refresh_requests[0].generation, "status": "completed"}
    two = evaluate(graph, monday.state, event(3 * 86400 + 1, refresh=ack2))
    assert two.new_intents[0].reset_epoch == 1
    assert two.new_intents[0].intent_id != one.new_intents[0].intent_id
    tuesday = evaluate(graph, two.state, event(4 * 86400))
    assert tuesday.state.reset_epoch == 2 and not tuesday.refresh_requests
    assert tuesday.nodes["intent"].reason == "risk_or_quality"
    assert len(tuesday.state.emitted) == 2
    # A stopped run is not restarted by the next cycle.
    stopped = evaluate(graph, initial.state, event(1, halt="1"))
    later = evaluate(graph, stopped.state, event(4 * 86400))
    assert later.state.stopped and not later.new_intents


def test_late_previous_cycle_input_does_not_count_even_if_fresh():
    data = graph_data()
    data["nodes"] = [
        node(
            "c",
            "indicator",
            series_id="signal",
            unit="index",
            threshold="10",
            freshness_seconds=86400,
        ),
        node("l", "latch", hits=1),
        node("r", "condition_result"),
    ]
    data["edges"] = [edge("c", "l"), edge("l", "r")]
    graph = Graph.model_validate(data)
    prev = datetime(2026, 11, 23, 20, 59, 50, tzinfo=UTC)
    next_ = datetime(2026, 11, 24, 14, 30, tzinfo=UTC)
    t0 = int((prev - NOW).total_seconds())
    t1 = int((next_ - NOW).total_seconds())
    old = evaluate(graph, RunState(run_id="run"), event(t0))
    assert old.nodes["r"].effective == Truth.TRUE
    assert next_ - prev < timedelta(days=1)
    late = evaluate(graph, old.state, event(t1, stamp=t0))
    assert late.state.reset_epoch == 1
    assert late.nodes["l"].hits == 0 and late.nodes["r"].effective == Truth.UNKNOWN
    new = evaluate(graph, late.state, event(t1 + 1))
    assert new.nodes["r"].effective == Truth.TRUE


def test_legacy_hash_shape_and_one_intent_run():
    graph = Graph.model_validate(graph_data())
    assert "execution_policy" not in graph.model_dump(mode="json")
    initial = evaluate(graph, RunState(run_id="run"), event(0))
    ack = {"generation": initial.refresh_requests[0].generation, "status": "completed"}
    done = evaluate(graph, initial.state, event(1, refresh=ack))
    assert len(done.new_intents) == 1
    later = evaluate(graph, done.state, event(3 * 86400))
    assert later.nodes["intent"].reason == "intent_already_emitted"
    assert not later.refresh_requests


def offset(at):
    return int((datetime.fromisoformat(at) - NOW).total_seconds())


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize(
    "source_at,evaluate_at",
    [
        ("2026-11-29T23:00:00+00:00", "2026-11-30T14:30:00+00:00"),
        ("2026-11-30T14:29:59+00:00", "2026-11-30T14:30:00+00:00"),
        ("2026-11-30T21:00:00+00:00", "2026-12-01T14:30:00+00:00"),
    ],
)
def test_off_session_source_cannot_count_latch_within_multi_day_cycle(
    committed, source_at, evaluate_at
):
    data = graph_data()
    data["reset_policy"]["business_days"] = 5
    data["nodes"] = [
        node(
            "c",
            "indicator",
            series_id="signal",
            unit="index",
            threshold="10",
            freshness_seconds=86400,
        ),
        node("l", "latch", hits=2),
        node("out", "condition_result"),
    ]
    data["edges"] = [edge("c", "l"), edge("l", "out")]
    graph = Graph.model_validate(data)

    def step(state, i, value="11", stamp=None):
        fixture = event(i, signal=value, stamp=stamp)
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
    assert first.nodes["l"].hits == 1
    rearmed = step(first.state, 1, "9")
    saved = RunState.model_validate_json(rearmed.state.model_dump_json())
    rejected = step(saved, offset(evaluate_at), stamp=offset(source_at))
    assert rejected.state.reset_epoch == 0
    assert rejected.nodes["c"].effective == Truth.UNKNOWN
    assert rejected.nodes["l"].hits == 1
    assert rejected.nodes["out"].effective == Truth.UNKNOWN
    assert rejected.state.watermarks == saved.watermarks
    fresh = step(rejected.state, offset(evaluate_at) + 1)
    assert fresh.nodes["l"].hits == 2
    assert fresh.nodes["out"].effective == Truth.TRUE
    # The final close clears latch state exactly, independent of its raw value.
    reset = step(fresh.state, offset("2026-12-03T21:00:00+00:00"))
    assert reset.state.reset_epoch == 1 and not reset.state.memory
    assert reset.nodes["out"].effective == Truth.UNEVALUATED


@pytest.mark.parametrize("explicit_close", [False, True])
def test_continuous_wait_cannot_span_missed_session_close(explicit_close):
    data = graph_data()
    data["reset_policy"]["business_days"] = 5
    data["nodes"] = [
        node(
            "c",
            "indicator",
            series_id="signal",
            unit="index",
            threshold="10",
            freshness_seconds=86400,
        ),
        node("wait", "wait", seconds=30),
        node("out", "condition_result"),
    ]
    data["edges"] = [edge("c", "wait"), edge("wait", "out")]
    graph = Graph.model_validate(data)
    first = evaluate(graph, RunState(run_id="run"), event(offset("2026-11-30T20:59:50+00:00")))
    assert first.nodes["wait"].effective == Truth.FALSE
    state = first.state
    if explicit_close:
        state = evaluate(graph, state, event(offset("2026-11-30T21:00:00+00:00"))).state
    saved = RunState.model_validate_json(state.model_dump_json())
    opening = offset("2026-12-01T14:30:00+00:00")
    reopened = evaluate(graph, saved, event(opening))
    assert reopened.state.reset_epoch == 0
    assert reopened.nodes["c"].effective == Truth.TRUE
    assert reopened.nodes["wait"].effective == Truth.FALSE
    assert reopened.state.memory["wait"].since == NOW + timedelta(seconds=opening)
    completed = evaluate(graph, reopened.state, event(opening + 30))
    assert completed.nodes["out"].effective == Truth.TRUE
