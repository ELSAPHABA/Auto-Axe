"""Managed mixed market reentry preserves proof without opening admission."""

from datetime import timedelta
from types import SimpleNamespace

import pytest
from test_workflow_core import edge, node
from test_workflow_group_speed import frame as group_frame
from test_workflow_intraday_market import NOW
from test_workflow_mixed_preview import definitions, event, mixed_graph, policy

from autoaxe.domain.workflow_core import Graph, RunState
from autoaxe.infrastructure import workflow_mixed_sequence as seq
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy
from autoaxe.infrastructure.workflow_store import Imported


@pytest.mark.parametrize(
    ("age", "version", "baseline", "scalar_gap", "hard", "blocked", "clock_case"),
    [
        pytest.param(10, 3, 1, False, False, False, None, id="exact-ttl"),
        pytest.param(11, 3, 1, False, False, True, None, id="group-ttl-only"),
        pytest.param(11, 4, 1, False, True, True, None, id="revision-skip"),
        pytest.param(11, 3, 2, False, True, True, None, id="baseline-correction"),
        pytest.param(10, 3, 1, True, True, True, None, id="scalar-ttl-still-hard"),
        pytest.param(11, 3, 1, False, False, True, "quiet", id="clock-first-replacement"),
        pytest.param(11, 4, 1, False, True, True, "version", id="clock-first-version-gap"),
        pytest.param(11, 3, 2, False, True, True, "baseline", id="clock-first-correction"),
        pytest.param(11, 3, 1, False, True, True, "pending", id="clock-first-pending"),
        pytest.param(11, 3, 1, False, True, True, "expiry", id="clock-first-expiry-due"),
        pytest.param(11, 3, 1, False, True, True, "timer", id="clock-first-only-wait-due"),
        pytest.param(11, 3, 1, False, True, True, "expiry-pending", id="clock-due-with-pending"),
        pytest.param(11, 3, 1, False, True, True, "expiry-action", id="clock-due-action-lane"),
        pytest.param(11, 3, 1, False, True, True, "expiry-stale", id="clock-due-stale-worker"),
        pytest.param(11, 4, 1, False, True, True, "expiry-version", id="clock-due-series-jump"),
        pytest.param(
            11, 3, 2, False, True, True, "expiry-baseline", id="clock-due-baseline-correction"
        ),
        pytest.param(11, 3, 1, False, True, True, "stale", id="clock-first-stale-poll"),
        pytest.param(11, 3, 1, False, True, True, "action", id="clock-first-action-mode"),
        pytest.param(11, 3, 1, False, True, True, "skew", id="clock-first-cross-group-skew"),
        pytest.param(11, 3, 1, False, True, True, "missing", id="clock-first-incomplete"),
        pytest.param(11, 3, 1, False, True, True, "metric", id="clock-first-undefined-metric"),
        pytest.param(10, 3, 1, False, False, False, "boundary", id="clock-first-exact-ttl"),
        pytest.param(
            11,
            3,
            1,
            False,
            False,
            True,
            "refresh-before-deadline",
            id="refresh-before-deadline-input-gap",
        ),
        pytest.param(
            11, 3, 1, False, False, True, "refresh-deadline", id="refresh-exact-deadline-input-gap"
        ),
        pytest.param(
            11, 3, 1, False, False, True, "refresh-deadline-rewind", id="refresh-sticky-deadline"
        ),
        pytest.param(
            11,
            3,
            1,
            False,
            False,
            True,
            "refresh-stop-uncertain",
            id="refresh-deadline-stop-uncertain",
        ),
    ],
)
def test_automatic_market_reentry(
    monkeypatch, age, version, baseline, scalar_gap, hard, blocked, clock_case
):
    groups, p = definitions(), policy()
    graph = mixed_graph(groups, p)
    if scalar_gap:
        raw = graph.model_dump(mode="json")
        next(n for n in raw["nodes"] if n["node_id"] == "scalar")["config"]["freshness_seconds"] = 2
        graph = Graph.model_validate(raw)
    if clock_case == "metric":
        raw = graph.model_dump(mode="json")
        rel = next(n for n in raw["nodes"] if n["node_id"] == "relative")
        rel["node_type"] = "group_condition"
        rel["config"].pop("benchmark")
        rel["config"]["metric"] = "GROUP_AVG_UP_RETURN"
        graph = Graph.model_validate(raw)
    if clock_case and clock_case.startswith("expiry"):
        raw = graph.model_dump(mode="json")
        cfg = next(n for n in raw["nodes"] if n["node_id"] == "latch")["config"]
        cfg.update(hits=1, expires_seconds=2)
        graph = Graph.model_validate(raw)
    if clock_case == "timer":
        raw = graph.model_dump(mode="json")
        raw["nodes"].append(node("wait", "wait", seconds=2))
        raw["edges"].append(edge("scalar", "wait"))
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
        for idx, (g, snapshot) in enumerate(zip(groups, e.snapshots, strict=True)):
            ident = g.members[0].instrument_id
            members = pairs
            member_at = sample_at
            if clock_case == "skew" and ordinal == 2 and idx:
                member_at += timedelta(seconds=6)
                members = group_frame(
                    rev, as_of, stamp=member_at, baseline_version=baseline_version
                )
            pair = members.pairs[ident]
            if clock_case and ordinal == 2:
                pair = pair.model_copy(
                    update={
                        "current": pair.current.model_copy(
                            update={
                                "available_at": as_of,
                                "ingested_at": as_of,
                            }
                        )
                    }
                )
            if clock_case == "metric" and idx == 0:
                snapshot = snapshot.model_copy(
                    update={
                        "metrics": {
                            **snapshot.metrics,
                            "GROUP_AVG_UP_RETURN": "3" if ordinal == 1 else None,
                        }
                    }
                )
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
                        "source_times": {ident: member_at},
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
    if clock_case:
        current = current.model_copy(update={"scalars": first.scalars})
        pool[2] = (pool[1][0], pool[2][1])
        if clock_case == "missing":
            current = current.model_copy(update={"reason": "unknown", "scalars": {}, "groups": ()})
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
    monkeypatch.setattr(
        seq,
        "capture_frame",
        lambda _payload, _run, request, *_: current.model_copy(update={"request_id": request}),
    )
    monkeypatch.setattr(
        seq,
        "resolve",
        lambda _market, _payload, frame, _now: (
            pool[frame.ordinal] if frame.reason == "ready" else ((), ())
        ),
    )
    monkeypatch.setattr(
        seq.readiness, "clock_recent", lambda *_: clock_case not in {"stale", "expiry-stale"}
    )
    monkeypatch.setattr(seq.store, "db_now", lambda *_: current.as_of)
    monkeypatch.setattr(seq.refresh, "pending", lambda *_: None)
    monkeypatch.setattr(seq.refresh, "queue", lambda *_args, **_kw: queued.append(True))
    monkeypatch.setattr(seq.actions, "observe", lambda *_args, **_kw: observed.append(True))
    monkeypatch.setattr(seq.actions, "decisions_at", lambda *_: ())
    if clock_case and clock_case.startswith("refresh-"):
        before_deadline = clock_case == "refresh-before-deadline"
        stop_clear = clock_case != "refresh-stop-uncertain"
        pending = seq.refresh.Generation(
            generation="c" * 64,
            parent_ordinal=first.ordinal,
            frame_hash=first_result.frame_hash,
            epoch=first_state.reset_epoch,
            targets=("UST_10Y",),
            created_at=first.as_of,
            deadline_at=current.as_of + timedelta(microseconds=int(before_deadline)),
        )
        deps = seq.mixed.contracts(payload, first.policies)[2]
        assert seq.continuity_gap(first, current, deps)
        assert not seq.continuity_gap(first, current, deps, include_group_ttl=False)
        outcomes = []
        original_progress = seq.refresh.progress
        progress_calls = []

        def progress(*args):
            progress_calls.append(True)
            status = "ready" if before_deadline else original_progress(*args)
            if clock_case == "refresh-deadline-rewind":
                assert status == "deadline"
                monkeypatch.setattr(
                    seq.store, "db_now", lambda *_: current.as_of - timedelta(microseconds=1)
                )
            return status

        monkeypatch.setattr(seq.refresh, "pending", lambda *_: pending)
        monkeypatch.setattr(seq.refresh, "progress", progress)
        monkeypatch.setattr(seq, "read_witnesses", lambda *_: [])
        monkeypatch.setattr(seq.refresh, "finish", lambda *args: outcomes.append(args[2:]))
        monkeypatch.setattr(seq.actions, "complete", lambda *_args, **_kwargs: None)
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
            action_mode=not stop_clear,
            now=current.as_of,
            target=None,
            independent=(stop_clear, False, None, pin),
            body=None,
            clock_only=False,
            automatic=True,
            dispatch_writer=None,
            poll_scope="fixture",
            refresh_series=frozenset({"UST_10Y"}),
            initial_enrollment_scope=None,
        )
        assert result and result.reason == "unknown" and not result.source_quality_ok
        assert not result.execution_allowed and not queued and not observed
        assert (
            len(writes) == 1 and not writes[0][5].obj["groups"] and not writes[0][5].obj["scalars"]
        )
        assert bool(progress_calls) is stop_clear
        expected = {
            "refresh-before-deadline": "input_discontinuity",
            "refresh-deadline": "deadline",
            "refresh-deadline-rewind": "deadline",
            "refresh-stop-uncertain": "stop_uncertain",
        }[clock_case]
        assert outcomes == [(pending, "rejected", expected, 2)]
        return
    if clock_case:
        if clock_case and (clock_case.startswith("expiry") or clock_case == "timer"):
            assert seq.clock.needed(graph, first_state, current.as_of, invalidate=False)
        candidate = seq.mixed.Capture(
            evidence=[],
            observations=list(pool[2][0]),
            snapshots=list(pool[2][1]),
            scalar_status={},
            group_status=[],
        )
        if clock_case in {"pending", "expiry-pending"}:
            pending = SimpleNamespace(
                parent_ordinal=first.ordinal,
                epoch=first_state.reset_epoch,
                deadline_at=current.as_of + timedelta(seconds=30),
            )
            monkeypatch.setattr(seq.refresh, "pending", lambda *_: pending)
            monkeypatch.setattr(seq, "read_witnesses", lambda *_: ())
            monkeypatch.setattr(seq, "record_witness", lambda *_: pytest.fail("stale witness"))
        tick = seq.replay_ordinary(
            SimpleNamespace(execute=execute),
            None,
            "owner",
            run,
            "digest",
            1,
            "clock-probe",
            payload=payload,
            fixture=state,
            append=True,
            managed=(1, seq.readiness.policy_hash(first.policies)),
            action_mode=clock_case in {"action", "expiry-action"},
            now=current.as_of,
            target=None,
            independent=(True, False, candidate, pin),
            body=None,
            clock_only=True,
            automatic=False,
            dispatch_writer=None,
            poll_scope="fixture",
            refresh_series=frozenset(),
            initial_enrollment_scope=None,
        )
        assert not queued and not observed
        if clock_case in {"quiet", "boundary"}:
            assert tick is None and not writes
        elif clock_case == "expiry":
            assert tick is not None and tick.reason == "clock"
            assert tick.nodes["latch"].reason == "mixed_clock_latch_expired"
            assert tick.nodes["relative"].reason == "clock_only"
            assert len(writes) == 1 and "invalidate" not in writes[0][5].obj
            saved = writes[0][5].obj
            assert saved["scalars"] == {} and saved["groups"] == []
            assert saved["clock_ttl_proof"] == {
                "schema_version": 1,
                "prior_ordinal": 1,
                "prior_frame_hash": first_result.frame_hash,
                "pairs": [g.model_dump(mode="json")["pairs"] for g in current.groups],
            }
            assert not tick.source_quality_ok and not tick.execution_allowed
            assert all(not n.input_refs and n.effective != "TRUE" for n in tick.nodes.values())
            stored = seq.Frame.model_validate(saved)
            replayed_state, replayed = seq.step(
                None, payload, first_state, stored, current.as_of, evidence=((), ()), previous=first
            )
            assert replayed.result_hash == tick.result_hash == writes[0][7]
            assert replayed_state.memory["latch"].hits == 0
            assert replayed_state.watermarks == first_state.watermarks
            assert replayed_state.memory.get("relative") == first_state.memory.get("relative")
            proof = stored.clock_ttl_proof
            assert proof is not None
            wrong_hash = proof.model_copy(update={"prior_frame_hash": "0" * 64})
            with pytest.raises(seq.store.Conflict, match="mixed clock TTL proof binding"):
                seq.clock_ttl_candidate(
                    payload, stored.model_copy(update={"clock_ttl_proof": wrong_hash}), first
                )
            refresh_parent = first.model_copy(update={"refresh_generation": "b" * 64})
            refresh_proof = proof.model_copy(
                update={
                    "prior_frame_hash": seq.canonical_sha256(refresh_parent.model_dump(mode="json"))
                }
            )
            with pytest.raises(seq.store.Conflict, match="mixed clock TTL proof binding"):
                seq.clock_ttl_candidate(
                    payload,
                    stored.model_copy(update={"clock_ttl_proof": refresh_proof}),
                    refresh_parent,
                )
            with pytest.raises(seq.store.Conflict, match="invalid mixed clock TTL proof shape"):
                seq.clock_ttl_candidate(
                    payload, stored.model_copy(update={"invalidate": True}), first
                )
            return
        else:
            assert tick is not None and tick.reason == "clock"
            assert len(writes) == 1 and writes[0][5].obj["invalidate"] is True
            assert "clock_ttl_proof" not in writes[0][5].obj
            assert not tick.source_quality_ok and not tick.execution_allowed
            write = writes[0]
            saved_clock = seq.checked_frame(
                (write[1], write[2], write[3], write[4], write[5].obj, write[6], write[7]), run, 1
            )
            assert saved_clock.invalidate and not saved_clock.scalars and not saved_clock.groups
            legacy_state, legacy_result = seq.step(
                None, payload, first_state, saved_clock, current.as_of, evidence=((), ())
            )
            assert not legacy_state.memory and not legacy_state.children
            assert legacy_result.result_hash == tick.result_hash == write[7]
            return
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
