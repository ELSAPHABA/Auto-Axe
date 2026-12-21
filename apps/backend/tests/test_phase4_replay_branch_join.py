"""Exclusive Branch arms, selected-only Join(ALL), and Wait restart in fixture replay."""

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
LOCAL = timezone(timedelta(hours=9))
GO_FALSE = AT + S
FALSE_WAIT_DONE = GO_FALSE + 2 * S
RETURN_RELEASE = AT + 4 * S
RETURN_KNOWN = RETURN_RELEASE + timedelta(milliseconds=200)
TRUE_WAIT_DONE = RETURN_KNOWN + 2 * S
RETURN_TTL_EDGE = RETURN_RELEASE + 3 * S
CUTS = (
    AT - US,
    AT,
    AT + US,
    GO_FALSE,
    AT + 2 * S,
    FALSE_WAIT_DONE - US,
    FALSE_WAIT_DONE,
    RETURN_RELEASE,
    RETURN_KNOWN,
    TRUE_WAIT_DONE - US,
    TRUE_WAIT_DONE,
    RETURN_TTL_EDGE,
    RETURN_TTL_EDGE + US,
)
SCOPE = {
    "series_id": "fixture-scalar",
    "source_id": "fixture-designated",
    "event_key": "branch-join-event",
}
U, F, T, SKIP = Truth.UNKNOWN, Truth.FALSE, Truth.TRUE, Truth.SKIPPED


def _node(node_id: str, kind: str, **config: object) -> dict[str, object]:
    return {"node_id": node_id, "node_type": kind, "config": config}


def _edge(source: str, target: str, port: str = "result") -> dict[str, str]:
    return {
        "edge_id": f"{source}-{port}-{target}",
        "source_node_id": source,
        "source_port": port,
        "target_node_id": target,
        "target_port": "condition",
    }


def _graph() -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": "phase4-branch-join",
            "workflow_version": 1,
            "name": "Offline Branch, two Waits, and Join",
            "reset_policy": {"calendar_version": "fixture-1"},
            "nodes": [
                _node(
                    "signal",
                    "indicator",
                    series_id=SCOPE["series_id"],
                    unit="index",
                    threshold="10",
                    freshness_seconds=3,
                ),
                _node("branch", "branch"),
                _node("wait-true", "wait", seconds=2),
                _node("wait-false", "wait", seconds=2),
                _node("join", "join", policy="ALL"),
                _node("main", "condition_result"),
                _node("review", "condition_result"),
            ],
            "edges": [
                _edge("signal", "branch"),
                _edge("branch", "wait-true", "true"),
                _edge("branch", "wait-false", "false"),
                _edge("branch", "review", "unknown"),
                _edge("wait-true", "join"),
                _edge("wait-false", "join"),
                _edge("join", "main"),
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
    _revision(3, "7", GO_FALSE, GO_FALSE),
    _revision(4, "12", RETURN_RELEASE, RETURN_KNOWN),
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
        assert result.new_intents == result.refresh_requests == ()
        assert not (state.pending or state.emitted or state.refresh_attempted)
        assert not (state.children or state.action_activations or state.stopped)
        assert state.stop_reason is None


def _assert_frame(
    frame: WorkflowReplayFrame,
    rev: int | None,
    branch_truth: Truth,
    joined_truth: Truth,
    wait_since: datetime | None,
) -> None:
    nodes, memory = frame.result.nodes, frame.result.state.memory
    offered = None if rev is None else _ref(rev)
    assert frame.observation_id == offered
    refs = (offered,) if offered is not None and branch_truth != U else ()
    for name in ("signal", "branch"):
        assert nodes[name].raw == nodes[name].effective == branch_truth
        assert nodes[name].input_refs == refs
    active = "wait-true" if branch_truth == T else "wait-false" if branch_truth == F else None
    for lane in ("wait-true", "wait-false"):
        node = nodes[lane]
        if lane == active:
            # A false branch still selects its lane with a TRUE path input.
            assert node.raw == T and node.effective == joined_truth
            assert node.input_refs == refs
            assert wait_since is not None and memory[lane].since == wait_since
            assert memory[lane].last_raw == T
        else:
            assert node.raw == node.effective == SKIP and node.input_refs == ()
            assert node.reason == "unselected_path"
            assert lane not in memory
    for name in ("join", "main"):
        assert nodes[name].raw == nodes[name].effective == joined_truth
        assert nodes[name].input_refs == refs
    marker = T if branch_truth == U else SKIP
    assert nodes["review"].raw == nodes["review"].effective == marker
    assert nodes["review"].input_refs == ()


def test_join_all_uses_only_selected_wait_and_returning_arm_starts_from_zero():
    graph = _graph()
    frames = _play(graph)
    assert tuple(frame.cutoff for frame in frames) == CUTS
    assert tuple(frame.result.state.evaluation_seq for frame in frames) == tuple(
        range(1, len(CUTS) + 1)
    )
    # Hand-checked (offered revision, actual Branch truth, selected Join
    # result, active Wait origin) independent of replay/checkpoint output.
    expected = (
        (None, U, SKIP, None),
        (2, T, F, AT),
        (2, T, F, AT),
        (3, F, F, GO_FALSE),
        (3, F, F, GO_FALSE),
        (3, F, F, GO_FALSE),
        (3, F, T, GO_FALSE),
        (3, F, T, GO_FALSE),
        (4, T, F, RETURN_KNOWN),
        (4, T, F, RETURN_KNOWN),
        (4, T, T, RETURN_KNOWN),
        (4, T, T, RETURN_KNOWN),
        (4, U, SKIP, None),
    )
    for frame, row in zip(frames, expected, strict=True):
        assert frame.cutoff.tzinfo is UTC
        _assert_frame(frame, *row)
    # The previous true arm had only one second and is gone. Its own former
    # due time does not complete the newer false arm.
    assert frames[2].result.state.memory["wait-true"].since == AT
    assert "wait-true" not in frames[3].result.state.memory
    assert frames[4].result.nodes["main"].effective == F
    assert frames[5].result.nodes["main"].effective == F
    assert frames[6].result.nodes["main"].effective == T
    # The delayed r4 was already released at +4s but is not admitted until R.
    assert tuple(frames[7].result.state.watermarks.values()) == ((GO_FALSE, _ref(3)),)
    assert tuple(frames[8].result.state.watermarks.values()) == ((RETURN_RELEASE, _ref(4)),)
    assert frames[8].result.state.memory["wait-true"].since == RETURN_KNOWN
    assert "wait-false" not in frames[8].result.state.memory
    assert frames[9].result.nodes["main"].effective == F
    assert frames[10].result.nodes["main"].effective == T
    # At source TTL +1us the same reference is offered but not admitted.
    # Review TRUE is a selection marker; Branch truth is still UNKNOWN.
    expired = frames[-1]
    assert tuple(expired.result.state.watermarks.values()) == ((RETURN_RELEASE, _ref(4)),)
    assert expired.result.nodes["branch"].effective == U
    assert expired.result.nodes["review"].effective == T
    assert expired.result.nodes["join"].effective == SKIP
    _assert_inert(frames)


def test_observed_stale_gap_clears_both_waits_and_hides_delayed_revision_from_prefix():
    graph = _graph()
    prefix = (*CUTS[:8], RETURN_RELEASE + US, RETURN_KNOWN - US)
    original_prefix = _play(graph, TAPE, prefix)
    missing = TAPE[:2]
    lower = (*TAPE[:2], replace(TAPE[2], actual="8"))
    assert _play(graph, missing, prefix) == _play(graph, lower, prefix) == original_prefix
    _assert_frame(original_prefix[7], 3, F, T, GO_FALSE)  # The low source's inclusive TTL edge.
    for stale in original_prefix[-2:]:
        _assert_frame(stale, 3, U, SKIP, None)
        assert tuple(stale.result.state.watermarks.values()) == ((GO_FALSE, _ref(3)),)
    receipt = build_workflow_replay_checkpoint(graph, rows=TAPE, cutoffs=prefix, **SCOPE)
    assert all(
        build_workflow_replay_checkpoint(graph, rows=rows, cutoffs=prefix, **SCOPE) == receipt
        for rows in (missing, lower)
    )
    body = json.loads(receipt.canonical_json)
    assert [row["revision"] for row in body["eligible_evidence"]] == [2, 3]
    assert body["offered_refs"][-1] == _ref(3)
    assert not ({"wait-true", "wait-false"} & body["state"]["memory"].keys())
    suffix = CUTS[8:]
    resumed = resume_workflow_replay_conditions(
        graph, receipt, trusted_sha256=receipt.sha256, rows=TAPE, cutoffs=suffix, **SCOPE
    )
    assert original_prefix + resumed == _play(graph, TAPE, prefix + suffix)
    _assert_frame(resumed[0], 4, T, F, RETURN_KNOWN)
    now_low = _play(graph, lower, prefix + (RETURN_KNOWN,))[-1]
    # Actual known FALSE routes a new FALSE-arm timer, never the old completed one.
    _assert_frame(now_low, 4, F, F, RETURN_KNOWN)
    _assert_inert(original_prefix + resumed + (now_low,))


@pytest.mark.parametrize(
    "split",
    (1, 3, 4, 6, 7, 8, 9, 10, 12),
    ids=(
        "unknown",
        "first-true-pending",
        "switched-to-false",
        "false-one-us-before",
        "false-complete",
        "released-not-known",
        "returning-true",
        "true-one-us-before",
        "exact-source-ttl",
    ),
)
def test_verified_checkpoint_resume_preserves_branch_arm_exclusivity_and_wait_origin(split: int):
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
