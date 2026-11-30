"""Pure DRY_RUN action admission; condition evaluation remains side-effect free."""

from datetime import datetime
from decimal import Decimal, localcontext
from typing import Literal

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.equity_price import MAPPING
from autoaxe.domain.stock_groups import Id, Model, Number, Time
from autoaxe.domain.types import decimal_string
from autoaxe.domain.workflow_core import (
    ControlNode,
    Empty,
    Graph,
    GroupCompareNode,
    GroupMemberNode,
    GroupNode,
    Hash,
    IndicatorNode,
    Intent,
    IntentNode,
    LatchNode,
    Node,
    NodeResult,
    TimerNode,
    Truth,
    WorkflowConditionNode,
    group_pins,
    validate_dependencies,
)


def has_actions(graph: Graph) -> bool:
    return any(n.node_type in {"intent", "stop"} for n in graph.nodes)


def condition_graph(graph: Graph) -> Graph:
    """Project root terminal actions only; original approval hash stays external."""
    if not has_actions(graph):
        return graph
    return graph.model_copy(
        update={
            "nodes": tuple(
                ControlNode(node_id=n.node_id, node_type="condition_result", config=Empty())
                if n.node_type in {"intent", "stop"}
                else n
                for n in graph.nodes
            )
        }
    )


def stop_graphs(
    graph: Graph,
    workflows: dict[tuple[str, int], Graph] | None = None,
    *,
    allow_scalar_stateful: bool = False,
    allow_group_stateful: bool = False,
    allow_temporal: bool = False,
) -> dict[str, Graph]:
    """Independent paths, including pinned condition-only invocations.

    Check the complete child graph, not just its output ancestors: evaluation
    visits the full pinned definition and requires its complete source set.
    Stateful comparisons and temporal nodes require the opted-in replay lane.
    """
    definitions = workflows or {}
    nodes = {n.node_id: n for n in graph.nodes}
    result = {}
    checked: set[tuple[str, int]] = set()

    def check_node(n: Node) -> None:
        if isinstance(n, (IndicatorNode, GroupNode, GroupMemberNode, GroupCompareNode)):
            if (
                n.config.trigger != "level"
                and not (
                    (allow_scalar_stateful and isinstance(n, IndicatorNode))
                    or (allow_group_stateful and not isinstance(n, IndicatorNode))
                )
            ) or (
                isinstance(n, GroupNode)
                and n.config.metric == "GROUP_RETURN_SPEED"
                and not allow_group_stateful
            ):
                raise ValueError("committed interrupt requires stateless level sources")
        elif isinstance(n, WorkflowConditionNode):
            key = n.config.workflow_id, n.config.workflow_version
            child = definitions.get(key)
            if child is None or child.approval_hash() != n.config.approval_hash:
                raise ValueError("missing or mismatched interrupt child")
            if key in checked:
                return
            checked.add(key)
            if any(e.target_port != "condition" or e.source_port != "result" for e in child.edges):
                raise ValueError("committed interrupt child path must be independent")
            for child_node in child.nodes:
                check_node(child_node)
        elif isinstance(n, (LatchNode, TimerNode)) and allow_temporal:
            return
        elif n.node_type not in {"stop", "logic", "fork", "condition_result"}:
            raise ValueError("unsupported committed interrupt dependency")

    for stop in (n for n in graph.nodes if n.node_type == "stop"):
        seen = {stop.node_id}
        todo = [stop.node_id]
        while todo:
            current = todo.pop()
            for e in graph.edges:
                if e.target_node_id != current:
                    continue
                if e.source_node_id not in seen:
                    seen.add(e.source_node_id)
                    todo.append(e.source_node_id)
        projected = condition_graph(graph)
        independent = projected.model_copy(
            update={
                "nodes": tuple(n for n in projected.nodes if n.node_id in seen),
                "edges": tuple(e for e in graph.edges if e.target_node_id in seen),
                "presentation": {},
            }
        )
        # The original dependency validator enforces pin identity, expanded
        # size/depth/cycle limits and the child condition-only contract.
        referenced = validate_dependencies(independent, definitions)
        for key in seen:
            check_node(nodes[key])
        result[stop.node_id] = independent
        subtree = tuple(n for g in (independent, *referenced) for n in g.nodes)
        if not allow_group_stateful and any(
            isinstance(n, IndicatorNode) and n.config.trigger != "level" for n in subtree
        ):
            if any(group_pins(n) for n in subtree):
                raise ValueError("stateful committed interrupt requires scalar-only subtree")
    return result


def stateful_stop(graph: Graph, workflows: dict[tuple[str, int], Graph]) -> bool:
    """Classify an already validated projected Stop path."""
    referenced = validate_dependencies(graph, workflows)
    return any(
        isinstance(n, (LatchNode, TimerNode))
        or (isinstance(n, GroupNode) and n.config.metric == "GROUP_RETURN_SPEED")
        or (
            isinstance(n, (IndicatorNode, GroupNode, GroupMemberNode, GroupCompareNode))
            and n.config.trigger != "level"
        )
        for g in (graph, *referenced)
        for n in g.nodes
    )


def mapped_symbol(node: IntentNode) -> str:
    matches = {
        symbol
        for (ident, _, _), symbol in MAPPING.items()
        if ident == node.config.instrument_id
        and f"{symbol}_REGULAR_PRICE" == node.config.price_series_id
    }
    if len(matches) != 1:
        raise ValueError("unverified committed action price mapping")
    return next(iter(matches))


class Activation(Model):
    activation_id: Hash
    node_id: Id
    epoch: int
    trigger_refs_hash: Hash
    generation: Hash
    parent_ordinal: int
    action_ordinal: Literal[0] = 0


class PriceEvidence(Model):
    instrument_id: Id
    series_id: Id
    observation_id: Id
    value: Number
    source_event_at: Time
    available_at: Time
    ingested_at: Time


def build_intent(
    graph: Graph,
    node: IntentNode,
    run_id: str,
    activation: Activation,
    price: PriceEvidence,
) -> Intent:
    with localcontext() as ctx:
        ctx.prec = 64
        notional = decimal_string(Decimal(node.config.quantity) * Decimal(price.value))
    return Intent(
        intent_id=canonical_sha256(
            [
                "DRY_RUN",
                None,
                graph.workflow_id,
                graph.workflow_version,
                run_id,
                activation.epoch,
                activation.activation_id,
                node.node_id,
                0,
            ]
        ),
        node_id=node.node_id,
        instrument_id=node.config.instrument_id,
        side=node.config.side,
        quantity=node.config.quantity,
        price=price.value,
        notional_usd=notional,
        observation_id=price.observation_id,
        refresh_generation=activation.generation,
        reset_epoch=activation.epoch,
        activation_id=activation.activation_id,
        action_ordinal=0,
    )


def admit(
    graph: Graph,
    node: IntentNode,
    run_id: str,
    activation: Activation,
    condition: NodeResult,
    *,
    epoch: int,
    at: datetime,
    deadline: datetime,
    source_quality_ok: bool,
    refresh_completed: bool,
    stopped: bool,
    stop_clear: bool,
    source_authorized: bool,
    price: PriceEvidence | None,
    prior_count: int,
    prior_notional: Decimal,
) -> tuple[Intent | None, str]:
    if stopped or not stop_clear:
        return None, "stop_gate"
    if not refresh_completed or at >= deadline or activation.epoch != epoch:
        return None, "refresh_gate"
    if not source_quality_ok or condition.effective != Truth.TRUE or not condition.input_refs:
        return None, "condition_or_quality_gate"
    if not source_authorized:
        return None, "source_trading_denied"
    risk = graph.risk
    cfg = node.config
    if (
        price is None
        or price.instrument_id != cfg.instrument_id
        or price.series_id != cfg.price_series_id
        or not price.source_event_at <= price.available_at <= price.ingested_at <= at
        or not 0 < Decimal(price.value)
        or (at - price.source_event_at).total_seconds() > risk.price_freshness_seconds
    ):
        return None, "price_gate"
    if (
        activation.node_id != node.node_id
        or cfg.instrument_id not in risk.instrument_ids
        or prior_count < 0
        or prior_notional < 0
        or prior_count >= risk.max_intents
        or Decimal(cfg.quantity) > Decimal(risk.max_quantity)
    ):
        return None, "risk_limit"
    intent = build_intent(graph, node, run_id, activation, price)
    with localcontext() as ctx:
        ctx.prec = 64
        if prior_notional + Decimal(intent.notional_usd) > Decimal(risk.max_notional_usd):
            return None, "notional_limit"
    return intent, "dry_run_intent"
