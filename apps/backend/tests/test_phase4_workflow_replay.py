"""Fixture-only workflow replay over explicit virtual clock cuts."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import ROUND_DOWN, localcontext

import pytest
from test_phase4_pit_fixture import ACTUAL, EVENT, RELEASE, SCHEDULE, SERIES, SOURCE, graph

from autoaxe.domain import workflow_replay
from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.workflow_core import Graph, Truth
from autoaxe.domain.workflow_replay import WorkflowReplayFrame

TICK = timedelta(microseconds=1)
SECOND = timedelta(seconds=1)
LOCAL = timezone(timedelta(hours=9))
REF2 = "fixture-release-v2"
REF3 = "fixture-release-v3"


def _replay(
    rows: tuple[EventRevision, ...],
    cutoffs: tuple[datetime, ...],
    strategy: Graph | None = None,
) -> tuple[WorkflowReplayFrame, ...]:
    return workflow_replay.replay_workflow_conditions(
        strategy if strategy is not None else graph(),
        series_id=SERIES,
        source_id=SOURCE,
        event_key=EVENT,
        rows=rows,
        cutoffs=cutoffs,
    )


def _trace(frames: tuple[WorkflowReplayFrame, ...]) -> tuple[tuple[datetime, str | None, str], ...]:
    return tuple(
        (frame.cutoff, frame.observation_id, frame.result.model_dump_json()) for frame in frames
    )


def _assert_inert(frames: tuple[WorkflowReplayFrame, ...]) -> None:
    for frame in frames:
        result = frame.result
        assert not result.refresh_requests and not result.new_intents
        assert not result.state.pending and not result.state.emitted
        assert not result.state.action_activations


def test_exact_release_ttl_and_deterministic_pinned_projection():
    before = RELEASE - TICK
    fresh_until = RELEASE + 60 * SECOND
    cutoffs = (before, RELEASE, fresh_until, fresh_until + TICK)
    wrong_source = replace(
        ACTUAL, source_id="fixture-other", revision=8, released_at=before, available_at=before
    )
    wrong_event = replace(wrong_source, source_id=SOURCE, event_key="fixture-other-event")
    post_cut = replace(
        ACTUAL,
        revision=3,
        actual="2",
        released_at=RELEASE + SECOND,
        available_at=fresh_until + SECOND,
    )
    rows = (wrong_event, post_cut, ACTUAL, wrong_source, SCHEDULE)
    frames = _replay(rows, cutoffs)

    assert tuple(frame.cutoff for frame in frames) == cutoffs
    assert all(frame.cutoff.tzinfo is UTC for frame in frames)
    assert tuple(frame.result.state.evaluation_seq for frame in frames) == (1, 2, 3, 4)
    assert tuple(frame.observation_id for frame in frames) == (None, REF2, REF2, REF2)
    assert tuple(frame.result.nodes["out"].effective for frame in frames) == (
        Truth.UNKNOWN,
        Truth.TRUE,
        Truth.TRUE,
        Truth.UNKNOWN,
    )
    assert tuple(frame.result.nodes["signal"].input_refs for frame in frames) == (
        (),
        (REF2,),
        (REF2,),
        (),
    )
    assert not frames[0].result.state.watermarks
    assert tuple(frames[1].result.state.watermarks.values()) == ((RELEASE, REF2),)
    _assert_inert(frames)

    equivalent = tuple(cutoff.astimezone(LOCAL) for cutoff in cutoffs)
    repeated = _replay(rows[::-1], equivalent)
    assert all(frame.cutoff.tzinfo is UTC for frame in repeated)
    assert _trace(frames) == _trace(repeated)
    assert _trace(frames) == _trace(_replay((ACTUAL, SCHEDULE), cutoffs))


def test_delayed_high_only_crosses_after_observed_with_state_carrying_between_frames():
    data = graph().model_dump(mode="json")
    data["nodes"][0]["config"]["trigger"] = "cross_up"
    strategy = Graph.model_validate(data)
    low = replace(ACTUAL, actual="8")
    high_event = RELEASE + 10 * SECOND
    high_known = RELEASE + 20 * SECOND
    high = replace(
        ACTUAL,
        revision=3,
        released_at=high_event,
        first_seen_at=high_known,
        available_at=high_known,
    )
    cutoffs = (RELEASE, high_event, high_known - TICK, high_known, high_known + TICK)
    frames = _replay((high, SCHEDULE, low), cutoffs, strategy)

    assert tuple(frame.observation_id for frame in frames) == (REF2, REF2, REF2, REF3, REF3)
    assert tuple(frame.result.nodes["out"].effective for frame in frames) == (
        Truth.UNKNOWN,
        Truth.UNKNOWN,
        Truth.UNKNOWN,
        Truth.TRUE,
        Truth.FALSE,
    )
    assert tuple(frames[2].result.state.watermarks.values()) == ((RELEASE, REF2),)
    assert tuple(frames[3].result.state.watermarks.values()) == ((high_event, REF3),)
    assert frames[2].result.nodes["signal"].input_refs == (REF2,)
    assert frames[3].result.nodes["signal"].input_refs == (REF3,)
    assert _trace(frames[:3]) == _trace(_replay((SCHEDULE, low), cutoffs[:3], strategy))
    _assert_inert(frames)


def test_release_clock_also_gates_an_actual_marked_available_early():
    early_available = replace(ACTUAL, available_at=RELEASE - SECOND)
    before, exact = _replay((early_available, SCHEDULE), (RELEASE - TICK, RELEASE))

    assert before.observation_id is None
    assert before.result.nodes["out"].effective is Truth.UNKNOWN
    assert not before.result.state.watermarks
    assert exact.observation_id == REF2
    assert exact.result.nodes["signal"].input_refs == (REF2,)
    assert exact.result.nodes["out"].effective is Truth.TRUE


def test_late_arrival_does_not_restart_freshness_from_arrival_time():
    arrival = RELEASE + 60 * SECOND + TICK
    late = replace(ACTUAL, first_seen_at=arrival, available_at=arrival)
    before, exact = _replay((late, SCHEDULE), (arrival - TICK, arrival))

    assert before.observation_id is None
    assert exact.observation_id == REF2
    assert exact.result.nodes["signal"].input_refs == ()
    assert exact.result.nodes["out"].effective is Truth.UNKNOWN
    _assert_inert((before, exact))


def test_same_event_time_correction_respects_existing_core_watermark():
    correction_at = RELEASE + SECOND
    correction = replace(ACTUAL, revision=3, actual="2", available_at=correction_at)
    first, corrected = _replay((correction, ACTUAL), (RELEASE, correction_at))

    assert first.result.nodes["out"].effective is Truth.TRUE
    # A selected revision is only an offered ref. Core may reject it before use.
    assert corrected.observation_id == REF3
    assert corrected.result.nodes["signal"].input_refs == ()
    assert corrected.result.nodes["out"].effective is Truth.UNKNOWN
    assert corrected.result.state.watermarks == first.result.state.watermarks
    _assert_inert((first, corrected))


def test_exact_early_close_keeps_core_session_gate_for_fresh_input():
    close = datetime(2026, 11, 27, 18, tzinfo=UTC)
    release = close - TICK
    timely = replace(ACTUAL, released_at=release, available_at=release)
    before, exact = _replay((timely,), (release, close))

    assert before.result.nodes["out"].effective is Truth.TRUE
    assert exact.observation_id == REF2
    assert exact.result.nodes["out"].effective is Truth.UNEVALUATED
    assert exact.result.nodes["out"].reason == "outside_regular_session"
    assert exact.result.nodes["signal"].input_refs == ()
    _assert_inert((before, exact))


def test_replay_arithmetic_is_deterministic_across_ambient_precision():
    data = graph().model_dump(mode="json")
    data["nodes"][0]["config"].update(trigger="change_pct", threshold="0.1")
    strategy = Graph.model_validate(data)
    later = RELEASE + SECOND
    low = replace(ACTUAL, actual="100")
    high = replace(ACTUAL, revision=3, released_at=later, available_at=later, actual="100.123456")
    cutoffs = (RELEASE, later)
    frames = _replay((low, high), cutoffs, strategy)
    assert tuple(frame.result.nodes["out"].effective for frame in frames) == (
        Truth.FALSE,
        Truth.TRUE,
    )
    with localcontext() as ambient:
        ambient.prec = 2
        ambient.rounding = ROUND_DOWN
        repeat = _replay((high, low), cutoffs, strategy)
    assert _trace(frames) == _trace(repeat)


def _unexpected_evaluate(*args: object, **kwargs: object) -> None:
    pytest.fail("invalid replay reached the shared evaluator")


def test_conflicting_revision_after_either_clock_cannot_poison_valid_prefix(
    monkeypatch: pytest.MonkeyPatch,
):
    shortly = RELEASE + SECOND
    disputed = RELEASE + 5 * SECOND
    late_available = replace(
        ACTUAL, revision=3, released_at=shortly, available_at=disputed, actual="8"
    )
    late_release = replace(late_available, released_at=disputed, available_at=shortly, actual="2")
    rows = (late_available, ACTUAL, late_release, SCHEDULE)
    prefix = (RELEASE, disputed - TICK)

    assert _trace(_replay(rows, prefix)) == _trace(_replay((SCHEDULE, ACTUAL), prefix))
    monkeypatch.setattr(workflow_replay, "evaluate", _unexpected_evaluate)
    with pytest.raises(ValueError, match="duplicate pinned replay revision"):
        _replay(rows, (*prefix, disputed))


@pytest.fixture
def forbid_evaluate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workflow_replay, "evaluate", _unexpected_evaluate)


@pytest.mark.usefixtures("forbid_evaluate")
@pytest.mark.parametrize(
    ("tail", "message"),
    [
        (RELEASE + SECOND, "strictly increasing"),
        ((RELEASE + SECOND).astimezone(LOCAL), "strictly increasing"),
        (RELEASE + TICK, "strictly increasing"),
        ((RELEASE + 2 * SECOND).replace(tzinfo=None), "timezone-aware"),
    ],
    ids=("duplicate", "same-instant-offset", "retrograde", "naive"),
)
def test_offending_tail_clock_is_rejected_before_any_frame(tail: datetime, message: str):
    with pytest.raises(ValueError, match=message):
        _replay((ACTUAL,), (RELEASE, RELEASE + SECOND, tail))


@pytest.mark.usefixtures("forbid_evaluate")
@pytest.mark.parametrize("duplicate", [ACTUAL, replace(ACTUAL, actual="2")])
def test_same_pinned_revision_preflight_rejects_duplicate(duplicate: EventRevision):
    with pytest.raises(ValueError, match="duplicate pinned replay revision"):
        _replay((ACTUAL, duplicate), (RELEASE,))


@pytest.mark.usefixtures("forbid_evaluate")
@pytest.mark.parametrize(
    ("node_type", "config"),
    [
        (
            "intent",
            {
                "instrument_id": "fixture:ABC:equity",
                "price_series_id": "fixture-price",
                "side": "BUY",
                "quantity": "1",
            },
        ),
        ("stop", {}),
        (
            "workflow_condition",
            {
                "workflow_id": "other-workflow",
                "workflow_version": 1,
                "approval_hash": "0" * 64,
            },
        ),
    ],
)
def test_replay_rejects_nonlocal_or_action_nodes_before_evaluation(node_type: str, config: dict):
    data = graph().model_dump(mode="json")
    data["nodes"].append({"node_id": "extra", "node_type": node_type, "config": config})
    if node_type != "workflow_condition":
        data["edges"].append(
            {
                "edge_id": "signal-extra",
                "source_node_id": "signal",
                "target_node_id": "extra",
                "source_port": "result",
                "target_port": "condition",
            }
        )
    strategy = Graph.model_validate(data)

    with pytest.raises(ValueError, match="condition-only"):
        _replay((ACTUAL,), (RELEASE,), strategy)
