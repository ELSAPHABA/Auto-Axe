"""Logical Fork fan-out and independent waits before ANY and ALL fixture joins."""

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
S = timedelta(seconds=1)
US = timedelta(microseconds=1)
LOCAL = timezone(timedelta(hours=5, minutes=45))
LOW = AT + 4 * S
SECOND_RELEASE = AT + 6 * S
SECOND_KNOWN = AT + 7 * S + timedelta(milliseconds=200)
CUTS = (
    AT - US,
    AT,
    AT + S - US,
    AT + S,
    AT + 3 * S - US,
    AT + 3 * S,
    LOW,
    SECOND_RELEASE,
    SECOND_KNOWN - US,
    SECOND_KNOWN,
    SECOND_KNOWN + S - US,
    SECOND_KNOWN + S,
    SECOND_KNOWN + 3 * S - US,
    SECOND_KNOWN + 3 * S,
)
SCOPE = {
    "series_id": "fixture-scalar",
    "source_id": "fixture-designated",
    "event_key": "fork-join-event",
}
U, F, T = Truth.UNKNOWN, Truth.FALSE, Truth.TRUE


def _node(node_id: str, kind: str, **config: object) -> dict[str, object]:
    return {"node_id": node_id, "node_type": kind, "config": config}


def _edge(source: str, target: str) -> dict[str, str]:
    return {
        "edge_id": f"{source}-{target}",
        "source_node_id": source,
        "source_port": "result",
        "target_node_id": target,
        "target_port": "condition",
    }


def _graph() -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": "phase4-fork-join",
            "workflow_version": 1,
            "name": "Offline Fork, two Waits, ANY and ALL",
            "reset_policy": {"calendar_version": "fixture-1"},
            "nodes": [
                _node(
                    "signal",
                    "indicator",
                    series_id=SCOPE["series_id"],
                    unit="index",
                    operator="GTE",
                    threshold="10",
                ),
                _node("fork", "fork"),
                _node("wait-fast", "wait", seconds=1),
                _node("wait-slow", "wait", seconds=3),
                _node("join-any", "join", policy="ANY"),
                _node("join-all", "join", policy="ALL"),
                _node("out-any", "condition_result"),
                _node("out-all", "condition_result"),
            ],
            "edges": [
                _edge("signal", "fork"),
                _edge("fork", "wait-fast"),
                _edge("fork", "wait-slow"),
                *(
                    _edge(wait, join)
                    for wait in ("wait-fast", "wait-slow")
                    for join in ("join-any", "join-all")
                ),
                _edge("join-any", "out-any"),
                _edge("join-all", "out-all"),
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


TAPE = (
    _revision(2, "12", AT, AT),
    _revision(3, "8", LOW, LOW),
    _revision(4, "13", SECOND_RELEASE, SECOND_KNOWN),
)


def _ref(revision: int) -> str:
    return f"{SCOPE['event_key']}-v{revision}"


def _play(
    graph: Graph, rows: tuple[EventRevision, ...] = TAPE, cuts: tuple[datetime, ...] = CUTS
) -> tuple[WorkflowReplayFrame, ...]:
    return replay_workflow_conditions(graph, rows=rows, cutoffs=cuts, **SCOPE)


def _assert_inert(frames: tuple[WorkflowReplayFrame, ...]) -> None:
    for frame in frames:
        result, state = frame.result, frame.result.state
        assert result.refresh_requests == result.new_intents == ()
        assert not (state.pending or state.emitted or state.refresh_attempted)
        assert not (state.children or state.action_activations or state.stopped)
        assert state.stop_reason is None


def _assert_frame(
    frame: WorkflowReplayFrame,
    revision: int | None,
    raw: Truth,
    active_since: datetime | None,
    fast: Truth,
    slow: Truth,
) -> None:
    # Both Wait lanes are selected structurally even for UNKNOWN/FALSE; they
    # are not skipped. Their durations differ despite a shared fixture ref.
    offered = None if revision is None else _ref(revision)
    refs = (offered,) if offered else ()
    assert frame.observation_id == offered
    assert frame.cutoff.tzinfo is UTC
    nodes, memory = frame.result.nodes, frame.result.state.memory
    for name in ("signal", "fork"):
        assert nodes[name].raw == nodes[name].effective == raw
        assert nodes[name].input_refs == refs
    for name, expected in (("wait-fast", fast), ("wait-slow", slow)):
        assert nodes[name].raw == raw and nodes[name].effective == expected
        assert nodes[name].input_refs == refs
        assert memory[name].since == active_since and memory[name].last_raw == raw
    # In this ordered-duration fixture fast dominates ANY and slow dominates
    # ALL over the two selected paths. The common input ref is deduplicated.
    for name, expected in (
        ("join-any", fast),
        ("out-any", fast),
        ("join-all", slow),
        ("out-all", slow),
    ):
        assert nodes[name].raw == nodes[name].effective == expected
        assert nodes[name].input_refs == refs


def test_fork_feeds_distinct_wait_ages_and_any_differs_from_all_until_slow_finishes():
    graph = _graph()
    frames = _play(graph)
    assert tuple(frame.cutoff for frame in frames) == CUTS
    assert tuple(frame.result.state.evaluation_seq for frame in frames) == tuple(
        range(1, len(CUTS) + 1)
    )
    # Hand-worked oracle: revision, Fork input truth, original Wait cut,
    # fast result, slow result. No operational concurrency is being tested.
    expected = (
        (None, U, None, U, U),
        (2, T, AT, F, F),
        (2, T, AT, F, F),
        (2, T, AT, T, F),
        (2, T, AT, T, F),
        (2, T, AT, T, T),
        (3, F, None, F, F),
        (3, F, None, F, F),
        (3, F, None, F, F),
        (4, T, SECOND_KNOWN, F, F),
        (4, T, SECOND_KNOWN, F, F),
        (4, T, SECOND_KNOWN, T, F),
        (4, T, SECOND_KNOWN, T, F),
        (4, T, SECOND_KNOWN, T, T),
    )
    for frame, row in zip(frames, expected, strict=True):
        _assert_frame(frame, *row)
    for i in (6, 7, 8):
        assert tuple(frames[i].result.state.watermarks.values()) == ((LOW, _ref(3)),)
    assert tuple(frames[9].result.state.watermarks.values()) == ((SECOND_RELEASE, _ref(4)),)
    assert frames[9].result.state.memory["wait-fast"].since == SECOND_KNOWN
    assert frames[9].result.state.memory["wait-slow"].since == SECOND_KNOWN
    # A later TRUE observation starts timers only at the available cut, not
    # at release and not at the first activation interval's origin.
    assert SECOND_KNOWN > SECOND_RELEASE + S
    assert frames[9].result.nodes["out-any"].effective == F
    _assert_inert(frames)


def test_delayed_high_cannot_prefill_either_wait_or_the_prefix_receipt():
    graph = _graph()
    prefix = CUTS[:9]
    absent = TAPE[:2]
    lower_late = (*TAPE[:2], replace(TAPE[2], actual="9"))
    prefix_frames = _play(graph, TAPE, prefix)
    assert _play(graph, absent, prefix) == _play(graph, lower_late, prefix) == prefix_frames
    receipt = build_workflow_replay_checkpoint(graph, rows=TAPE, cutoffs=prefix, **SCOPE)
    assert all(
        build_workflow_replay_checkpoint(graph, rows=rows, cutoffs=prefix, **SCOPE) == receipt
        for rows in (absent, lower_late)
    )
    body = json.loads(receipt.canonical_json)
    assert [entry["revision"] for entry in body["eligible_evidence"]] == [2, 3]
    assert body["offered_refs"][-1] == _ref(3)
    for name in ("wait-fast", "wait-slow"):
        assert body["state"]["memory"][name]["since"] is None
    after_known = _play(graph, lower_late, CUTS[:10])[-1]
    _assert_frame(after_known, 4, F, None, F, F)
    _assert_frame(_play(graph)[9], 4, T, SECOND_KNOWN, F, F)
    _assert_inert((*prefix_frames, after_known))


@pytest.mark.parametrize(
    "split",
    (1, 2, 3, 4, 6, 7, 9, 11, 13),
    ids=(
        "initial-unknown",
        "first-activation",
        "first-fast-minus-us",
        "first-fast-exact",
        "first-slow-exact",
        "confirmed-low-reset",
        "before-delayed-known",
        "second-fast-minus-us",
        "second-slow-minus-us",
    ),
)
def test_checkpoint_resume_keeps_both_wait_origins_and_join_outputs(split: int):
    graph = _graph()
    continuous = _play(graph)
    prefix = CUTS[:split]
    receipt = build_workflow_replay_checkpoint(
        graph, rows=TAPE[::-1], cutoffs=tuple(cut.astimezone(LOCAL) for cut in prefix), **SCOPE
    )
    assert receipt.cutoffs == prefix
    suffix = resume_workflow_replay_conditions(
        graph,
        receipt,
        trusted_sha256=receipt.sha256,
        rows=TAPE[::-1],
        cutoffs=tuple(cut.astimezone(LOCAL) for cut in CUTS[split:]),
        **SCOPE,
    )
    assert suffix == continuous[split:]
    assert _play(graph, TAPE, prefix) + suffix == continuous
    assert all(frame.cutoff.tzinfo is UTC for frame in suffix)
    _assert_inert(suffix)
