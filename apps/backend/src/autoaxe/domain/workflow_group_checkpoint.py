"""Reference codec for committed group and per-member condition memory."""

from typing import Annotated

from pydantic import Field

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model, StockGroup
from autoaxe.domain.workflow_core import (
    CommittedGroupSnapshot,
    Graph,
    GroupMemberNode,
    GroupNode,
    Hash,
    Memory,
    RunState,
    supports_committed_group,
)
from autoaxe.domain.workflow_reference_checkpoint import FIELDS, ValueField


class Link(Model):
    node_id: Id
    member_id: Id | None = None
    field: ValueField
    ordinal: Annotated[int, Field(strict=True, ge=1, le=65536)]


class ReferenceState(Model):
    control: RunState
    links: Annotated[tuple[Link, ...], Field(max_length=900)]
    state_hash: Hash


Pool = dict[int, CommittedGroupSnapshot]


def check_control(graph: Graph, state: RunState) -> None:
    if (
        not supports_committed_group(graph)
        or state.stopped
        or state.stop_reason is not None
        or state.children
        or state.pending
        or state.emitted
        or state.refresh_attempted
        or state.action_activations
        or not state.memory.keys() <= {n.node_id for n in graph.nodes}
    ):
        raise ValueError("unsupported group checkpoint state")


def check_memory(memory: Memory) -> None:
    if (
        memory.group_snapshot is not None
        or memory.group_refs
        or memory.last_sample_at is not None
        or memory.loop_invocation is not None
        or memory.loop_seen_refs
    ):
        raise ValueError("unsupported group checkpoint memory")


def value_for(
    node: GroupNode | GroupMemberNode,
    member: str | None,
    memory: Memory,
    field: ValueField,
    snapshot: CommittedGroupSnapshot,
) -> str | None:
    if (snapshot.group_id, snapshot.version, snapshot.group_checksum) != (
        node.config.group_id,
        node.config.group_version,
        node.config.group_checksum,
    ) or snapshot.policy.checksum() != node.config.policy_checksum:
        return None
    if isinstance(node, GroupNode) and member is None:
        refs = tuple(r for k in sorted(snapshot.input_refs) for r in snapshot.input_refs[k])
        baselines = tuple(snapshot.input_refs[k][1] for k in sorted(snapshot.input_refs))
        value = snapshot.metrics.get(node.config.metric)
        if node.config.metric == "GROUP_RETURN_SPEED":
            if not snapshot.speed_refs:
                return None
            refs += snapshot.speed_refs
    elif isinstance(node, GroupMemberNode) and member in snapshot.input_refs:
        assert member is not None
        refs = snapshot.input_refs[member]
        baselines = (refs[1],)
        value = snapshot.returns.get(member)
    else:
        return None
    if baselines != memory.baseline_refs or (
        field == "last_value" and canonical_sha256(refs) != memory.last_ref
    ):
        return None
    return value


def transform(
    graph: Graph,
    group: StockGroup,
    state: RunState,
    pool: Pool,
    links: dict[tuple[str, str | None, ValueField], int],
    *,
    restore: bool,
) -> RunState:
    check_control(graph, state)
    nodes = {n.node_id: n for n in graph.nodes}
    ids = {m.instrument_id for m in group.members}
    ordered = sorted(pool)

    def scalar(key: str, member: str | None, memory: Memory) -> Memory:
        check_memory(memory)
        if memory.members:
            raise ValueError("nested group checkpoint member memory")
        node = nodes[key]
        updates: dict[str, str | None] = {}
        for field in FIELDS:
            path = key, member, field
            value = getattr(memory, field)
            if restore:
                if value is not None:
                    raise ValueError("raw numeric group checkpoint memory")
                ordinal = links.pop(path, None)
                if ordinal is None:
                    continue
                if not isinstance(node, (GroupNode, GroupMemberNode)):
                    raise ValueError("numeric link outside group node")
                resolved = value_for(node, member, memory, field, pool[ordinal])
                if resolved is None:
                    raise ValueError("group checkpoint link binding mismatch")
                updates[field] = resolved
            elif value is not None:
                if not isinstance(node, (GroupNode, GroupMemberNode)):
                    raise ValueError("numeric memory outside group node")
                ordinal = next(
                    (
                        i
                        for i in ordered
                        if value_for(node, member, memory, field, pool[i]) == value
                    ),
                    None,
                )
                if ordinal is None:
                    raise ValueError("unresolved group checkpoint memory")
                links[path] = ordinal
                updates[field] = None
        return memory.model_copy(update=updates)

    memories = {}
    for key, memory in sorted(state.memory.items()):
        check_memory(memory)
        node = nodes[key]
        if memory.members:
            if not isinstance(node, GroupMemberNode) or memory.members.keys() != ids:
                raise ValueError("group checkpoint member set mismatch")
            if any(getattr(memory, f) is not None for f in FIELDS) or memory.baseline_refs:
                raise ValueError("unexpected group parent numeric memory")
            memories[key] = memory.model_copy(
                update={
                    "members": {
                        ident: scalar(key, ident, m) for ident, m in sorted(memory.members.items())
                    }
                }
            )
        else:
            memories[key] = scalar(key, None, memory)
    return state.model_copy(update={"memory": memories})


def pack(graph: Graph, group: StockGroup, state: RunState, pool: Pool) -> ReferenceState:
    links: dict[tuple[str, str | None, ValueField], int] = {}
    control = transform(graph, group, state, pool, links, restore=False)
    return ReferenceState(
        control=control,
        links=tuple(
            Link(node_id=k, member_id=m, field=f, ordinal=i) for (k, m, f), i in links.items()
        ),
        state_hash=canonical_sha256(state.model_dump(mode="json")),
    )


def unpack(graph: Graph, group: StockGroup, packed: ReferenceState, pool: Pool) -> RunState:
    links = {(v.node_id, v.member_id, v.field): v.ordinal for v in packed.links}
    if len(links) != len(packed.links) or set(links.values()) != set(pool):
        raise ValueError("group checkpoint link set mismatch")
    state = transform(graph, group, packed.control, pool, links, restore=True)
    if links or canonical_sha256(state.model_dump(mode="json")) != packed.state_hash:
        raise ValueError("group checkpoint state hash mismatch")
    return state
