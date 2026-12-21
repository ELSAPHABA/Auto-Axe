"""Checkpoint verification is equivalent to continuous synthetic condition replay."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import ROUND_DOWN, localcontext
from hashlib import sha256

import pytest
from test_phase4_pit_fixture import ACTUAL, EVENT, RELEASE, SCHEDULE, SERIES, SOURCE, graph
from test_phase4_workflow_replay import LOCAL, REF2, REF3, SECOND, TICK, _assert_inert, _trace

from autoaxe.domain import workflow_replay
from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.workflow_core import Evaluation, EvaluationResult, Graph, RunState, Truth
from autoaxe.domain.workflow_replay import WorkflowReplayCheckpoint, WorkflowReplayFrame

HIGH_EVENT = RELEASE + 10 * SECOND
HIGH_KNOWN = RELEASE + 20 * SECOND
HIGH_EXPIRES = HIGH_EVENT + 60 * SECOND
LOW = replace(ACTUAL, actual="8")
HIGH = replace(
    ACTUAL, revision=3, released_at=HIGH_EVENT, first_seen_at=HIGH_KNOWN, available_at=HIGH_KNOWN
)
ROWS = (SCHEDULE, LOW, HIGH)
CUTS = (RELEASE - TICK, RELEASE, HIGH_KNOWN - TICK, HIGH_KNOWN, HIGH_EXPIRES, HIGH_EXPIRES + TICK)
PREFIX, SUFFIX = CUTS[:3], CUTS[3:]
SCOPE = {"series_id": SERIES, "source_id": SOURCE, "event_key": EVENT}
MISMATCH = "checkpoint differs from pinned prefix"


def _edge(source: str, target: str) -> dict[str, str]:
    return {
        "edge_id": f"{source}-{target}",
        "source_node_id": source,
        "target_node_id": target,
        "source_port": "result",
        "target_port": "condition",
    }


def _sequence_graph() -> Graph:
    data = graph().model_dump(mode="json")
    data["nodes"][0]["config"]["threshold"] = "5"
    data["nodes"] += [
        {
            "node_id": "second",
            "node_type": "indicator",
            "config": {"series_id": SERIES, "unit": "index", "threshold": "10"},
        },
        {"node_id": "ordered", "node_type": "sequence", "config": {}},
        {"node_id": "fresh-gate", "node_type": "logic", "config": {"operator": "AND"}},
    ]
    data["edges"] = [
        _edge("signal", "ordered"),
        _edge("second", "ordered"),
        _edge("ordered", "fresh-gate"),
        _edge("second", "fresh-gate"),
        _edge("fresh-gate", "out"),
    ]
    return Graph.model_validate(data)


def _full(
    strategy: Graph, rows: tuple[EventRevision, ...], cutoffs: tuple[datetime, ...]
) -> tuple[WorkflowReplayFrame, ...]:
    return workflow_replay.replay_workflow_conditions(strategy, rows=rows, cutoffs=cutoffs, **SCOPE)


def _checkpoint(
    strategy: Graph,
    rows: tuple[EventRevision, ...] = ROWS,
    cutoffs: tuple[datetime, ...] = PREFIX,
) -> WorkflowReplayCheckpoint:
    return workflow_replay.build_workflow_replay_checkpoint(
        strategy, rows=rows, cutoffs=cutoffs, **SCOPE
    )


def _resume(
    strategy: Graph,
    checkpoint: WorkflowReplayCheckpoint,
    rows: tuple[EventRevision, ...] = ROWS,
    cutoffs: tuple[datetime, ...] = SUFFIX,
    *,
    trusted_sha256: str | None = None,
    source_id: str = SOURCE,
) -> tuple[WorkflowReplayFrame, ...]:
    return workflow_replay.resume_workflow_replay_conditions(
        strategy,
        checkpoint,
        trusted_sha256=checkpoint.sha256 if trusted_sha256 is None else trusted_sha256,
        series_id=SERIES,
        source_id=source_id,
        event_key=EVENT,
        rows=rows,
        cutoffs=cutoffs,
    )


@pytest.mark.parametrize(
    "pivot", [1, 2, 3, 4], ids=("before-release", "stage-one", "delayed", "done")
)
def test_verified_splits_preserve_ordered_condition_state_and_exact_freshness(pivot: int):
    strategy = _sequence_graph()
    prefix_cuts, suffix_cuts = CUTS[:pivot], CUTS[pivot:]
    prefix_rows = (SCHEDULE,) if pivot == 1 else ROWS[:2] if pivot < 4 else ROWS
    sealed = _checkpoint(strategy, prefix_rows, prefix_cuts)
    offset_suffix = tuple(cut.astimezone(LOCAL) for cut in suffix_cuts)
    continued = _resume(strategy, sealed, ROWS[::-1], offset_suffix)
    continuous = _full(strategy, ROWS, CUTS)

    assert _trace(_full(strategy, prefix_rows, prefix_cuts) + continued) == _trace(continuous)
    assert all(frame.cutoff.tzinfo is UTC for frame in continued)
    assert tuple(frame.result.state.evaluation_seq for frame in continued) == tuple(
        range(pivot + 1, len(CUTS) + 1)
    )
    assert tuple(frame.result.state.memory["ordered"].stage for frame in continuous) == (
        0,
        1,
        1,
        2,
        2,
        2,
    )
    assert tuple(frame.result.nodes["out"].effective for frame in continuous) == (
        Truth.UNKNOWN,
        Truth.FALSE,
        Truth.FALSE,
        Truth.TRUE,
        Truth.TRUE,
        Truth.UNKNOWN,
    )
    assert tuple(frame.observation_id for frame in continuous) == (
        None,
        REF2,
        REF2,
        REF3,
        REF3,
        REF3,
    )
    assert tuple(continuous[2].result.state.watermarks.values()) == ((RELEASE, REF2),)
    assert tuple(continuous[3].result.state.watermarks.values()) == ((HIGH_EVENT, REF3),)
    assert continuous[-2].result.nodes["second"].input_refs == (REF3,)
    assert not continuous[-1].result.nodes["second"].input_refs
    assert not continuous[-1].result.source_quality_ok
    _assert_inert(continued)

    if pivot == 3:
        fresh_only = _full(strategy, ROWS, suffix_cuts)
        assert fresh_only[0].result.state.memory["ordered"].stage == 1
        assert fresh_only[0].result.nodes["out"].effective is Truth.FALSE
        assert continued[0].result.nodes["out"].effective is Truth.TRUE


def _offset_row(row: EventRevision) -> EventRevision:
    return replace(
        row,
        scheduled_at=row.scheduled_at.astimezone(LOCAL) if row.scheduled_at is not None else None,
        released_at=row.released_at.astimezone(LOCAL) if row.released_at is not None else None,
        first_seen_at=row.first_seen_at.astimezone(LOCAL),
        available_at=row.available_at.astimezone(LOCAL),
    )


def test_prefix_receipt_is_canonical_and_frozen_before_later_source_arrival():
    strategy = _sequence_graph()
    sealed = _checkpoint(strategy, ROWS[:2], PREFIX)
    layout = strategy.model_copy(update={"presentation": {}})
    layout_data = layout.model_dump(mode="json")
    layout_data["presentation"] = {"signal": {"x": 20.0, "y": -50.0}}
    layout = Graph.model_validate(layout_data)
    off_scope = replace(
        HIGH,
        source_id="fixture-other",
        released_at=RELEASE,
        available_at=RELEASE,
        first_seen_at=RELEASE,
    )
    unobserved_variants = (off_scope, *ROWS, replace(HIGH, actual="18"))
    equivalent = _checkpoint(
        layout,
        tuple(_offset_row(row) for row in reversed(unobserved_variants)),
        tuple(cut.astimezone(LOCAL) for cut in PREFIX),
    )

    assert equivalent.cutoffs == PREFIX
    assert all(cut.tzinfo is UTC for cut in equivalent.cutoffs)
    assert equivalent.canonical_json == sealed.canonical_json
    assert (
        equivalent.sha256
        == sealed.sha256
        == sha256(sealed.canonical_json.encode("utf-8")).hexdigest()
    )
    payload = json.loads(sealed.canonical_json)
    assert payload["scope"] == SCOPE
    assert "presentation" not in payload["graph"]
    assert [row["revision"] for row in payload["eligible_evidence"]] == [1, 2]
    assert payload["offered_refs"] == [None, REF2, REF2]
    assert payload["state"]["memory"]["ordered"]["stage"] == 1


def _prevent_suffix(monkeypatch: pytest.MonkeyPatch, through: datetime | None) -> None:
    real = workflow_replay.evaluate

    def guarded(strategy: Graph, state: RunState, event: Evaluation) -> EvaluationResult:
        if through is None or event.evaluation_at > through:
            pytest.fail("invalid checkpoint or cut reached an unverified evaluation")
        return real(strategy, state, event)

    monkeypatch.setattr(workflow_replay, "evaluate", guarded)


def test_equal_observed_transcript_does_not_hide_changed_eligible_receipt(
    monkeypatch: pytest.MonkeyPatch,
):
    strategy = _sequence_graph()
    prefix = (RELEASE - TICK, RELEASE + SECOND)
    arrived = replace(LOW, available_at=RELEASE + TICK)
    moved = replace(arrived, available_at=arrived.available_at + TICK)
    original, altered = (SCHEDULE, arrived), (SCHEDULE, moved)
    assert _trace(_full(strategy, original, prefix)) == _trace(_full(strategy, altered, prefix))
    assert (
        _checkpoint(strategy, original, prefix).sha256
        != _checkpoint(strategy, altered, prefix).sha256
    )

    sealed = _checkpoint(strategy, original, prefix)
    _prevent_suffix(monkeypatch, prefix[-1])
    with pytest.raises(ValueError, match=MISMATCH):
        _resume(strategy, sealed, (*altered, HIGH))


def test_semantic_graph_change_rejects_even_when_original_outcomes_stay_equal(
    monkeypatch: pytest.MonkeyPatch,
):
    strategy = _sequence_graph()
    data = strategy.model_dump(mode="json")
    data["nodes"][0]["config"]["threshold"] = "6"
    changed = Graph.model_validate(data)
    sealed = _checkpoint(strategy)
    assert _trace(_full(changed, ROWS, CUTS)) == _trace(_full(strategy, ROWS, CUTS))

    _prevent_suffix(monkeypatch, PREFIX[-1])
    with pytest.raises(ValueError, match=MISMATCH):
        _resume(changed, sealed)


def test_wrong_source_pin_rejected_even_when_scoped_rows_have_same_references(
    monkeypatch: pytest.MonkeyPatch,
):
    strategy = _sequence_graph()
    sealed = _checkpoint(strategy)
    source = "fixture-other"
    rows = (*ROWS, *(replace(row, source_id=source) for row in ROWS))

    _prevent_suffix(monkeypatch, PREFIX[-1])
    with pytest.raises(ValueError, match=MISMATCH):
        _resume(strategy, sealed, rows, source_id=source)


@pytest.mark.parametrize("change", ["state", "effect-state", "offered-ref", "scope", "encoding"])
def test_rederivation_rejects_wrong_receipt_even_with_a_checksum_for_new_bytes(
    monkeypatch: pytest.MonkeyPatch, change: str
):
    strategy = _sequence_graph()
    sealed = _checkpoint(strategy)
    payload = json.loads(sealed.canonical_json)
    if change == "state":
        payload["state"]["memory"]["ordered"]["stage"] = 2
    elif change == "effect-state":
        payload["state"]["stopped"] = True
    elif change == "offered-ref":
        payload["offered_refs"][-1] = REF3
    elif change == "scope":
        payload["scope"]["event_key"] = "other-event"
    alternate = json.dumps(
        payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ) + ("\n" if change == "encoding" else "")
    updated = replace(
        sealed, canonical_json=alternate, sha256=sha256(alternate.encode()).hexdigest()
    )

    _prevent_suffix(monkeypatch, PREFIX[-1])
    with pytest.raises(ValueError, match=MISMATCH):
        _resume(strategy, updated)


def test_verified_checkpoint_does_not_accept_another_pin_or_another_prefix_clock(
    monkeypatch: pytest.MonkeyPatch,
):
    strategy = _sequence_graph()
    sealed = _checkpoint(strategy)
    other_prefix = (PREFIX[0] - TICK, *PREFIX[1:])
    shifted_clock = replace(sealed, cutoffs=other_prefix)
    assert _full(strategy, ROWS, other_prefix)[-1] == _full(strategy, ROWS, PREFIX)[-1]

    _prevent_suffix(monkeypatch, PREFIX[-1])
    with pytest.raises(ValueError, match=MISMATCH):
        _resume(strategy, sealed, trusted_sha256="0" * 64)
    with pytest.raises(ValueError, match=MISMATCH):
        _resume(strategy, shifted_clock)


@pytest.mark.parametrize(
    "suffix",
    (
        (PREFIX[-1].astimezone(LOCAL),),
        (PREFIX[-1] - TICK,),
        (SUFFIX[0], SUFFIX[0].astimezone(LOCAL)),
        (SUFFIX[1], SUFFIX[0]),
    ),
    ids=("equal-boundary", "retrograde-boundary", "duplicate-in-suffix", "retrograde-suffix"),
)
def test_invalid_combined_virtual_clock_rejects_before_any_replay(
    monkeypatch: pytest.MonkeyPatch, suffix: tuple[datetime, ...]
):
    strategy = _sequence_graph()
    sealed = _checkpoint(strategy)
    _prevent_suffix(monkeypatch, None)

    with pytest.raises(ValueError, match="strictly increasing"):
        _resume(strategy, sealed, cutoffs=suffix)


def test_new_suffix_revision_conflict_rejects_before_even_replaying_prefix(
    monkeypatch: pytest.MonkeyPatch,
):
    strategy = _sequence_graph()
    rows = (*ROWS, replace(HIGH, actual="18"))
    sealed = _checkpoint(strategy, rows)
    assert sealed == _checkpoint(strategy)
    _prevent_suffix(monkeypatch, None)

    with pytest.raises(ValueError, match="duplicate pinned replay revision"):
        _resume(strategy, sealed, rows)


def test_checkpoint_resumes_change_percent_under_frozen_decimal_arithmetic():
    data = graph().model_dump(mode="json")
    data["nodes"][0]["config"].update(trigger="change_pct", threshold="0.1")
    strategy = Graph.model_validate(data)
    rows = (replace(LOW, actual="100"), replace(HIGH, actual="100.123456"))
    sealed = _checkpoint(strategy, rows[:1], (RELEASE,))
    continuous = _full(strategy, rows, (RELEASE, HIGH_KNOWN))

    with localcontext() as ambient:
        ambient.prec = 2
        ambient.rounding = ROUND_DOWN
        continued = _resume(strategy, sealed, rows, (HIGH_KNOWN,))

    assert continuous[-1].result.nodes["out"].effective is Truth.TRUE
    assert _trace(continued) == _trace(continuous[-1:])
