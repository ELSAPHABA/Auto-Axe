"""Presentation-only, reference-redacted paths derived from verified evaluations."""

from autoaxe.domain.stock_groups import Id, Model
from autoaxe.domain.workflow_core import Graph, Hash, NodeResult, WorkflowConditionNode
from autoaxe.domain.workflow_refresh_scope import EdgeStatus, Path, Trace, active_scope


class EdgeAudit(Model):
    edge_id: Id
    source_node_id: Id
    source_port: str
    target_node_id: Id
    target_port: str
    status: EdgeStatus


class InvocationAudit(Model):
    path: tuple[Id, ...]
    workflow_id: Id
    workflow_version: int
    approval_hash: Hash
    reset_epoch: int
    nodes: dict[Id, NodeResult]
    edges: tuple[EdgeAudit, ...]


def build(
    graph: Graph,
    workflows: dict[tuple[str, int], Graph],
    nodes: dict[str, NodeResult],
    trace: Trace,
    epoch: int,
) -> tuple[InvocationAudit, ...]:
    edges: dict[tuple[Path, str], EdgeStatus] = {}
    active_scope(graph, workflows, nodes, trace, edge_states=edges)
    views = []

    def walk(g: Graph, path: Path, results: dict[str, NodeResult], reset: int) -> None:
        views.append(
            InvocationAudit(
                path=path,
                workflow_id=g.workflow_id,
                workflow_version=g.workflow_version,
                approval_hash=g.approval_hash(),
                reset_epoch=reset,
                nodes={k: v.model_copy(update={"value": None}) for k, v in results.items()},
                edges=tuple(
                    EdgeAudit(
                        edge_id=e.edge_id,
                        source_node_id=e.source_node_id,
                        source_port=e.source_port,
                        target_node_id=e.target_node_id,
                        target_port=e.target_port,
                        status=edges.get((path, e.edge_id), "unevaluated"),
                    )
                    for e in g.edges
                ),
            )
        )
        for n in g.nodes:
            call = (*path, n.node_id)
            if isinstance(n, WorkflowConditionNode) and call in trace:
                invocation = trace[call]
                child = workflows[(n.config.workflow_id, n.config.workflow_version)]
                walk(child, call, invocation.nodes, invocation.state.reset_epoch)

    walk(graph, (), nodes, epoch)
    return tuple(views)
