"""Pure intent admission tests; no provider approval is granted by these fixtures."""

from datetime import timedelta
from decimal import Decimal

import pytest
from test_workflow_core import edge, graph_data, node
from test_workflow_intraday_market import NOW
from test_workflow_mixed_preview import definitions, event, policy

from autoaxe.domain import workflow_committed_actions as action
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import (
    CommittedObservation,
    Graph,
    IntentNode,
    NodeResult,
    RunState,
    Truth,
)
from autoaxe.infrastructure import workflow_mixed_actions as journal
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_scalar_interrupt as scalar_interrupt
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.workflow_mixed_preview import Capture
from autoaxe.infrastructure.workflow_store import Imported


def graph():
    return Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "committed-action",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "execution_policy": "repeat_per_activation",
            "risk": {
                "instrument_ids": ["XNAS:NVDA:equity"],
                "max_quantity": "2",
                "max_notional_usd": "300",
                "max_intents": 2,
                "price_freshness_seconds": 10,
            },
            "nodes": [
                node("c", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("halt", "indicator", series_id="UST_5Y", unit="percent", threshold="5"),
                node(
                    "order",
                    "intent",
                    instrument_id="XNAS:NVDA:equity",
                    price_series_id="NVDA_REGULAR_PRICE",
                    side="BUY",
                    quantity="1",
                ),
                node("stop", "stop"),
            ],
            "edges": [edge("c", "order"), edge("halt", "stop")],
        }
    )


def test_independent_intent_risk_and_deterministic_identity():
    g = graph()
    n = next(n for n in g.nodes if isinstance(n, IntentNode))
    a = action.Activation(
        activation_id="a" * 64,
        node_id=n.node_id,
        epoch=1,
        trigger_refs_hash="b" * 64,
        generation="c" * 64,
        parent_ordinal=4,
    )
    price = action.PriceEvidence(
        instrument_id=n.config.instrument_id,
        series_id=n.config.price_series_id,
        observation_id="quote",
        value="150",
        source_event_at=NOW - timedelta(seconds=1),
        available_at=NOW,
        ingested_at=NOW,
    )
    condition = NodeResult(
        raw=Truth.TRUE, effective=Truth.TRUE, reason="test", input_refs=("signal",)
    )
    options = dict(
        epoch=1,
        at=NOW,
        deadline=NOW + timedelta(seconds=5),
        source_quality_ok=True,
        refresh_completed=True,
        stopped=False,
        stop_clear=True,
        source_authorized=True,
        price=price,
        prior_count=0,
        prior_notional=Decimal("0"),
    )

    def admit(**overrides):
        return action.admit(g, n, "run", a, condition, **(options | overrides))

    intent, reason = admit()
    assert intent and reason == "dry_run_intent"
    assert intent.notional_usd == "150" and intent.external_order_allowed is False
    assert intent.action_ordinal == 0 and intent.activation_id == a.activation_id
    assert admit()[0] == intent
    assert admit(prior_count=1, prior_notional=Decimal("151")) == (None, "notional_limit")
    assert admit(prior_count=2) == (None, "risk_limit")
    assert admit(source_authorized=False) == (None, "source_trading_denied")
    assert admit(stopped=True) == (None, "stop_gate")
    assert admit(stop_clear=False) == (None, "stop_gate")
    assert admit(refresh_completed=False) == (None, "refresh_gate")
    assert admit(epoch=2) == (None, "refresh_gate")
    assert admit(deadline=NOW) == (None, "refresh_gate")
    assert admit(source_quality_ok=False) == (None, "condition_or_quality_gate")
    assert admit(price=price.model_copy(update={"series_id": "QLD_REGULAR_PRICE"})) == (
        None,
        "price_gate",
    )
    stale = price.model_copy(update={"source_event_at": NOW - timedelta(seconds=11)})
    assert admit(price=stale) == (None, "price_gate")
    assert action.mapped_symbol(n) == "NVDA"
    with pytest.raises(ValueError, match="price mapping"):
        action.mapped_symbol(
            n.model_copy(
                update={
                    "config": n.config.model_copy(
                        update={"price_series_id": "QLD_REGULAR_PRICE"},
                    )
                }
            )
        )


def test_projection_preserves_original_action_pin_and_independent_stop():
    g = graph()
    original = g.approval_hash()
    projected = action.condition_graph(g)
    assert g.approval_hash() == original
    assert projected.approval_hash() != original
    assert not action.has_actions(projected)
    assert {n.node_id for n in action.stop_graphs(g)["stop"].nodes} == {"halt", "stop"}
    changed = g.model_copy(
        update={
            "nodes": tuple(
                n.model_copy(update={"config": n.config.model_copy(update={"trigger": "cross_up"})})
                if n.node_id == "halt"
                else n
                for n in g.nodes
            )
        }
    )
    with pytest.raises(ValueError, match="stateless"):
        action.stop_graphs(changed)


def test_independent_nested_group_interrupt_and_missing_input():
    gs, p = definitions(), policy()
    group = gs[0]
    pin = dict(
        group_id=group.group_id,
        group_version=group.version,
        group_checksum=group.checksum(),
        policy_checksum=p.checksum(),
    )

    def call(key, child):
        return node(
            key,
            "workflow_condition",
            workflow_id=child.workflow_id,
            workflow_version=child.workflow_version,
            approval_hash=child.approval_hash(),
        )

    leaf = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "interrupt-leaf",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("group", "group_condition", **pin, metric="GROUP_AVG_RETURN", threshold="2"),
                node("out", "condition_result"),
            ],
            "edges": [edge("group", "out")],
        }
    )
    child = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "interrupt-child",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                call("left", leaf),
                call("right", leaf),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("left", "both"), edge("right", "both"), edge("both", "out")],
        }
    )
    raw = graph().model_dump(mode="json")
    raw["nodes"] = [n for n in raw["nodes"] if n["node_id"] != "halt"] + [call("halt", child)]
    root = Graph.model_validate(raw)
    payload = Imported(graph=root, groups=gs, children=(child, leaf))
    definitions_by_key = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    assert {n.node_id for n in action.stop_graphs(root, definitions_by_key)["stop"].nodes} == {
        "halt",
        "stop",
    }
    with pytest.raises(ValueError, match="missing or mismatched child"):
        action.stop_graphs(root, {})

    def stop(seq, value, *, missing=False):
        e = event(gs, p, seq, value, "0")
        # Deliberately omit the unrelated action's scalar and provide an
        # unrelated group. Only the interrupt's pinned subtree is evaluated.
        capture = Capture([], [], list(e.snapshots[1:] if missing else e.snapshots), {}, [])
        return journal.stop_results(payload, capture, e.evaluation_at)["stop"]

    assert stop(1, "0").effective == Truth.FALSE
    high = stop(2, "3")
    assert high.effective == Truth.TRUE and high.input_refs == ("p-0-2", "b-0-0")
    assert stop(3, "3", missing=True).effective == Truth.UNKNOWN
    assert journal.stop_results(payload, None, NOW)["stop"].effective == Truth.UNKNOWN

    stateful_raw = leaf.model_dump(mode="json")
    stateful_raw["nodes"][0]["config"]["trigger"] = "cross_up"
    stateful = Graph.model_validate(stateful_raw)
    child_raw = child.model_dump(mode="json")
    child_raw["nodes"][:2] = [call("left", stateful), call("right", stateful)]
    stateful_child = Graph.model_validate(child_raw)
    raw["nodes"][-1] = call("halt", stateful_child)
    changed = Graph.model_validate(raw)
    with pytest.raises(ValueError, match="stateless"):
        action.stop_graphs(
            changed, {(g.workflow_id, g.workflow_version): g for g in (stateful_child, stateful)}
        )


@pytest.mark.parametrize(
    ("trigger", "values", "expected"),
    [
        ("cross_up", ("4", "6"), (Truth.UNKNOWN, Truth.TRUE)),
        ("cross_down", ("6", "4"), (Truth.UNKNOWN, Truth.TRUE)),
        ("reverse_down", ("5", "7", "6"), (Truth.FALSE, Truth.FALSE, Truth.TRUE)),
        ("reverse_up", ("5", "3", "4"), (Truth.FALSE, Truth.FALSE, Truth.TRUE)),
    ],
)
def test_scalar_interrupt_replay_and_gap(monkeypatch, trigger, values, expected):
    raw = graph().model_dump(mode="json")
    halt = next(n for n in raw["nodes"] if n["node_id"] == "halt")
    halt["config"].update(trigger=trigger, freshness_seconds=10)
    if trigger.startswith("reverse"):
        halt["config"]["reversal"] = "1"
    g = Graph.model_validate(raw)
    with pytest.raises(ValueError, match="stateless"):
        action.stop_graphs(g)
    projected = action.stop_graphs(g, allow_scalar_stateful=True)["stop"]
    assert action.stateful_stop(projected, {})
    values_by_ref = {}

    def original(_market, ref, unit, ttl, at, now):
        assert unit == "percent" and ttl == 10
        assert ref.source_event_at <= at <= now
        return CommittedObservation(
            series_id=ref.series_id,
            observation_id=ref.observation_id,
            unit=unit,
            value=values_by_ref[ref.observation_id],
            source_event_at=ref.source_event_at,
            available_at=ref.available_at,
        )

    monkeypatch.setattr(sequence, "scalar_value", original)
    deps = {"UST_5Y": ("percent", 10)}

    def frame(ordinal, version, value, at, previous=None):
        ref = sequence.ScalarRef(
            series_id="UST_5Y",
            series_version=version,
            observation_id=f"obs-{version}",
            event_id=f"event-{version}",
            revision=1,
            permission_version=1,
            mapping_version=1,
            source_event_at=at,
            available_at=at,
            ingested_at=at,
            envelope_hash="a" * 64,
            payload_hash="b" * 64,
        )
        values_by_ref[ref.observation_id] = value
        return scalar_interrupt.Frame(
            run_id="run",
            stop_id="stop",
            ordinal=ordinal,
            as_of=at,
            approval_hash=g.approval_hash(),
            authority_hash="c" * 64,
            auth_version=1,
            refs={"UST_5Y": ref},
            reason="ready",
            previous_hash=previous,
        )

    state, last = RunState(run_id="independent"), None
    frames = []
    for ordinal, (value, truth) in enumerate(zip(values, expected, strict=True), 1):
        f = frame(ordinal, ordinal, value, NOW + timedelta(seconds=ordinal))
        state, result, digest = scalar_interrupt.advance(
            None, projected, {}, deps, state, last, f, f.as_of
        )
        assert result.effective == truth
        frames.append((f, digest))
        last = f
    replay = RunState(run_id="independent")
    last = None
    for f, digest in frames:
        replay, _, actual = scalar_interrupt.advance(
            None, projected, {}, deps, replay, last, f, frames[-1][0].as_of
        )
        assert actual == digest
        last = f
    assert replay == state

    # A skipped source version or an expired prior observation cannot prove
    # a crossing/reversal. Verify the transition is reconstructed from scratch.
    first = frames[0][0]
    initial, _, _ = scalar_interrupt.advance(
        None, projected, {}, deps, RunState(run_id="independent"), None, first, first.as_of
    )
    for version, seconds in ((3, 2), (2, 12)):
        # Use fresh ids for this independent scenario.
        f = frame(2, version + 10, values[-1], NOW + timedelta(seconds=seconds))
        f = f.model_copy(
            update={
                "refs": {"UST_5Y": f.refs["UST_5Y"].model_copy(update={"series_version": version})}
            }
        )
        _, result, _ = scalar_interrupt.advance(
            None, projected, {}, deps, initial, first, f, f.as_of
        )
        assert result.effective != Truth.TRUE
    regressed = frame(2, 1, values[0], NOW + timedelta(seconds=2))
    with pytest.raises(store.Conflict, match="source regression"):
        scalar_interrupt.advance(
            None, projected, {}, deps, initial, first, regressed, regressed.as_of
        )


def test_scalar_interrupt_checkpoint_production_interval(monkeypatch):
    """Production cadence, >64 frames, cold restore and terminal reversal."""
    raw = graph().model_dump(mode="json")
    halt = next(n for n in raw["nodes"] if n["node_id"] == "halt")
    halt["config"].update(trigger="reverse_down", reversal="1", freshness_seconds=10)
    g = Graph.model_validate(raw)
    projected = action.stop_graphs(g, allow_scalar_stateful=True)["stop"]
    deps = {"UST_5Y": ("percent", 10)}
    history, anchors, values = {}, {}, {}
    calls = []

    def original(_market, ref, unit, ttl, at, now):
        calls.append(ref.series_version)
        return CommittedObservation(
            series_id=ref.series_id,
            observation_id=ref.observation_id,
            unit=unit,
            value=values[ref.observation_id],
            source_event_at=ref.source_event_at,
            available_at=ref.available_at,
        )

    monkeypatch.setattr(sequence, "scalar_value", original)

    class Query:
        def __init__(self, rows):
            self.rows = rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchall(self):
            return self.rows

    class Mode:
        def execute(self, sql, params):
            if sql.startswith("SELECT count"):
                return Query([(len(history), max(history, default=0))])
            if sql.startswith("SELECT ordinal,anchor"):
                through = params[2]
                keys = [i for i in anchors if i <= through]
                return Query([anchors[max(keys)]] if keys else [])
            if sql.startswith("SELECT ordinal,as_of"):
                start, end = params[2:]
                return Query([history[i] for i in sorted(history) if start < i <= end])
            assert sql.startswith("INSERT INTO workflow.committed_scalar_interrupt_anchors")
            _, _, ordinal, wrapped, digest = params
            assert ordinal not in anchors
            anchors[ordinal] = (ordinal, wrapped.obj, digest)
            return Query([])

    mode = Mode()
    approval, authority = g.approval_hash(), "c" * 64
    full_state = RunState(run_id=canonical_sha256(["long-run", "scalar-interrupt", "stop"]))
    previous = None
    last_hash = None
    for ordinal in range(1, 100):
        now = NOW + timedelta(seconds=ordinal)
        ref = sequence.ScalarRef(
            series_id="UST_5Y",
            series_version=ordinal,
            observation_id=f"long-obs-{ordinal}",
            event_id=f"long-event-{ordinal}",
            revision=1,
            permission_version=1,
            mapping_version=1,
            source_event_at=now,
            available_at=now,
            ingested_at=now,
            envelope_hash="a" * 64,
            payload_hash="b" * 64,
        )
        values[ref.observation_id] = (
            str(Decimal(5) + Decimal(ordinal) / 100) if ordinal < 99 else "4"
        )
        f = scalar_interrupt.Frame(
            run_id="long-run",
            stop_id="stop",
            ordinal=ordinal,
            as_of=now,
            approval_hash=approval,
            authority_hash=authority,
            auth_version=1,
            refs={"UST_5Y": ref},
            reason="ready",
            previous_hash=last_hash,
        )
        ledger = scalar_interrupt.Ledger(
            mode, None, projected, {}, deps, "long-run", "stop", approval, authority, 1, now
        )
        calls.clear()
        assert ledger.load() == ordinal - 1
        assert ledger.state == full_state
        assert len(calls) <= 2 * scalar_interrupt.CHECKPOINT_INTERVAL + 4
        actual = ledger.advance_frame(f)
        full_state, node, expected = scalar_interrupt.advance(
            None, projected, {}, deps, full_state, previous, f, now
        )
        assert actual == expected and ledger.state == full_state and ledger.last_node == node
        assert node.effective == (Truth.FALSE if ordinal < 99 else Truth.TRUE)
        raw_frame = f.model_dump(mode="json")
        last_hash = canonical_sha256(raw_frame)
        history[ordinal] = (ordinal, now, raw_frame, last_hash, actual)
        ledger.seal(actual)
        previous = f

    assert list(anchors) == [32, 64, 96]
    for _, raw_anchor, digest in anchors.values():
        assert canonical_sha256(raw_anchor) == digest
        memory = raw_anchor["state"]["control"]["memory"]["halt"]
        assert all(memory[k] is None for k in ("last_value", "baseline", "extreme"))
        assert "1" in raw_anchor["reference_hashes"]  # baseline predates the suffix
    # The runtime refuses a TRUE terminal ledger if the run somehow remains active.
    with pytest.raises(store.Conflict, match="unstopped run"):
        scalar_interrupt.Ledger(
            mode, None, projected, {}, deps, "long-run", "stop", approval, authority, 1, now
        ).load()
