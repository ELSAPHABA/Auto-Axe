"""Read-only projection of pinned graph conditions, never a second evaluator."""

from autoaxe.domain.stock_groups import Id, Model
from autoaxe.domain.workflow_core import Edge, Graph


class ConditionSummary(Model):
    node_id: Id
    inputs: tuple[Id, ...] = ()
    edges: tuple[Edge, ...] = ()


CONDITIONS = frozenset(
    {
        "indicator",
        "group_condition",
        "group_member_condition",
        "group_comparison",
        "workflow_condition",
        "controlled_loop",
        "logic",
        "latch",
    }
)


def condition_summary(graph: Graph) -> tuple[ConditionSummary, ...]:
    """One row per outer AND/OR result or independent predicate.

    Logic and latch wrappers are expanded recursively. Other controls
    (including a pinned child workflow) are opaque inputs. A shared input
    appears once per expression detail but never contributes another
    top-level row.
    """
    logical = {n.node_id for n in graph.nodes if n.node_type in {"logic", "latch"}}
    incoming: dict[str, list[Edge]] = {i: [] for i in logical}
    consumed: set[str] = set()
    for e in graph.edges:
        if e.target_node_id in logical:
            incoming[e.target_node_id].append(e)
            consumed.add(e.source_node_id)
    rows = []
    order = graph.order()
    for root in graph.nodes:
        if root.node_type not in CONDITIONS or root.node_id in consumed:
            continue
        visited: set[str] = set()
        edges: dict[str, Edge] = {}
        todo = [root.node_id]
        while todo:
            current = todo.pop()
            for e in incoming.get(current, []):
                edges[e.edge_id] = e
                if e.source_node_id not in visited:
                    visited.add(e.source_node_id)
                    todo.append(e.source_node_id)
        rows.append(
            ConditionSummary(
                node_id=root.node_id,
                inputs=tuple(i for i in order if i in visited),
                edges=tuple(e for e in graph.edges if e.edge_id in edges),
            )
        )
    return tuple(rows)
