"""Conformance of Graph v2 node types and the narrower synthetic replay boundary."""

from datetime import UTC, datetime, timedelta
from typing import NoReturn

import pytest

from autoaxe.domain import workflow_core, workflow_replay
from autoaxe.domain.calendars import EventRevision
from autoaxe.domain.stock_groups import GroupPolicy, StockGroup
from autoaxe.domain.workflow_core import Graph, IndicatorNode
from autoaxe.domain.workflow_replay import WorkflowReplayCheckpoint

REPLAY_ALLOWED = frozenset(
    {
        "indicator",
        "logic",
        "branch",
        "fork",
        "join",
        "switch",
        "sequence",
        "latch",
        "wait",
        "timeout",
        "cooldown",
        "condition_result",
    }
)
REPLAY_BLOCKED = frozenset(
    {
        "controlled_loop",
        "group_comparison",
        "group_condition",
        "group_member_condition",
        "intent",
        "stop",
        "workflow_condition",
    }
)
AT = datetime(2026, 11, 27, 15, tzinfo=UTC)
SECOND = timedelta(seconds=1)
CUTS = (AT, AT + SECOND, AT + 2 * SECOND)
SCOPE = {
    "series_id": "fixture-scalar",
    "source_id": "fixture-designated",
    "event_key": "fixture-event",
}
TAPE = (
    EventRevision(
        event_key=SCOPE["event_key"],
        source_id=SCOPE["source_id"],
        scheduled_at=AT,
        released_at=AT,
        first_seen_at=AT,
        available_at=AT,
        actual="11",
        forecast=None,
        previous=None,
        unit="index",
        revision=1,
        source_url="https://fixture.invalid/unused",
    ),
)


def _node(node_id: str, kind: str, **config: object) -> dict[str, object]:
    return {"node_id": node_id, "node_type": kind, "config": config}


def _edge(
    source: str, target: str, source_port: str = "result", target_port: str = "condition"
) -> dict[str, str]:
    return {
        "edge_id": f"{source}-{source_port}-{target}-{target_port}",
        "source_node_id": source,
        "target_node_id": target,
        "source_port": source_port,
        "target_port": target_port,
    }


def _graph(nodes: list[dict[str, object]], edges: list[dict[str, str]], *, suffix: str) -> Graph:
    return Graph.model_validate(
        {
            "workflow_id": f"fixture-replay-{suffix}",
            "workflow_version": 1,
            "name": "Replay capability contract",
            "reset_policy": {"calendar_version": "fixture-1"},
            "nodes": nodes,
            "edges": edges,
        }
    )


def _signal() -> dict[str, object]:
    return _node("signal", "indicator", series_id=SCOPE["series_id"], unit="index", threshold="10")


def _scalar_graph(*, suffix: str = "control") -> Graph:
    return _graph(
        [_signal(), _node("out", "condition_result")], [_edge("signal", "out")], suffix=suffix
    )


def _group_pin(kind: str) -> dict[str, str | int]:
    group = StockGroup.model_validate(
        {
            "group_id": f"fixture-replay-{kind}",
            "version": 1,
            "name": "Synthetic group definition",
            "members": [{"instrument_id": f"fixture:{kind}:equity", "exchange": "XNYS"}],
        }
    )
    policy = GroupPolicy(as_of=AT, reference_at=AT - SECOND, session_id="fixture-session")
    return {
        "group_id": group.group_id,
        "group_version": group.version,
        "group_checksum": group.checksum(),
        "policy_checksum": policy.checksum(),
    }


def _blocked_probe(kind: str) -> Graph:
    if kind in ("workflow_condition", "controlled_loop"):
        child = _scalar_graph(suffix="child")
        config: dict[str, object] = {
            "workflow_id": child.workflow_id,
            "workflow_version": child.workflow_version,
            "approval_hash": child.approval_hash(),
        }
        if kind == "controlled_loop":
            config.update(iterations=2, timeout_seconds=10)
    elif kind.startswith("group_"):
        config = {**_group_pin("primary"), "threshold": "1"}
        if kind == "group_condition":
            config["metric"] = "GROUP_AVG_RETURN"
        elif kind == "group_member_condition":
            config["aggregation"] = "ALL"
        elif kind == "group_comparison":
            config.update(metric="GROUP_AVG_RETURN", benchmark=_group_pin("benchmark"))
        else:
            raise AssertionError(f"unclassified group fixture: {kind}")
    elif kind == "intent":
        config = {
            "instrument_id": "fixture:asset:equity",
            "price_series_id": "fixture-price",
            "side": "BUY",
            "quantity": "1",
        }
    elif kind == "stop":
        config = {}
    else:
        raise AssertionError(f"unclassified fixture: {kind}")

    nodes = [_signal(), _node("probe", kind, **config), _node("out", "condition_result")]
    if kind in {"intent", "stop"}:
        edges = [_edge("signal", "probe"), _edge("signal", "out")]
    else:
        edges = [_edge("signal", "probe", target_port="activation"), _edge("probe", "out")]
    result = _graph(nodes, edges, suffix="probe")
    assert Graph.model_validate(result.model_dump()) == result
    assert {n.node_type for n in result.nodes} - REPLAY_ALLOWED == {kind}
    assert {n.config.series_id for n in result.nodes if isinstance(n, IndicatorNode)} == {
        SCOPE["series_id"]
    }
    return result


def test_runtime_graph_v2_discriminator_has_exact_disjoint_replay_partition():
    schema = Graph.model_json_schema()
    assert schema["properties"]["schema_version"]["const"] == 2
    actual = schema["properties"]["nodes"]["items"]["discriminator"]
    assert actual["propertyName"] == "node_type"
    assert len(REPLAY_ALLOWED) == 12 and len(REPLAY_BLOCKED) == 7
    assert not (REPLAY_ALLOWED & REPLAY_BLOCKED)
    assert set(actual["mapping"]) == REPLAY_ALLOWED | REPLAY_BLOCKED
    assert workflow_replay._CONDITION_NODES == REPLAY_ALLOWED


@pytest.fixture(scope="module")
def genuine_scalar_prefix() -> WorkflowReplayCheckpoint:
    return workflow_replay.build_workflow_replay_checkpoint(
        _scalar_graph(), rows=TAPE, cutoffs=CUTS[:1], **SCOPE
    )


@pytest.mark.parametrize("kind", sorted(REPLAY_BLOCKED))
@pytest.mark.parametrize("entry", ("replay", "checkpoint", "resume"))
def test_valid_blocked_graph_cannot_reach_shared_evaluator_through_any_entry(
    kind: str,
    entry: str,
    genuine_scalar_prefix: WorkflowReplayCheckpoint,
    monkeypatch: pytest.MonkeyPatch,
):
    graph = _blocked_probe(kind)

    def fail_if_called(*args: object, **kwargs: object) -> NoReturn:
        pytest.fail(f"{entry} reached the evaluator for runtime-valid but blocked {kind}")

    monkeypatch.setattr(workflow_replay, "evaluate", fail_if_called)
    monkeypatch.setattr(workflow_core, "evaluate", fail_if_called)
    with pytest.raises(ValueError, match="replay requires a scalar condition-only graph"):
        if entry == "replay":
            workflow_replay.replay_workflow_conditions(graph, rows=TAPE, cutoffs=CUTS, **SCOPE)
        elif entry == "checkpoint":
            workflow_replay.build_workflow_replay_checkpoint(
                graph, rows=TAPE, cutoffs=CUTS, **SCOPE
            )
        else:
            workflow_replay.resume_workflow_replay_conditions(
                graph,
                genuine_scalar_prefix,
                trusted_sha256=genuine_scalar_prefix.sha256,
                rows=TAPE,
                cutoffs=CUTS[1:],
                **SCOPE,
            )


def test_boundary_admits_all_twelve_scalar_replay_node_kinds_without_effects():
    graph = _graph(
        [
            _signal(),
            _node("logic", "logic", operator="NOT"),
            _node("branch", "branch"),
            _node("fork", "fork"),
            _node("join", "join", policy="ANY"),
            _node("switch", "switch", case_count=2),
            _node("sequence", "sequence"),
            _node("latch", "latch", hits=1),
            _node("wait", "wait", seconds=1),
            _node("timeout", "timeout", seconds=2),
            _node("cooldown", "cooldown", seconds=3),
            _node("out", "condition_result"),
        ],
        [
            _edge("signal", "logic"),
            _edge("signal", "fork"),
            _edge("fork", "branch"),
            _edge("fork", "sequence"),
            _edge("logic", "sequence"),
            _edge("logic", "switch", target_port="case_1"),
            _edge("fork", "switch", target_port="case_2"),
            _edge("branch", "join", source_port="true"),
            _edge("switch", "join", source_port="case_2"),
            _edge("sequence", "join"),
            _edge("join", "wait"),
            _edge("wait", "timeout"),
            _edge("timeout", "cooldown"),
            _edge("cooldown", "latch"),
            _edge("latch", "out"),
        ],
        suffix="all-scalar-kinds",
    )
    assert {node.node_type for node in graph.nodes} == REPLAY_ALLOWED
    uninterrupted = workflow_replay.replay_workflow_conditions(
        graph, rows=TAPE, cutoffs=CUTS, **SCOPE
    )
    prefix = workflow_replay.build_workflow_replay_checkpoint(
        graph, rows=TAPE, cutoffs=CUTS[:1], **SCOPE
    )
    resumed = workflow_replay.resume_workflow_replay_conditions(
        graph,
        prefix,
        trusted_sha256=prefix.sha256,
        rows=TAPE,
        cutoffs=CUTS[1:],
        **SCOPE,
    )
    assert resumed == uninterrupted[1:]
    assert tuple(frame.cutoff for frame in uninterrupted) == CUTS
    for frame in uninterrupted:
        result, state = frame.result, frame.result.state
        assert set(result.nodes) == {node.node_id for node in graph.nodes}
        assert not (result.new_intents or result.refresh_requests or state.pending or state.emitted)
        assert not (state.children or state.action_activations or state.stopped)
