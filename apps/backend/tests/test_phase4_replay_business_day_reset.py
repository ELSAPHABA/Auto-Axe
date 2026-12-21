"""Fixture one-business-day reset, exact early close and verified replay continuation."""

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

S = timedelta(seconds=1)
US = timedelta(microseconds=1)
DAY = timedelta(days=1)
LOCAL = timezone(timedelta(hours=9))
FRI_OPEN = datetime(2026, 11, 27, 14, 30, tzinfo=UTC)
FRI_CLOSE = datetime(2026, 11, 27, 18, tzinfo=UTC)
MON_OPEN = datetime(2026, 11, 30, 14, 30, tzinfo=UTC)
MON_CLOSE = datetime(2026, 11, 30, 21, tzinfo=UTC)
FRI_FIRST = FRI_CLOSE - 14 * S
FRI_REARM = FRI_CLOSE - 11 * S
FRI_SECOND = FRI_CLOSE - 8 * S
FRI_HELD_LOW = FRI_CLOSE - 4 * S
PREOPEN = MON_OPEN - US
MON_RELEASE = MON_OPEN + S
MON_KNOWN = MON_OPEN + 2 * S
CUTS = (
    FRI_FIRST - US,
    FRI_FIRST,
    FRI_REARM,
    FRI_SECOND,
    FRI_HELD_LOW,
    FRI_CLOSE - US,
    FRI_CLOSE,
    FRI_CLOSE + US,
    FRI_CLOSE + DAY,
    FRI_CLOSE + 2 * DAY,
    PREOPEN,
    MON_OPEN,
    MON_RELEASE,
    MON_KNOWN - US,
    MON_KNOWN,
    MON_KNOWN + US,
)
SCOPE = {
    "series_id": "fixture-scalar",
    "source_id": "fixture-designated",
    "event_key": "business-reset-event",
}
U, F, T, OUTSIDE = Truth.UNKNOWN, Truth.FALSE, Truth.TRUE, Truth.UNEVALUATED


def _graph(wanted_hits: int) -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": "phase4-business-day-reset",
            "workflow_version": 1,
            "name": "Offline business day reset",
            "reset_policy": {"business_days": 1, "calendar_version": "fixture-1"},
            "nodes": [
                {
                    "node_id": "signal",
                    "node_type": "indicator",
                    "config": {"series_id": SCOPE["series_id"], "unit": "index", "threshold": "10"},
                },
                {"node_id": "latch", "node_type": "latch", "config": {"hits": wanted_hits}},
                {"node_id": "out", "node_type": "condition_result", "config": {}},
            ],
            "edges": [
                {
                    "edge_id": f"{src}-{dst}",
                    "source_node_id": src,
                    "source_port": "result",
                    "target_node_id": dst,
                    "target_port": "condition",
                }
                for src, dst in (("signal", "latch"), ("latch", "out"))
            ],
        }
    )


def _revision(revision: int, value: str, release: datetime, known: datetime) -> EventRevision:
    return EventRevision(
        event_key=SCOPE["event_key"],
        source_id=SCOPE["source_id"],
        scheduled_at=release,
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
    _revision(2, "11", FRI_FIRST, FRI_FIRST),
    _revision(3, "9", FRI_REARM, FRI_REARM),
    _revision(4, "12", FRI_SECOND, FRI_SECOND),
    _revision(5, "8", FRI_HELD_LOW, FRI_HELD_LOW),
    _revision(6, "99", FRI_CLOSE, FRI_CLOSE),
    _revision(7, "98", PREOPEN, PREOPEN),
    _revision(8, "13", MON_RELEASE, MON_KNOWN),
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


@pytest.mark.parametrize("wanted_hits", (1, 2), ids=("one-hit", "two-hit"))
def test_exact_early_close_resets_held_latch_and_rejects_fresh_preopen_high(
    wanted_hits: int,
) -> None:
    frames = _play(_graph(wanted_hits))
    assert tuple(f.cutoff for f in frames) == CUTS
    assert tuple(f.result.state.evaluation_seq for f in frames) == tuple(range(1, len(CUTS) + 1))
    one_hit = T if wanted_hits == 1 else F
    # Hand-authored cutoff oracle; replay offers known evidence separately
    # from the evaluator's cycle/session admission and latch counters.
    offered = (None, 2, 3, 4, 5, 5, 6, 6, 6, 6, 7, 7, 7, 7, 8, 8)
    expected_raw = (U, T, F, T, F, F) + (OUTSIDE,) * 5 + (U,) * 3 + (T, T)
    expected_out = (U, one_hit, one_hit, T, T, T) + (OUTSIDE,) * 5 + (U,) * 3 + (one_hit, one_hit)
    expected_hits = (0, 1, 1, wanted_hits, wanted_hits, wanted_hits) + (0,) * 8 + (1, 1)
    expected_epochs = (0,) * 6 + (1,) * 10
    for frame, rev, raw, output, hits, epoch in zip(
        frames, offered, expected_raw, expected_out, expected_hits, expected_epochs, strict=True
    ):
        state, nodes = frame.result.state, frame.result.nodes
        ref = None if rev is None else _ref(rev)
        expected_refs = (ref,) if ref is not None and raw in (T, F) else ()
        assert frame.cutoff.tzinfo is UTC
        assert frame.observation_id == ref
        assert state.reset_epoch == epoch
        assert state.cycle is not None
        bounds = (FRI_OPEN, FRI_CLOSE) if epoch == 0 else (MON_OPEN, MON_CLOSE)
        assert (state.cycle.first_open, state.cycle.last_close) == bounds
        assert nodes["signal"].raw == nodes["signal"].effective == nodes["latch"].raw == raw
        assert nodes["latch"].effective == nodes["out"].raw == nodes["out"].effective == output
        assert nodes["latch"].hits == hits
        assert all(node.input_refs == expected_refs for node in nodes.values())
        if raw == OUTSIDE:
            assert all(node.reason == "outside_regular_session" for node in nodes.values())
            assert not state.memory and not state.watermarks
        elif raw == U:
            assert not state.watermarks and state.memory["latch"].last_ref is None
        else:
            assert rev is not None
            assert tuple(state.watermarks.values()) == ((TAPE[rev - 2].released_at, ref),)

    # The previous latch was held despite actual FALSE and had no separate
    # latch expiry. Exactly at the calendar close even the offered r6 is inert.
    immediately_before, at_close = frames[5:7]
    assert immediately_before.result.nodes["latch"].raw == F
    assert immediately_before.result.nodes["latch"].effective == T
    assert immediately_before.result.state.memory["latch"].expires is None
    assert immediately_before.result.state.memory["latch"].hits == wanted_hits
    assert at_close.observation_id == _ref(6)
    assert not at_close.result.state.memory and not at_close.result.state.watermarks

    # A preopen observation only 1us old cannot be admitted at the exact
    # regular open; mere freshness and an available ref do not establish a hit.
    at_open, delayed, just_before_known = frames[11:14]
    assert MON_OPEN - PREOPEN == US
    assert all(f.observation_id == _ref(7) for f in (at_open, delayed, just_before_known))
    for frame in (at_open, delayed, just_before_known):
        assert frame.result.state.memory["latch"].hits == 0
        assert frame.result.state.memory["latch"].armed
        assert not frame.result.state.watermarks
    first_new, repeated_new = frames[14:]
    assert first_new.result.nodes["latch"].hits == repeated_new.result.nodes["latch"].hits == 1
    assert repeated_new.result.nodes["signal"].reason == "same_observation"
    _assert_inert(frames)


def test_delayed_monday_high_cannot_enter_prefix_but_preopen_offer_remains_diagnostic_only():
    graph = _graph(2)
    prefix = CUTS[:14]
    without_late = TAPE[:-1]
    lower_late = (*TAPE[:-1], replace(TAPE[-1], actual="9"))
    baseline_prefix = _play(graph, TAPE, prefix)
    assert _play(graph, without_late, prefix) == _play(graph, lower_late, prefix) == baseline_prefix
    receipt = build_workflow_replay_checkpoint(graph, rows=TAPE, cutoffs=prefix, **SCOPE)
    assert all(
        build_workflow_replay_checkpoint(graph, rows=rows, cutoffs=prefix, **SCOPE) == receipt
        for rows in (without_late, lower_late)
    )
    body = json.loads(receipt.canonical_json)
    assert [entry["revision"] for entry in body["eligible_evidence"]] == [2, 3, 4, 5, 6, 7]
    assert body["offered_refs"][-1] == _ref(7)
    assert body["state"]["reset_epoch"] == 1
    assert body["state"]["watermarks"] == {}
    assert body["state"]["memory"]["latch"]["hits"] == 0
    low = _play(graph, lower_late, CUTS[:15])[-1]
    high = _play(graph)[14]
    assert low.observation_id == high.observation_id == _ref(8)
    assert (
        low.result.nodes["signal"].input_refs
        == high.result.nodes["signal"].input_refs
        == (_ref(8),)
    )
    assert low.result.nodes["latch"].raw == F and low.result.nodes["latch"].hits == 0
    assert high.result.nodes["latch"].raw == T and high.result.nodes["latch"].hits == 1
    assert low.result.nodes["out"].effective == high.result.nodes["out"].effective == F
    _assert_inert((*baseline_prefix, low, high))


def _offset_row(row: EventRevision) -> EventRevision:
    return replace(
        row,
        scheduled_at=row.scheduled_at.astimezone(LOCAL) if row.scheduled_at else None,
        released_at=row.released_at.astimezone(LOCAL) if row.released_at else None,
        first_seen_at=row.first_seen_at.astimezone(LOCAL),
        available_at=row.available_at.astimezone(LOCAL),
    )


@pytest.mark.parametrize("wanted_hits", (1, 2), ids=("one-hit", "two-hit"))
@pytest.mark.parametrize("split", range(1, len(CUTS)))
def test_checkpoint_resume_preserves_early_close_epoch_and_monday_admission(
    wanted_hits: int, split: int
) -> None:
    graph = _graph(wanted_hits)
    continuous = _play(graph)
    prefix = CUTS[:split]
    aliased_tape = tuple(_offset_row(row) for row in TAPE[::-1])
    receipt = build_workflow_replay_checkpoint(
        graph, rows=aliased_tape, cutoffs=tuple(cut.astimezone(LOCAL) for cut in prefix), **SCOPE
    )
    assert receipt.cutoffs == prefix
    state = json.loads(receipt.canonical_json)["state"]
    assert state["reset_epoch"] == (0 if prefix[-1] < FRI_CLOSE else 1)
    if FRI_CLOSE <= prefix[-1] < MON_OPEN:
        assert state["memory"] == state["watermarks"] == {}
    suffix = resume_workflow_replay_conditions(
        graph,
        receipt,
        trusted_sha256=receipt.sha256,
        rows=aliased_tape,
        cutoffs=tuple(cut.astimezone(LOCAL) for cut in CUTS[split:]),
        **SCOPE,
    )
    assert suffix == continuous[split:]
    assert _play(graph, TAPE, prefix) + suffix == continuous
    assert all(frame.cutoff.tzinfo is UTC for frame in suffix)
    _assert_inert(suffix)
