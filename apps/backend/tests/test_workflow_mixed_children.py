"""Pinned mixed child calls, invocation-scoped memory and reference replay."""

from datetime import timedelta

import pytest
from test_workflow_core import edge, graph_data, node
from test_workflow_intraday_market import NOW
from test_workflow_mixed_preview import definitions, event, mixed_graph, policy

from autoaxe.domain import workflow_mixed_checkpoint as checkpoint
from autoaxe.domain import workflow_mixed_clock as clock
from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph, RunState, Truth, evaluate
from autoaxe.domain.workflow_group_checkpoint import ReferenceState as LegacyReferenceState


def tree(gs, p, *, trigger="cross_up", gated=False):
    raw = mixed_graph(gs, p, trigger=trigger).model_dump(mode="json")
    raw["workflow_id"] = "mixed-child"
    raw["nodes"] = [n for n in raw["nodes"] if n["node_id"] != "scalar"]
    raw["edges"] = [e for e in raw["edges"] if e["source_node_id"] != "scalar"]
    child = Graph.model_validate(raw)
    pin = dict(
        workflow_id=child.workflow_id,
        workflow_version=child.workflow_version,
        approval_hash=child.approval_hash(),
    )
    parent = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "mixed-parent",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("scalar", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("left", "workflow_condition", **pin),
                node("right", "workflow_condition", **pin),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [
                edge("scalar", "both"),
                edge("left", "both"),
                edge("right", "both"),
                edge("both", "out"),
                *([edge("scalar", "right", target_port="activation")] if gated else []),
            ],
        }
    )
    return parent, child


def test_mixed_child_projection_isolation_checkpoint_and_gap():
    gs = definitions()
    p = policy()
    graph, child = tree(gs, p, gated=True)
    groups = {(g.group_id, g.version): g for g in gs}
    workflows = {(child.workflow_id, child.workflow_version): child}
    state = RunState(run_id="mixed-parent")
    pool = {}

    def tick(i, left, right, *, scalar="4.2", **kw):
        nonlocal state
        e = event(gs, p, i, left, right, **kw)
        if e.observations:
            e = e.model_copy(
                update={"observations": (e.observations[0].model_copy(update={"value": scalar}),)}
            )
        result = evaluate(graph, state, e, groups, workflows)
        assert result == evaluate(graph, state, e, groups, workflows)
        assert not result.refresh_requests and not result.new_intents
        state = result.state
        pool[i] = (e.observations, e.snapshots)
        return result

    tick(1, "0", "0")
    tick(2, "3", "1")
    assert state.children["left"].memory["latch"].hits == 1
    assert state.children["right"].memory["latch"].hits == 1
    tick(3, "0", "0", scalar="3.9")
    assert "right" not in state.children
    tick(4, "3", "1")
    assert state.children["left"].memory["latch"].hits == 2
    assert state.children["right"].memory["latch"].hits == 0
    assert state.children["left"].run_id == canonical_sha256([state.run_id, "left"])
    assert state.children["right"].run_id == canonical_sha256([state.run_id, "right"])
    packed = checkpoint.pack(graph, groups, state, pool, workflows)
    assert {link.path for link in packed.links} == {(), ("left",), ("right",)}
    for invocation in (packed.control, *packed.control.children.values()):
        for memory in invocation.memory.values():
            for m in (memory, *memory.members.values()):
                assert m.last_value is None and m.baseline is None and m.extreme is None
    evidence = {link.ordinal: pool[link.ordinal] for link in packed.links}
    restored = checkpoint.unpack(graph, groups, packed, evidence, workflows)
    assert restored == state
    e = event(gs, p, 5, "0", "0")
    assert evaluate(graph, restored, e, groups, workflows) == evaluate(
        graph, state, e, groups, workflows
    )
    bad = packed.model_copy(
        update={
            "links": (
                *packed.links[:-1],
                packed.links[-1].model_copy(update={"path": ("missing",)}),
            )
        }
    )
    with pytest.raises(ValueError):
        checkpoint.unpack(graph, groups, bad, evidence, workflows)
    expiry = state.children["left"].memory["latch"].expires
    assert expiry is not None
    assert clock.needed(graph, state, expiry, invalidate=False, workflows=workflows)
    expired = clock.transition(graph, state, expiry, invalidate=False, workflows=workflows)
    assert expired.state.children["left"].memory["latch"].hits == 0
    assert expired.nodes["left"].reason == "mixed_clock_child_transition"
    assert not expired.source_quality_ok and not expired.new_intents
    assert all(n.effective != Truth.TRUE for n in expired.nodes.values())
    invalidated = clock.transition(
        graph, state, NOW + timedelta(seconds=5), invalidate=True, workflows=workflows
    )
    assert not invalidated.state.children and not invalidated.state.memory
    tick(5, "3", "1", baseline_revision=1)
    assert all(s.memory["latch"].hits == 0 for s in state.children.values())
    result = tick(6, "3", "1", missing=True)
    assert not result.source_quality_ok and not state.children and not state.memory
    assert all(n.effective == Truth.UNKNOWN for n in result.nodes.values())
    with pytest.raises(ValueError, match="missing or mismatched child"):
        evaluate(graph, state, event(gs, p, 7, "3", "1"), groups, {})


def test_root_checkpoint_serialization_remains_legacy_compatible():
    gs = definitions()
    p = policy()
    graph = mixed_graph(gs, p)
    groups = {(g.group_id, g.version): g for g in gs}
    e = event(gs, p, 1, "3", "1")
    state = evaluate(graph, RunState(run_id="root"), e, groups).state
    packed = checkpoint.pack(graph, groups, state, {1: (e.observations, e.snapshots)})
    raw = packed.model_dump(mode="json")
    assert all("path" not in link for link in raw["links"])
    assert LegacyReferenceState.model_validate(raw).model_dump(mode="json") == raw


def test_nested_mixed_and_scalar_only_children():
    gs = definitions()
    p = policy()
    parent, child = tree(gs, p)
    scalar = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "scalar-child",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node("scalar", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("out", "condition_result"),
            ],
            "edges": [edge("scalar", "out")],
        }
    )

    def call(key, g):
        return node(
            key,
            "workflow_condition",
            workflow_id=g.workflow_id,
            workflow_version=g.workflow_version,
            approval_hash=g.approval_hash(),
        )

    graph = Graph.model_validate(
        {
            **graph_data(),
            "workflow_id": "outer",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                call("nested", parent),
                call("scalar-only", scalar),
                node("both", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("nested", "both"), edge("scalar-only", "both"), edge("both", "out")],
        }
    )
    workflows = {(g.workflow_id, g.workflow_version): g for g in (parent, child, scalar)}
    groups = {(g.group_id, g.version): g for g in gs}
    e = event(gs, p, 1, "3", "1")
    result = evaluate(graph, RunState(run_id="outer"), e, groups, workflows)
    assert result.source_quality_ok
    assert result.nodes["scalar-only"].effective == Truth.TRUE
    packed = checkpoint.pack(
        graph, groups, result.state, {1: (e.observations, e.snapshots)}, workflows
    )
    assert {link.path for link in packed.links} == {
        ("nested",),
        ("nested", "left"),
        ("nested", "right"),
        ("scalar-only",),
    }
    assert (
        checkpoint.unpack(graph, groups, packed, {1: (e.observations, e.snapshots)}, workflows)
        == result.state
    )


def test_due_proof_requires_wait_reset_in_each_active_invocation():
    gs = definitions()
    p = policy()
    root, child = tree(gs, p, trigger="level")
    nested = child.model_dump(mode="json")
    latch = next(n for n in nested["nodes"] if n["node_id"] == "latch")
    latch["config"].update(hits=1, expires_seconds=11)
    nested["nodes"].append(node("child-wait", "wait", seconds=30))
    nested["edges"] = [e for e in nested["edges"] if e["target_node_id"] != "out"]
    nested["edges"].extend([edge("latch", "child-wait"), edge("child-wait", "out")])
    child = Graph.model_validate(nested)
    parent = root.model_dump(mode="json")
    for raw in parent["nodes"]:
        if raw["node_type"] == "workflow_condition":
            raw["config"]["approval_hash"] = child.approval_hash()
    parent["nodes"].append(node("root-wait", "wait", seconds=30))
    parent["edges"].append(edge("scalar", "root-wait"))
    graph = Graph.model_validate(parent)
    workflows = {(child.workflow_id, child.workflow_version): child}
    groups = {(g.group_id, g.version): g for g in gs}
    e = event(gs, p, 1, "3", "1")
    state = evaluate(graph, RunState(run_id="nested-proof"), e, groups, workflows).state
    at = e.evaluation_at + timedelta(seconds=11)
    assert state.memory["root-wait"].since == e.evaluation_at
    for invocation in state.children.values():
        assert invocation.memory["child-wait"].since == e.evaluation_at
        assert invocation.memory["latch"].expires == at
    assert clock.proven_latch_deadline(graph, state, at, workflows)
    clocked = clock.transition(graph, state, at, invalidate=False, workflows=workflows)
    assert clocked.state.memory["root-wait"].since is None
    assert not clocked.source_quality_ok and not clocked.new_intents
    for node_id, invocation in clocked.state.children.items():
        assert invocation.run_id == state.children[node_id].run_id
        assert invocation.memory["latch"].hits == 0
        assert invocation.memory["child-wait"].since is None

    sibling = state.children["right"]
    later = sibling.memory["latch"].model_copy(update={"expires": at + timedelta(seconds=1)})
    unrelated = sibling.model_copy(update={"memory": {**sibling.memory, "latch": later}})
    unsafe = state.model_copy(update={"children": {**state.children, "right": unrelated}})
    assert not clock.proven_latch_deadline(graph, unsafe, at, workflows)
    parent["edges"].append(edge("scalar", "right", target_port="activation"))
    gated = Graph.model_validate(parent)
    assert not clock.proven_latch_deadline(gated, state, at, workflows)
