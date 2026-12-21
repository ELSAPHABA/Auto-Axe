"""Ordered, exclusive Switch selection from one pinned synthetic replay tape."""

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
LOCAL = timezone(timedelta(hours=5, minutes=45))
TTL_EDGE = AT + 3 * SECOND
MIDDLE_RELEASE = AT + 4 * SECOND
MIDDLE_KNOWN = AT + 5 * SECOND
LOW = AT + 6 * SECOND
HIGH_RELEASE = AT + 7 * SECOND
HIGH_KNOWN = AT + 8 * SECOND
DELAYED_HIGH_TTL_EDGE = HIGH_RELEASE + 3 * SECOND
CUTS = (
    AT - US,
    AT,
    TTL_EDGE,
    TTL_EDGE + US,
    MIDDLE_RELEASE,
    MIDDLE_KNOWN - US,
    MIDDLE_KNOWN,
    LOW,
    HIGH_RELEASE,
    HIGH_KNOWN - US,
    HIGH_KNOWN,
    DELAYED_HIGH_TTL_EDGE,
    DELAYED_HIGH_TTL_EDGE + US,
)
SCOPE = {
    "series_id": "fixture-scalar",
    "source_id": "fixture-designated",
    "event_key": "switch-event",
}
TERMINALS = {
    "case_1": "first-diagnostic",
    "case_2": "second-diagnostic",
    "default": "default-diagnostic",
    "unknown": "unknown-diagnostic",
}
T, F, U, SKIP = Truth.TRUE, Truth.FALSE, Truth.UNKNOWN, Truth.SKIPPED


def _node(node_id: str, kind: str, **config: object) -> dict[str, object]:
    return {"node_id": node_id, "node_type": kind, "config": config}


def _edge(
    source: str, target: str, source_port: str = "result", target_port: str = "condition"
) -> dict[str, str]:
    return {
        "edge_id": f"{source}-{source_port}-{target}-{target_port}",
        "source_node_id": source,
        "source_port": source_port,
        "target_node_id": target,
        "target_port": target_port,
    }


def _graph(*, reverse_edges: bool = True) -> Graph:
    edges = [
        _edge("strong", "switch", target_port="case_1"),
        _edge("weak", "switch", target_port="case_2"),
        *(_edge("switch", output, source_port=port) for port, output in TERMINALS.items()),
    ]
    return Graph.model_validate(
        {
            "workflow_id": "phase4-switch-priority",
            "workflow_version": 1,
            "name": "Offline single-series Switch",
            "reset_policy": {"calendar_version": "fixture-1"},
            "nodes": [
                _node(
                    "strong",
                    "indicator",
                    series_id=SCOPE["series_id"],
                    unit="index",
                    threshold="10",
                    freshness_seconds=3,
                ),
                _node(
                    "weak",
                    "indicator",
                    series_id=SCOPE["series_id"],
                    unit="index",
                    threshold="5",
                    freshness_seconds=20,
                ),
                _node("switch", "switch", case_count=2),
                *(_node(output, "condition_result") for output in TERMINALS.values()),
            ],
            "edges": edges[::-1] if reverse_edges else edges,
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
    _revision(3, "7", MIDDLE_RELEASE, MIDDLE_KNOWN),
    _revision(4, "2", LOW, LOW),
    _revision(5, "10", HIGH_RELEASE, HIGH_KNOWN),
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


def test_switch_uses_target_port_priority_and_routes_earlier_unknown_exclusively():
    graph = _graph()
    normal_order_graph = _graph(reverse_edges=False)
    assert [e.target_port for e in graph.edges if e.target_node_id == "switch"] == [
        "case_2",
        "case_1",
    ]
    assert [e.target_port for e in normal_order_graph.edges if e.target_node_id == "switch"] == [
        "case_1",
        "case_2",
    ]
    frames = _play(graph)
    assert frames == _play(normal_order_graph, rows=TAPE[::-1])
    assert tuple(frame.cutoff for frame in frames) == CUTS
    assert tuple(frame.result.state.evaluation_seq for frame in frames) == tuple(
        range(1, len(CUTS) + 1)
    )
    # Independent expectations in clock order: (offered revision, raw case 1,
    # raw case 2, exclusive output port). Both inputs share one series.
    expected = (
        (None, U, U, "unknown"),
        (2, T, T, "case_1"),
        (2, T, T, "case_1"),
        (2, U, T, "unknown"),
        (2, U, T, "unknown"),
        (2, U, T, "unknown"),
        (3, F, T, "case_2"),
        (4, F, F, "default"),
        (4, F, F, "default"),
        (4, F, F, "default"),
        (5, T, T, "case_1"),
        (5, T, T, "case_1"),
        (5, U, T, "unknown"),
    )
    for frame, (rev, strong, weak, port) in zip(frames, expected, strict=True):
        nodes = frame.result.nodes
        assert frame.cutoff.tzinfo is UTC
        offered = None if rev is None else _ref(rev)
        assert frame.observation_id == offered
        refs = (offered,) if offered else ()
        for node_id, truth in (("strong", strong), ("weak", weak)):
            assert nodes[node_id].raw == nodes[node_id].effective == truth
            assert nodes[node_id].input_refs == (() if truth == U else refs)
        selector = nodes["switch"]
        decision = U if port == "unknown" else T
        assert selector.selected_port == port and selector.reason == f"switch:{port}"
        assert selector.raw == selector.effective == decision
        assert selector.input_refs == refs
        for wiring, diagnostic in TERMINALS.items():
            routed = wiring == port
            marker = T if routed else SKIP
            assert nodes[diagnostic].raw == nodes[diagnostic].effective == marker
            assert nodes[diagnostic].input_refs == (refs if routed else ())
            if not routed:
                assert nodes[diagnostic].reason == "unselected_path"

    # The UNKNOWN diagnostic merely reports that its port was chosen. It
    # never turns an unknown earlier case into a true condition.
    stale = frames[3].result
    assert stale.nodes["switch"].effective == U and stale.nodes["unknown-diagnostic"].effective == T
    assert tuple(stale.state.watermarks.values()) == ((AT, _ref(2)),)
    assert tuple(frames[6].result.state.watermarks.values()) == ((MIDDLE_RELEASE, _ref(3)),)
    assert tuple(frames[10].result.state.watermarks.values()) == ((HIGH_RELEASE, _ref(5)),)
    assert frames[10].result.nodes["strong"].value == "10"
    # A delayed observation uses its release clock for freshness, not its
    # later availability clock. At +10s+1us, the new r5 is stale for case 1.
    assert frames[11].result.nodes["strong"].effective == T
    assert frames[12].result.nodes["strong"].input_refs == ()
    assert frames[12].result.nodes["weak"].input_refs == (_ref(5),)
    _assert_inert(frames)


@pytest.mark.parametrize(
    ("revision", "at_index", "alternate_value", "alternate_port"),
    [(3, 6, "10", "case_1"), (5, 10, "9.999", "case_2")],
    ids=("delayed-second-case", "delayed-equal-first-case-threshold"),
)
def test_delayed_value_is_absent_from_prefix_trace_and_receipt_until_availability(
    revision: int, at_index: int, alternate_value: str, alternate_port: str
):
    graph = _graph()
    prefix = CUTS[:at_index]
    omitted = tuple(row for row in TAPE if row.revision != revision)
    mutated = tuple(
        replace(row, actual=alternate_value) if row.revision == revision else row for row in TAPE
    )
    original = _play(graph, TAPE, prefix)
    assert _play(graph, omitted, prefix) == _play(graph, mutated, prefix) == original
    expected_receipt = build_workflow_replay_checkpoint(graph, rows=TAPE, cutoffs=prefix, **SCOPE)
    assert all(
        build_workflow_replay_checkpoint(graph, rows=rows, cutoffs=prefix, **SCOPE)
        == expected_receipt
        for rows in (omitted, mutated)
    )
    eligible = json.loads(expected_receipt.canonical_json)["eligible_evidence"]
    assert revision not in {row["revision"] for row in eligible}
    at_admission = _play(graph, mutated, CUTS[: at_index + 1])[-1]
    assert at_admission.observation_id == _ref(revision)
    assert at_admission.result.nodes["strong"].input_refs == (_ref(revision),)
    assert at_admission.result.nodes["switch"].selected_port == alternate_port
    assert _play(graph)[at_index].result.nodes["switch"].selected_port != alternate_port
    _assert_inert((*original, at_admission))


@pytest.mark.parametrize(
    "split",
    (1, 3, 4, 6, 7, 9, 10, 12),
    ids=(
        "no-observation",
        "exact-first-ttl",
        "earlier-unknown",
        "before-middle-known",
        "second-case",
        "high-release-not-known",
        "before-high-known",
        "exact-delayed-ttl",
    ),
)
def test_verified_checkpoint_resume_preserves_switch_priority_and_all_diagnostic_states(split: int):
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
