"""Managed mixed market reentry preserves proof without opening admission."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_workflow_group_speed import frame as group_frame
from test_workflow_intraday_market import NOW
from test_workflow_mixed_preview import definitions, event, mixed_graph, policy

from autoaxe.domain.workflow_core import Graph, RunState
from autoaxe.infrastructure import workflow_mixed_sequence as seq
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy
from autoaxe.infrastructure.workflow_store import Imported


@pytest.mark.parametrize(
    ("age", "version", "baseline", "scalar_gap", "hard", "blocked"),
    [
        pytest.param(10, 3, 1, False, False, False, id="exact-ttl"),
        pytest.param(11, 3, 1, False, False, True, id="group-ttl-only"),
        pytest.param(11, 4, 1, False, True, True, id="revision-skip"),
        pytest.param(11, 3, 2, False, True, True, id="baseline-correction"),
        pytest.param(10, 3, 1, True, True, True, id="scalar-ttl-still-hard"),
    ],
)
def test_automatic_market_reentry(monkeypatch, age, version, baseline, scalar_gap, hard, blocked):
    groups, p = definitions(), policy()
    graph = mixed_graph(groups, p)
    if scalar_gap:
        raw = graph.model_dump(mode="json")
        next(n for n in raw["nodes"] if n["node_id"] == "scalar")["config"]["freshness_seconds"] = 2
        graph = Graph.model_validate(raw)
    payload = Imported(graph=graph, groups=groups)
    body = MixedPreviewInput(
        policies=tuple(
            PinnedPolicy(group_id=g.group_id, version=g.version, policy=p) for g in groups
        )
    )
    run, pin = "market-resume", "a" * 64
    pool = {}

    def ready(ordinal, at, stamp, rev, baseline_version):
        e = event(groups, p, at, "3", "1")
        as_of = e.evaluation_at
        sample_at = NOW + timedelta(seconds=stamp)
        obs = e.observations[0]
        if ordinal == 1 and scalar_gap:
            prior = as_of - timedelta(seconds=1)
            obs = obs.model_copy(update={"source_event_at": prior, "available_at": prior})
        scalar = seq.ScalarRef(
            series_id=obs.series_id,
            series_version=ordinal,
            observation_id=obs.observation_id,
            event_id=f"event-{ordinal}",
            revision=1,
            permission_version=1,
            mapping_version=1,
            source_event_at=obs.source_event_at,
            available_at=obs.available_at,
            ingested_at=obs.available_at,
            envelope_hash="1" * 64,
            payload_hash="2" * 64,
        )
        pairs = group_frame(rev, as_of, stamp=sample_at, baseline_version=baseline_version)
        frames, snapshots = [], []
        for g, snapshot in zip(groups, e.snapshots, strict=True):
            ident = g.members[0].instrument_id
            pair = pairs.pairs[ident]
            frames.append(
                pairs.model_copy(
                    update={
                        "group_checksum": g.checksum(),
                        "pairs": {ident: pair},
                        "permissions": {ident: 1},
                    }
                )
            )
            snapshots.append(
                snapshot.model_copy(
                    update={
                        "source_times": {ident: sample_at},
                        "input_refs": {
                            ident: (pair.current.observation_id, pair.baseline.observation_id)
                        },
                    }
                )
            )
        pool[ordinal] = ((obs,), tuple(snapshots))
        return seq.Frame(
            run_id=run,
            request_id=f"request-{ordinal}",
            ordinal=ordinal,
            approval_hash=graph.approval_hash(),
            as_of=as_of,
            policies=seq.normalized(body, as_of),
            authority_hash=pin,
            scalars={scalar.series_id: scalar},
            groups=tuple(frames),
            reason="ready",
        )

    first = ready(1, 8, 0, 2, 1)
    current = ready(2, age, 5, version, baseline)
    state = RunState(run_id=run)
    first_state, first_result = seq.step(
        None, payload, state, first, current.as_of, evidence=pool[1]
    )
    assert first_state.memory["latch"].hits == 1
    row = (
        1,
        first.request_id,
        1,
        first.as_of,
        first.model_dump(mode="json"),
        first_result.frame_hash,
        first_result.result_hash,
    )
    writes, queued, observed = [], [], []

    def execute(query, params):
        if query.startswith("SELECT count(*)"):
            return SimpleNamespace(fetchone=lambda: (1, 1, 1, 1))
        assert "INSERT INTO workflow.committed_mixed_history" in query
        writes.append(params)
        return None

    monkeypatch.setattr(seq, "read_anchor", lambda *_: None)
    monkeypatch.setattr(seq, "history_rows", lambda *_args, **_kw: [row])
    monkeypatch.setattr(seq, "authority", lambda *_: pin)
    monkeypatch.setattr(seq, "capture_frame", lambda *_: current)
    monkeypatch.setattr(seq, "resolve", lambda _market, _payload, frame, _now: pool[frame.ordinal])
    monkeypatch.setattr(seq.readiness, "clock_recent", lambda *_: True)
    monkeypatch.setattr(seq.store, "db_now", lambda *_: current.as_of)
    monkeypatch.setattr(seq.refresh, "pending", lambda *_: None)
    monkeypatch.setattr(seq.refresh, "queue", lambda *_args, **_kw: queued.append(True))
    monkeypatch.setattr(seq.actions, "observe", lambda *_args, **_kw: observed.append(True))
    monkeypatch.setattr(seq.actions, "decisions_at", lambda *_: ())
    result = seq.replay_ordinary(
        SimpleNamespace(execute=execute),
        None,
        "owner",
        run,
        "digest",
        1,
        current.request_id,
        payload=payload,
        fixture=state,
        append=True,
        managed=(1, seq.readiness.policy_hash(first.policies)),
        action_mode=True,
        now=current.as_of,
        target=None,
        independent=(True, False, None, pin),
        body=None,
        clock_only=False,
        automatic=True,
        dispatch_writer=None,
        poll_scope="fixture",
        refresh_series=frozenset(),
        initial_enrollment_scope=None,
    )
    assert result is not None and result.source_quality_ok and not result.execution_allowed
    assert len(writes) == 1
    write = writes[0]
    saved = seq.checked_frame(
        (write[1], write[2], write[3], write[4], write[5].obj, write[6], write[7]), run, 1
    )
    assert saved.discontinuity is hard
    deps = seq.mixed.contracts(payload, first.policies)[2]
    assert seq.continuity_gap(first, current, deps) is blocked
    assert bool(queued) is (not blocked)
    assert bool(observed) is (not blocked)

    definitions_by_key = {(g.group_id, g.version): g for g in groups}
    checkpoint = seq.checkpoint.pack(graph, definitions_by_key, first_state, {1: pool[1]})
    restored = seq.checkpoint.unpack(graph, definitions_by_key, checkpoint, {1: pool[1]})
    assert restored == first_state
    later, replayed = seq.step(None, payload, restored, saved, current.as_of, evidence=pool[2])
    assert replayed.result_hash == result.result_hash == write[7]
    assert (later.memory["latch"].last_ref != first_state.memory["latch"].last_ref) is hard
    assert later.memory["latch"].hits == 1

    # A recorded legacy hard marker must still clear memory on replay.
    legacy = saved.model_copy(update={"discontinuity": True})
    old_state, old_result = seq.step(
        None, payload, restored, legacy, current.as_of, evidence=pool[2]
    )
    assert old_state.memory["latch"].last_ref != first_state.memory["latch"].last_ref
    assert (old_result.result_hash == replayed.result_hash) is hard
