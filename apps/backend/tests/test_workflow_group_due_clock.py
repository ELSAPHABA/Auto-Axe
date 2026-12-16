"""Group due Clock proof never turns a candidate into evaluated market data."""

from datetime import timedelta

import pytest
from test_workflow_core import edge, node
from test_workflow_group_sequence import pinned_graph
from test_workflow_group_speed import frame as group_frame
from test_workflow_intraday_market import NOW, group

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import CommittedGroupSnapshot, Graph, RunState, Truth
from autoaxe.infrastructure import workflow_group_sequence as sequence
from autoaxe.infrastructure import workflow_store as store


def snapshot(definition, frame, value="3"):
    return CommittedGroupSnapshot(
        group_id=definition.group_id,
        version=definition.version,
        group_checksum=definition.checksum(),
        policy=frame.policy,
        input_refs={
            k: (p.current.observation_id, p.baseline.observation_id) for k, p in frame.pairs.items()
        },
        source_times={k: p.current.source_event_at for k, p in frame.pairs.items()},
        returns=dict.fromkeys(frame.pairs, value),
        metrics={"GROUP_AVG_RETURN": value},
    )


def history_row(frame, result):
    return (
        frame.ordinal,
        frame.request_id,
        1,
        frame.policy.as_of,
        frame.model_dump(mode="json"),
        result.frame_hash,
        result.result_hash,
    )


@pytest.fixture
def due_case():
    definition = group()
    old = group_frame(2, NOW + timedelta(seconds=8), stamp=NOW)
    clock_at = NOW + timedelta(seconds=11)
    raw = pinned_graph(definition, old.policy).model_dump(mode="json")
    next(n for n in raw["nodes"] if n["node_id"] == "cross")["config"]["trigger"] = "level"
    raw["nodes"].append(node("due", "latch", hits=1, expires_at=clock_at.isoformat()))
    raw["edges"].append(edge("cross", "due"))
    graph = Graph.model_validate(raw)
    payload = store.Imported(graph=graph, groups=(definition,))
    old = old.model_copy(update={"ordinal": 1, "approval_hash": graph.approval_hash()})
    current = group_frame(3, clock_at, stamp=NOW + timedelta(seconds=10))
    current = current.model_copy(update={"approval_hash": graph.approval_hash()})
    state, seed = sequence.step(
        payload, definition, RunState(run_id=old.run_id), old, snapshot(definition, old)
    )
    proof = sequence.ClockTTLProof(
        schema_version=1,
        prior_ordinal=old.ordinal,
        prior_frame_hash=seed.frame_hash,
        pairs=current.pairs,
    )
    frame = old.model_copy(
        update={
            "ordinal": 2,
            "request_id": "due-clock",
            "policy": current.policy,
            "reason": "clock",
            "pairs": {},
            "clock_ttl_proof": proof,
        }
    )
    return payload, definition, old, state, seed, current, frame


def test_due_group_clock_proof_preserves_latch_dedup_without_market_hit(due_case):
    payload, definition, old, state, seed, current, frame = due_case
    assert state.memory["due"].expires == frame.policy.as_of
    assert state.memory["latch"].hits == 1 and not state.memory["latch"].armed
    after, tick = sequence.step(payload, definition, state, frame, None, previous=old)
    assert tick.nodes["due"].reason == "group_clock_latch_expired"
    assert after.memory["due"].hits == 0 and not after.memory["due"].armed
    assert after.memory["latch"] == state.memory["latch"]
    assert after.watermarks == state.watermarks
    assert not tick.source_quality_ok and not tick.execution_allowed
    assert all(not r.input_refs and r.effective != Truth.TRUE for r in tick.nodes.values())
    assert not frame.pairs and frame.invalidate is None
    assert sequence.checked_frame(history_row(frame, tick), old.run_id, 1) == frame

    ready = current.model_copy(
        update={
            "policy": current.policy.model_copy(
                update={"as_of": current.policy.as_of + timedelta(milliseconds=1)}
            )
        }
    )
    final, result = sequence.step(payload, definition, after, ready, snapshot(definition, ready))
    assert result.nodes["latch"].hits == 1
    assert final.memory["latch"].last_ref == state.memory["latch"].last_ref
    assert result.nodes["due"].effective == Truth.FALSE

    legacy = frame.model_copy(update={"clock_ttl_proof": None, "invalidate": True})
    legacy_state, legacy_result = sequence.step(payload, definition, state, legacy, None)
    assert "clock_ttl_proof" not in legacy.model_dump(mode="json")
    assert "clock_ttl_proof" not in old.model_dump(mode="json")
    assert seed.frame_hash == canonical_sha256(old.model_dump(mode="json"))
    assert not legacy_state.memory
    assert legacy_result.nodes["due"].reason == "group_clock_input_invalidated"
    assert sequence.checked_frame(history_row(legacy, legacy_result), old.run_id, 1) == legacy


@pytest.mark.parametrize("case", ["wrong-hash", "wrong-ordinal", "hard-flag", "early", "not-clock"])
def test_bad_group_clock_proof_does_not_fall_back_to_unproved_continuity(due_case, case):
    payload, definition, old, state, _, _, frame = due_case
    proof = frame.clock_ttl_proof
    assert proof is not None
    match = "group clock TTL proof"
    if case == "wrong-hash":
        frame = frame.model_copy(
            update={"clock_ttl_proof": proof.model_copy(update={"prior_frame_hash": "0" * 64})}
        )
    elif case == "wrong-ordinal":
        frame = frame.model_copy(update={"ordinal": 3})
    elif case == "hard-flag":
        frame = frame.model_copy(update={"invalidate": True})
    elif case == "not-clock":
        frame = frame.model_copy(update={"reason": "ready"})
    else:
        frame = frame.model_copy(
            update={
                "policy": frame.policy.model_copy(
                    update={"as_of": frame.policy.as_of - timedelta(milliseconds=1)}
                )
            }
        )
        match = "requires a same-session latch deadline"
    with pytest.raises(store.Conflict, match=match):
        sequence.step(payload, definition, state, frame, None, previous=old)


def test_group_anchor_revalidates_interior_clock_proof_without_pooling_it(monkeypatch, due_case):
    payload, definition, old, state, seed, current, frame = due_case
    after, tick = sequence.step(payload, definition, state, frame, None, previous=old)
    ready = current.model_copy(
        update={
            "policy": current.policy.model_copy(
                update={"as_of": current.policy.as_of + timedelta(milliseconds=1)}
            )
        }
    )
    older_input, ready_input = snapshot(definition, old), snapshot(definition, ready)
    final, result = sequence.step(payload, definition, after, ready, ready_input)
    entries = [(old, seed), (frame, tick), (ready, result)]
    rows = [history_row(f, r) for f, r in entries]
    chain = sequence.chain_start(None)
    for f, r in entries:
        chain = sequence.chain_next(chain, f.ordinal, r.frame_hash, r.result_hash)
    anchor = sequence.build_anchor(
        payload,
        definition,
        final,
        {1: older_input, 3: ready_input},
        ready,
        result,
        0,
        None,
        chain,
        ready,
    )
    resolved = []
    monkeypatch.setattr(sequence, "read_anchor", lambda *_: None)
    monkeypatch.setattr(sequence, "history_rows", lambda _mode, _run, lo, hi: rows[lo:hi])

    def resolve_original(_market, _group, origin, _info, _now):
        assert origin.reason == "ready" and origin.clock_ttl_proof is None
        resolved.append(origin.request_id)
        if origin.request_id == frame.request_id:
            assert origin.pairs == current.pairs and origin.policy == frame.policy
        return snapshot(definition, origin)

    monkeypatch.setattr(sequence, "resolve", resolve_original)
    restored, pool, tip, last_ready = sequence.restore_anchor(
        None, None, payload, definition, anchor, 1, {}, ready.policy.as_of
    )
    assert restored == final and tip == last_ready == ready
    assert set(resolved) == {old.request_id, frame.request_id, ready.request_id}
    assert 2 not in pool and anchor.last_ready_ordinal == 3

    def missing_original(*args):
        if args[2].request_id == frame.request_id:
            raise store.Conflict("group original reference changed")
        return resolve_original(*args)

    monkeypatch.setattr(sequence, "resolve", missing_original)
    with pytest.raises(store.Conflict, match="original reference changed"):
        sequence.restore_anchor(None, None, payload, definition, anchor, 1, {}, ready.policy.as_of)
