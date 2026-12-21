"""Point-in-time two-hit Latch -> Wait composition in the existing fixture replay."""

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
US = timedelta(microseconds=1)
S = timedelta(seconds=1)
LOCAL = timezone(timedelta(hours=9))
SCOPE = {
    "series_id": "fixture-scalar",
    "source_id": "fixture-designated",
    "event_key": "latch-event",
}
FIRST_HIT = AT + S
REPEAT_HIGH = AT + 2 * S
REARM = AT + 3 * S
SECOND_RELEASE = AT + 4 * S
SECOND_KNOWN = AT + 5 * S
WAIT_DONE = SECOND_KNOWN + 2 * S
RAW_FALSE_WHILE_HELD = AT + 8 * S
EXPIRY = SECOND_KNOWN + 6 * S
CUTS = (
    AT - US,
    AT,
    FIRST_HIT,
    REPEAT_HIGH,
    REARM,
    SECOND_RELEASE,
    SECOND_KNOWN - US,
    SECOND_KNOWN,
    WAIT_DONE - US,
    WAIT_DONE,
    RAW_FALSE_WHILE_HELD,
    EXPIRY - US,
    EXPIRY,
)
U, F, T = Truth.UNKNOWN, Truth.FALSE, Truth.TRUE


def _revision(revision: int, value: str, released: datetime, known: datetime) -> EventRevision:
    return EventRevision(
        event_key=SCOPE["event_key"],
        source_id=SCOPE["source_id"],
        scheduled_at=AT,
        released_at=released,
        first_seen_at=known,
        available_at=known,
        actual=value,
        forecast=None,
        previous=None,
        unit="index",
        revision=revision,
        source_url="https://fixture.invalid/unused",
    )


TAPE = (
    _revision(2, "9", AT, AT),
    _revision(3, "11", FIRST_HIT, FIRST_HIT),
    _revision(4, "8", REARM, REARM),
    _revision(5, "13", SECOND_RELEASE, SECOND_KNOWN),
    _revision(6, "9", RAW_FALSE_WHILE_HELD, RAW_FALSE_WHILE_HELD),
)


def _ref(revision: int) -> str:
    return f"{SCOPE['event_key']}-v{revision}"


def _graph() -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": "phase4-latch-wait",
            "workflow_version": 1,
            "name": "Offline Latch and Wait",
            "reset_policy": {"calendar_version": "fixture-1"},
            "nodes": [
                {
                    "node_id": "signal",
                    "node_type": "indicator",
                    "config": {
                        "series_id": SCOPE["series_id"],
                        "unit": "index",
                        "operator": "GTE",
                        "threshold": "10",
                    },
                },
                {
                    "node_id": "latch",
                    "node_type": "latch",
                    "config": {"hits": 2, "expires_seconds": 6},
                },
                {"node_id": "wait", "node_type": "wait", "config": {"seconds": 2}},
                {"node_id": "out", "node_type": "condition_result", "config": {}},
            ],
            "edges": [
                {
                    "edge_id": f"{src}-{dst}",
                    "source_node_id": src,
                    "target_node_id": dst,
                    "source_port": "result",
                    "target_port": "condition",
                }
                for src, dst in (("signal", "latch"), ("latch", "wait"), ("wait", "out"))
            ],
        }
    )


def _play(
    rows: tuple[EventRevision, ...] = TAPE, cuts: tuple[datetime, ...] = CUTS
) -> tuple[WorkflowReplayFrame, ...]:
    return replay_workflow_conditions(_graph(), rows=rows, cutoffs=cuts, **SCOPE)


def _assert_no_effects(frames: tuple[WorkflowReplayFrame, ...]) -> None:
    for frame in frames:
        result, state = frame.result, frame.result.state
        assert result.new_intents == result.refresh_requests == ()
        assert not (state.pending or state.emitted or state.refresh_attempted)
        assert not (state.children or state.action_activations or state.stopped)
        assert state.stop_reason is None


def test_two_distinct_known_hits_wait_and_expiry_have_exact_fixture_boundary_trace():
    frames = _play()
    assert tuple(frame.cutoff for frame in frames) == CUTS
    assert tuple(frame.result.state.evaluation_seq for frame in frames) == tuple(
        range(1, len(CUTS) + 1)
    )
    # Independent hand-worked expectations, not evaluator calls or checkpoint outputs.
    expected_revisions = (None, 2, 3, 3, 4, 4, 4, 5, 5, 5, 6, 6, 6)
    expected_hits = (0, 0, 1, 1, 1, 1, 1, 2, 2, 2, 2, 2, 0)
    expected_signal = (U, F, T, T, F, F, F, T, T, T, F, F, F)
    expected_latch = (U, F, F, F, F, F, F, T, T, T, T, T, F)
    expected_out = (U, F, F, F, F, F, F, F, F, T, T, T, F)
    for i, frame in enumerate(frames):
        refs = () if expected_revisions[i] is None else (_ref(expected_revisions[i]),)
        assert frame.observation_id == (refs[0] if refs else None)
        nodes = frame.result.nodes
        assert nodes["signal"].input_refs == refs
        assert nodes["signal"].effective == nodes["latch"].raw == expected_signal[i]
        assert nodes["latch"].hits == expected_hits[i]
        assert nodes["latch"].effective == nodes["wait"].raw == expected_latch[i]
        assert nodes["wait"].effective == nodes["out"].effective == expected_out[i]

    by_cut = {f.cutoff: f.result for f in frames}
    original = by_cut[FIRST_HIT].state.memory["latch"]
    repeated = by_cut[REPEAT_HIGH].state.memory["latch"]
    rearmed = by_cut[REARM].state.memory["latch"]
    assert by_cut[REPEAT_HIGH].nodes["signal"].reason == "same_observation"
    assert original.hits == repeated.hits == rearmed.hits == 1
    assert original.last_ref == repeated.last_ref == rearmed.last_ref
    assert not original.armed and not repeated.armed and rearmed.armed
    assert original.expires is repeated.expires is rearmed.expires is None

    for cut in (SECOND_RELEASE, SECOND_KNOWN - US):
        state = by_cut[cut].state
        assert tuple(state.watermarks.values()) == ((REARM, _ref(4)),)
        assert state.memory["latch"].armed
        assert state.memory["wait"].since is None
    at_second = by_cut[SECOND_KNOWN].state
    assert tuple(at_second.watermarks.values()) == ((SECOND_RELEASE, _ref(5)),)
    assert at_second.memory["latch"].last_ref != original.last_ref
    assert at_second.memory["latch"].expires == EXPIRY
    assert not at_second.memory["latch"].armed
    assert at_second.memory["wait"].since == SECOND_KNOWN

    assert by_cut[WAIT_DONE - US].nodes["out"].effective == F
    assert by_cut[WAIT_DONE].nodes["out"].effective == T
    for cut in (RAW_FALSE_WHILE_HELD, EXPIRY - US):
        held = by_cut[cut]
        assert held.nodes["latch"].raw == F and held.nodes["latch"].effective == T
        assert held.state.memory["latch"].expires == EXPIRY
        assert held.state.memory["wait"].since == SECOND_KNOWN
        assert held.nodes["out"].effective == T
    expired = by_cut[EXPIRY]
    assert expired.state.memory["latch"].hits == 0
    assert expired.state.memory["latch"].expires is expired.state.memory["wait"].since is None
    assert expired.nodes["out"].effective == F
    _assert_no_effects(frames)


def test_delayed_second_actual_never_affects_prefix_or_receipt_before_its_availability():
    prefix_cuts = CUTS[:7]
    without_late = (*TAPE[:3], TAPE[-1])
    lower_late = (*TAPE[:3], replace(TAPE[3], actual="5"), TAPE[-1])
    expected_prefix = _play(TAPE, prefix_cuts)
    assert _play(without_late, prefix_cuts) == _play(lower_late, prefix_cuts) == expected_prefix

    def receipt(rows):
        return build_workflow_replay_checkpoint(_graph(), rows=rows, cutoffs=prefix_cuts, **SCOPE)

    expected_receipt = receipt(TAPE)
    assert expected_receipt == receipt(without_late) == receipt(lower_late)
    body = json.loads(expected_receipt.canonical_json)
    assert [row["revision"] for row in body["eligible_evidence"]] == [2, 3, 4]
    assert body["offered_refs"][-1] == _ref(4)
    # Positive counter-control: once admissible, a lower revision value is a
    # real false observation and still cannot complete the two-hit Latch.
    alternate = _play(lower_late)
    assert alternate[7].result.nodes["signal"].input_refs == (_ref(5),)
    assert alternate[7].result.nodes["signal"].effective == F
    assert alternate[7].result.nodes["latch"].hits == 1
    assert alternate[9].result.nodes["out"].effective == F
    assert _play()[9].result.nodes["out"].effective == T
    _assert_no_effects(alternate)


@pytest.mark.parametrize(
    "split",
    (2, 3, 4, 7, 8, 9, 11, 12),
    ids=(
        "before-first-hit",
        "first-hit",
        "same-first-ref",
        "before-second-known",
        "second-hit",
        "one-us-before-wait",
        "raw-false-held",
        "one-us-before-expiry",
    ),
)
def test_verified_prefix_resume_reproduces_continuous_virtual_clock_state(split: int):
    graph = _graph()
    continuous = _play()
    prefix_cuts = CUTS[:split]
    receipt = build_workflow_replay_checkpoint(
        graph,
        rows=TAPE[::-1],
        cutoffs=tuple(cut.astimezone(LOCAL) for cut in prefix_cuts),
        **SCOPE,
    )
    assert receipt.cutoffs == prefix_cuts
    # Reverse raw input order and vary timezone notation across both prefixes
    # and suffixes: comparison still includes every node and evaluator state.
    suffix = resume_workflow_replay_conditions(
        graph,
        receipt,
        trusted_sha256=receipt.sha256,
        rows=TAPE[::-1],
        cutoffs=tuple(cut.astimezone(LOCAL) for cut in CUTS[split:]),
        **SCOPE,
    )
    assert suffix == continuous[split:]
    assert _play(TAPE, prefix_cuts) + suffix == continuous
    assert all(frame.cutoff.tzinfo is UTC for frame in suffix)
    _assert_no_effects(suffix)
