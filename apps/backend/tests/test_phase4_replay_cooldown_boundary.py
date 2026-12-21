"""Exact three-second Cooldown boundaries in offline scalar Workflow replay."""

import json
from dataclasses import replace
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
LOCAL = timezone(timedelta(hours=9))
REARM = AT + SECOND
RISING_RELEASE = AT + 2 * SECOND
EXPIRY = AT + 3 * SECOND
LATER_LOW = AT + 5 * SECOND
LATER_HIGH = AT + 7 * SECOND
CUTS = (
    AT,
    REARM,
    RISING_RELEASE,
    EXPIRY - US,
    EXPIRY,
    EXPIRY + US,
    EXPIRY + 2 * US,
    AT + 4 * SECOND,
    LATER_LOW,
    AT + 6 * SECOND,
    LATER_HIGH,
    LATER_HIGH + US,
)
SCOPE = {
    "series_id": "fixture-scalar",
    "source_id": "fixture-designated",
    "event_key": "cooldown-event",
}
F, T, U = Truth.FALSE, Truth.TRUE, Truth.UNKNOWN

# First accepted high cut for revision 4, and whether that rising observation
# produces a one-cut TRUE result in this continuously active fixture.
BOUNDARIES = (
    pytest.param(EXPIRY - US, 3, False, id="known-one-us-before-expiry"),
    pytest.param(EXPIRY, 4, True, id="known-at-expiry"),
    pytest.param(EXPIRY + US, 5, True, id="known-one-us-after-expiry"),
)


def _graph() -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": "phase4-cooldown",
            "workflow_version": 1,
            "name": "Offline Cooldown fixture",
            "reset_policy": {"calendar_version": "fixture-1"},
            "nodes": [
                {
                    "node_id": "signal",
                    "node_type": "indicator",
                    "config": {"series_id": SCOPE["series_id"], "unit": "index", "threshold": "10"},
                },
                {"node_id": "cooldown", "node_type": "cooldown", "config": {"seconds": 3}},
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
                for source, target in (("signal", "cooldown"), ("cooldown", "out"))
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


def _tape(rising_known: datetime) -> tuple[EventRevision, ...]:
    return (
        _revision(2, "11", AT, AT),
        _revision(3, "9", REARM, REARM),
        _revision(4, "12", RISING_RELEASE, rising_known),
        _revision(5, "8", LATER_LOW, LATER_LOW),
        _revision(6, "12", LATER_HIGH, LATER_HIGH),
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


@pytest.mark.parametrize(("known", "first_high_index", "fires"), BOUNDARIES)
def test_consumed_high_is_not_retried_but_new_rise_at_or_after_expiry_fires_once(
    known: datetime, first_high_index: int, fires: bool
):
    frames = _play(_graph(), _tape(known))
    assert tuple(frame.cutoff for frame in frames) == CUTS
    assert tuple(frame.result.state.evaluation_seq for frame in frames) == tuple(
        range(1, len(CUTS) + 1)
    )
    # Independent expected observation and firing trace for every virtual cut.
    expected_revisions = (
        (2,) + (3,) * (first_high_index - 1) + (4,) * (8 - first_high_index) + (5, 5, 6, 6)
    )
    expected_firing_cuts = (AT, known, LATER_HIGH) if fires else (AT, LATER_HIGH)
    for frame, rev in zip(frames, expected_revisions, strict=True):
        assert frame.cutoff.tzinfo is UTC
        nodes, state = frame.result.nodes, frame.result.state
        raw = F if rev in (3, 5) else T
        expected = T if frame.cutoff in expected_firing_cuts else F
        assert frame.observation_id == _ref(rev)
        assert nodes["signal"].input_refs == nodes["cooldown"].input_refs == (_ref(rev),)
        assert nodes["signal"].effective == nodes["cooldown"].raw == raw
        assert nodes["cooldown"].effective == nodes["out"].effective == expected
        assert nodes["cooldown"].reason == "cooldown"
        memory = state.memory["cooldown"]
        assert memory.last_raw == raw
        if frame.cutoff >= LATER_HIGH:
            assert memory.since == LATER_HIGH
        elif fires and frame.cutoff >= known:
            assert memory.since == known
        else:
            assert memory.since == AT

    initial_low, release_cut, first_high = frames[1], frames[2], frames[first_high_index]
    assert initial_low.result.state.memory["cooldown"].last_raw == F
    assert tuple(release_cut.result.state.watermarks.values()) == ((REARM, _ref(3)),)
    assert tuple(first_high.result.state.watermarks.values()) == ((RISING_RELEASE, _ref(4)),)
    if not fires:
        expiry = frames[4].result
        assert expiry.nodes["signal"].reason == "same_observation"
        assert expiry.nodes["cooldown"].raw == T and expiry.nodes["out"].effective == F
        assert expiry.state.memory["cooldown"].since == AT
    assert frames[first_high_index + 1].result.nodes["signal"].reason == "same_observation"
    assert frames[first_high_index + 1].result.nodes["out"].effective == F
    assert frames[8].result.state.memory["cooldown"].last_raw == F
    assert frames[10].result.nodes["out"].effective == T
    assert frames[11].result.nodes["signal"].reason == "same_observation"
    assert frames[11].result.nodes["out"].effective == F
    _assert_inert(frames)


def test_same_event_correction_may_be_offered_at_expiry_but_not_admitted_or_fired():
    graph = _graph()
    base = _tape(EXPIRY - US)
    correction = replace(
        base[2], revision=5, actual="15", first_seen_at=EXPIRY, available_at=EXPIRY
    )
    corrected_rows = (*base[:3], correction)
    prefix_cuts, suffix_cuts = CUTS[:4], CUTS[4:7]
    frames = _play(graph, corrected_rows, prefix_cuts + suffix_cuts)
    assert frames[:4] == _play(graph, base, prefix_cuts)
    for frame in frames[4:]:
        nodes, state = frame.result.nodes, frame.result.state
        assert frame.observation_id == _ref(5)
        assert nodes["signal"].input_refs == nodes["cooldown"].input_refs == ()
        assert nodes["signal"].effective == nodes["cooldown"].raw == U
        assert nodes["cooldown"].effective == nodes["out"].effective == U
        assert tuple(state.watermarks.values()) == ((RISING_RELEASE, _ref(4)),)
        assert state.memory["cooldown"].since == AT
    receipt = build_workflow_replay_checkpoint(
        graph, rows=corrected_rows, cutoffs=prefix_cuts, **SCOPE
    )
    resumed = resume_workflow_replay_conditions(
        graph,
        receipt,
        trusted_sha256=receipt.sha256,
        rows=corrected_rows,
        cutoffs=suffix_cuts,
        **SCOPE,
    )
    assert resumed == frames[4:]
    _assert_inert(frames)


@pytest.mark.parametrize("known", [EXPIRY - US, EXPIRY, EXPIRY + US], ids=["before", "at", "after"])
@pytest.mark.parametrize(
    "split",
    (1, 3, 4, 5, 6, 10),
    ids=(
        "first-fire",
        "released-not-known",
        "one-us-before",
        "at-expiry",
        "one-us-after",
        "rearmed",
    ),
)
def test_checkpoint_resume_preserves_cooldown_anchor_raw_state_and_fresh_rise(
    known: datetime, split: int
):
    graph = _graph()
    rows = _tape(known)
    continuous = _play(graph, rows)
    prefix = CUTS[:split]
    receipt = build_workflow_replay_checkpoint(
        graph, rows=rows[::-1], cutoffs=tuple(cut.astimezone(LOCAL) for cut in prefix), **SCOPE
    )
    assert receipt.cutoffs == prefix
    if split in (4, 5, 6):
        visible = json.loads(receipt.canonical_json)["eligible_evidence"]
        assert [row["revision"] for row in visible] == [2, 3] + ([4] if known <= prefix[-1] else [])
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
