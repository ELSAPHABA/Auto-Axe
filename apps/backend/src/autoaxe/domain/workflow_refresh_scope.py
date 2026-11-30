"""Select related active scalar dependencies without changing evaluation state."""

from collections import defaultdict
from collections.abc import Mapping

from autoaxe.domain.workflow_core import (
    Edge,
    EvaluationResult,
    Graph,
    GroupCompareNode,
    GroupMemberNode,
    GroupNode,
    IndicatorNode,
    NodeResult,
    SwitchNode,
    Truth,
    WorkflowConditionNode,
)

Path = tuple[str, ...]
Trace = dict[Path, EvaluationResult]
Source = IndicatorNode | GroupNode | GroupMemberNode | GroupCompareNode
INACTIVE = {Truth.SKIPPED, Truth.UNEVALUATED}


def active_scope(
    graph: Graph,
    workflows: dict[tuple[str, int], Graph],
    root: Mapping[str, NodeResult],
    trace: Trace,
) -> tuple[dict[Path, Source], dict[Path, set[Path]]]:
    """Expand evaluated invocations; use only edges admitted by this evaluation."""
    sources: dict[Path, Source] = {}
    links: dict[Path, set[Path]] = defaultdict(set)

    def walk(g: Graph, path: Path, results: Mapping[str, NodeResult]) -> None:
        nodes = {n.node_id: n for n in g.nodes}
        active = {k for k, v in results.items() if v.effective not in INACTIVE}

        def edge_value(e: Edge) -> Truth:
            src = results[e.source_node_id]
            if isinstance(nodes[e.source_node_id], SwitchNode):
                return Truth.TRUE if src.selected_port == e.source_port else Truth.SKIPPED
            if e.source_port == "result" or src.effective in INACTIVE:
                return src.effective
            return Truth.TRUE if src.effective.value.lower() == e.source_port else Truth.SKIPPED

        for key in active:
            n = nodes[key]
            if isinstance(n, (IndicatorNode, GroupNode, GroupMemberNode, GroupCompareNode)):
                sources[(*path, key)] = n
            if isinstance(n, WorkflowConditionNode):
                child_path = (*path, key)
                invocation = trace.get(child_path)
                if invocation is not None:
                    child = workflows[(n.config.workflow_id, n.config.workflow_version)]
                    walk(child, child_path, invocation.nodes)
                    output = next(
                        n.node_id for n in child.nodes if n.node_type == "condition_result"
                    )
                    if invocation.nodes[output].effective not in INACTIVE:
                        links[(*child_path, output)].add(child_path)
        for e in g.edges:
            if e.source_node_id not in active or e.target_node_id not in active:
                continue
            value = edge_value(e)
            selected = (
                value == Truth.TRUE if e.target_port == "activation" else value not in INACTIVE
            )
            if not selected:
                continue
            # Later switch cases were not inspected after the selected case.
            if isinstance(nodes[e.target_node_id], SwitchNode) and e.target_port != "activation":
                cases = sorted(
                    (
                        x
                        for x in g.edges
                        if x.target_node_id == e.target_node_id and x.target_port != "activation"
                    ),
                    key=lambda x: x.target_port,
                )
                examined = []
                for case in cases:
                    examined.append(case.target_port)
                    if edge_value(case) != Truth.FALSE:
                        break
                if e.target_port not in examined:
                    continue
            links[(*path, e.source_node_id)].add((*path, e.target_node_id))

    walk(graph, (), root)
    return sources, links


def related_paths(
    links: dict[Path, set[Path]],
    hits: set[Path],
) -> set[Path]:
    """Downstream consumers plus their active prerequisites, not other branches."""

    def closure(seed: set[Path], edges: dict[Path, set[Path]]) -> set[Path]:
        seen = set(seed)
        todo = list(seed)
        while todo:
            for target in edges.get(todo.pop(), set()) - seen:
                seen.add(target)
                todo.append(target)
        return seen

    reverse: dict[Path, set[Path]] = defaultdict(set)
    for source, targets in links.items():
        for target in targets:
            reverse[target].add(source)
    return closure(closure(hits, links), reverse)


def related(
    sources: dict[Path, Source],
    links: dict[Path, set[Path]],
    hits: set[Path],
) -> set[str]:
    relevant = related_paths(links, hits)
    return {
        n.config.series_id
        for p, n in sources.items()
        if p in relevant and isinstance(n, IndicatorNode)
    } - {
        n.config.series_id for p, n in sources.items() if p in hits and isinstance(n, IndicatorNode)
    }
