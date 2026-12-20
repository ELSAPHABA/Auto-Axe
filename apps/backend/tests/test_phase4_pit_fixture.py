"""Phase 4 pilot: fixture-only calendar visibility composed with the pure evaluator."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from autoaxe.domain.calendars import EventRevision, point_in_time
from autoaxe.domain.workflow_core import Evaluation, Graph, Observation, RunState, Truth, evaluate

RELEASE = datetime(2026, 11, 27, 15, tzinfo=UTC)
BEFORE = RELEASE - timedelta(milliseconds=1)
SOURCE = "fixture-designated"
EVENT = "fixture-release"
SERIES = "fixture-signal"

SCHEDULE = EventRevision(
    event_key=EVENT,
    source_id=SOURCE,
    scheduled_at=RELEASE,
    released_at=None,
    first_seen_at=RELEASE - timedelta(hours=1),
    available_at=RELEASE - timedelta(hours=1),
    actual=None,
    forecast="99",
    previous="99",
    unit="index",
    revision=1,
    source_url="https://fixture.invalid/release",
)
ACTUAL = replace(SCHEDULE, revision=2, released_at=RELEASE, available_at=RELEASE, actual="11")
OTHER = replace(SCHEDULE, source_id="fixture-other", actual="99")


def graph() -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": "phase4-fixture",
            "workflow_version": 1,
            "name": "Phase 4 synthetic release",
            "reset_policy": {"calendar_version": "fixture-1"},
            "nodes": [
                {
                    "node_id": "signal",
                    "node_type": "indicator",
                    "config": {"series_id": SERIES, "unit": "index", "threshold": "10"},
                },
                {"node_id": "out", "node_type": "condition_result", "config": {}},
            ],
            "edges": [
                {
                    "edge_id": "signal-out",
                    "source_node_id": "signal",
                    "target_node_id": "out",
                    "source_port": "result",
                    "target_port": "condition",
                },
            ],
        }
    )


def observation(row: EventRevision) -> Observation:
    assert row.actual is not None and row.released_at is not None
    return Observation(
        series_id=SERIES,
        observation_id=f"{row.event_key}-v{row.revision}",
        unit=row.unit,
        value=row.actual,
        source_event_at=row.released_at,
        available_at=row.available_at,
        quality="fixture",
    )


def test_calendar_selection_and_pure_replay_at_exact_release():
    def replay(rows: list[EventRevision]) -> tuple[str, str]:
        strategy = graph()
        state = RunState(run_id="phase4-pit")
        first = None
        for cutoff, event_id, revision, truth in (
            (BEFORE, "before", 1, Truth.UNKNOWN),
            (RELEASE, "exact", 2, Truth.TRUE),
        ):
            chosen = next(
                row
                for row in point_in_time(rows, cutoff)
                if row.source_id == SOURCE and row.event_key == EVENT
            )
            assert chosen.revision == revision
            result = evaluate(
                strategy,
                state,
                Evaluation(
                    event_id=event_id,
                    evaluation_at=cutoff,
                    observations=() if chosen.actual is None else (observation(chosen),),
                ),
            )
            assert result.nodes["out"].effective is truth
            assert not result.refresh_requests and not result.new_intents
            state = result.state
            if cutoff == BEFORE:
                assert result.nodes["signal"].input_refs == ()
                assert not state.watermarks
                first = result.model_dump_json()
            else:
                assert result.nodes["signal"].input_refs == ("fixture-release-v2",)
                assert list(state.watermarks.values()) == [(RELEASE, "fixture-release-v2")]
        assert first is not None
        return first, result.model_dump_json()

    rows = [OTHER, ACTUAL, SCHEDULE]
    assert replay(rows) == replay(list(reversed(rows)))


def test_evaluator_blocks_future_actual_even_if_passed_directly():
    initial = RunState(run_id="phase4-pit-direct")
    future = observation(ACTUAL)
    result = evaluate(
        graph(),
        initial,
        Evaluation(event_id="early", evaluation_at=BEFORE, observations=(future,)),
    )
    assert result.nodes["out"].effective is Truth.UNKNOWN
    assert result.nodes["signal"].input_refs == ()
    assert not result.state.watermarks
    assert not result.refresh_requests and not result.new_intents
