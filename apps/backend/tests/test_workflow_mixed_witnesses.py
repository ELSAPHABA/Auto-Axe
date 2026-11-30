"""Mixed witness guards reject missing historical evidence before evaluation."""

from datetime import timedelta

from test_workflow_intraday_market import NOW
from test_workflow_mixed_preview import definitions, mixed_graph, policy

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import RunState
from autoaxe.infrastructure import workflow_mixed_sequence as sequence
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy
from autoaxe.infrastructure.workflow_mixed_refresh import Generation
from autoaxe.infrastructure.workflow_store import Imported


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
        }
        & raw.keys()
    )
