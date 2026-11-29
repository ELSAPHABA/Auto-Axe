"""Reference-only codec for condition state; no raw market values on disk."""

from typing import Annotated, Literal

from pydantic import Field

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import Id, Model
from autoaxe.domain.workflow_core import (
    CommittedObservation,
    Graph,
    Hash,
    IndicatorNode,
    Memory,
    RunState,
    WorkflowConditionNode,
    supports_committed_sequence,
)

ValueField = Literal["last_value", "baseline", "extreme"]
FIELDS: tuple[ValueField, ...] = ("last_value", "baseline", "extreme")


class Evidence(Model):
    ordinal: Annotated[int, Field(strict=True, ge=1)]
    series_id: Id
    version: Annotated[int, Field(strict=True, ge=1)]
    observation_id: Id
    receipt_hash: Hash


class ValueLink(Model):
    path: Annotated[tuple[Id, ...], Field(min_length=1, max_length=9)]
    field: ValueField
    evidence: Evidence


class ReferenceState(Model):
    control: RunState
    values: Annotated[tuple[ValueLink, ...], Field(max_length=900)]
    state_hash: Hash


Definitions = dict[tuple[str, int], Graph]
EvidencePool = dict[Evidence, CommittedObservation]


def evidence_order(item: Evidence) -> tuple[int, str, int, str]:
    return item.ordinal, item.series_id, item.version, item.observation_id


def check_control(graph: Graph, state: RunState) -> None:
    if (
        not supports_committed_sequence(graph)
        or state.stopped
        or state.stop_reason is not None
        or state.pending
        or state.emitted
        or state.refresh_attempted
        or state.action_activations
        or not state.memory.keys() <= {n.node_id for n in graph.nodes}
        or not state.children.keys()
        <= {n.node_id for n in graph.nodes if isinstance(n, WorkflowConditionNode)}
    ):
        raise ValueError("reference checkpoint requires condition-only control state")


def check_memory(memory: Memory) -> None:
    if (
        memory.members
        or memory.group_snapshot is not None
        or memory.group_refs
        or memory.last_sample_at is not None
        or memory.baseline_refs
        or memory.loop_invocation is not None
        or memory.loop_seen_refs
    ):
        raise ValueError("unsupported reference checkpoint memory")


def pack(
    graph: Graph, state: RunState, definitions: Definitions, pool: EvidencePool
) -> ReferenceState:
    links: list[ValueLink] = []
    ordered = sorted(pool, key=evidence_order)
    candidates: dict[tuple[str, str], list[Evidence]] = {}
    for evidence in ordered:
        observation = pool[evidence]
        if (evidence.series_id, evidence.observation_id) != (
            observation.series_id,
            observation.observation_id,
        ):
            raise ValueError("checkpoint evidence binding mismatch")
        candidates.setdefault((evidence.series_id, observation.value), []).append(evidence)

    def walk(g: Graph, s: RunState, path: tuple[str, ...]) -> RunState:
        check_control(g, s)
        nodes = {n.node_id: n for n in g.nodes}
        memory = {}
        for key, m in sorted(s.memory.items()):
            check_memory(m)
            node = nodes[key]
            for field in FIELDS:
                value = getattr(m, field)
                if value is None:
                    continue
                if not isinstance(node, IndicatorNode):
                    raise ValueError("numeric memory outside scalar indicator")
                choices = candidates.get((node.config.series_id, value), [])
                if field == "last_value":
                    choices = [
                        e for e in choices if canonical_sha256([e.observation_id]) == m.last_ref
                    ]
                if not choices:
                    raise ValueError("unresolved checkpoint numeric memory")
                links.append(ValueLink(path=(*path, key), field=field, evidence=choices[0]))
            memory[key] = m.model_copy(update=dict.fromkeys(FIELDS))
        children = {}
        for key, child in sorted(s.children.items()):
            node = nodes[key]
            assert isinstance(node, WorkflowConditionNode)
            if child.run_id != canonical_sha256([s.run_id, key]):
                raise ValueError("checkpoint child invocation mismatch")
            children[key] = walk(
                definitions[(node.config.workflow_id, node.config.workflow_version)],
                child,
                (*path, key),
            )
        return s.model_copy(update={"memory": memory, "children": children})

    control = walk(graph, state, ())
    return ReferenceState(
        control=control,
        values=tuple(links),
        state_hash=canonical_sha256(state.model_dump(mode="json")),
    )


def restore(
    graph: Graph, packed: ReferenceState, definitions: Definitions, pool: EvidencePool
) -> RunState:
    links = {(v.path, v.field): v.evidence for v in packed.values}
    if len(links) != len(packed.values) or set(pool) != set(links.values()):
        raise ValueError("checkpoint value link set mismatch")

    def walk(g: Graph, s: RunState, path: tuple[str, ...]) -> RunState:
        check_control(g, s)
        nodes = {n.node_id: n for n in g.nodes}
        memory = {}
        for key, m in sorted(s.memory.items()):
            check_memory(m)
            if any(getattr(m, f) is not None for f in FIELDS):
                raise ValueError("checkpoint contains a raw market value")
            node = nodes[key]
            updates: dict[str, str] = {}
            for field in FIELDS:
                evidence = links.pop(((*path, key), field), None)
                if evidence is None:
                    continue
                observation = pool[evidence]
                if (
                    not isinstance(node, IndicatorNode)
                    or node.config.series_id != evidence.series_id
                    or (observation.series_id, observation.observation_id)
                    != (evidence.series_id, evidence.observation_id)
                    or (
                        field == "last_value"
                        and canonical_sha256([evidence.observation_id]) != m.last_ref
                    )
                ):
                    raise ValueError("checkpoint value link binding mismatch")
                updates[field] = observation.value
            memory[key] = m.model_copy(update=updates)
        children = {}
        for key, child in sorted(s.children.items()):
            node = nodes[key]
            assert isinstance(node, WorkflowConditionNode)
            if child.run_id != canonical_sha256([s.run_id, key]):
                raise ValueError("checkpoint child invocation mismatch")
            children[key] = walk(
                definitions[(node.config.workflow_id, node.config.workflow_version)],
                child,
                (*path, key),
            )
        return s.model_copy(update={"memory": memory, "children": children})

    restored = walk(graph, packed.control, ())
    if links or canonical_sha256(restored.model_dump(mode="json")) != packed.state_hash:
        raise ValueError("checkpoint restored state hash mismatch")
    return restored
