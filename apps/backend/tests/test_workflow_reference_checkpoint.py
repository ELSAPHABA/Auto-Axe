"""Numeric state is reconstructed only from verified scalar observation references."""

from datetime import UTC, datetime, timedelta

import pytest
from test_workflow_core import child_graph, edge, node

from autoaxe.domain import workflow_reference_checkpoint as checkpoint
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import CommittedObservation, Graph, RunState, Truth
from autoaxe.infrastructure.workflow_ingress_evaluation import Frame, FramePoint, remember, step
from autoaxe.infrastructure.workflow_store import Imported

BASE = datetime(2026, 11, 25, 16, tzinfo=UTC)
SID = "UST_10Y"


def graphs():
    child = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "nodes": [
                node(
                    "c",
                    "indicator",
                    series_id=SID,
                    unit="percent",
                    threshold="4",
                    trigger="cross_up",
                ),
                node("l", "latch", hits=2, expires_seconds=60),
                node("out", "condition_result"),
            ],
            "edges": [edge("c", "l"), edge("l", "out")],
        }
    )
    ref = dict(
        workflow_id=child.workflow_id, workflow_version=1, approval_hash=child.approval_hash()
    )
    parent = Graph.model_validate(
        {
            **child.model_dump(mode="json"),
            "workflow_id": "root-wf",
            "nodes": [
                node("a", "workflow_condition", **ref),
                node("b", "workflow_condition", **ref),
                node(
                    "pct",
                    "indicator",
                    series_id=SID,
                    unit="percent",
                    threshold="5",
                    trigger="change_pct",
                ),
                node(
                    "reverse",
                    "indicator",
                    series_id=SID,
                    unit="percent",
                    threshold="4",
                    trigger="reverse_down",
                    reversal="0.2",
                ),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge(k, "both") for k in ("a", "b", "pct", "reverse")]
            + [edge("both", "out")],
        }
    )
    return parent, child


def test_reference_checkpoint_matches_full_replay_across_child_latches_and_gaps():
    graph, child = graphs()
    payload = Imported(graph=graph, groups=(), children=(child,))
    definitions = {(child.workflow_id, 1): child}
    full = restored = RunState(run_id="root")
    pool = {}
    for i, value in enumerate(("3.8", "4.1", "4.5", "3.9", "4.2", None, "4.3", "3.8", "4.1"), 1):
        at = BASE + timedelta(seconds=i)
        obs = (
            []
            if value is None
            else [
                CommittedObservation(
                    series_id=SID,
                    observation_id=f"obs-{i}",
                    unit="percent",
                    value=value,
                    source_event_at=at,
                    available_at=at,
                )
            ]
        )
        frame = Frame(
            run_id="root",
            ordinal=i,
            as_of=at,
            approval_hash=graph.approval_hash(),
            points={
                SID: FramePoint(
                    version=i,
                    reason="ready" if obs else "unknown",
                    observation_id=f"obs-{i}",
                    receipt_hash="a" * 64,
                )
            },
        )
        full, digest, view = step(payload, full, frame, tuple(obs))
        restored, check, projection = step(payload, restored, frame, tuple(obs))
        assert (restored, check, projection) == (full, digest, view)
        remember(pool, frame, obs)
        if i in (2, 4, 5, 6, 8):
            packed = checkpoint.pack(graph, restored, definitions, pool)
            encoded = packed.model_dump(mode="json")

            def check_memory(control):
                for memory in control["memory"].values():
                    assert all(memory[f] is None for f in checkpoint.FIELDS)
                for child_state in control["children"].values():
                    check_memory(child_state)

            check_memory(encoded["control"])
            assert packed.state_hash == canonical_sha256(full.model_dump(mode="json"))
            pool = {link.evidence: pool[link.evidence] for link in packed.values}
            restored = checkpoint.restore(
                graph, checkpoint.ReferenceState.model_validate(encoded), definitions, pool
            )
            assert restored == full
            if i == 2:
                assert restored.children["a"].memory["l"].hits == 1
                assert restored.children["a"].run_id != restored.children["b"].run_id
                corrupt = dict(pool)
                key = next(iter(corrupt))
                corrupt[key] = corrupt[key].model_copy(update={"value": "99"})
                with pytest.raises(ValueError, match="state hash"):
                    checkpoint.restore(graph, packed, definitions, corrupt)
                with pytest.raises(ValueError, match="link set"):
                    checkpoint.restore(graph, packed, definitions, {})
            if i == 5:
                assert restored.children["a"].memory["l"].hits == 2
                assert view["nodes"]["a"]["effective"] == Truth.TRUE
            if i == 6:
                assert restored.memory["pct"].baseline is None
                assert restored.memory["reverse"].extreme is None
                assert not packed.values
