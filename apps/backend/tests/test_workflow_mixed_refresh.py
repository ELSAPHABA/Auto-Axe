"""Mixed refresh selection and fail-closed admission without external calls."""

from datetime import timedelta

from test_workflow_core import edge, graph_data, node
from test_workflow_group_speed import frame as group_frame
from test_workflow_intraday_market import NOW, group

from autoaxe.domain.workflow_core import Graph, GroupMemberNode, Memory, NodeResult, RunState, Truth
from autoaxe.domain.workflow_refresh_scope import related_paths
from autoaxe.infrastructure import workflow_mixed_refresh as refresh
from autoaxe.infrastructure.workflow_mixed_preview import MixedPreviewInput, PinnedPolicy
from autoaxe.infrastructure.workflow_mixed_sequence import Frame, ScalarRef
from autoaxe.infrastructure.workflow_store import Imported


def test_member_achievement_uses_aggregate_not_any_prior_hit():
    cfg = group_frame(2, NOW)
    g = group()
    n = GroupMemberNode.model_validate(
        node(
            "member",
            "group_member_condition",
            group_id=g.group_id,
            group_version=g.version,
            group_checksum=g.checksum(),
            policy_checksum=cfg.policy.checksum(),
            threshold="1",
            aggregation="ALL",
        )
    )
    memory = Memory(members={"a": Memory(last_raw=Truth.TRUE), "b": Memory(last_raw=Truth.FALSE)})
    assert not refresh.was_true(n, memory, 2)
    assert refresh.was_true(
        n, Memory(members={"a": Memory(last_raw=Truth.TRUE), "b": Memory(last_raw=Truth.TRUE)}), 2
    )


def test_group_hit_targets_related_scalar_and_does_not_retime():
    g = group()
    first = group_frame(2, NOW)
    second = group_frame(3, NOW + timedelta(seconds=1))
    graph = Graph.model_validate(
        {
            **graph_data(),
            "nodes": [
                node(
                    "group",
                    "group_condition",
                    group_id=g.group_id,
                    group_version=g.version,
                    group_checksum=g.checksum(),
                    policy_checksum=first.policy.checksum(),
                    metric="GROUP_AVG_RETURN",
                    threshold="1",
                ),
                node("scalar", "indicator", series_id="UST_10Y", unit="percent", threshold="4"),
                node("and", "logic", operator="AND"),
                node("out", "condition_result"),
            ],
            "edges": [edge("group", "and"), edge("scalar", "and"), edge("and", "out")],
        }
    )
    payload = Imported(graph=graph, groups=(g,))
    scalar = ScalarRef(
        series_id="UST_10Y",
        series_version=1,
        observation_id="scalar1",
        event_id="event1",
        revision=1,
        permission_version=1,
        mapping_version=1,
        source_event_at=NOW,
        available_at=NOW,
        ingested_at=NOW,
        envelope_hash="a" * 64,
        payload_hash="b" * 64,
    )

    def wrap(f):
        return Frame(
            run_id="run",
            request_id=f.request_id,
            ordinal=f.ordinal,
            approval_hash=graph.approval_hash(),
            authority_hash="a" * 64,
            as_of=f.policy.as_of,
            policies=MixedPreviewInput(
                policies=(
                    PinnedPolicy(
                        group_id=g.group_id,
                        version=g.version,
                        policy=f.policy,
                    ),
                )
            ),
            scalars={"UST_10Y": scalar},
            groups=(f,),
            reason="ready",
        )

    def result(t, refs=()):
        return NodeResult(raw=t, effective=t, reason="test", input_refs=refs)

    refs = tuple(
        r
        for i in sorted(second.pairs)
        for r in (
            second.pairs[i].current.observation_id,
            second.pairs[i].baseline.observation_id,
        )
    )
    nodes = {
        "group": result(Truth.TRUE, refs),
        "scalar": result(Truth.FALSE, ("scalar1",)),
        "and": result(Truth.FALSE),
        "out": result(Truth.FALSE),
    }
    prior = RunState(run_id="run", memory={"group": Memory(last_raw=Truth.FALSE)})
    hits, series, links = refresh.select(
        payload, prior, prior, wrap(first), wrap(second), nodes, {}
    )
    assert set(hits) == {("group",)}
    assert set().union(*(series.get(p, set()) for p in related_paths(links, set(hits)))) - series[
        ("group",)
    ] == {"UST_10Y"}
    assert not refresh.select(payload, prior, prior, wrap(second), wrap(second), nodes, {})[0]
    assert not refresh.select(
        payload,
        prior,
        prior,
        wrap(first),
        wrap(second).model_copy(update={"discontinuity": True}),
        nodes,
        {},
    )[0]


def test_group_transport_and_deadline_fail_closed_before_dispatch():
    gen = refresh.Generation(
        generation="a" * 64,
        parent_ordinal=1,
        frame_hash="b" * 64,
        epoch=0,
        targets=("NVDA_REGULAR_PRICE",),
        created_at=NOW,
        deadline_at=NOW + timedelta(seconds=5),
    )
    assert (
        refresh.progress(None, None, gen, frozenset(), {}, NOW, NOW + timedelta(seconds=5))
        == "deadline"
    )
    assert (
        refresh.progress(
            None, object(), gen, frozenset({"UST_10Y"}), {"UST_10Y": ("percent", 60)}, NOW, NOW
        )
        == "unsupported_target"
    )
