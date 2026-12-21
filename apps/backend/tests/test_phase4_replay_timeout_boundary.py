"""Exact virtual Timeout boundaries through the existing offline scalar replay."""

import json
from datetime import UTC, datetime, timedelta, timezone

import pytest

from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.workflow_core import Graph, Truth
from autoaxe.domain.workflow_replay import (
    WorkflowReplayFrame,
    build_workflow_replay_checkpoint,
    replay_workflow_conditions,
    resume_workflow_replay_conditions,
)

AT = datetime(2026, 11, 27, 15, tzinfo=UTC)
SECOND = timedelta(seconds=1)
US = timedelta(microseconds=1)
LOCAL = timezone(timedelta(hours=5, minutes=45))
DEADLINE = AT + 3 * SECOND
HIGH_RELEASE = AT + SECOND
LATER_LOW = AT + 4 * SECOND
LATER_HIGH = AT + 5 * SECOND
CUTS = (
    AT,
    HIGH_RELEASE,
    AT + 2 * SECOND,
    DEADLINE - US,
    DEADLINE,
    DEADLINE + US,
    LATER_LOW,
    LATER_HIGH,
    AT + 6 * SECOND,
)
SCOPE = {
    "series_id": "fixture-scalar",
    "source_id": "fixture-designated",
    "event_key": "timeout-event",
}
U, F, T = Truth.UNKNOWN, Truth.FALSE, Truth.TRUE


def _graph() -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": "phase4-timeout",
            "workflow_version": 1,
            "name": "Offline Timeout fixture",
            "reset_policy": {"calendar_version": "fixture-1"},
            "nodes": [
                {
                    "node_id": "signal",
                    "node_type": "indicator",
                    "config": {"series_id": SCOPE["series_id"], "unit": "index", "threshold": "10"},
                },
                {"node_id": "timeout", "node_type": "timeout", "config": {"seconds": 3}},
                {"node_id": "out", "node_type": "condition_result", "config": {}},
            ],
            "edges": [
                {
                    "edge_id": f"{source}-{target}",
                    "source_node_id": source,
                    "source_port": "result",
                    "target_node_id": target,
                    "target_port": "condition",
                }
                for source, target in (("signal", "timeout"), ("timeout", "out"))
            ],
        }
    )


def _revision(revision: int, value: str, release: datetime, known: datetime) -> EventRevision:
    return EventRevision(
        event_key=SCOPE["event_key"],
        source_id=SCOPE["source_id"],
        scheduled_at=AT,
        released_at=release,
        first_seen_at=known,
        available_at=known,
        actual=value,
        forecast=None,
        previous=None,
        unit="index",
        revision=revision,
        source_url="https://fixture.invalid/unused",
    )


def _tape(initial_low: bool, known_before_deadline: bool) -> tuple[EventRevision, ...]:
    initial = (_revision(2, "9", AT, AT),) if initial_low else ()
    high_known = DEADLINE - US if known_before_deadline else DEADLINE
    return (
        *initial,
        _revision(3, "11", HIGH_RELEASE, high_known),
        _revision(4, "8", LATER_LOW, LATER_LOW),
        _revision(5, "12", LATER_HIGH, LATER_HIGH),
    )


def _ref(revision: int) -> str:
    return f"{SCOPE['event_key']}-v{revision}"


def _play(
    graph: Graph, rows: tuple[EventRevision, ...], cuts: tuple[datetime, ...] = CUTS
) -> tuple[WorkflowReplayFrame, ...]:
    return replay_workflow_conditions(graph, rows=rows, cutoffs=cuts, **SCOPE)


def _assert_inert(frames: tuple[WorkflowReplayFrame, ...]) -> None:
    for frame in frames:
        outcome, state = frame.result, frame.result.state
        assert outcome.refresh_requests == outcome.new_intents == ()
        assert not (state.pending or state.emitted or state.refresh_attempted)
        assert not (state.children or state.action_activations or state.stopped)
        assert state.stop_reason is None


@pytest.mark.parametrize("initial_low", [False, True], ids=["initial-unknown", "initial-false"])
@pytest.mark.parametrize(
    "before_deadline", [False, True], ids=["known-exactly-at-deadline", "known-one-us-before"]
)
def test_timeout_starts_on_first_active_cut_and_exact_deadline_beats_raw_true(
    initial_low: bool, before_deadline: bool
):
    frames = _play(_graph(), _tape(initial_low, before_deadline))
    assert tuple(frame.cutoff for frame in frames) == CUTS
    assert tuple(frame.result.state.evaluation_seq for frame in frames) == tuple(
        range(1, len(CUTS) + 1)
    )
    initial_truth = F if initial_low else U
    first_high_or_initial = T if before_deadline else initial_truth
    expected_raw = (initial_truth,) * 3 + (first_high_or_initial, T, T, F, T, T)
    expected_output = expected_raw[:4] + (U,) * 5
    initial_ref = _ref(2) if initial_low else None
    expected_refs = (initial_ref,) * 3 + (
        _ref(3) if before_deadline else initial_ref,
        _ref(3),
        _ref(3),
        _ref(4),
        _ref(5),
        _ref(5),
    )

    for frame, raw, effective, ref in zip(
        frames, expected_raw, expected_output, expected_refs, strict=True
    ):
        nodes, state = frame.result.nodes, frame.result.state
        assert frame.cutoff.tzinfo is UTC
        assert frame.observation_id == ref
        assert nodes["signal"].input_refs == nodes["timeout"].input_refs == ((ref,) if ref else ())
        assert nodes["signal"].effective == nodes["timeout"].raw == raw
        assert nodes["timeout"].effective == nodes["out"].effective == effective
        memory = state.memory["timeout"]
        assert memory.since == AT and memory.last_raw == raw
    # The start tick is active even without an admitted observation. Subsequent
    # virtual-cutoff equality suppresses the target, not the admitted indicator.
    first, exact = frames[0].result, frames[4].result
    assert first.nodes["timeout"].reason == "timeout"
    assert tuple(first.state.watermarks.values()) == (((AT, _ref(2)),) if initial_low else ())
    assert exact.nodes["timeout"].raw == T and exact.nodes["timeout"].effective == U
    assert tuple(exact.state.watermarks.values()) == ((HIGH_RELEASE, _ref(3)),)
    assert frames[5].result.nodes["signal"].reason == "same_observation"
    assert frames[6].result.nodes["timeout"].raw == F
    assert frames[7].result.nodes["timeout"].raw == T
    assert frames[8].result.nodes["signal"].reason == "same_observation"
    _assert_inert(frames)


@pytest.mark.parametrize("initial_low", [False, True], ids=["initial-unknown", "initial-false"])
@pytest.mark.parametrize(
    "before_deadline", [False, True], ids=["known-exactly-at-deadline", "known-one-us-before"]
)
@pytest.mark.parametrize(
    "split",
    (1, 3, 4, 5, 7, 8),
    ids=(
        "first-active-cut",
        "before-availability",
        "one-us-before",
        "exact-deadline",
        "post-expiry-low",
        "post-expiry-new-high",
    ),
)
def test_checked_prefix_resume_preserves_timeout_evidence_and_state(
    initial_low: bool, before_deadline: bool, split: int
):
    graph = _graph()
    rows = _tape(initial_low, before_deadline)
    continuous = _play(graph, rows)
    prefix = CUTS[:split]
    receipt = build_workflow_replay_checkpoint(
        graph, rows=rows[::-1], cutoffs=tuple(cut.astimezone(LOCAL) for cut in prefix), **SCOPE
    )
    assert receipt.cutoffs == prefix
    if split == 4:
        # One microsecond before the deadline, only one of the two high
        # variants is permitted in the reproducible prefix evidence.
        visible = json.loads(receipt.canonical_json)["eligible_evidence"]
        expected = ([2] if initial_low else []) + ([3] if before_deadline else [])
        assert [row["revision"] for row in visible] == expected
    suffix = resume_workflow_replay_conditions(
        graph,
        receipt,
        trusted_sha256=receipt.sha256,
        rows=rows[::-1],
        cutoffs=tuple(cut.astimezone(LOCAL) for cut in CUTS[split:]),
        **SCOPE,
    )
    assert suffix == continuous[split:]
    assert _play(graph, rows, prefix) + suffix == continuous
    assert all(frame.cutoff.tzinfo is UTC for frame in suffix)
    _assert_inert(suffix)
