"""Absolute and reviewed-session expiry, with legacy canonical compatibility."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import NOW, edge, event, graph_data, node

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_clock import clock_transition, next_due
from autoaxe.domain.workflow_committed_clock import transition as committed_tick
from autoaxe.domain.workflow_core import (
    CommittedObservation,
    CommittedSequenceEvaluation,
    Graph,
    LatchConfig,
    RunState,
    Truth,
    evaluate,
)


def graph(**expiry):
    return Graph.model_validate(
        {
            **graph_data(),
            "reset_policy": {"business_days": 20, "calendar_version": XNYS_VERSION},
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="10"),
                node("l", "latch", **expiry),
                node("wait", "wait", seconds=5),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "wait"), edge("wait", "out")],
        }
    )


def step(g, state, i, *, committed=False, signal="11"):
    e = event(i, signal=signal)
    if committed:
        e = CommittedSequenceEvaluation(
            event_id=e.event_id,
            evaluation_at=e.evaluation_at,
            observations=(
                CommittedObservation.model_validate(
                    e.observations[0].model_dump(exclude={"quality"})
                ),
            ),
        )
    return evaluate(g, state, e)


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("clock", [False, True])
def test_absolute_cutoff_never_reactivates_after_deadline(committed, clock):
    deadline = NOW + timedelta(seconds=10)
    g = graph(expires_at=deadline.isoformat())
    first = step(g, RunState(run_id="expiry"), 0, committed=committed)
    assert first.state.memory["l"].expires == deadline
    before = step(g, first.state, 1, committed=committed, signal="9")
    saved = RunState.model_validate_json(before.state.model_dump_json())
    assert next_due(saved, g) == deadline
    if clock:
        tick = (
            committed_tick(g, saved, deadline, {"signal"}, {}, all_ready=True)
            if committed
            else clock_transition(g, saved, deadline)
        )
        assert tick.state.memory["l"].hits == 0
        assert tick.state.memory["wait"].since is None
        assert not tick.new_intents and not tick.refresh_requests
        saved = tick.state
    current = step(g, saved, 11 if clock else 10, committed=committed)
    assert current.nodes["l"].effective == Truth.FALSE
    assert current.nodes["l"].hits == 0
    assert current.state.memory["l"].expires is None
    assert current.state.memory["wait"].since is None
    later = step(g, current.state, 3 * 86400, committed=committed)
    assert later.nodes["l"].hits == 0 and not later.new_intents


def test_business_day_expiry_counts_early_close_and_weekend_and_rearms_only_fresh():
    g = graph(expires_business_days=2)
    first = step(g, RunState(run_id="business"), 0)
    deadline = datetime(2026, 11, 30, 21, tzinfo=UTC)
    assert first.state.memory["l"].expires == deadline
    assert next_due(first.state, g) == deadline
    # Missed clock polls through weekend, before the 20-session reset.
    saved = RunState.model_validate_json(first.state.model_dump_json())
    tick = clock_transition(g, saved, deadline + timedelta(hours=1))
    assert tick.state.reset_epoch == 0
    assert tick.state.memory["l"].hits == 0 and not tick.state.memory["l"].armed
    assert not tick.new_intents and not tick.refresh_requests
    opening = int((datetime(2026, 12, 1, 14, 30, tzinfo=UTC) - NOW).total_seconds())
    still_true = step(g, tick.state, opening)
    assert still_true.nodes["l"].hits == 0
    rearmed = step(g, still_true.state, opening + 1, signal="9")
    attained = step(g, rearmed.state, opening + 2)
    assert attained.state.memory["l"].expires == datetime(2026, 12, 2, 21, tzinfo=UTC)


def test_business_expiry_holiday_dst_and_cycle_priority():
    g = graph(expires_business_days=2)
    for start, expected in [
        (datetime(2026, 11, 25, 15, tzinfo=UTC), datetime(2026, 11, 27, 18, tzinfo=UTC)),
        (datetime(2026, 3, 6, 15, tzinfo=UTC), datetime(2026, 3, 9, 20, tzinfo=UTC)),
    ]:
        first = step(g, RunState(run_id="holiday"), int((start - NOW).total_seconds()))
        assert first.state.memory["l"].expires == expected
    short = Graph.model_validate(
        {
            **g.model_dump(mode="json"),
            "reset_policy": {"business_days": 1, "calendar_version": XNYS_VERSION},
        }
    )
    first = step(short, RunState(run_id="short"), 0)
    assert first.state.memory["l"].expires == first.state.cycle.last_close
    reset = clock_transition(short, first.state, first.state.cycle.last_close)
    assert reset.state.reset_epoch == 1 and not reset.state.memory


def test_expiry_config_exclusive_utc_and_legacy_hash():
    assert (
        canonical_sha256(LatchConfig(hits=2, expires_seconds=10).model_dump(mode="json"))
        == "5905b15df5a3afeead703dc413392ac8dc3c9f32305aa060bb31ccff7df4e1a4"
    )
    assert LatchConfig().model_dump(mode="json") == {"hits": 1, "expires_seconds": None}
    for config in [
        dict(expires_seconds=1, expires_business_days=2),
        dict(expires_at="2026-11-27T15:00:00"),
        dict(expires_business_days=0),
        dict(expires_business_days=True),
    ]:
        with pytest.raises(ValueError):
            LatchConfig.model_validate(config)


@pytest.mark.parametrize("already_emitted", [False, True])
def test_absolute_expiry_blocks_refresh_ack_and_repeat_activation(already_emitted):
    deadline = NOW + timedelta(seconds=10)
    raw = graph_data()
    raw["execution_policy"] = "repeat_per_activation"
    raw["risk"]["max_intents"] = 3
    raw["reset_policy"]["business_days"] = 5
    raw["nodes"].append(node("l", "latch", hits=1, expires_at=deadline.isoformat()))
    raw["edges"] = [edge("c", "l"), edge("l", "intent"), edge("stop-c", "stop")]
    g = Graph.model_validate(raw)
    first = evaluate(g, RunState(run_id="repeat-expiry"), event(0))
    ack = {"generation": first.refresh_requests[0].generation, "status": "completed"}
    state = first.state
    if already_emitted:
        filled = evaluate(g, state, event(1, refresh=ack))
        assert len(filled.new_intents) == 1
        state = filled.state
    saved = RunState.model_validate_json(state.model_dump_json())
    expired = evaluate(g, saved, event(10, refresh=ack))
    assert not expired.new_intents and not expired.refresh_requests and not expired.state.pending
    assert expired.state.emitted == saved.emitted
    assert expired.nodes["l"].effective == Truth.FALSE
    later = evaluate(g, expired.state, event(3 * 86400))
    assert (
        not later.new_intents
        and not later.refresh_requests
        and later.state.emitted == saved.emitted
    )
    stopped = evaluate(g, saved, event(10, refresh=ack, halt="1"))
    assert stopped.state.stopped and not stopped.new_intents and not stopped.state.pending
    assert stopped.state.emitted == saved.emitted


def test_absolute_partial_hits_expire_even_without_new_market_event():
    g = graph(hits=2, expires_at=(NOW + timedelta(seconds=10)).isoformat())
    first = step(g, RunState(run_id="partial"), 0)
    assert first.nodes["l"].hits == 1
    assert next_due(first.state, g) == NOW + timedelta(seconds=10)
    tick = clock_transition(g, first.state, NOW + timedelta(seconds=11))
    assert tick.state.memory["l"].hits == 0 and not tick.new_intents
    assert tick.state.memory["l"].last_ref == first.state.memory["l"].last_ref
