"""Session-time condition transitions, gaps and reference-only result projection."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import child_graph, edge, graph_data, node

from autoaxe.application.workflow_refresh import Dispatch
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import CommittedObservation, Graph, RunState, Truth
from autoaxe.infrastructure import collection_provenance as provenance
from autoaxe.infrastructure import workflow_ingress_evaluation as evaluation
from autoaxe.infrastructure import workflow_ingress_refresh as refresh
from autoaxe.infrastructure.workflow_ingress_evaluation import Frame, FramePoint, step
from autoaxe.infrastructure.workflow_mixed_refresh import Generation
from autoaxe.infrastructure.workflow_store import Conflict, Imported


def test_deferred_refresh_selection_is_ordered_unique_and_bounded():
    at = datetime(2026, 11, 25, 16, tzinfo=UTC)
    group = evaluation.DeferredHitGroup(
        ordinal=2, frame_hash="1" * 64, keys=("2" * 64,), targets=("UST_5Y",)
    )
    other = group.model_copy(update={"ordinal": 3, "keys": ("3" * 64,)})
    frame = Frame(
        run_id="run",
        ordinal=4,
        as_of=at,
        approval_hash="4" * 64,
        points={},
        refresh_generation="5" * 64,
        deferred_refresh=(group, other),
    )
    assert refresh.deferred_selection(frame) == ({"2" * 64, "3" * 64}, {"UST_5Y"})
    assert "deferred_refresh" not in frame.model_copy(update={"deferred_refresh": None}).model_dump(
        mode="json"
    )
    for groups in (
        (other, group),
        (group, group),
        (group, other.model_copy(update={"keys": group.keys})),
    ):
        with pytest.raises(ValueError, match="order or duplicate"):
            refresh.deferred_selection(frame.model_copy(update={"deferred_refresh": groups}))
    first = group.model_copy(update={"keys": tuple(f"{i:064x}" for i in range(300))})
    with pytest.raises(ValueError, match="capacity"):
        refresh.deferred_selection(frame.model_copy(update={"deferred_refresh": (first, other)}))


def test_admitted_collection_origin_binds_job_and_original(monkeypatch):
    base = datetime(2026, 11, 25, 16, tzinfo=UTC)
    sid = "UST_5Y"
    generation = Generation(
        generation="1" * 64,
        parent_ordinal=2,
        frame_hash="2" * 64,
        epoch=0,
        targets=(sid,),
        created_at=base,
        deadline_at=base + timedelta(seconds=60),
    )
    admitted_at = base + timedelta(seconds=1)
    followup = base + timedelta(seconds=5)
    ref = Dispatch(
        series_id=sid,
        source_id="yfinance",
        permission_version=2,
        mapping_version=1,
        decision="coalesced",
        job_id="job-1",
    )
    original = provenance.Original(
        series_version=4,
        event_id="event-4",
        observation_id="obs-4",
        envelope_hash="3" * 64,
    )
    proof = provenance.Result(
        job_id="job-1",
        series_id=sid,
        source_id="yfinance",
        owner_ref="poll:yfinance",
        attempt=1,
        permission_version=2,
        mapping_version=1,
        finished_at=base + timedelta(seconds=4),
        before_version=3,
        after_version=4,
        candidate_count=1,
        originals=(original,),
    )
    saved = {
        **original.model_dump(),
        "series_id": sid,
        "permission_version": 2,
        "mapping_version": 1,
    }
    independent = {**saved, "series_version": 3, "event_id": "event-3"}

    class Market:
        admission = ref.model_dump(mode="json"), admitted_at

        def execute(self, _query, params):
            assert params == (
                canonical_sha256(["mixed-refresh-admission-v1", generation.generation, sid]),
            )
            return self

        def fetchone(self):
            return self.admission

    market = Market()
    monkeypatch.setattr(provenance, "read", lambda _, job: proof if job == "job-1" else None)
    monkeypatch.setattr(
        provenance,
        "classify",
        lambda _, p, o: "response" if o in p.originals else "independent",
    )
    response = refresh.collection_origin(market, generation, saved, followup)
    witness = refresh.collection_origin(market, generation, independent, followup)
    assert response and response.classification == "response"
    assert witness and witness.classification == "independent"
    assert witness.result_hash == canonical_sha256(proof.model_dump(mode="json"))
    frame = Frame(
        run_id="run",
        ordinal=3,
        as_of=base + timedelta(seconds=2),
        approval_hash="4" * 64,
        receipt_merge=True,
        pending_refresh=generation.generation,
        points={sid: FramePoint(version=3, reason="ready")},
        collection_origin=witness,
    )
    assert refresh.independent_advance(frame, sid, {})
    assert not refresh.independent_advance(
        frame.model_copy(update={"collection_origin": response}),
        sid,
        {},
    )
    assert "collection_origin" not in frame.model_copy(
        update={"collection_origin": None}
    ).model_dump(mode="json")
    with pytest.raises(ValueError, match="job or generation binding"):
        refresh.collection_origin(market, generation, saved, base + timedelta(seconds=3))
    with pytest.raises(ValueError, match="job or generation binding"):
        refresh.collection_origin(market, generation, {**saved, "permission_version": 9}, followup)
    market.admission = ref.model_dump(mode="json"), base - timedelta(seconds=1)
    with pytest.raises(ValueError, match="job or generation binding"):
        refresh.collection_origin(market, generation, saved, followup)
    market.admission = (
        ref.model_copy(update={"decision": "cadence", "job_id": None}).model_dump(mode="json"),
        admitted_at,
    )
    assert refresh.collection_origin(market, generation, saved, followup) is None
    market.admission = ref.model_dump(mode="json"), admitted_at
    monkeypatch.setattr(provenance, "read", lambda *_: None)
    assert refresh.collection_origin(market, generation, saved, followup) is None


def test_ingress_condition_replay_crossing_gap_and_no_side_effect():
    graph = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="UST_10Y",
                    unit="percent",
                    threshold="4",
                    trigger="cross_up",
                ),
                node("l", "latch", hits=2),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "out")],
        }
    )
    payload = Imported(graph=graph, groups=())
    base = datetime(2026, 11, 25, 16, tzinfo=UTC)

    def replay():
        state = RunState(run_id="run")
        results = []
        for i, value in enumerate(("3.8", "4.1", "3.8", None, "4.1", "3.8", "4.2"), 1):
            at = base + timedelta(seconds=i)
            observations = (
                ()
                if value is None
                else (
                    CommittedObservation(
                        series_id="UST_10Y",
                        observation_id=f"obs-{i}",
                        unit="percent",
                        value=value,
                        source_event_at=at,
                        available_at=at,
                    ),
                )
            )
            frame = Frame(
                run_id="run",
                ordinal=i,
                as_of=at,
                approval_hash=graph.approval_hash(),
                points={
                    "UST_10Y": FramePoint(
                        version=i, reason="coalesced_gap" if value is None else "ready"
                    )
                },
            )
            state, digest, projection = step(payload, state, frame, observations)
            assert not projection["execution_allowed"]
            assert not state.emitted and not state.pending
            assert all(n["value"] is None for n in projection["nodes"].values())
            results.append((digest, projection))
        return results

    first = replay()
    assert first == replay()
    assert first[1][1]["nodes"]["l"]["hits"] == 1
    assert first[3][1]["nodes"]["c"]["raw"] == Truth.UNKNOWN
    assert first[4][1]["nodes"]["c"]["raw"] == Truth.UNKNOWN
    assert first[-1][1]["nodes"]["out"]["effective"] == Truth.TRUE
    unsafe = Imported(graph=Graph.model_validate(graph_data()), groups=())
    frame = Frame(
        run_id="run", ordinal=1, as_of=base, approval_hash=unsafe.graph.approval_hash(), points={}
    )
    with pytest.raises(ValueError, match="condition-only"):
        step(unsafe, RunState(run_id="run"), frame, ())


def test_ready_receipt_merge_preserves_cross_series_order_and_crossings(monkeypatch):
    graph = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id="UST_10Y",
                    unit="percent",
                    threshold="4",
                    trigger="cross_up",
                ),
                node("other", "indicator", series_id="UST_5Y", unit="percent", threshold="1"),
                node("l", "latch", hits=2, expires_seconds=60),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("c", "l"),
                edge("l", "both"),
                edge("other", "both"),
                edge("both", "out"),
            ],
        }
    )
    payload = Imported(graph=graph, groups=())
    base = datetime(2026, 11, 25, 16, tzinfo=UTC)
    baseline = {"UST_5Y": 0, "UST_10Y": 0}
    latest = {"UST_5Y": 1, "UST_10Y": 4}
    deps = {sid: ("percent", 10) for sid in baseline}
    bindings = {sid: ("fixture", 1, 1) for sid in baseline}
    receipts, stamps, values = {}, {}, {}
    for second, (sid, version, value) in enumerate(
        [
            ("UST_5Y", 1, "2"),
            ("UST_10Y", 1, "3.8"),
            ("UST_10Y", 2, "4.2"),
            ("UST_10Y", 3, "3.8"),
            ("UST_10Y", 4, "4.3"),
        ],
        1,
    ):
        key = sid, version
        at = base + timedelta(seconds=second)
        stamps[key] = at
        values[key] = value
        receipts[key] = {
            "series_id": sid,
            "series_version": version,
            "event_id": f"event-{second}",
            "observation_id": f"obs-{second}",
            "status": "ready",
            "reason": "ready_reference",
            "source_event_at": at - timedelta(milliseconds=100),
            "available_at": at - timedelta(milliseconds=50),
            "ingested_at": at - timedelta(milliseconds=10),
        }
    monkeypatch.setattr(evaluation, "receipt", lambda _, run, sid, v: receipts[(sid, v)])
    monkeypatch.setattr(evaluation, "receipt_time", lambda _, run, sid, v: stamps[(sid, v)])
    monkeypatch.setattr(evaluation, "CHECKPOINT_INTERVAL", 2)

    def original(_market, saved, binding, unit, ttl, at, now, *, current, receipt_merge=False):
        key = saved["series_id"], saved["series_version"]
        if current:
            assert latest[key[0]] == key[1]
        else:
            assert stamps[key] <= at
        if not 0 <= (at - saved["source_event_at"]).total_seconds() <= ttl:
            return None
        return CommittedObservation(
            series_id=key[0],
            observation_id=saved["observation_id"],
            unit=unit,
            value=values[key],
            source_event_at=saved["source_event_at"],
            available_at=saved["available_at"],
        )

    monkeypatch.setattr(evaluation, "resolve", original)
    now = base + timedelta(seconds=6)

    def build():
        return evaluation.build_merged_batch(
            None,
            None,
            payload,
            RunState(run_id="run"),
            {},
            baseline,
            latest,
            baseline,
            bindings,
            deps,
            now,
            0,
            None,
            evaluation.seed(None),
            {},
        )

    entries = build()
    assert entries is not None and len(entries) == 5
    assert entries == build()
    assert [f.as_of for f, *_ in entries] == sorted(stamps.values())
    assert [f.points["UST_10Y"].version for f, *_ in entries] == [0, 1, 2, 3, 4]
    assert [p["nodes"]["l"]["hits"] for _, _, p, _ in entries] == [0, 0, 1, 1, 2]
    assert entries[-1][2]["nodes"]["out"]["effective"] == Truth.TRUE
    assert [f.ordinal for f, _, _, a in entries if a] == [2, 4]
    assert all(not p["execution_allowed"] for _, _, p, _ in entries)
    assert all(n["value"] is None for _, _, p, _ in entries for n in p["nodes"].values())
    assert all(f.receipt_merge is True for f, *_ in entries)
    prior = entries[1][0]
    cursor = {sid: p.version for sid, p in prior.points.items()}
    prior_state = RunState(run_id="run", evaluation_at=prior.as_of, evaluation_seq=2)

    def clock_defer(at=now):
        return evaluation.clock_can_defer_receipts(
            None, None, prior_state, cursor, latest, prior.points, bindings, deps, at
        )

    assert clock_defer()
    assert not clock_defer(base + timedelta(seconds=20))
    assert "receipt_merge" not in entries[0][0].model_copy(
        update={"receipt_merge": None}
    ).model_dump(mode="json")
    with pytest.raises(Conflict, match="range or capacity"):
        evaluation.ordered_receipts(None, "run", baseline, {"UST_5Y": 1, "UST_10Y": 32}, None, now)
    # An altered timestamp or cross-series order cannot be made valid by
    # rehashing the altered frame.
    first = entries[0][0]
    with pytest.raises(Conflict, match="receipt time mismatch"):
        evaluation.verify_merge_frame(
            None, first.model_copy(update={"as_of": first.as_of + timedelta(microseconds=1)})
        )
    with pytest.raises(Conflict, match="receipt order mismatch"):
        evaluation.verify_merge_frame(None, entries[1][0], cursor=baseline, latest=latest)
    # Superseded-at-ingress remains unknown. Equal receipt timestamps and
    # source regressions cannot acquire a synthetic order.
    key = "UST_10Y", 2
    receipts[key]["status"] = "unknown"
    assert build() is None
    assert not clock_defer()
    receipts[key]["status"] = "ready"
    original_stamp = stamps[key]
    stamps[key] = stamps[("UST_10Y", 1)]
    assert build() is None
    assert not clock_defer()
    stamps[key] = original_stamp
    receipts[key]["source_event_at"] = receipts[("UST_10Y", 1)]["source_event_at"]
    assert build() is None
    assert not clock_defer()
