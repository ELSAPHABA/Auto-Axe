"""Pure intent admission tests; no provider approval is granted by these fixtures."""

from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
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
from autoaxe.infrastructure import workflow_group_sequence as group_sequence
from autoaxe.infrastructure import workflow_mixed_actions as journal
from autoaxe.infrastructure import workflow_mixed_readiness as readiness
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure import workflow_scalar_interrupt as scalar_interrupt
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied
from autoaxe.infrastructure.workflow_intraday_market import PriceRef
from autoaxe.infrastructure.workflow_mixed_preview import Capture, MixedPreviewInput, PinnedPolicy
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


@pytest.mark.parametrize("failure_kind", ["conflict", "permission", "validation", "unexpected"])
def test_stateful_stop_path_savepoints(monkeypatch, failure_kind):
    raw = graph().model_dump(mode="json")
    next(n for n in raw["nodes"] if n["node_id"] == "halt")["config"]["trigger"] = "cross_up"
    for suffix in ("backup", "unused"):
        raw["nodes"] += [
            node(
                "halt-" + suffix,
                "indicator",
                series_id="UST_5Y",
                unit="percent",
                threshold="5",
                trigger="cross_up",
            ),
            node("stop-" + suffix, "stop"),
        ]
        raw["edges"].append(edge("halt-" + suffix, "stop-" + suffix))
    payload = Imported(graph=Graph.model_validate(raw), groups=())
    writes, calls = [], []

    class Mode:
        @contextmanager
        def transaction(self):
            before = list(writes)
            try:
                yield
            except BaseException:
                writes[:] = before
                raise

    def evaluate_path(
        mode,
        market,
        payload,
        run_id,
        auth,
        authority,
        capture,
        deps,
        now,
        stop_id,
        graph,
        children,
        policies,
        *,
        initial_enrollment=False,
    ):
        calls.append(stop_id)
        writes.append(stop_id)
        if stop_id == "stop":
            if failure_kind == "conflict":
                raise store.Conflict("bad proof")
            if failure_kind == "permission":
                raise PermissionDenied("bad pin")
            if failure_kind == "validation":
                scalar_interrupt.Frame.model_validate({})
            raise RuntimeError("unexpected")
        return NodeResult(raw=Truth.TRUE, effective=Truth.TRUE, reason="terminal")

    monkeypatch.setattr(scalar_interrupt, "poll_path", evaluate_path)
    args = (Mode(), None, payload, "run", 1, "a" * 64, None, {}, NOW)
    if failure_kind == "unexpected":
        with pytest.raises(RuntimeError, match="unexpected"):
            scalar_interrupt.poll(*args)
        assert writes == [] and calls == ["stop"]
    else:
        result = scalar_interrupt.poll(*args)
        assert list(result) == ["stop", "stop-backup"]
        assert result["stop"].effective == Truth.UNKNOWN
        assert result["stop"].reason == "interrupt_path_unverified"
        assert result["stop-backup"].effective == Truth.TRUE
        assert writes == ["stop-backup"] and calls == ["stop", "stop-backup"]

        # No terminal proof: propagate original error, including rollback
        # of the other otherwise healthy lanes.
        original = evaluate_path
        calls.clear()
        writes.clear()

        def nonterminal(*args, **kwargs):
            result = original(*args, **kwargs)
            return result.model_copy(update={"raw": Truth.FALSE, "effective": Truth.FALSE})

        monkeypatch.setattr(scalar_interrupt, "poll_path", nonterminal)
        with pytest.raises(
            {
                "conflict": store.Conflict,
                "permission": PermissionDenied,
                "validation": ValidationError,
            }[failure_kind]
        ):
            scalar_interrupt.poll(*args)
        assert calls == ["stop", "stop-backup", "stop-unused"]
        assert writes == []


def test_interrupt_enrollment_origin_and_legacy_marker():
    payload = Imported(graph=graph(), groups=())
    frame = scalar_interrupt.Frame(
        run_id="enrollment-test",
        stop_id="stop",
        ordinal=1,
        as_of=NOW,
        approval_hash=payload.graph.approval_hash(),
        authority_hash="a" * 64,
        auth_version=1,
        refs={},
        reason="unknown",
        previous_hash=None,
        coverage="uncertain",
    )
    raw = frame.model_dump(mode="json")
    digest = canonical_sha256(raw)
    proof = scalar_interrupt.Enrollment(
        run_id=frame.run_id,
        as_of=NOW,
        approval_hash=frame.approval_hash,
        authority_hash=frame.authority_hash,
        auth_version=1,
        policy_hash="b" * 64,
        scope="yahoo-treasury",
        seed_ordinal=1,
        seed_hash="c" * 64,
        paths={"stop": scalar_interrupt.EnrollmentLink(frame_hash=digest, result_hash="d" * 64)},
    )
    row = (1, NOW, raw, digest, "d" * 64)
    scalar_interrupt.verify_enrollment_origin(proof, "stop", row)
    with pytest.raises(store.Conflict, match="origin missing"):
        scalar_interrupt.verify_enrollment_origin(proof, "stop", None)
    altered = {**raw, "coverage": "observed"}
    with pytest.raises(store.Conflict, match="origin binding"):
        scalar_interrupt.verify_enrollment_origin(
            proof, "stop", (1, NOW, altered, canonical_sha256(altered), row[4])
        )
    with pytest.raises(store.Conflict, match="origin binding"):
        scalar_interrupt.verify_enrollment_origin(proof, "stop", (*row[:4], "e" * 64))

    class Mode:
        def __init__(self, required):
            self.required = required

        def execute(self, query, params):
            assert params == (frame.run_id,)
            return self

        def fetchone(self):
            return self.required, 1, "b" * 64, "yahoo-treasury", True, None, None

    args = (payload, frame.run_id, 1, frame.authority_hash, NOW)
    assert scalar_interrupt.read_enrollment(Mode(False), *args) is None
    with pytest.raises(store.Conflict, match="proof missing"):
        scalar_interrupt.read_enrollment(Mode(True), *args)


def test_interrupt_enrollment_seed_is_independent_of_normal_history_suffix():
    payload = Imported(graph=graph(), groups=())
    body = MixedPreviewInput(
        policies=tuple(
            PinnedPolicy(group_id=g.group_id, version=g.version, policy=policy())
            for g in definitions()
        )
    )
    seed = sequence.Frame(
        run_id="independent-seed",
        request_id="seed",
        ordinal=1,
        approval_hash=payload.graph.approval_hash(),
        as_of=NOW,
        policies=sequence.normalized(body, NOW),
        authority_hash="a" * 64,
        scalars={},
        groups=(),
        reason="unknown",
    )
    raw = seed.model_dump(mode="json")
    proof = scalar_interrupt.Enrollment(
        run_id=seed.run_id,
        as_of=NOW,
        approval_hash=seed.approval_hash,
        authority_hash=seed.authority_hash,
        auth_version=1,
        policy_hash=readiness.policy_hash(seed.policies),
        scope="yahoo-treasury",
        seed_ordinal=1,
        seed_hash=canonical_sha256(raw),
        paths={"stop": scalar_interrupt.EnrollmentLink(frame_hash="b" * 64, result_hash="c" * 64)},
    )

    class Mode:
        def __init__(self):
            self.proof = proof.model_dump(mode="json")
            self.seed = (1, "seed", 1, NOW, raw, proof.seed_hash, "d" * 64)
            self.calls = []

        def execute(self, query, params):
            self.calls.append(params)
            if "committed_interrupt_enrollments" in query:
                assert params == (seed.run_id,)
                self.result = (
                    True,
                    1,
                    proof.policy_hash,
                    proof.scope,
                    True,
                    self.proof,
                    canonical_sha256(self.proof),
                )
            else:
                assert params[0] == seed.run_id
                self.result = self.seed if params[1] == 1 else None
            return self

        def fetchone(self):
            return self.result

    mode = Mode()
    assert scalar_interrupt.read_enrollment_seed(mode, payload, seed.run_id, 1, NOW) == (
        proof,
        seed,
    )
    assert mode.calls == [(seed.run_id,), (seed.run_id, 1)]
    with pytest.raises(store.Conflict, match="proof binding"):
        scalar_interrupt.read_enrollment_seed(
            mode,
            payload,
            seed.run_id,
            1,
            NOW,
            authority="e" * 64,
        )
    changed = seed.model_copy(update={"authority_hash": "e" * 64}).model_dump(mode="json")
    mode.seed = (*mode.seed[:4], changed, canonical_sha256(changed), mode.seed[6])
    with pytest.raises(store.Conflict, match="seed binding"):
        scalar_interrupt.read_enrollment_seed(mode, payload, seed.run_id, 1, NOW)
    mode.seed = (1, "seed", 1, NOW, raw, proof.seed_hash, "d" * 64)
    mode.proof = proof.model_copy(update={"seed_ordinal": 2}).model_dump(mode="json")
    # Rehashed proof is still bound to the exact enrolled seed row.
    with pytest.raises(store.Conflict, match="seed missing"):
        scalar_interrupt.read_enrollment_seed(mode, payload, seed.run_id, 1, NOW)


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


@pytest.mark.parametrize("trigger", ["cross_up", "level"])
def test_interrupt_unobserved_coverage_cannot_be_cleared_by_fresh_false(monkeypatch, trigger):
    raw = graph().model_dump(mode="json")
    halt = next(n for n in raw["nodes"] if n["node_id"] == "halt")
    halt["config"].update(trigger=trigger, freshness_seconds=10)
    g = Graph.model_validate(raw)
    projected = action.stop_graphs(g, allow_scalar_stateful=True)["stop"]
    deps = {"UST_5Y": ("percent", 10)}
    values = {}

    def original(_market, ref, unit, ttl, at, now):
        return CommittedObservation(
            series_id=ref.series_id,
            observation_id=ref.observation_id,
            unit=unit,
            value=values[ref.observation_id],
            source_event_at=ref.source_event_at,
            available_at=ref.available_at,
        )

    monkeypatch.setattr(sequence, "scalar_value", original)
    state, previous = RunState(run_id="coverage-test"), None
    saved = []
    for ordinal, (version, value) in enumerate(
        ((1, "4"), (2, "4.5"), (4, "4"), (5, "4.5"), (6, "6")), 1
    ):
        at = NOW + timedelta(seconds=ordinal)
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
        values[ref.observation_id] = value
        f = scalar_interrupt.Frame(
            run_id="coverage-test",
            stop_id="stop",
            ordinal=ordinal,
            as_of=at,
            approval_hash=g.approval_hash(),
            authority_hash="c" * 64,
            auth_version=1,
            refs={"UST_5Y": ref},
            reason="ready",
            previous_hash=canonical_sha256(previous.model_dump(mode="json")) if previous else None,
        )
        f = f.model_copy(
            update={"coverage": scalar_interrupt.coverage_for(projected, state, previous, f, deps)}
        )
        assert f.coverage == ("observed" if ordinal < 3 else "uncertain")
        if ordinal in (3, 4):
            for forged in (None, "observed"):
                with pytest.raises(store.Conflict, match="coverage"):
                    scalar_interrupt.advance(
                        None,
                        projected,
                        {},
                        deps,
                        state,
                        previous,
                        f.model_copy(update={"coverage": forged}),
                        at,
                    )
        state, result, digest = scalar_interrupt.advance(
            None, projected, {}, deps, state, previous, f, at
        )
        first = Truth.UNKNOWN if trigger == "cross_up" else Truth.FALSE
        assert (
            result.effective
            == [first, Truth.FALSE, Truth.UNKNOWN, Truth.UNKNOWN, Truth.TRUE][ordinal - 1]
        )
        if ordinal in (3, 4):
            assert result.reason == "interrupt_coverage_uncertain"
        saved.append((f, digest))
        previous = f
    replay, previous = RunState(run_id="coverage-test"), None
    for f, digest in saved:
        replay, _, actual = scalar_interrupt.advance(
            None, projected, {}, deps, replay, previous, f, saved[-1][0].as_of
        )
        assert actual == digest
        previous = f
    assert replay == state


@pytest.mark.parametrize("kind", ["group_condition", "group_member_condition", "group_comparison"])
def test_stateful_group_interrupt_reference_replay(monkeypatch, kind):
    gs, p = definitions(), policy()
    pins = [
        dict(
            group_id=g.group_id,
            group_version=g.version,
            group_checksum=g.checksum(),
            policy_checksum=p.checksum(),
        )
        for g in gs
    ]
    extra = (
        {"metric": "GROUP_AVG_RETURN"}
        if kind != "group_member_condition"
        else {"aggregation": "ALL"}
    )
    if kind == "group_comparison":
        extra["benchmark"] = pins[1]
    raw = graph().model_dump(mode="json")
    raw["nodes"] = [
        node("halt", kind, **pins[0], **extra, threshold="2", trigger="cross_up")
        if n["node_id"] == "halt"
        else n
        for n in raw["nodes"]
    ]
    g = Graph.model_validate(raw)
    with pytest.raises(ValueError, match="stateless"):
        action.stop_graphs(g)
    projected = action.stop_graphs(g, allow_group_stateful=True)["stop"]
    assert action.stateful_stop(projected, {})
    used = gs if kind == "group_comparison" else gs[:1]
    mapping = {(d.group_id, d.version): d for d in used}
    policies = {k: p for k in mapping}
    originals = {}

    def original(_market, definition, saved, info, now):
        assert saved.policy.as_of <= now
        assert saved.permissions == {i: v["permission_version"] for i, v in info.items()}
        return originals[(definition.group_id, saved.policy.as_of)]

    monkeypatch.setattr(group_sequence, "resolve", original)
    monkeypatch.setattr(
        group_sequence,
        "bindings",
        lambda _, d: {m.instrument_id: {"permission_version": 1} for m in d.members},
    )

    def frame(ordinal, seq, value, *, version=None, baseline_revision=0, previous=None):
        e = event(gs, p, seq, value, "0", baseline_revision=baseline_revision)
        frames = []
        for d, s in zip(used, e.snapshots[: len(used)], strict=True):
            ident = d.members[0].instrument_id
            cur, base = s.input_refs[ident]

            def ref(oid, at, ver, ident=ident):
                return PriceRef(
                    series_id=ident.split(":")[1] + "_REGULAR_PRICE",
                    observation_id=oid,
                    revision=1,
                    series_version=ver,
                    permission_version=1,
                    mapping_version=1,
                    source_event_at=at,
                    available_at=at,
                    ingested_at=at,
                    calendar_version=XNYS_VERSION,
                )

            pair = group_sequence.PairRef(
                current=ref(cur, e.evaluation_at, version or seq + 1),
                baseline=ref(base, p.reference_at, 1),
            )
            originals[(d.group_id, e.evaluation_at)] = s
            frames.append(
                group_sequence.Frame(
                    run_id="group-run",
                    request_id="mixed-preview",
                    ordinal=1,
                    approval_hash=g.approval_hash(),
                    group_checksum=d.checksum(),
                    policy=s.policy,
                    permissions={ident: 1},
                    pairs={ident: pair},
                    reason="ready",
                )
            )
        return scalar_interrupt.Frame(
            run_id="group-run",
            stop_id="stop",
            ordinal=ordinal,
            as_of=e.evaluation_at,
            approval_hash=g.approval_hash(),
            authority_hash="a" * 64,
            auth_version=1,
            refs={},
            reason="ready",
            previous_hash=previous,
            groups=tuple(frames),
        )

    first = frame(1, 1, "1")
    initial = RunState(run_id="group-run")

    def step(state, previous, f):
        return scalar_interrupt.advance(
            None,
            projected,
            {},
            {},
            state,
            previous,
            f,
            f.as_of,
            definitions=mapping,
            policies=policies,
        )

    state, low, _ = step(initial, None, first)
    assert low.effective == Truth.UNKNOWN
    high = frame(2, 2, "3")
    assert step(state, first, high)[1].effective == Truth.TRUE
    assert step(state, first, frame(2, 3, "3", version=4))[1].effective != Truth.TRUE
    assert (
        step(state, first, frame(2, 4, "3", version=3, baseline_revision=1))[1].effective
        != Truth.TRUE
    )
    assert step(state, first, frame(2, 12, "3", version=3))[1].effective != Truth.TRUE
    with pytest.raises(store.Conflict, match="source regression"):
        step(state, first, frame(2, 13, "3", version=1))
    with pytest.raises(store.Conflict, match="source binding"):
        step(state, first, high.model_copy(update={"groups": ()}))
    malformed = high.model_copy(
        update={
            "groups": (
                high.groups[0].model_copy(update={"approval_hash": "f" * 64}),
                *high.groups[1:],
            )
        }
    )
    with pytest.raises(store.Conflict, match="group frame binding"):
        step(state, first, malformed)
    unknown = high.model_copy(update={"groups": (), "reason": "unknown"})
    missing_state, missing, _ = step(state, first, unknown)
    assert missing.effective == Truth.UNKNOWN
    assert step(missing_state, unknown, frame(3, 5, "3"))[1].effective != Truth.TRUE
    assert scalar_interrupt.group_identity(first.groups) == scalar_interrupt.group_identity(
        tuple(
            f.model_copy(
                update={
                    "policy": f.policy.model_copy(
                        update={"as_of": f.policy.as_of + timedelta(milliseconds=1)}
                    )
                }
            )
            for f in first.groups
        )
    )
    # No numeric values in the durable checkpoint: both relative pins and
    # individual member memory are restored from the original evidence pool.
    pool = {
        1: scalar_interrupt.resolve(
            None, {}, first, first.as_of, definitions=mapping, policies=policies
        )
    }
    packed = scalar_interrupt.checkpoint.pack(projected, mapping, state, pool)
    assert packed.links
    assert scalar_interrupt.checkpoint.unpack(projected, mapping, packed, pool) == state
    # Legacy scalar frame serialization remains byte-for-byte compatible.
    assert "groups" not in first.model_copy(update={"groups": ()}).model_dump(mode="json")


@pytest.mark.parametrize("kind", ["wait", "timeout", "cooldown", "latch"])
def test_independent_temporal_interrupt_clock(monkeypatch, kind):
    raw = graph().model_dump(mode="json")
    raw["nodes"].extend(
        [
            node(
                "temporal",
                kind,
                **({"hits": 1, "expires_seconds": 2} if kind == "latch" else {"seconds": 2}),
            ),
            node("block", "indicator", series_id="UST_5Y", unit="percent", threshold="100"),
            node("both", "logic", operator="AND"),
        ]
    )
    raw["edges"] = [
        edge("c", "order"),
        edge("halt", "temporal"),
        edge("temporal", "both"),
        edge("block", "both"),
        edge("both", "stop"),
    ]
    g = Graph.model_validate(raw)
    with pytest.raises(ValueError, match="unsupported committed interrupt dependency"):
        action.stop_graphs(g)
    projected = action.stop_graphs(g, allow_temporal=True)["stop"]
    assert action.stateful_stop(projected, {})
    deps = {"UST_5Y": ("percent", 10)}

    def original(_market, ref, unit, ttl, at, now):
        assert 0 <= (at - ref.source_event_at).total_seconds() <= ttl
        return CommittedObservation(
            series_id=ref.series_id,
            observation_id=ref.observation_id,
            unit=unit,
            value="6",
            source_event_at=ref.source_event_at,
            available_at=ref.available_at,
        )

    monkeypatch.setattr(sequence, "scalar_value", original)
    ref = sequence.ScalarRef(
        series_id="UST_5Y",
        series_version=1,
        observation_id="original",
        event_id="event",
        revision=1,
        permission_version=1,
        mapping_version=1,
        source_event_at=NOW,
        available_at=NOW,
        ingested_at=NOW,
        envelope_hash="a" * 64,
        payload_hash="b" * 64,
    )
    first = scalar_interrupt.Frame(
        run_id="temporal",
        stop_id="stop",
        ordinal=1,
        as_of=NOW,
        approval_hash=g.approval_hash(),
        authority_hash="c" * 64,
        auth_version=1,
        refs={"UST_5Y": ref},
        reason="ready",
        previous_hash=None,
    )

    def step(state, previous, frame):
        return scalar_interrupt.advance(
            None, projected, {}, deps, state, previous, frame, frame.as_of
        )

    state, result, _ = step(RunState(run_id="temporal"), None, first)
    assert result.effective == Truth.FALSE
    before = state.memory["temporal"]
    due = first.model_copy(
        update={
            "ordinal": 2,
            "as_of": NOW + timedelta(seconds=2),
            "reason": "clock",
        }
    )
    premature = due.model_copy(update={"as_of": NOW + timedelta(seconds=1)})
    with pytest.raises(store.Conflict, match="invalid interrupt clock frame"):
        step(state, first, premature)
    clocked, result, digest = step(state, first, due)
    assert result.effective != Truth.TRUE
    assert clocked.evaluation_seq == 2
    assert step(state, first, due)[2] == digest
    with pytest.raises(store.Conflict, match="duplicate temporal interrupt observation"):
        step(state, first, due.model_copy(update={"reason": "ready"}))
    with pytest.raises(store.Conflict, match="duplicate temporal interrupt observation"):
        step(
            clocked,
            due,
            due.model_copy(
                update={
                    "ordinal": 3,
                    "as_of": NOW + timedelta(seconds=3),
                    "reason": "ready",
                }
            ),
        )
    after = clocked.memory["temporal"]
    if kind == "latch":
        assert before.hits == 1 and after.hits == 0 and after.expires is None
    else:
        assert before.since == after.since == NOW
    assert not scalar_interrupt.clock.needed(
        projected, clocked, NOW + timedelta(seconds=3), invalidate=False
    )
    pool = {1: scalar_interrupt.resolve(None, deps, first, first.as_of)}
    packed = scalar_interrupt.checkpoint.pack(projected, {}, clocked, pool)
    assert scalar_interrupt.checkpoint.unpack(projected, {}, packed, pool) == clocked
    # Clock cannot introduce a changed observation vector.
    changed_ref = ref.model_copy(
        update={
            "series_version": 2,
            "observation_id": "new",
            "source_event_at": due.as_of,
            "available_at": due.as_of,
            "ingested_at": due.as_of,
        }
    )
    with pytest.raises(store.Conflict, match="invalid interrupt clock frame"):
        step(state, first, due.model_copy(update={"refs": {"UST_5Y": changed_ref}}))
    fresh = due.model_copy(
        update={
            "ordinal": 3,
            "as_of": NOW + timedelta(seconds=3),
            "reason": "ready",
            "refs": {"UST_5Y": changed_ref},
        }
    )
    refreshed, result, _ = step(clocked, due, fresh)
    assert result.effective == Truth.FALSE
    if kind == "latch":
        assert refreshed.memory["temporal"].hits == 0  # no false -> true rearm


def test_independent_speed_interrupt_prior_binding_and_expiry():
    definition = definitions()[0]
    p = policy()
    raw = graph().model_dump(mode="json")
    raw["nodes"] = [
        node(
            "halt",
            "group_condition",
            group_id=definition.group_id,
            group_version=definition.version,
            group_checksum=definition.checksum(),
            policy_checksum=p.checksum(),
            metric="GROUP_RETURN_SPEED",
            threshold="100",
        )
        if n["node_id"] == "halt"
        else n
        for n in raw["nodes"]
    ]
    g = Graph.model_validate(raw)
    with pytest.raises(ValueError, match="stateless"):
        action.stop_graphs(g)
    projected = action.stop_graphs(g, allow_group_stateful=True)["stop"]
    assert action.stateful_stop(projected, {})  # level speed still needs replay
    ident = definition.members[0].instrument_id

    def ref(key, version, at):
        return PriceRef(
            series_id="NVDA_REGULAR_PRICE",
            observation_id=key,
            revision=1,
            series_version=version,
            permission_version=1,
            mapping_version=1,
            source_event_at=at,
            available_at=at,
            ingested_at=at,
            calendar_version=XNYS_VERSION,
        )

    baseline = ref("base", 1, p.reference_at)

    def frame(ordinal, second, version, *, current=None, base=baseline):
        at = NOW + timedelta(seconds=second)
        gf = group_sequence.Frame(
            run_id="speed",
            request_id="mixed-preview",
            ordinal=1,
            approval_hash=g.approval_hash(),
            group_checksum=definition.checksum(),
            policy=p.model_copy(update={"as_of": at}),
            permissions={ident: 1},
            pairs={
                ident: group_sequence.PairRef(
                    current=current or ref(f"price-{version}", version, at),
                    baseline=base,
                )
            },
            reason="ready",
        )
        return scalar_interrupt.Frame(
            run_id="speed",
            stop_id="stop",
            ordinal=ordinal,
            as_of=at,
            approval_hash=g.approval_hash(),
            authority_hash="a" * 64,
            auth_version=1,
            refs={},
            groups=(gf,),
            reason="ready",
            previous_hash=None,
        )

    first = frame(1, 1, 2)
    second = frame(2, 2, 3)
    bound = scalar_interrupt.attach_speed(projected, {}, first, second, gap=False)
    assert bound.groups[0].speed_prior == group_sequence.SpeedPrior(
        as_of=first.as_of,
        pairs=first.groups[0].pairs,
    )
    assert scalar_interrupt.attach_speed(projected, {}, None, bound, gap=True) == second
    current = second.groups[0].pairs[ident].current
    repeated = frame(3, 3, 3, current=current)
    assert (
        scalar_interrupt.attach_speed(projected, {}, bound, repeated, gap=False)
        .groups[0]
        .speed_prior
        == bound.groups[0].speed_prior
    )
    expired = frame(3, 12, 3, current=current)
    assert scalar_interrupt.speed_expired(bound, expired.groups)
    assert scalar_interrupt.attach_speed(projected, {}, bound, expired, gap=False) == expired
    assert not scalar_interrupt.speed_expired(bound, repeated.groups)
    skipped = frame(3, 3, 5)
    assert scalar_interrupt.group_gap(bound, skipped)
    assert scalar_interrupt.attach_speed(projected, {}, bound, skipped, gap=True) == skipped
    changed_base = frame(3, 3, 4, base=ref("corrected-base", 1, p.reference_at))
    assert scalar_interrupt.group_gap(bound, changed_base)
    assert (
        scalar_interrupt.attach_speed(projected, {}, bound, changed_base, gap=True) == changed_base
    )
    # A plausible, numerically resolvable speed prior with a different
    # predecessor time must still be rejected by independent replay.
    e = event(definitions(), p, 1, "0", "0").snapshots[0]
    state, low, _ = scalar_interrupt.advance(
        None,
        projected,
        {},
        {},
        RunState(run_id="speed"),
        None,
        first,
        first.as_of,
        evidence=((), (e,)),
        definitions={(definition.group_id, definition.version): definition},
    )
    assert low.effective == Truth.UNKNOWN
    e2 = event(definitions(), p, 2, "1", "0").snapshots[0]
    bad_prior = bound.groups[0].speed_prior.model_copy(
        update={"as_of": first.as_of - timedelta(milliseconds=1)}
    )
    forged = bound.model_copy(
        update={"groups": (bound.groups[0].model_copy(update={"speed_prior": bad_prior}),)}
    )
    with pytest.raises(store.Conflict, match="speed predecessor binding"):
        scalar_interrupt.advance(
            None,
            projected,
            {},
            {},
            state,
            first,
            forged,
            forged.as_of,
            evidence=((), (e2,)),
        )
