"""Mixed reference checkpoints preserve numeric condition state without values."""

import pytest
from test_workflow_mixed_preview import definitions, event, mixed_graph, policy

from autoaxe.domain import workflow_mixed_checkpoint as checkpoint
from autoaxe.domain.workflow_core import RunState, evaluate


def test_mixed_checkpoint_roundtrip_and_future_transition():
    gs = definitions()
    p = policy()
    graph = mixed_graph(gs, p, trigger="cross_up")
    mapping = {(g.group_id, g.version): g for g in gs}
    state = RunState(run_id="mixed-checkpoint")
    pool = {}
    for i, (left, right) in enumerate([("0", "0"), ("3", "1"), ("0", "0"), ("3", "1")], 1):
        e = event(gs, p, i, left, right)
        state = evaluate(graph, state, e, groups=mapping).state
        pool[i] = (e.observations, e.snapshots)
    packed = checkpoint.pack(graph, mapping, state, pool)
    assert {link.node_id for link in packed.links} == {"scalar", "relative", "members"}
    assert any(link.member_id is not None for link in packed.links)
    assert any(link.ordinal < 4 for link in packed.links)
    for m in packed.control.memory.values():
        for item in (m, *m.members.values()):
            assert item.last_value is None and item.baseline is None and item.extreme is None
    selected = {link.ordinal: pool[link.ordinal] for link in packed.links}
    restored = checkpoint.unpack(graph, mapping, packed, selected)
    assert restored == state
    e = event(gs, p, 5, "0", "0")
    assert evaluate(graph, restored, e, groups=mapping) == evaluate(graph, state, e, groups=mapping)
    with pytest.raises(ValueError, match="link set"):
        checkpoint.unpack(graph, mapping, packed, {})
    wrong = packed.model_copy(update={"state_hash": "0" * 64})
    with pytest.raises(ValueError, match="state hash"):
        checkpoint.unpack(graph, mapping, wrong, selected)
    duplicate = packed.model_copy(update={"links": (*packed.links, packed.links[0])})
    with pytest.raises(ValueError, match="link set"):
        checkpoint.unpack(graph, mapping, duplicate, selected)
