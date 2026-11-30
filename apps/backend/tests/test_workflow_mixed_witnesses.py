"""Mixed witness guards reject missing historical evidence before evaluation."""

from datetime import timedelta

import pytest
from test_workflow_intraday_market import NOW
from test_workflow_mixed_preview import definitions, mixed_graph, policy

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import EvaluationResult, NodeResult, RunState, Truth
from autoaxe.infrastructure import workflow_ingress_refresh as attribution
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy
from autoaxe.infrastructure.workflow_mixed_refresh import Generation
from autoaxe.infrastructure.workflow_store import Conflict, Imported


def test_mixed_witness_planner_rejects_gaps_unknown_and_overflow():
    groups, p = definitions(), policy()
    graph = mixed_graph(groups, p)
    payload = Imported(graph=graph, groups=groups)
    body = MixedPreviewInput(
        policies=tuple(
            PinnedPolicy(group_id=g.group_id, version=g.version, policy=p) for g in groups
        )
    )

    def point(version, at):
        return sequence.ScalarRef(
            series_id="UST_10Y",
            series_version=version,
            observation_id=f"obs-{version}",
            event_id=f"event-{version}",
            revision=1,
            permission_version=1,
            mapping_version=1,
            source_event_at=at,
            available_at=at,
            ingested_at=at,
            envelope_hash="1" * 64,
            payload_hash="2" * 64,
        )

    parent = sequence.Frame(
        run_id="witness-test",
        request_id="parent",
        ordinal=1,
        approval_hash=graph.approval_hash(),
        as_of=NOW,
        policies=sequence.normalized(body, NOW),
        authority_hash="3" * 64,
        scalars={"UST_10Y": point(1, NOW)},
        groups=(),
        reason="ready",
    )
    generation = Generation(
        generation="4" * 64,
        parent_ordinal=1,
        frame_hash=canonical_sha256(parent.model_dump(mode="json")),
        epoch=0,
        targets=("UST_10Y",),
        created_at=NOW,
        deadline_at=NOW + timedelta(seconds=60),
    )
    later = NOW + timedelta(seconds=1)
    skipped = parent.model_copy(
        update={
            "as_of": later,
            "policies": sequence.normalized(body, later),
            "scalars": {"UST_10Y": point(3, later)},
        }
    )
    current = skipped.model_copy(update={"as_of": later + timedelta(seconds=1)})
    state = RunState(run_id=parent.run_id, evaluation_seq=1, evaluation_at=NOW)

    def plan(saved, tail=current):
        return sequence.plan_witness_merge(
            None,
            None,
            payload,
            generation,
            state,
            parent,
            tail,
            saved,
            {"UST_10Y": ("percent", 10)},
            {},
            {},
        )

    # The planner never reaches the source resolver or state evaluator for
    # these inputs. A current ready head cannot establish the missing event.
    witness = sequence.witness_shape(skipped, 1)
    assert sequence.continuity_gap(parent, witness, {"UST_10Y": ("percent", 10)})
    assert plan([(witness, "5" * 64)]) is None
    unknown = witness.model_copy(update={"reason": "unknown", "scalars": {}})
    assert plan([(unknown, "6" * 64)]) is None
    assert plan([(witness, "5" * 64)] * 33) is None
    assert plan([(witness, "5" * 64)], unknown) is None
    assert plan([]) is None
    raw = parent.model_dump(mode="json")
    assert (
        not {
            "pending_refresh",
            "witness_hash",
            "witness_count",
            "deferred_hits",
            "deferred_targets",
            "witness_selection",
            "collection_origins",
        }
        & raw.keys()
    )


def test_mixed_witness_origin_binds_nested_paths_and_exact_advanced_references():
    definitions_, p = definitions(), policy()
    graph = mixed_graph(definitions_, p)
    body = MixedPreviewInput(
        policies=tuple(
            PinnedPolicy(group_id=g.group_id, version=g.version, policy=p) for g in definitions_
        )
    )
    source = sequence.ScalarRef(
        series_id="UST_10Y",
        series_version=1,
        observation_id="old",
        event_id="old-event",
        revision=1,
        permission_version=1,
        mapping_version=1,
        source_event_at=NOW,
        available_at=NOW,
        ingested_at=NOW,
        envelope_hash="1" * 64,
        payload_hash="2" * 64,
    )
    target = source.model_copy(update={"series_id": "UST_5Y", "observation_id": "target"})
    parent = sequence.Frame(
        run_id="origin-test",
        request_id="parent",
        ordinal=1,
        approval_hash=graph.approval_hash(),
        as_of=NOW,
        policies=sequence.normalized(body, NOW),
        authority_hash="3" * 64,
        scalars={"UST_10Y": source, "UST_5Y": target},
        groups=(),
        reason="ready",
    )
    current = parent.model_copy(
        update={
            "ordinal": 2,
            "pending_refresh": "4" * 64,
            "witness_hash": "5" * 64,
            "scalars": {
                "UST_10Y": source.model_copy(
                    update={
                        "series_version": 2,
                        "observation_id": "new",
                    }
                ),
                "UST_5Y": target,
            },
        }
    )
    source_result = NodeResult(
        raw=Truth.TRUE, effective=Truth.TRUE, reason="ready", input_refs=("new",)
    )
    composite_result = NodeResult(
        raw=Truth.FALSE,
        effective=Truth.TRUE,
        reason="latched",
        input_refs=("new", "target"),
    )
    nodes = {"latch": composite_result}
    trace = {
        ("child",): EvaluationResult(
            state=RunState(run_id="child"),
            nodes={"source": source_result},
            refresh_requests=(),
            new_intents=(),
            source_quality_ok=True,
        )
    }
    selected = {
        ("child", "source"): canonical_sha256(
            ["mixed-refresh-hit-v1", "origin-test", 0, ("child", "source"), ("new",)]
        ),
        ("latch",): canonical_sha256(
            ["mixed-composite-hit-v1", "origin-test", 0, ("latch",), ("new", "target")]
        ),
    }
    proof = sequence.origin_selection(current, 0, selected, {"UST_5Y"}, nodes, trace)
    assert [h.kind for h in proof.hits] == ["source", "composite"]
    frame = current.model_copy(update={"witness_selection": proof})
    sequence.verify_origin(frame, parent, 0, frozenset({"UST_5Y"}), nodes=nodes, trace=trace)
    assert sequence.witness_shape(frame, 1).witness_selection is None
    with pytest.raises(Conflict, match="origin key or advance binding"):
        sequence.verify_origin(frame, parent, 0, frozenset({"UST_10Y"}))
    with pytest.raises(Conflict, match="origin result binding"):
        sequence.verify_origin(
            frame,
            parent,
            0,
            frozenset(),
            nodes={"latch": composite_result.model_copy(update={"input_refs": ("new",)})},
            trace=trace,
        )
    with pytest.raises(Conflict, match="origin hit path unavailable|hit path unavailable"):
        sequence.verify_origin(frame, parent, 0, frozenset(), nodes=nodes)
    forged = proof.hits[0].model_copy(update={"key": "0" * 64})
    with pytest.raises(Conflict, match="origin key or advance binding"):
        sequence.verify_origin(
            frame.model_copy(
                update={
                    "witness_selection": proof.model_copy(update={"hits": (forged, proof.hits[1])})
                }
            ),
            parent,
            0,
            frozenset(),
        )
    with pytest.raises(Conflict, match="origin selection shape"):
        sequence.verify_origin(
            frame.model_copy(
                update={"witness_selection": proof.model_copy(update={"targets": ("UST_10Y",)})}
            ),
            parent,
            0,
            frozenset(),
        )


def test_mixed_collection_origins_only_classify_contiguous_changed_targets(monkeypatch):
    definitions_, p = definitions(), policy()
    graph = mixed_graph(definitions_, p)
    body = MixedPreviewInput(
        policies=tuple(
            PinnedPolicy(group_id=g.group_id, version=g.version, policy=p) for g in definitions_
        )
    )
    source = sequence.ScalarRef(
        series_id="UST_10Y",
        series_version=1,
        observation_id="old",
        event_id="old-event",
        revision=1,
        permission_version=1,
        mapping_version=1,
        source_event_at=NOW,
        available_at=NOW,
        ingested_at=NOW,
        envelope_hash="1" * 64,
        payload_hash="2" * 64,
    )
    parent = sequence.Frame(
        run_id="attribution-test",
        request_id="parent",
        ordinal=1,
        approval_hash=graph.approval_hash(),
        as_of=NOW,
        policies=sequence.normalized(body, NOW),
        authority_hash="3" * 64,
        scalars={"UST_10Y": source},
        groups=(),
        reason="ready",
    )
    generation = Generation(
        generation="4" * 64,
        parent_ordinal=1,
        frame_hash=canonical_sha256(parent.model_dump(mode="json")),
        epoch=0,
        targets=("UST_10Y",),
        created_at=NOW,
        deadline_at=NOW + timedelta(seconds=60),
    )
    at = NOW + timedelta(seconds=1)
    advanced = source.model_copy(
        update={
            "series_version": 2,
            "observation_id": "new",
            "event_id": "new-event",
            "source_event_at": at,
            "available_at": at,
            "ingested_at": at,
        }
    )
    frame = parent.model_copy(
        update={
            "ordinal": 2,
            "as_of": at,
            "scalars": {"UST_10Y": advanced},
            "pending_refresh": generation.generation,
            "witness_hash": "5" * 64,
        }
    )
    witness = attribution.CollectionOrigin(
        series_id="UST_10Y",
        job_id="job",
        admission_hash="6" * 64,
        admission_at=at,
        result_hash="7" * 64,
        classification="independent",
    )
    calls = []

    def classify(market, gen, saved, followup):
        calls.append((gen, saved, followup))
        return witness

    monkeypatch.setattr(attribution, "collection_origin", classify)
    assert sequence.collection_origins(None, generation, parent, parent, at) == ()
    assert calls == []
    assert sequence.collection_origins(None, generation, parent, frame, at) == (witness,)
    assert calls == [(generation, advanced.model_dump(), at)]
    marked = frame.model_copy(update={"collection_origins": (witness,)})
    assert sequence.origin_excluded(marked, frozenset(generation.targets)) == frozenset()
    assert sequence.witness_shape(marked, 1).collection_origins is None
    assert sequence.origin_excluded(
        frame.model_copy(
            update={
                "collection_origins": (witness.model_copy(update={"classification": "response"}),)
            }
        ),
        frozenset(generation.targets),
    ) == frozenset(generation.targets)
    assert sequence.origin_excluded(frame, frozenset(generation.targets)) == frozenset(
        generation.targets
    )
    for forged in ((witness, witness), (witness.model_copy(update={"series_id": "UST_5Y"}),)):
        with pytest.raises(Conflict, match="collection origin target binding"):
            sequence.origin_excluded(
                frame.model_copy(update={"collection_origins": forged}),
                frozenset(generation.targets),
            )
    skipped = frame.model_copy(
        update={
            "scalars": {"UST_10Y": advanced.model_copy(update={"series_version": 3})},
        }
    )
    with pytest.raises(Conflict, match="collection origin advance binding"):
        sequence.collection_origins(None, generation, parent, skipped, at)
    monkeypatch.setattr(attribution, "collection_origin", lambda *_: None)
    assert sequence.collection_origins(None, generation, parent, frame, at) == ()
