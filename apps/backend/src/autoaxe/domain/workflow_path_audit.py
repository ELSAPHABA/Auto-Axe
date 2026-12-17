"""Presentation-only, reference-redacted paths derived from verified evaluations."""

from typing import Annotated, Self

from pydantic import Field, model_validator

from autoaxe.domain.stock_groups import Id, Model
from autoaxe.domain.workflow_core import Graph, Hash, NodeResult, Truth, WorkflowConditionNode
from autoaxe.domain.workflow_refresh_scope import EdgeStatus, Path, Trace, active_scope
from autoaxe.domain.workflow_summary import condition_summary


class EdgeAudit(Model):
    edge_id: Id
    source_node_id: Id
    source_port: str
    target_node_id: Id
    target_port: str
    status: EdgeStatus


class ConditionCounts(Model):
    fulfilled: Annotated[int, Field(strict=True, ge=0, le=100)]
    total: Annotated[int, Field(strict=True, ge=1, le=100)]

    @model_validator(mode="after")
    def fulfilled_within_total(self) -> Self:
        if self.fulfilled > self.total:
            raise ValueError("fulfilled conditions exceed total")
        return self


class InvocationAudit(Model):
    path: tuple[Id, ...]
    workflow_id: Id
    workflow_version: int
    approval_hash: Hash
    reset_epoch: int
    nodes: dict[Id, NodeResult]
    edges: tuple[EdgeAudit, ...]
    condition_counts: ConditionCounts | None = Field(default=None, exclude_if=lambda v: v is None)


def direct_condition_counts(graph: Graph, results: dict[str, NodeResult]) -> ConditionCounts | None:
    """Count canonical expression rows only from complete typed invocation evidence."""
    rows = condition_summary(graph)
    if (
        not rows
        or results.keys() != {node.node_id for node in graph.nodes}
        or any(
            not isinstance(result, NodeResult)
            or not isinstance(result.raw, Truth)
            or not isinstance(result.effective, Truth)
            for result in results.values()
        )
    ):
        return None
    return ConditionCounts(
        fulfilled=sum(results[row.node_id].effective is Truth.TRUE for row in rows),
        total=len(rows),
    )


def build(
    graph: Graph,
    workflows: dict[tuple[str, int], Graph],
    nodes: dict[str, NodeResult],
    trace: Trace,
    epoch: int,
    *,
    include_condition_counts: bool = False,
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
                condition_counts=(
                    direct_condition_counts(g, results)
                    if include_condition_counts and len(path) == 1
                    else None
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
