"""Reference-only codec for mixed scalar, group, member and relative memory."""

from typing import Annotated

from pydantic import Field

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, StockGroup
from autoaxe.domain.workflow_core import (
    CommittedGroupSnapshot,
    CommittedObservation,
    Graph,
    GroupCompareNode,
    GroupMemberNode,
    GroupNode,
    Hash,
    IndicatorNode,
    Memory,
    RunState,
    WorkflowConditionNode,
    committed_relative,
    group_pins,
    supports_committed_mixed,
    validate_dependencies,
)
from autoaxe.domain.workflow_group_checkpoint import Link, check_memory, value_for
from autoaxe.domain.workflow_reference_checkpoint import FIELDS, ValueField

Evidence = tuple[tuple[CommittedObservation, ...], tuple[CommittedGroupSnapshot, ...]]
Pool = dict[int, Evidence]
Definitions = dict[tuple[str, int], StockGroup]
Workflows = dict[tuple[str, int], Graph]
Path = tuple[tuple[str, ...], str, str | None, ValueField]


class MixedLink(Link):
    # Absent for root links to preserve existing 0050 anchor hashes.
    path: Annotated[tuple[Id, ...], Field(max_length=7)] = Field(
        default=(),
        exclude_if=lambda v: not v,
    )


class ReferenceState(Model):
    control: RunState
    links: Annotated[tuple[MixedLink, ...], Field(max_length=900)]
    state_hash: Hash


def value_at(
    node: IndicatorNode | GroupNode | GroupMemberNode | GroupCompareNode,
    member: str | None,
    memory: Memory,
    field: ValueField,
    evidence: Evidence,
) -> str | None:
    observations, snapshots = evidence
    if isinstance(node, IndicatorNode):
        if member is not None or memory.baseline_refs:
            return None
        matches = [o for o in observations if o.series_id == node.config.series_id]
        if len(matches) != 1 or matches[0].unit != node.config.unit:
            return None
        obs = matches[0]
        if field == "last_value" and canonical_sha256([obs.observation_id]) != memory.last_ref:
            return None
        return obs.value
    bound = []
    for pin in group_pins(node):
        candidates = [
            s
            for s in snapshots
            if (s.group_id, s.version, s.group_checksum, s.policy.checksum())
            == (pin.group_id, pin.group_version, pin.group_checksum, pin.policy_checksum)
        ]
        if len(candidates) != 1:
            return None
        bound.append(candidates[0])
    if isinstance(node, (GroupNode, GroupMemberNode)):
        return value_for(node, member, memory, field, bound[0])
    if member is not None or len(bound) != 2:
        return None
    refs = tuple(r for s in bound for k in sorted(s.input_refs) for r in s.input_refs[k])
    baselines = tuple(s.input_refs[k][1] for s in bound for k in sorted(s.input_refs))
    if baselines != memory.baseline_refs or (
        field == "last_value" and canonical_sha256(refs) != memory.last_ref
    ):
        return None
    return committed_relative(bound[0], bound[1], node.config.metric)


def transform(
    graph: Graph,
    definitions: Definitions,
    state: RunState,
    pool: Pool,
    links: dict[Path, int],
    *,
    restore: bool,
    workflows: Workflows,
    path: tuple[str, ...] = (),
) -> RunState:
    nodes = {n.node_id: n for n in graph.nodes}
    if (
        not supports_committed_mixed(graph)
        or state.stopped
        or state.stop_reason is not None
        or not state.children.keys()
        <= {n.node_id for n in graph.nodes if isinstance(n, WorkflowConditionNode)}
        or state.pending
        or state.emitted
        or state.refresh_attempted
        or state.action_activations
        or not state.memory.keys() <= nodes.keys()
    ):
        raise ValueError("unsupported mixed checkpoint control")
    ordered = sorted(pool)

    def numeric(key: str, member: str | None, memory: Memory) -> Memory:
        check_memory(memory)
        if memory.members:
            raise ValueError("nested mixed member memory")
        node = nodes[key]
        updates: dict[str, str | None] = {}
        for field in FIELDS:
            link_path = path, key, member, field
            value = getattr(memory, field)
            if restore:
                if value is not None:
                    raise ValueError("raw mixed checkpoint value")
                ordinal = links.pop(link_path, None)
                if ordinal is None:
                    continue
                if not isinstance(
                    node, (IndicatorNode, GroupNode, GroupMemberNode, GroupCompareNode)
                ):
                    raise ValueError("mixed link outside input node")
                resolved = value_at(node, member, memory, field, pool[ordinal])
                if resolved is None:
                    raise ValueError("mixed checkpoint reference mismatch")
                updates[field] = resolved
            elif value is not None:
                if not isinstance(
                    node, (IndicatorNode, GroupNode, GroupMemberNode, GroupCompareNode)
                ):
                    raise ValueError("mixed numeric memory outside input node")
                ordinal = next(
                    (i for i in ordered if value_at(node, member, memory, field, pool[i]) == value),
                    None,
                )
                if ordinal is None:
                    raise ValueError("unresolved mixed checkpoint value")
                links[link_path] = ordinal
                updates[field] = None
        return memory.model_copy(update=updates)

    memories = {}
    for key, memory in sorted(state.memory.items()):
        check_memory(memory)
        node = nodes[key]
        if memory.members:
            if not isinstance(node, GroupMemberNode):
                raise ValueError("unexpected mixed member memory")
            group = definitions[(node.config.group_id, node.config.group_version)]
            if memory.members.keys() != {m.instrument_id for m in group.members}:
                raise ValueError("mixed checkpoint member set mismatch")
            if any(getattr(memory, f) is not None for f in FIELDS) or memory.baseline_refs:
                raise ValueError("mixed checkpoint parent numeric memory")
            memories[key] = memory.model_copy(
                update={
                    "members": {i: numeric(key, i, m) for i, m in sorted(memory.members.items())}
                }
            )
        else:
            memories[key] = numeric(key, None, memory)
    children = {}
    for key, child in sorted(state.children.items()):
        node = nodes[key]
        assert isinstance(node, WorkflowConditionNode)
        if child.run_id != canonical_sha256([state.run_id, key]):
            raise ValueError("mixed checkpoint child invocation mismatch")
        children[key] = transform(
            workflows[(node.config.workflow_id, node.config.workflow_version)],
            definitions,
            child,
            pool,
            links,
            restore=restore,
            workflows=workflows,
            path=(*path, key),
        )
    return state.model_copy(update={"memory": memories, "children": children})


def pack(
    graph: Graph,
    definitions: Definitions,
    state: RunState,
    pool: Pool,
    workflows: Workflows | None = None,
) -> ReferenceState:
    children = workflows or {}
    validate_dependencies(graph, children)
    links: dict[Path, int] = {}
    control = transform(graph, definitions, state, pool, links, restore=False, workflows=children)
    return ReferenceState(
        control=control,
        links=tuple(
            MixedLink(path=p, node_id=k, member_id=m, field=f, ordinal=i)
            for (p, k, m, f), i in links.items()
        ),
        state_hash=canonical_sha256(state.model_dump(mode="json")),
    )


def unpack(
    graph: Graph,
    definitions: Definitions,
    packed: ReferenceState,
    pool: Pool,
    workflows: Workflows | None = None,
) -> RunState:
    children = workflows or {}
    validate_dependencies(graph, children)
    links = {(v.path, v.node_id, v.member_id, v.field): v.ordinal for v in packed.links}
    if len(links) != len(packed.links) or set(links.values()) != set(pool):
        raise ValueError("mixed checkpoint link set mismatch")
    state = transform(
        graph, definitions, packed.control, pool, links, restore=True, workflows=children
    )
    if links or canonical_sha256(state.model_dump(mode="json")) != packed.state_hash:
        raise ValueError("mixed checkpoint state hash mismatch")
    return state
