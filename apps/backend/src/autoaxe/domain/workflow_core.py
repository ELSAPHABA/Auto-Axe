"""Phase 3 deterministic fixture DRY_RUN graph contract and evaluator.

No network, order submission, external code, or implicit market permission.
All state transitions are returned for the mode-local transaction to commit.
"""

import re
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from enum import StrEnum
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, field_validator, model_validator

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.stock_groups import (
    METRICS,
    GroupPolicy,
    GroupSnapshot,
    Id,
    Model,
    Number,
    PriceSample,
    StockGroup,
    Time,
    Version,
    aggregate,
    relative_metric,
    return_speed,
    speed_observation_conflict,
)
from autoaxe.domain.types import decimal_string
from autoaxe.domain.workflow_calendar import (
    NY,
    SUPPORTED_VERSIONS,
    Cycle,
    advance,
    business_expiry,
    in_regular_session,
)

Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
PositiveSeconds = Annotated[int, Field(strict=True, ge=1, le=86400)]
INPUT_ARITY_ERROR = "invalid input arity"


class Truth(StrEnum):
    TRUE = "TRUE"
    FALSE = "FALSE"
    UNKNOWN = "UNKNOWN"
    SKIPPED = "SKIPPED"
    UNEVALUATED = "UNEVALUATED"


def combine(values: Sequence[Truth], minimum: int) -> Truth:
    if not values or not 1 <= minimum <= len(values):
        raise ValueError("invalid logical arity")
    if values.count(Truth.TRUE) >= minimum:
        return Truth.TRUE
    if len(values) - values.count(Truth.FALSE) < minimum:
        return Truth.FALSE
    return Truth.UNKNOWN


class Comparison(Model):
    operator: Literal["GTE", "LTE", "GT", "LT", "EQ", "BETWEEN"] = "GTE"
    threshold: Number
    upper: Number | None = None
    freshness_seconds: PositiveSeconds = 60
    trigger: Literal[
        "level", "cross_up", "cross_down", "change_pct", "reverse_down", "reverse_up"
    ] = "level"
    reversal: Number | None = None

    @model_validator(mode="after")
    def check(self) -> "Comparison":
        if self.operator == "BETWEEN":
            if self.upper is None or Decimal(self.upper) < Decimal(self.threshold):
                raise ValueError("invalid interval")
        elif self.upper is not None:
            raise ValueError("unexpected upper bound")
        if self.trigger in {"reverse_down", "reverse_up"}:
            if self.reversal is None or Decimal(self.reversal) <= 0:
                raise ValueError("positive reversal required")
        elif self.reversal is not None:
            raise ValueError("unexpected reversal")
        return self


class IndicatorConfig(Comparison):
    series_id: Id
    unit: Id


class GroupPin(Model):
    group_id: Id
    group_version: Version
    group_checksum: Hash
    policy_checksum: Hash


class GroupConfig(Comparison, GroupPin):
    metric: str

    @model_validator(mode="after")
    def metric_check(self) -> "GroupConfig":
        if (
            self.metric not in METRICS
            or self.trigger == "change_pct"
            or self.metric == "GROUP_RELATIVE_RETURN"
        ):
            raise ValueError("unsupported group metric or relative change of return")
        return self


class GroupMemberConfig(Comparison, GroupPin):
    aggregation: Literal["ALL", "ANY", "N_OF_M", "PERCENT"] = "ALL"
    minimum: Annotated[int, Field(strict=True, ge=1, le=100)] = 1
    percentage: Number = "100"

    @model_validator(mode="after")
    def member_check(self) -> "GroupMemberConfig":
        if self.trigger == "change_pct" or not 0 < Decimal(self.percentage) <= 100:
            raise ValueError("invalid member return comparison")
        return self


class GroupCompareConfig(Comparison, GroupPin):
    benchmark: GroupPin
    metric: Literal["GROUP_AVG_RETURN", "GROUP_WEIGHTED_RETURN", "GROUP_NET_BREADTH"]

    @model_validator(mode="after")
    def comparison_check(self) -> "GroupCompareConfig":
        if self.trigger == "change_pct" or (self.group_id, self.group_version) == (
            self.benchmark.group_id,
            self.benchmark.group_version,
        ):
            raise ValueError("invalid relative group comparison")
        return self


class LogicConfig(Model):
    operator: Literal["AND", "OR", "NOT", "N_OF_M"]
    minimum: Annotated[int, Field(strict=True, ge=1, le=100)] = 1


class LatchConfig(Model):
    hits: Annotated[int, Field(strict=True, ge=1, le=100)] = 1
    expires_seconds: PositiveSeconds | None = None
    expires_at: Time | None = Field(default=None, exclude_if=lambda v: v is None)
    expires_business_days: Annotated[int, Field(strict=True, ge=1, le=250)] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )

    @field_validator("expires_at", mode="before")
    @classmethod
    def absolute_timestamp(cls, value: object) -> object:
        if value is None or isinstance(value, datetime):
            return value
        if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})", value
        ):
            raise ValueError("explicit offset-aware ISO timestamp required")
        return value

    @model_validator(mode="after")
    def expiry_check(self) -> "LatchConfig":
        if (
            sum(
                v is not None
                for v in (self.expires_seconds, self.expires_at, self.expires_business_days)
            )
            > 1
        ):
            raise ValueError("choose exactly one latch expiry or reset only")
        return self


class TimerConfig(Model):
    seconds: PositiveSeconds


class JoinConfig(Model):
    policy: Literal["ALL", "ANY"]


CasePort = Literal["case_1", "case_2", "case_3", "case_4", "case_5", "case_6", "case_7", "case_8"]
CASE_PORTS = tuple(f"case_{i}" for i in range(1, 9))


class SwitchConfig(Model):
    case_count: Annotated[int, Field(strict=True, ge=2, le=8)] = 2


class IntentConfig(Model):
    instrument_id: Id
    price_series_id: Id
    side: Literal["BUY", "SELL"]
    quantity: Number

    @model_validator(mode="after")
    def positive(self) -> "IntentConfig":
        if not 0 < Decimal(self.quantity) <= Decimal("1e9"):
            raise ValueError("quantity outside supported bounds")
        return self


class Empty(Model):
    pass


class NodeBase(Model):
    node_id: Id
    node_schema_version: Literal[1] = 1


class IndicatorNode(NodeBase):
    node_type: Literal["indicator"]
    config: IndicatorConfig


class GroupNode(NodeBase):
    node_type: Literal["group_condition"]
    config: GroupConfig


class GroupMemberNode(NodeBase):
    node_type: Literal["group_member_condition"]
    config: GroupMemberConfig


class GroupCompareNode(NodeBase):
    node_type: Literal["group_comparison"]
    config: GroupCompareConfig


GroupSource = GroupNode | GroupMemberNode | GroupCompareNode


def group_pins(node: NodeBase) -> tuple[GroupPin, ...]:
    if isinstance(node, GroupCompareNode):
        return node.config, node.config.benchmark
    if isinstance(node, (GroupNode, GroupMemberNode)):
        return (node.config,)
    return ()


class WorkflowConditionConfig(Model):
    workflow_id: Id
    workflow_version: Version
    approval_hash: Hash


class WorkflowConditionNode(NodeBase):
    node_type: Literal["workflow_condition"]
    config: WorkflowConditionConfig


class LoopConfig(WorkflowConditionConfig):
    iterations: Annotated[int, Field(strict=True, ge=2, le=20)]
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=3600)]


class LoopNode(NodeBase):
    node_type: Literal["controlled_loop"]
    config: LoopConfig


class LogicNode(NodeBase):
    node_type: Literal["logic"]
    config: LogicConfig


class LatchNode(NodeBase):
    node_type: Literal["latch"]
    config: LatchConfig


class ControlNode(NodeBase):
    node_type: Literal["sequence", "branch", "fork", "condition_result", "stop"]
    config: Empty


class JoinNode(NodeBase):
    node_type: Literal["join"]
    config: JoinConfig


class SwitchNode(NodeBase):
    node_type: Literal["switch"]
    config: SwitchConfig


class TimerNode(NodeBase):
    node_type: Literal["wait", "timeout", "cooldown"]
    config: TimerConfig


class IntentNode(NodeBase):
    node_type: Literal["intent"]
    config: IntentConfig


Node = Annotated[
    IndicatorNode
    | GroupNode
    | GroupMemberNode
    | GroupCompareNode
    | WorkflowConditionNode
    | LoopNode
    | LogicNode
    | LatchNode
    | ControlNode
    | JoinNode
    | SwitchNode
    | TimerNode
    | IntentNode,
    Field(discriminator="node_type"),
]


class Edge(Model):
    edge_id: Id
    source_node_id: Id
    source_port: Literal["result", "true", "false", "unknown", "default"] | CasePort = "result"
    target_node_id: Id
    target_port: Literal["condition", "activation"] | CasePort = "condition"


class Position(Model):
    x: float
    y: float


class RiskPolicy(Model):
    instrument_ids: Annotated[tuple[Id, ...], Field(max_length=100)] = ()
    max_quantity: Number = "0"
    max_notional_usd: Number = "0"
    max_intents: Annotated[int, Field(strict=True, ge=0, le=100)] = 0
    price_freshness_seconds: PositiveSeconds = 10
    refresh_timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=300)] = 10

    @model_validator(mode="after")
    def bounds(self) -> "RiskPolicy":
        if len(set(self.instrument_ids)) != len(self.instrument_ids):
            raise ValueError("duplicate risk instrument")
        if not 0 <= Decimal(self.max_quantity) <= Decimal("1e9"):
            raise ValueError("invalid quantity limit")
        if not 0 <= Decimal(self.max_notional_usd) <= Decimal("1e12"):
            raise ValueError("invalid notional limit")
        return self


class ResetPolicy(Model):
    business_days: Annotated[int, Field(strict=True, ge=1, le=250)] = 1
    calendar_id: Literal["XNYS"] = "XNYS"
    calendar_version: Id
    timezone: Literal["America/New_York"] = "America/New_York"

    @model_validator(mode="after")
    def reviewed(self) -> "ResetPolicy":
        if self.calendar_version not in SUPPORTED_VERSIONS:
            raise ValueError("unverified workflow calendar version")
        return self


class Graph(Model):
    schema_version: Literal[2] = 2
    workflow_id: Id
    workflow_version: Version
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
    mode: Literal["DRY_RUN"] = "DRY_RUN"
    fixture_only: Literal[True] = True
    priority: Annotated[int, Field(strict=True, ge=0, le=9007199254740991)] = 50
    reset_policy: ResetPolicy
    # Omit the absent field from canonical serialization for existing v2 pins.
    execution_policy: Literal["once", "repeat_per_cycle", "repeat_per_activation"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    risk: RiskPolicy = Field(default_factory=RiskPolicy)
    nodes: Annotated[tuple[Node, ...], Field(min_length=1, max_length=100)]
    edges: Annotated[tuple[Edge, ...], Field(max_length=300)] = ()
    presentation: dict[Id, Position] = Field(default_factory=dict)

    def order(self) -> tuple[str, ...]:
        incoming: dict[str, set[str]] = {n.node_id: set() for n in self.nodes}
        for e in self.edges:
            incoming[e.target_node_id].add(e.source_node_id)
        try:
            return tuple(
                TopologicalSorter({k: sorted(v) for k, v in incoming.items()}).static_order()
            )
        except CycleError as exc:
            raise ValueError("graph cycle") from exc

    @model_validator(mode="after")
    def semantic(self) -> "Graph":
        nodes = {n.node_id: n for n in self.nodes}
        if len(nodes) != len(self.nodes) or len({e.edge_id for e in self.edges}) != len(self.edges):
            raise ValueError("duplicate node or edge")
        if not set(self.presentation) <= set(nodes):
            raise ValueError("unknown presentation node")
        incoming: dict[str, list[Edge]] = {i: [] for i in nodes}
        seen = set()
        for e in self.edges:
            src, dst = nodes.get(e.source_node_id), nodes.get(e.target_node_id)
            if src is None or dst is None or src is dst:
                raise ValueError("invalid edge reference")
            if src.node_type in {"intent", "stop", "condition_result"}:
                raise ValueError("terminal node cannot have output edge")
            if isinstance(src, SwitchNode):
                if e.source_port not in (
                    *CASE_PORTS[: src.config.case_count],
                    "default",
                    "unknown",
                ):
                    raise ValueError("invalid switch output port")
            elif e.source_port != "result" and (
                src.node_type != "branch" or e.source_port not in {"true", "false", "unknown"}
            ):
                raise ValueError("invalid branch port")
            if isinstance(dst, SwitchNode):
                if e.target_port not in CASE_PORTS[: dst.config.case_count]:
                    raise ValueError("invalid switch input port")
            elif e.target_port in CASE_PORTS:
                raise ValueError("case input requires switch")
            if e.target_port == "activation" and dst.node_type not in {
                "indicator",
                "group_condition",
                "group_member_condition",
                "group_comparison",
                "workflow_condition",
                "controlled_loop",
                "latch",
                "wait",
                "timeout",
                "cooldown",
            }:
                raise ValueError("unsupported activation port")
            key = (e.source_node_id, e.source_port, e.target_node_id, e.target_port)
            if key in seen:
                raise ValueError("duplicate edge")
            seen.add(key)
            incoming[e.target_node_id].append(e)
        for node in self.nodes:
            edges = incoming[node.node_id]
            if isinstance(node, SwitchNode):
                if sorted(e.target_port for e in edges) != list(
                    CASE_PORTS[: node.config.case_count]
                ):
                    raise ValueError("switch requires exactly one input per ordered case")
                continue
            count = sum(e.target_port == "condition" for e in edges)
            if len(edges) - count > 1:
                raise ValueError("multiple activation inputs")
            if isinstance(
                node,
                (
                    IndicatorNode,
                    GroupNode,
                    GroupMemberNode,
                    GroupCompareNode,
                    WorkflowConditionNode,
                    LoopNode,
                ),
            ):
                valid = count == 0
                if (
                    isinstance(node, (WorkflowConditionNode, LoopNode))
                    and node.config.workflow_id == self.workflow_id
                ):
                    raise ValueError("self workflow reference")
            elif isinstance(node, LogicNode):
                valid = count == 1 if node.config.operator == "NOT" else count >= 2
                if node.config.operator == "N_OF_M":
                    valid = valid and node.config.minimum <= count
            elif node.node_type in {"sequence", "join"}:
                valid = count >= 2
            else:
                valid = count == 1
            if not valid:
                raise ValueError(INPUT_ARITY_ERROR)
        self.order()
        # Independent Stop paths cannot be branch-gated or action-dependent.
        for node in self.nodes:
            if node.node_type == "stop":
                todo = [node.node_id]
                visited: set[str] = set()
                while todo:
                    i = todo.pop()
                    if i in visited:
                        continue
                    visited.add(i)
                    for edge in incoming[i]:
                        if edge.target_port != "condition" or edge.source_port != "result":
                            raise ValueError("stop path must be independent")
                        if nodes[edge.source_node_id].node_type in {
                            "sequence",
                            "branch",
                            "join",
                            "switch",
                            "controlled_loop",
                        }:
                            raise ValueError("stop path cannot depend on execution branch")
                        todo.append(edge.source_node_id)
        if not any(n.node_type in {"condition_result", "intent", "stop"} for n in self.nodes):
            raise ValueError("missing graph terminal")
        return self

    def approval_hash(self) -> str:
        return canonical_sha256(self.model_dump(mode="json", exclude={"presentation"}))


class Observation(Model):
    series_id: Id
    observation_id: Id
    unit: Id
    value: Number | None
    source_event_at: Time | None
    available_at: Time
    quality: Literal["fixture", "missing", "stale", "unapproved", "halted"]

    @model_validator(mode="after")
    def time_order(self) -> "Observation":
        if self.source_event_at is not None and self.source_event_at > self.available_at:
            raise ValueError("availability precedes observation")
        return self


class GroupFrame(Model):
    group_id: Id
    version: Version
    policy: GroupPolicy
    samples: Annotated[tuple[PriceSample, ...], Field(max_length=100)]


class RefreshAck(Model):
    generation: Hash
    status: Literal["completed", "failed"]


class Evaluation(Model):
    event_id: Id
    evaluation_at: Time
    observations: Annotated[tuple[Observation, ...], Field(max_length=200)] = ()
    groups: Annotated[tuple[GroupFrame, ...], Field(max_length=20)] = ()
    refresh: RefreshAck | None = None

    @model_validator(mode="after")
    def check(self) -> "Evaluation":
        if len({x.series_id for x in self.observations}) != len(self.observations):
            raise ValueError("duplicate series")
        if len({(x.group_id, x.version) for x in self.groups}) != len(self.groups):
            raise ValueError("duplicate group frame")
        if any(x.policy.as_of != self.evaluation_at for x in self.groups):
            raise ValueError("group as-of mismatch")
        return self


class CommittedObservation(Model):
    """Server-resolved scalar evidence, distinct from the public fixture model."""

    series_id: Id
    observation_id: Id
    unit: Id
    value: Number
    source_event_at: Time
    available_at: Time
    quality: Literal["committed"] = "committed"

    @model_validator(mode="after")
    def time_order(self) -> "CommittedObservation":
        if self.source_event_at > self.available_at:
            raise ValueError("availability precedes observation")
        return self


class CommittedEvaluation(Model):
    """Internal historical single-snapshot check, never a fixture mutation."""

    event_id: Id
    evaluation_at: Time
    observations: Annotated[tuple[CommittedObservation, ...], Field(max_length=200)]
    groups: tuple[GroupFrame, ...] = ()
    refresh: None = None

    @model_validator(mode="after")
    def check(self) -> "CommittedEvaluation":
        if self.groups or len({o.series_id for o in self.observations}) != len(self.observations):
            raise ValueError("unsupported committed snapshot")
        return self


def supports_committed_check(graph: Graph) -> bool:
    return all(
        n.node_type
        in {
            "indicator",
            "logic",
            "branch",
            "fork",
            "join",
            "switch",
            "workflow_condition",
            "condition_result",
        }
        and (not isinstance(n, IndicatorNode) or n.config.trigger == "level")
        for n in graph.nodes
    )


class CommittedSequenceEvaluation(CommittedEvaluation):
    """Internal reference-replayed condition event, not a public fixture event."""


class CommittedGroupSnapshot(Model):
    """Server-resolved group return inputs; never a public fixture sample."""

    group_id: Id
    version: Version
    group_checksum: Hash
    policy: GroupPolicy
    input_refs: dict[Id, tuple[Id, Id]]
    source_times: dict[Id, Time]
    returns: dict[Id, Number]
    metrics: dict[str, Number | None]
    baseline_times: dict[Id, Time] = Field(default_factory=dict, exclude_if=lambda v: not v)
    speed_refs: tuple[Id, ...] = Field(default=(), exclude_if=lambda v: not v)


class CommittedGroupEvaluation(CommittedEvaluation):
    """Internal single-group event; a missing snapshot explicitly breaks continuity."""

    snapshot: CommittedGroupSnapshot | None = None


class CommittedMixedEvaluation(CommittedEvaluation):
    """Internal unified scalar/group event; never accepted as a fixture event."""

    snapshots: Annotated[tuple[CommittedGroupSnapshot, ...], Field(max_length=32)]

    @model_validator(mode="after")
    def unique_groups(self) -> "CommittedMixedEvaluation":
        keys = {(s.group_id, s.version) for s in self.snapshots}
        if len(keys) != len(self.snapshots):
            raise ValueError("duplicate committed group")
        return self


def supports_committed_mixed(graph: Graph) -> bool:
    # Individual invocations may be scalar-only; the mixed adapter requires
    # at least one group across the complete pinned dependency tree.
    return all(
        n.node_type
        in {
            "indicator",
            "group_condition",
            "group_member_condition",
            "group_comparison",
            "logic",
            "branch",
            "fork",
            "join",
            "switch",
            "sequence",
            "latch",
            "condition_result",
            "wait",
            "timeout",
            "cooldown",
            "workflow_condition",
        }
        for n in graph.nodes
    )


def supports_committed_group(graph: Graph) -> bool:
    pins = {
        (p.group_id, p.group_version, p.group_checksum, p.policy_checksum)
        for n in graph.nodes
        for p in group_pins(n)
    }
    return len(pins) == 1 and all(
        n.node_type
        in {"group_condition", "group_member_condition", "logic", "latch", "condition_result"}
        for n in graph.nodes
    )


def supports_committed_sequence(graph: Graph) -> bool:
    return all(
        n.node_type
        in {
            "indicator",
            "logic",
            "branch",
            "fork",
            "join",
            "switch",
            "workflow_condition",
            "condition_result",
            "sequence",
            "latch",
            "wait",
            "timeout",
            "cooldown",
        }
        for n in graph.nodes
    )


class Memory(Model):
    last_ref: str | None = None
    last_raw: Truth = Truth.UNKNOWN
    last_value: Number | None = None
    baseline: Number | None = None
    extreme: Number | None = None
    armed: bool = True
    hits: int = 0
    stage: int = 0
    since: Time | None = None
    expires: Time | None = None
    members: dict[Id, "Memory"] = Field(default_factory=dict)
    group_snapshot: GroupSnapshot | None = None
    group_refs: tuple[str, ...] = ()
    last_sample_at: Time | None = None
    baseline_refs: tuple[str, ...] = ()
    loop_invocation: Hash | None = None
    loop_seen_refs: tuple[Hash, ...] = ()


class RefreshRequest(Model):
    generation: Hash
    node_id: Id
    created_at: Time
    deadline_at: Time
    dependencies: tuple[str, ...]
    activation_id: Hash | None = Field(default=None, exclude_if=lambda value: value is None)
    action_ordinal: Literal[0] | None = Field(default=None, exclude_if=lambda value: value is None)


class ActionActivation(Model):
    activation_id: Hash
    trigger_refs_hash: Hash
    armed: bool = False


class Intent(Model):
    intent_id: Hash
    node_id: Id
    mode: Literal["DRY_RUN"] = "DRY_RUN"
    instrument_id: Id
    side: Literal["BUY", "SELL"]
    quantity: Number
    price: Number
    notional_usd: Number
    observation_id: Id
    refresh_generation: Hash
    reset_epoch: int = 0
    activation_id: Hash | None = Field(default=None, exclude_if=lambda value: value is None)
    action_ordinal: Literal[0] | None = Field(default=None, exclude_if=lambda value: value is None)
    external_order_allowed: Literal[False] = False


class RunState(Model):
    run_id: Id
    evaluation_seq: int = 0
    evaluation_at: Time | None = None
    reset_epoch: int = 0
    cycle: Cycle | None = None
    stopped: bool = False
    stop_reason: str | None = None
    memory: dict[str, Memory] = Field(default_factory=dict)
    children: dict[str, "RunState"] = Field(default_factory=dict)
    pending: dict[str, RefreshRequest] = Field(default_factory=dict)
    emitted: tuple[Intent, ...] = ()
    refresh_attempted: tuple[str, ...] = ()
    watermarks: dict[str, tuple[Time, Id]] = Field(default_factory=dict)
    action_activations: dict[Id, ActionActivation] = Field(
        default_factory=dict, exclude_if=lambda value: not value
    )


class NodeResult(Model):
    raw: Truth
    effective: Truth
    reason: str
    input_refs: tuple[str, ...] = ()
    value: Number | None = None
    hits: int = 0
    selected_port: str | None = None


class EvaluationResult(Model):
    state: RunState
    nodes: dict[str, NodeResult]
    refresh_requests: tuple[RefreshRequest, ...]
    new_intents: tuple[Intent, ...]
    source_quality_ok: bool = False


def mixed_sources(
    graph: Graph,
    state: RunState | None,
    workflows: dict[tuple[str, int], Graph],
) -> tuple[tuple[NodeBase, Memory | None], ...]:
    """Walk each invocation, not just each distinct workflow definition."""
    result: list[tuple[NodeBase, Memory | None]] = []
    if state is not None and (
        state.stopped
        or state.stop_reason is not None
        or state.pending
        or state.emitted
        or state.refresh_attempted
        or state.action_activations
        or not state.memory.keys() <= {n.node_id for n in graph.nodes}
        or not state.children.keys()
        <= {n.node_id for n in graph.nodes if isinstance(n, WorkflowConditionNode)}
    ):
        raise ValueError("mixed condition-only child state required")
    for node in graph.nodes:
        result.append((node, state.memory.get(node.node_id) if state else None))
        if isinstance(node, WorkflowConditionNode):
            child = state.children.get(node.node_id) if state else None
            if (
                child is not None
                and state is not None
                and (
                    child.run_id != canonical_sha256([state.run_id, node.node_id])
                    or child.evaluation_at is None
                    or state.evaluation_at is None
                    or child.evaluation_at > state.evaluation_at
                    or child.evaluation_seq > state.evaluation_seq
                )
            ):
                raise ValueError("mixed child invocation mismatch")
            result.extend(
                mixed_sources(
                    workflows[(node.config.workflow_id, node.config.workflow_version)],
                    child,
                    workflows,
                )
            )
    return tuple(result)


def truth(value: bool) -> Truth:
    return Truth.TRUE if value else Truth.FALSE


def compare(value: Decimal, cfg: Comparison) -> bool:
    threshold = Decimal(cfg.threshold)
    if cfg.operator == "BETWEEN":
        assert cfg.upper is not None
        return threshold <= value <= Decimal(cfg.upper)
    return {
        "GTE": value >= threshold,
        "LTE": value <= threshold,
        "GT": value > threshold,
        "LT": value < threshold,
        "EQ": value == threshold,
    }[cfg.operator]


def fresh(
    obs: Observation | CommittedObservation | None, now: datetime, unit: str, age: int
) -> bool:
    return bool(
        obs
        and (obs.quality == "fixture" or isinstance(obs, CommittedObservation))
        and obs.unit == unit
        and obs.value is not None
        and obs.source_event_at is not None
        and obs.available_at <= now
        and 0 <= (now - obs.source_event_at).total_seconds() <= age
    )


def repeated_sample_truth(cfg: Comparison, old: Memory) -> Truth:
    # Replaying an unresolved observation cannot establish a negative edge.
    # Completed edge events are still consumed only once; level conditions
    # preserve their current truth while the evidence remains fresh.
    if old.last_raw == Truth.UNKNOWN or cfg.trigger in {"level", "change_pct"}:
        return old.last_raw
    return Truth.FALSE


def sample_condition(
    cfg: Comparison, value: str | None, refs: tuple[str, ...], old: Memory
) -> tuple[NodeResult, Memory]:
    if value is None:
        # A gap cannot prove a crossing or preserve a reversal extreme.
        memory = old.model_copy(
            update={
                "last_value": None,
                "last_raw": Truth.UNKNOWN,
                "extreme": None,
                "armed": True,
                "last_ref": None,
                "baseline": None,
            }
        )
        return NodeResult(
            raw=Truth.UNKNOWN, effective=Truth.UNKNOWN, reason="invalid_input"
        ), memory
    v = Decimal(value)
    key = canonical_sha256(refs)
    if key == old.last_ref:
        result = repeated_sample_truth(cfg, old)
        return NodeResult(
            raw=result, effective=result, reason="same_observation", input_refs=refs, value=value
        ), old
    previous = Decimal(old.last_value) if old.last_value is not None else None
    baseline = Decimal(old.baseline) if old.baseline is not None else v
    extreme = Decimal(old.extreme) if old.extreme is not None else v
    armed = old.armed
    result = Truth.UNKNOWN
    if cfg.trigger == "level":
        result = truth(compare(v, cfg))
    elif cfg.trigger == "cross_up" and previous is not None:
        result = truth(previous < Decimal(cfg.threshold) <= v)
    elif cfg.trigger == "cross_down" and previous is not None:
        result = truth(previous > Decimal(cfg.threshold) >= v)
    elif cfg.trigger == "change_pct" and baseline > 0:
        result = truth(compare((v / baseline - 1) * 100, cfg))
    elif cfg.trigger in {"reverse_down", "reverse_up"}:
        # Threshold must be reached first; reversal is an absolute unit/%p.
        assert cfg.reversal is not None
        if armed:
            reached = (
                v >= Decimal(cfg.threshold)
                if cfg.trigger == "reverse_down"
                else v <= Decimal(cfg.threshold)
            )
            armed = not reached
            extreme = v
            result = Truth.FALSE
        else:
            extreme = max(v, extreme) if cfg.trigger == "reverse_down" else min(v, extreme)
            delta = extreme - v if cfg.trigger == "reverse_down" else v - extreme
            result = truth(delta >= Decimal(cfg.reversal))
            if result == Truth.TRUE:
                armed = True
    memory = old.model_copy(
        update={
            "last_ref": key,
            "last_value": value,
            "last_raw": result,
            "baseline": decimal_string(baseline),
            "extreme": decimal_string(extreme),
            "armed": armed,
        }
    )
    return NodeResult(
        raw=result, effective=result, reason="evaluated", input_refs=refs, value=value
    ), memory


def group_snapshot(
    pin: GroupPin,
    age: int,
    groups: dict[tuple[str, int], StockGroup],
    frames: dict[tuple[str, int], GroupFrame],
) -> GroupSnapshot | None:
    key = (pin.group_id, pin.group_version)
    group, frame = groups.get(key), frames.get(key)
    if (
        group is None
        or frame is None
        or group.checksum() != pin.group_checksum
        or frame.policy.checksum() != pin.policy_checksum
        or frame.policy.max_age_seconds > age
    ):
        return None
    return aggregate(group, frame.policy, frame.samples)


def complete_snapshot(snapshot: GroupSnapshot | None) -> bool:
    return bool(
        snapshot and snapshot.quality == "fixture" and snapshot.valid_count == snapshot.total_count
    )


def snapshot_refs(snapshot: GroupSnapshot) -> tuple[str, ...]:
    return tuple(x for key in sorted(snapshot.input_refs) for x in snapshot.input_refs[key])


def baseline_memory(old: Memory, refs: tuple[str, ...]) -> Memory:
    # Corrections to the reference-price identity cannot prove a crossing.
    if old.baseline_refs != refs:
        return Memory(baseline_refs=refs)
    return old


def evaluate_group(
    node: GroupSource,
    old: Memory,
    groups: dict[tuple[str, int], StockGroup],
    frames: dict[tuple[str, int], GroupFrame],
    *,
    gap: bool = False,
) -> tuple[NodeResult, Memory]:
    cfg = node.config
    first = group_snapshot(cfg, cfg.freshness_seconds, groups, frames)
    if gap and not (isinstance(node, GroupNode) and node.config.metric == "GROUP_RETURN_SPEED"):
        old = Memory()
    if isinstance(node, GroupMemberNode):
        mc = node.config
        group = groups.get((mc.group_id, mc.group_version))
        if group is None or first is None:
            return sample_condition(mc, None, (), Memory())
        minimum = (
            len(group.members)
            if mc.aggregation == "ALL"
            else 1
            if mc.aggregation == "ANY"
            else mc.minimum
            if mc.aggregation == "N_OF_M"
            else int(
                (Decimal(mc.percentage) * len(group.members) / 100).to_integral_value(
                    rounding=ROUND_CEILING
                )
            )
        )
        if minimum > len(group.members):
            raise ValueError("member condition minimum exceeds group size")
        memories: dict[str, Memory] = {}
        values: list[Truth] = []
        refs: list[str] = []
        for member in group.members:
            key = member.instrument_id
            sample_refs = first.input_refs.get(key, ())
            member_memory = baseline_memory(old.members.get(key, Memory()), tuple(sample_refs[1:]))
            result, memories[key] = sample_condition(
                mc,
                first.returns.get(key)
                if first.reason
                in {None, "strict_coverage", "insufficient_coverage", "no_valid_weight"}
                else None,
                sample_refs,
                member_memory,
            )
            values.append(result.effective)
            refs.extend(result.input_refs)
        raw = combine(values, minimum)
        # Keep mathematical three-valued result separate from the quality gate.
        effective = raw if first.quality == "fixture" else Truth.UNKNOWN
        return NodeResult(
            raw=raw,
            effective=effective,
            reason="member_condition",
            input_refs=tuple(refs),
            hits=values.count(Truth.TRUE),
        ), Memory(members=memories if first.quality == "fixture" else {})
    if not complete_snapshot(first):
        return sample_condition(cfg, None, (), Memory())
    assert first is not None
    refs_tuple = snapshot_refs(first)
    first_baselines = tuple(first.input_refs[k][1] for k in sorted(first.input_refs))
    if isinstance(node, GroupCompareNode):
        cc = node.config
        second = group_snapshot(cc.benchmark, cc.freshness_seconds, groups, frames)
        if not complete_snapshot(second):
            return sample_condition(cc, None, (), Memory())
        assert second is not None
        value = relative_metric(first, second, cc.metric)
        if value is None:
            return sample_condition(cc, None, (), Memory())
        second_baselines = tuple(second.input_refs[k][1] for k in sorted(second.input_refs))
        return sample_condition(
            cc,
            value,
            (*refs_tuple, *snapshot_refs(second)),
            baseline_memory(old, (*first_baselines, *second_baselines)),
        )
    assert isinstance(node, GroupNode)
    gc = node.config
    if gc.metric == "GROUP_RETURN_SPEED":
        # Check immutable identities before the same-frame fast path or a
        # baseline reset. An invalid frame must not become the next reference.
        if old.group_snapshot is not None and speed_observation_conflict(first, old.group_snapshot):
            return sample_condition(gc, None, (), old)
        if gap:
            old = Memory()
        old = baseline_memory(old, first_baselines)
        # Use source timestamps, not evaluation frequency, and only distinct
        # complete observations. Never move the baseline on an identical frame.
        frame = frames[(gc.group_id, gc.group_version)]
        stamp = max(s.source_event_at for s in frame.samples)
        if refs_tuple == old.group_refs:
            same_result = repeated_sample_truth(gc, old)
            return NodeResult(
                raw=same_result,
                effective=same_result,
                reason="same_group_frame",
                input_refs=refs_tuple,
                value=old.last_value,
            ), old
        previous = old.group_snapshot
        value = None
        if previous is not None:
            value = return_speed(first, previous)
        result, memory = sample_condition(gc, value, refs_tuple, old)
        return result, memory.model_copy(
            update={"group_snapshot": first, "group_refs": refs_tuple, "last_sample_at": stamp}
        )
    return sample_condition(
        gc, first.metrics[gc.metric], refs_tuple, baseline_memory(old, first_baselines)
    )


def valid_committed_group(
    pin: GroupPin,
    age: int,
    snapshot: CommittedGroupSnapshot | None,
    group: StockGroup | None,
    now: datetime,
) -> bool:
    return not (
        snapshot is None
        or group is None
        or (snapshot.group_id, snapshot.version, snapshot.group_checksum)
        != (pin.group_id, pin.group_version, pin.group_checksum)
        or group.checksum() != pin.group_checksum
        or snapshot.policy.checksum() != pin.policy_checksum
        or snapshot.policy.as_of != now
        or snapshot.policy.partial
        or snapshot.policy.max_age_seconds > age
        or snapshot.input_refs.keys() != {m.instrument_id for m in group.members}
        or snapshot.input_refs.keys() != snapshot.returns.keys()
        or snapshot.input_refs.keys() != snapshot.source_times.keys()
        or any(not 0 <= (now - t).total_seconds() <= age for t in snapshot.source_times.values())
    )


def evaluate_committed_group(
    node: GroupNode | GroupMemberNode,
    old: Memory,
    snapshot: CommittedGroupSnapshot | None,
    group: StockGroup | None,
    now: datetime,
) -> tuple[NodeResult, Memory]:
    cfg = node.config
    if not valid_committed_group(cfg, cfg.freshness_seconds, snapshot, group, now):
        return sample_condition(cfg, None, (), Memory())
    assert snapshot is not None and group is not None
    if isinstance(node, GroupMemberNode):
        mc = node.config
        minimum = (
            len(group.members)
            if mc.aggregation == "ALL"
            else 1
            if mc.aggregation == "ANY"
            else mc.minimum
            if mc.aggregation == "N_OF_M"
            else int(
                (Decimal(mc.percentage) * len(group.members) / 100).to_integral_value(
                    rounding=ROUND_CEILING
                )
            )
        )
        memories = {}
        values = []
        refs: list[str] = []
        for member in group.members:
            key = member.instrument_id
            pair = snapshot.input_refs[key]
            result, memories[key] = sample_condition(
                mc,
                snapshot.returns[key],
                pair,
                baseline_memory(old.members.get(key, Memory()), (pair[1],)),
            )
            values.append(result.effective)
            refs.extend(result.input_refs)
        raw = combine(values, minimum)
        return NodeResult(
            raw=raw,
            effective=raw,
            reason="committed_member_condition",
            input_refs=tuple(refs),
            hits=values.count(Truth.TRUE),
        ), Memory(members=memories)
    refs_tuple = tuple(r for k in sorted(snapshot.input_refs) for r in snapshot.input_refs[k])
    baselines = tuple(snapshot.input_refs[k][1] for k in sorted(snapshot.input_refs))
    value = snapshot.metrics.get(node.config.metric)
    if node.config.metric == "GROUP_RETURN_SPEED":
        refs_tuple += snapshot.speed_refs
        if not snapshot.speed_refs:
            value = None
    return sample_condition(
        node.config,
        value,
        refs_tuple,
        baseline_memory(old, baselines),
    )


def committed_relative(
    first: CommittedGroupSnapshot, second: CommittedGroupSnapshot, metric: str
) -> str | None:
    a, b = first.policy, second.policy
    times = (*first.source_times.values(), *second.source_times.values())
    base_times = (*first.baseline_times.values(), *second.baseline_times.values())
    if (
        not times
        or not base_times
        or (a.as_of, a.reference_at, a.session_id, a.adjustment)
        != (b.as_of, b.reference_at, b.session_id, b.adjustment)
        or (max(times) - min(times)).total_seconds() > min(a.max_skew_seconds, b.max_skew_seconds)
        or (max(base_times) - min(base_times)).total_seconds()
        > min(a.max_skew_seconds, b.max_skew_seconds)
        or (metric == "GROUP_NET_BREADTH" and a.epsilon != b.epsilon)
    ):
        return None
    left, right = first.metrics.get(metric), second.metrics.get(metric)
    return (
        decimal_string(Decimal(left) - Decimal(right))
        if left is not None and right is not None
        else None
    )


def evaluate(
    graph: Graph,
    state: RunState,
    event: Evaluation | CommittedEvaluation,
    groups: dict[tuple[str, int], StockGroup] | None = None,
    workflows: dict[tuple[str, int], Graph] | None = None,
    *,
    invocation_trace: dict[tuple[str, ...], EvaluationResult] | None = None,
    invocation_path: tuple[str, ...] = (),
    discontinuity_out: set[str] | None = None,
) -> EvaluationResult:
    if isinstance(event, CommittedSequenceEvaluation) and (
        not supports_committed_sequence(graph)
        or any(not supports_committed_sequence(g) for g in (workflows or {}).values())
        or state.emitted
        or state.pending
        or state.refresh_attempted
        or state.action_activations
        or state.stopped
        or event.groups
        or any(not isinstance(o, CommittedObservation) for o in event.observations)
    ):
        raise ValueError("committed sequence requires condition-only state")
    if isinstance(event, CommittedGroupEvaluation):
        if (
            not supports_committed_group(graph)
            or workflows
            or event.observations
            or event.groups
            or state.emitted
            or state.pending
            or state.refresh_attempted
            or state.action_activations
            or state.stopped
        ):
            raise ValueError("committed group requires condition-only state")
    if isinstance(event, CommittedMixedEvaluation) and (
        not supports_committed_mixed(graph)
        or any(not supports_committed_mixed(g) for g in (workflows or {}).values())
        or state.emitted
        or state.pending
        or state.refresh_attempted
        or state.action_activations
        or state.stopped
    ):
        raise ValueError("mixed committed evaluation requires condition-only state")
    if (
        isinstance(event, CommittedEvaluation)
        and not isinstance(
            event, (CommittedSequenceEvaluation, CommittedGroupEvaluation, CommittedMixedEvaluation)
        )
        and (
            not supports_committed_check(graph)
            or any(not supports_committed_check(g) for g in (workflows or {}).values())
            or state != RunState(run_id=state.run_id, reset_epoch=state.reset_epoch)
            or event.groups
            or any(not isinstance(o, CommittedObservation) for o in event.observations)
        )
    ):
        raise ValueError("committed checks require a fresh stateless condition-only graph")
    if state.evaluation_at is not None and event.evaluation_at <= state.evaluation_at:
        raise ValueError("evaluation time must increase")
    now = event.evaluation_at
    if state.stopped:
        return EvaluationResult(
            state=state.model_copy(
                update={"evaluation_at": now, "evaluation_seq": state.evaluation_seq + 1}
            ),
            nodes={
                n.node_id: NodeResult(raw=Truth.SKIPPED, effective=Truth.SKIPPED, reason="stopped")
                for n in graph.nodes
            },
            refresh_requests=(),
            new_intents=(),
        )
    cycle, epoch, session_active = advance(
        state.cycle,
        state.reset_epoch,
        now,
        graph.reset_policy.business_days,
        graph.reset_policy.calendar_version,
    )
    if epoch != state.reset_epoch or (state.cycle is None and state.evaluation_at is not None):
        # Legacy runs with no cycle cannot safely inherit pre-cycle condition state.
        state = state.model_copy(
            update={
                "memory": {},
                "children": {},
                "pending": {},
                "refresh_attempted": (),
                "watermarks": {},
                "action_activations": {},
            }
        )
    state = state.model_copy(update={"cycle": cycle, "reset_epoch": epoch})
    if not session_active:
        return EvaluationResult(
            state=state.model_copy(
                update={
                    "evaluation_at": now,
                    "evaluation_seq": state.evaluation_seq + 1,
                    "pending": {},
                }
            ),
            nodes={
                n.node_id: NodeResult(
                    raw=Truth.UNEVALUATED,
                    effective=Truth.UNEVALUATED,
                    reason="outside_regular_session",
                )
                for n in graph.nodes
            },
            refresh_requests=(),
            new_intents=(),
        )
    memory, pending = dict(state.memory), dict(state.pending)
    children = dict(state.children)
    child_quality: dict[str, bool] = {}
    emitted = list(state.emitted)
    attempted = set(state.refresh_attempted)
    activations = dict(state.action_activations)
    repeat_activation = graph.execution_policy == "repeat_per_activation"
    results: dict[str, NodeResult] = {}
    requests: list[RefreshRequest] = []
    intents: list[Intent] = []
    nodes = {n.node_id: n for n in graph.nodes}
    calendar_version = graph.reset_policy.calendar_version
    session_crossed = bool(
        state.evaluation_at is not None
        and (
            state.evaluation_at.astimezone(NY).date() != now.astimezone(NY).date()
            or not in_regular_session(state.evaluation_at, calendar_version)
        )
    )

    def eligible_source(at: datetime) -> bool:
        return cycle.first_open <= at <= now and in_regular_session(at, calendar_version)

    obs = {
        o.series_id: o
        for o in event.observations
        if o.source_event_at is not None and eligible_source(o.source_event_at)
    }
    frames = {
        (f.group_id, f.version): f.model_copy(
            update={"samples": tuple(s for s in f.samples if eligible_source(s.source_event_at))}
        )
        for f in event.groups
    }
    group_defs = groups or {}
    workflow_defs = workflows or {}
    referenced = validate_dependencies(graph, workflow_defs)
    stopped, stop_reason = state.stopped, state.stop_reason
    watermarks = dict(state.watermarks)
    all_nodes = tuple(n for g in (graph, *referenced) for n in g.nodes)
    series = {
        n.config.series_id if isinstance(n, IndicatorNode) else n.config.price_series_id
        for n in all_nodes
        if isinstance(n, (IndicatorNode, IntentNode))
    }
    allowed_groups = {(pin.group_id, pin.group_version) for n in all_nodes for pin in group_pins(n)}

    def accept(key: str, at: datetime, ref: str) -> bool:
        old_mark = watermarks.get(key)
        if old_mark and (at < old_mark[0] or (at == old_mark[0] and ref != old_mark[1])):
            return False
        watermarks[key] = (at, ref)
        return True

    obs = {
        key: o
        for key, o in obs.items()
        if key in series
        and o.source_event_at is not None
        and o.available_at <= now
        and accept(canonical_sha256(["series", key]), o.source_event_at, o.observation_id)
    }
    # Atomic per-frame watermark update: reject any regressions without
    # advancing other constituent marks from a rejected frame.
    for frame_key, frame in tuple(frames.items()):
        group_def = group_defs.get(frame_key)
        if frame_key not in allowed_groups or group_def is None:
            del frames[frame_key]
            continue
        ids = {m.instrument_id for m in group_def.members}
        if (
            len({s.instrument_id for s in frame.samples}) != len(frame.samples)
            or not {s.instrument_id for s in frame.samples} <= ids
        ):
            raise ValueError("duplicate or unexpected sample")
        before = dict(watermarks)
        if not all(
            s.available_at <= now
            and s.baseline_available_at <= now
            and accept(
                canonical_sha256(["group", *frame_key, s.instrument_id]),
                s.source_event_at,
                s.observation_id,
            )
            for s in frame.samples
        ):
            watermarks = before
            del frames[frame_key]

    committed_group = event.snapshot if isinstance(event, CommittedGroupEvaluation) else None

    def previous_group_gap(snapshot: CommittedGroupSnapshot) -> bool:
        key = snapshot.group_id, snapshot.version
        return (
            session_crossed
            or (
                state.evaluation_at is not None
                and (now - state.evaluation_at).total_seconds() > snapshot.policy.max_age_seconds
            )
            or any(
                (now - previous[0]).total_seconds() > snapshot.policy.max_age_seconds
                for ident in snapshot.source_times
                if (previous := state.watermarks.get(canonical_sha256(["group", *key, ident])))
                is not None
            )
        )

    if committed_group is not None:
        before = dict(watermarks)
        group_key = (committed_group.group_id, committed_group.version)
        if (
            group_key not in allowed_groups
            or committed_group.source_times.keys() != committed_group.input_refs.keys()
            or any(
                committed_group.metrics.get(n.config.metric) is None
                for n in graph.nodes
                if isinstance(n, GroupNode)
            )
            or not all(
                eligible_source(t)
                and accept(
                    canonical_sha256(["group", *group_key, ident]),
                    t,
                    committed_group.input_refs[ident][0],
                )
                for ident, t in committed_group.source_times.items()
            )
        ):
            watermarks = before
            committed_group = None
    if isinstance(event, CommittedGroupEvaluation) and committed_group is None:
        # Preserve the explicit invalid-frame fail-closed contract. Temporal
        # gaps in valid frames are handled per source below, not as reactivation.
        memory.clear()

    mixed_groups: dict[tuple[str, int], CommittedGroupSnapshot] = {}
    if isinstance(event, CommittedMixedEvaluation):
        mixed_groups = {(s.group_id, s.version): s for s in event.snapshots}
        before = dict(watermarks)
        invalid = (
            mixed_groups.keys() != allowed_groups
            or set(obs) != series
            or {o.series_id for o in event.observations} != series
        )
        continuity_lost = False
        for source, previous_memory in mixed_sources(graph, state, workflow_defs):
            if isinstance(source, IndicatorNode):
                c = source.config
                o = obs.get(c.series_id)
                invalid |= not fresh(o, now, c.unit, c.freshness_seconds)
            if isinstance(source, (GroupNode, GroupMemberNode, GroupCompareNode)):
                for pin in group_pins(source):
                    mixed_key = pin.group_id, pin.group_version
                    snap = mixed_groups.get(mixed_key)
                    invalid |= not valid_committed_group(
                        pin, source.config.freshness_seconds, snap, group_defs.get(mixed_key), now
                    )
                # A corrected reference price breaks downstream latch/sequence
                # continuity too, not just the source condition's own memory.
                if previous_memory is not None:
                    bound = [
                        mixed_groups.get((pin.group_id, pin.group_version))
                        for pin in group_pins(source)
                    ]
                    if all(s is not None for s in bound):
                        if isinstance(source, GroupMemberNode):
                            member_snap = bound[0]
                            assert member_snap is not None
                            continuity_lost |= any(
                                ident not in member_snap.input_refs
                                or member.baseline_refs != (member_snap.input_refs[ident][1],)
                                for ident, member in previous_memory.members.items()
                            )
                        elif previous_memory.baseline_refs:
                            new_baselines = tuple(
                                s.input_refs[ident][1]
                                for s in bound
                                if s is not None
                                for ident in sorted(s.input_refs)
                            )
                            continuity_lost |= previous_memory.baseline_refs != new_baselines
                if isinstance(source, GroupNode):
                    snap = mixed_groups.get((source.config.group_id, source.config.group_version))
                    invalid |= snap is None or snap.metrics.get(source.config.metric) is None
                elif isinstance(source, GroupCompareNode):
                    compare_cfg = source.config
                    left = mixed_groups.get((compare_cfg.group_id, compare_cfg.group_version))
                    right = mixed_groups.get(
                        (compare_cfg.benchmark.group_id, compare_cfg.benchmark.group_version)
                    )
                    invalid |= (
                        left is None
                        or right is None
                        or committed_relative(left, right, compare_cfg.metric) is None
                    )
        for mixed_key, snap in mixed_groups.items():
            if (
                not snap.source_times
                or snap.source_times.keys() != snap.input_refs.keys()
                or snap.baseline_times.keys() != snap.input_refs.keys()
            ):
                invalid = True
                continue
            invalid |= (
                max(snap.source_times.values()) - min(snap.source_times.values())
            ).total_seconds() > snap.policy.max_skew_seconds
            invalid |= (
                max(snap.baseline_times.values()) - min(snap.baseline_times.values())
            ).total_seconds() > snap.policy.max_skew_seconds
            invalid |= any(
                not 0 <= (now - t).total_seconds() <= snap.policy.max_age_seconds
                or not 0
                <= (snap.policy.reference_at - snap.baseline_times[ident]).total_seconds()
                <= snap.policy.max_age_seconds
                or not snap.baseline_times[ident] < t
                for ident, t in snap.source_times.items()
            )
            for ident, stamp in snap.source_times.items():
                mark = canonical_sha256(["group", *mixed_key, ident])
                invalid |= not (
                    eligible_source(stamp) and accept(mark, stamp, snap.input_refs[ident][0])
                )
        if invalid:
            return EvaluationResult(
                state=state.model_copy(
                    update={
                        "memory": {},
                        "children": {},
                        "evaluation_at": now,
                        "evaluation_seq": state.evaluation_seq + 1,
                    }
                ),
                nodes={
                    n.node_id: NodeResult(
                        raw=Truth.UNKNOWN,
                        effective=Truth.UNKNOWN,
                        reason="mixed_snapshot_incomplete",
                    )
                    for n in graph.nodes
                },
                refresh_requests=(),
                new_intents=(),
            )
        if continuity_lost:
            memory.clear()
            children.clear()

    def output(edge: Edge) -> Truth:
        result = results[edge.source_node_id]
        value = result.effective
        if isinstance(nodes[edge.source_node_id], SwitchNode):
            if value in {Truth.SKIPPED, Truth.UNEVALUATED}:
                return value
            return Truth.TRUE if result.selected_port == edge.source_port else Truth.SKIPPED
        if edge.source_port == "result":
            return value
        if value in {Truth.SKIPPED, Truth.UNEVALUATED}:
            return value
        return Truth.TRUE if value.value.lower() == edge.source_port else Truth.SKIPPED

    def record(
        i: str,
        value: Truth,
        reason: str,
        refs: tuple[str, ...] = (),
        *,
        raw: Truth | None = None,
        hits: int = 0,
    ) -> None:
        results[i] = NodeResult(
            raw=raw or value, effective=value, reason=reason, input_refs=refs, hits=hits
        )

    discontinuous: set[str] = set()
    for i in graph.order():
        node = nodes[i]
        if stopped:
            record(i, Truth.SKIPPED, "stopped")
            continue
        edges = [e for e in graph.edges if e.target_node_id == i]
        if any(e.source_node_id in discontinuous and output(e) != Truth.SKIPPED for e in edges):
            discontinuous.add(i)
        active = [output(e) for e in edges if e.target_port == "activation"]
        if active and active[0] != Truth.TRUE:
            memory.pop(i, None)
            children.pop(i, None)
            record(
                i,
                Truth.SKIPPED if active[0] in {Truth.FALSE, Truth.SKIPPED} else Truth.UNEVALUATED,
                "inactive",
            )
            continue
        conditions = [e for e in edges if e.target_port != "activation"]
        if isinstance(node, SwitchNode):
            conditions.sort(key=lambda e: e.target_port)
        values = [output(e) for e in conditions]
        refs = tuple(
            dict.fromkeys(r for e in conditions for r in results[e.source_node_id].input_refs)
        )
        old = memory.get(i, Memory())
        # Propagate an entirely unselected path through downstream logic,
        # timers and nested branches rather than treating it as FALSE.
        if values and all(v == Truth.SKIPPED for v in values):
            memory.pop(i, None)
            children.pop(i, None)
            record(i, Truth.SKIPPED, "unselected_path")
            continue
        if isinstance(node, IndicatorNode):
            c = node.config
            observation = obs.get(c.series_id)
            value = None
            source_refs: tuple[str, ...] = ()
            previous = state.watermarks.get(canonical_sha256(["series", c.series_id]))
            # A fresh current sample cannot establish continuity across an
            # unobserved interval after the previous sample's validity ended.
            if (
                old.last_ref
                and previous
                and ((now - previous[0]).total_seconds() > c.freshness_seconds or session_crossed)
            ):
                discontinuous.add(i)
                if c.trigger != "level":
                    old = Memory()
            if observation and fresh(observation, now, c.unit, c.freshness_seconds):
                value, source_refs = observation.value, (observation.observation_id,)
            else:
                discontinuous.add(i)
            results[i], memory[i] = sample_condition(c, value, source_refs, old)
        elif isinstance(node, (GroupNode, GroupMemberNode, GroupCompareNode)):
            if isinstance(event, CommittedMixedEvaluation):
                mixed_cfg = node.config
                first = mixed_groups[(mixed_cfg.group_id, mixed_cfg.group_version)]
                if any(
                    previous_group_gap(mixed_groups[(p.group_id, p.group_version)])
                    for p in group_pins(node)
                ):
                    discontinuous.add(i)
                    old = Memory()
                if isinstance(node, GroupCompareNode):
                    second = mixed_groups[
                        (node.config.benchmark.group_id, node.config.benchmark.group_version)
                    ]
                    refs_tuple = tuple(
                        r
                        for s in (first, second)
                        for k in sorted(s.input_refs)
                        for r in s.input_refs[k]
                    )
                    baselines = tuple(
                        s.input_refs[k][1] for s in (first, second) for k in sorted(s.input_refs)
                    )
                    results[i], memory[i] = sample_condition(
                        mixed_cfg,
                        committed_relative(first, second, node.config.metric),
                        refs_tuple,
                        baseline_memory(old, baselines),
                    )
                else:
                    results[i], memory[i] = evaluate_committed_group(
                        node,
                        old,
                        first,
                        group_defs.get((mixed_cfg.group_id, mixed_cfg.group_version)),
                        now,
                    )
            elif isinstance(event, CommittedGroupEvaluation):
                assert isinstance(node, (GroupNode, GroupMemberNode))
                if committed_group is not None and previous_group_gap(committed_group):
                    discontinuous.add(i)
                    old = Memory()
                results[i], memory[i] = evaluate_committed_group(
                    node,
                    old,
                    committed_group,
                    group_defs.get((node.config.group_id, node.config.group_version)),
                    now,
                )
            else:
                gap = session_crossed
                for pin in group_pins(node):
                    group_key = (pin.group_id, pin.group_version)
                    current_frame = frames.get(group_key)
                    if current_frame is None:
                        continue
                    gap |= any(
                        (now - prior_mark[0]).total_seconds() > current_frame.policy.max_age_seconds
                        for sample in current_frame.samples
                        if (
                            prior_mark := state.watermarks.get(
                                canonical_sha256(["group", *group_key, sample.instrument_id])
                            )
                        )
                        is not None
                    )
                if old.group_snapshot is not None:
                    gap |= any(
                        (now - stamp).total_seconds() > old.group_snapshot.policy.max_age_seconds
                        for stamp in old.group_snapshot.source_times.values()
                    )
                results[i], memory[i] = evaluate_group(node, old, group_defs, frames, gap=gap)
                if gap or results[i].effective == Truth.UNKNOWN:
                    discontinuous.add(i)
        elif isinstance(node, LoopNode):
            loop_cfg = node.config
            child = workflow_defs[(loop_cfg.workflow_id, loop_cfg.workflow_version)]
            started = old.since or now
            invocation = old.loop_invocation or canonical_sha256(
                [state.run_id, epoch, i, event.event_id]
            )
            old = old.model_copy(update={"since": started, "loop_invocation": invocation})
            if (
                old.stage < loop_cfg.iterations
                and (now - started).total_seconds() >= loop_cfg.timeout_seconds
            ):
                children.pop(i, None)
                memory[i] = old
                record(i, Truth.UNKNOWN, "loop_timeout", hits=old.stage)
                child_quality[i] = False
                continue
            complete = old.stage == loop_cfg.iterations
            iteration = min(old.stage, loop_cfg.iterations - 1)
            child_id = canonical_sha256([invocation, iteration])
            child_state = children.get(i)
            if child_state is None or child_state.run_id != child_id:
                child_state = RunState(run_id=child_id, reset_epoch=epoch)
            checked = evaluate(
                child,
                child_state,
                event.model_copy(
                    update={"observations": tuple(obs.values()), "groups": tuple(frames.values())}
                ),
                group_defs,
                workflow_defs,
            )
            child_quality[i] = checked.source_quality_ok
            result_id = next(n.node_id for n in child.nodes if n.node_type == "condition_result")
            child_result = checked.nodes[result_id]
            stage = old.stage
            evidence = canonical_sha256(sorted(set(child_result.input_refs)))
            if not complete:
                children[i] = checked.state
                if (
                    checked.source_quality_ok
                    and child_result.effective == Truth.TRUE
                    and child_result.input_refs
                    and evidence not in old.loop_seen_refs
                ):
                    stage += 1
                    old = old.model_copy(
                        update={"stage": stage, "loop_seen_refs": (*old.loop_seen_refs, evidence)}
                    )
                    # Each successful iteration has a new invocation. Keep only
                    # the final body state for non-mutating barrier verification.
                    if stage < loop_cfg.iterations:
                        children.pop(i, None)
            memory[i] = old
            record(
                i,
                Truth.TRUE
                if stage == loop_cfg.iterations and checked.source_quality_ok
                else Truth.UNKNOWN
                if child_result.effective == Truth.UNKNOWN or not checked.source_quality_ok
                else Truth.FALSE,
                f"loop:{stage}/{loop_cfg.iterations}",
                child_result.input_refs,
                raw=child_result.raw,
                hits=stage,
            )
        elif isinstance(node, WorkflowConditionNode):
            child = workflow_defs[(node.config.workflow_id, node.config.workflow_version)]
            child_state = children.get(i) or RunState(
                run_id=canonical_sha256([state.run_id, i]), reset_epoch=state.reset_epoch
            )
            child_update: dict[str, Any] = {
                "observations": tuple(obs.values()),
                "groups": tuple(frames.values()),
            }
            if isinstance(event, CommittedMixedEvaluation):
                child_nodes = tuple(
                    n
                    for g in (child, *validate_dependencies(child, workflow_defs))
                    for n in g.nodes
                )
                child_series = {
                    n.config.series_id for n in child_nodes if isinstance(n, IndicatorNode)
                }
                child_groups = {
                    (p.group_id, p.group_version) for n in child_nodes for p in group_pins(n)
                }
                child_update = {
                    "observations": tuple(o for o in obs.values() if o.series_id in child_series),
                    "snapshots": tuple(s for k, s in mixed_groups.items() if k in child_groups),
                }
            child_discontinuous: set[str] = set()
            evaluated = evaluate(
                child,
                child_state,
                event.model_copy(update=child_update),
                group_defs,
                workflow_defs,
                invocation_trace=invocation_trace,
                invocation_path=(*invocation_path, i),
                discontinuity_out=child_discontinuous,
            )
            if invocation_trace is not None:
                invocation_trace[(*invocation_path, i)] = evaluated
            children[i] = evaluated.state
            child_quality[i] = evaluated.source_quality_ok
            result_id = next(n.node_id for n in child.nodes if n.node_type == "condition_result")
            result = evaluated.nodes[result_id]
            if (
                result_id in child_discontinuous
                or evaluated.state.reset_epoch != child_state.reset_epoch
            ):
                discontinuous.add(i)
            results[i] = result.model_copy(update={"reason": "child:" + result.reason})
        elif isinstance(node, SwitchNode):
            selected_port = "default"
            decision = Truth.TRUE
            for case, value in zip(conditions, values, strict=True):
                if value == Truth.TRUE:
                    selected_port = case.target_port
                    break
                if value != Truth.FALSE:
                    selected_port = "unknown"
                    decision = Truth.UNKNOWN
                    break
            results[i] = NodeResult(
                raw=decision,
                effective=decision,
                reason="switch:" + selected_port,
                selected_port=selected_port,
                input_refs=refs,
            )
        elif isinstance(node, LogicNode):
            op = node.config.operator
            if op == "NOT":
                v = {Truth.TRUE: Truth.FALSE, Truth.FALSE: Truth.TRUE}.get(values[0], Truth.UNKNOWN)
            else:
                v = combine(
                    values,
                    len(values) if op == "AND" else node.config.minimum if op == "N_OF_M" else 1,
                )
            record(i, v, "logic", refs)
        elif isinstance(node, LatchNode):
            raw = values[0]
            if raw in {Truth.SKIPPED, Truth.UNEVALUATED}:
                memory.pop(i, None)
                record(i, raw, "inactive_latch", refs)
                continue
            hits, armed, expiry = old.hits, old.armed, old.expires
            absolute = node.config.expires_at
            if absolute is not None and now >= absolute:
                # A fixed cutoff is not a rolling TTL: no attainment can
                # start or restart this latch after the approved timestamp.
                memory[i] = old.model_copy(update={"hits": 0, "expires": None})
                if hits or expiry is not None:
                    discontinuous.add(i)
                record(
                    i,
                    Truth.UNKNOWN if raw == Truth.UNKNOWN else Truth.FALSE,
                    "latch_absolute_expired",
                    refs,
                    raw=raw,
                )
                continue
            if expiry and now >= expiry:
                hits, expiry = 0, None
                discontinuous.add(i)
            elif hits >= node.config.hits and not any(
                e.target_port == "activation" and e.source_node_id in discontinuous for e in edges
            ):
                # A retained latch proves effective continuity despite a gap
                # in its raw condition. Activation gaps and actual expiry do not.
                discontinuous.discard(i)
            key = canonical_sha256(refs)
            if raw == Truth.FALSE:
                armed = True
            elif raw == Truth.TRUE and armed and refs and key != old.last_ref:
                # Consume the rearmed transition even at saturation. It
                # cannot extend the existing latch or be counted later
                # merely because its expiry has cleared the hit counter.
                armed = False
                old = old.model_copy(update={"last_ref": key})
                if hits < node.config.hits:
                    hits += 1
                    if hits == node.config.hits:
                        if node.config.expires_seconds is not None:
                            expiry = now + timedelta(seconds=node.config.expires_seconds)
                        elif node.config.expires_business_days is not None:
                            expiry = business_expiry(
                                now, node.config.expires_business_days, calendar_version, cycle
                            )
            if absolute is not None:
                # Also expire partially accumulated hits at the absolute cutoff.
                expiry = min(absolute, cycle.last_close)
            memory[i] = old.model_copy(update={"hits": hits, "armed": armed, "expires": expiry})
            v = (
                Truth.TRUE
                if hits >= node.config.hits
                else Truth.UNKNOWN
                if raw == Truth.UNKNOWN
                else Truth.FALSE
            )
            record(i, v, "latched", refs, raw=raw, hits=hits)
        elif isinstance(node, JoinNode):
            selected = [v for v in values if v != Truth.SKIPPED]
            v = (
                combine(selected, len(selected) if node.config.policy == "ALL" else 1)
                if selected
                else Truth.SKIPPED
            )
            record(i, v, "join", refs)
        elif isinstance(node, TimerNode):
            raw = values[0]
            if raw in {Truth.SKIPPED, Truth.UNEVALUATED}:
                memory.pop(i, None)
                record(i, raw, "inactive_timer", refs)
                continue
            since = old.since
            if node.node_type == "wait":
                if session_crossed or i in discontinuous:
                    since = None
                since = (since or now) if raw == Truth.TRUE else None
                v = truth((now - since).total_seconds() >= node.config.seconds) if since else raw
            elif node.node_type == "timeout":
                since = since or now
                v = Truth.UNKNOWN if (now - since).total_seconds() >= node.config.seconds else raw
            else:
                v = raw
                if raw == Truth.TRUE:
                    if since and (now - since).total_seconds() < node.config.seconds:
                        v = Truth.FALSE
                    elif old.last_raw != Truth.TRUE:
                        since = now
                    else:
                        v = Truth.FALSE
            memory[i] = old.model_copy(update={"since": since, "last_raw": raw})
            record(i, v, node.node_type, refs, raw=raw)
        elif node.node_type == "sequence":
            stage = old.stage
            if stage < len(values) and values[stage] == Truth.TRUE:
                stage_refs = results[conditions[stage].source_node_id].input_refs
                key = canonical_sha256([stage, stage_refs])
                if stage_refs and key != old.last_ref:
                    stage += 1
                    old = old.model_copy(update={"last_ref": key})
            memory[i] = old.model_copy(update={"stage": stage})
            v = (
                Truth.TRUE
                if stage == len(values)
                else Truth.UNKNOWN
                if values[stage] == Truth.UNKNOWN
                else Truth.FALSE
            )
            record(i, v, f"sequence:{stage}/{len(values)}", refs)
        else:
            record(i, values[0], node.node_type, refs)

    # All independent stop paths evaluated before ANY intent. Stop is durable.
    if not stopped and any(
        results[n.node_id].effective == Truth.TRUE for n in graph.nodes if n.node_type == "stop"
    ):
        stopped, stop_reason = True, "interrupt"
    stop_uncertain = any(
        results[n.node_id].effective != Truth.FALSE for n in graph.nodes if n.node_type == "stop"
    )
    # Check each source in its own invocation. Descendants propagate readiness
    # separately from the truth of their selected ConditionResult.
    source_quality_ok = True
    for source in graph.nodes:
        if isinstance(source, IndicatorNode):
            sc = source.config
            source_quality_ok &= fresh(obs.get(sc.series_id), now, sc.unit, sc.freshness_seconds)
        elif isinstance(source, (WorkflowConditionNode, LoopNode)):
            source_quality_ok &= child_quality.get(source.node_id, False)
        elif isinstance(source, (GroupNode, GroupMemberNode, GroupCompareNode)):
            if isinstance(event, CommittedMixedEvaluation):
                source_quality_ok &= bool(results[source.node_id].input_refs)
                continue
            if isinstance(event, CommittedGroupEvaluation):
                source_quality_ok &= committed_group is not None and bool(
                    results[source.node_id].input_refs
                )
                continue
            for pin in group_pins(source):
                snapshot = group_snapshot(pin, source.config.freshness_seconds, group_defs, frames)
                source_quality_ok &= complete_snapshot(snapshot)
                if isinstance(source, GroupNode) and source.config.metric != "GROUP_RETURN_SPEED":
                    source_quality_ok &= bool(
                        snapshot and snapshot.metrics[source.config.metric] is not None
                    )
            if isinstance(source, (GroupMemberNode, GroupCompareNode)) or (
                isinstance(source, GroupNode) and source.config.metric == "GROUP_RETURN_SPEED"
            ):
                source_quality_ok &= results[source.node_id].effective in {Truth.TRUE, Truth.FALSE}
    dependency_ids = {n.config.series_id for n in all_nodes if isinstance(n, IndicatorNode)} | {
        f"group:{p.group_id}:{p.group_version}" for n in all_nodes for p in group_pins(n)
    }
    for n in graph.nodes:
        if not isinstance(n, IntentNode):
            continue
        i, cfg = n.node_id, n.config
        prior = results[i]
        if stopped or stop_uncertain:
            pending.pop(i, None)
            record(i, Truth.SKIPPED if stopped else Truth.UNKNOWN, "stop_gate", prior.input_refs)
            continue
        if prior.effective != Truth.TRUE:
            pending.pop(i, None)
            if not repeat_activation:
                attempted.discard(i)
            elif (
                prior.effective == Truth.FALSE
                and prior.input_refs
                and source_quality_ok
                and event.refresh is None
                and i in activations
            ):
                activations[i] = activations[i].model_copy(update={"armed": True})
                attempted.discard(i)
            continue
        activation = activations.get(i) if repeat_activation else None
        if (
            repeat_activation
            and activation is not None
            and not activation.armed
            and any(x.activation_id == activation.activation_id for x in emitted)
        ) or (
            not repeat_activation
            and any(
                x.node_id == i
                and (graph.execution_policy != "repeat_per_cycle" or x.reset_epoch == epoch)
                for x in emitted
            )
        ):
            record(i, Truth.SKIPPED, "intent_already_emitted", prior.input_refs)
            continue
        risk = graph.risk
        price = obs.get(cfg.price_series_id)
        # Conservatively require all graph source inputs to be valid for this
        # first fixture barrier; no UNKNOWN branch can waive risk data.
        deps = dependency_ids | {cfg.price_series_id}
        if (
            not price
            or not fresh(price, now, "USD", risk.price_freshness_seconds)
            or not source_quality_ok
            or cfg.instrument_id not in risk.instrument_ids
            or len(emitted) >= risk.max_intents
            or Decimal(cfg.quantity) > Decimal(risk.max_quantity)
        ):
            pending.pop(i, None)
            record(i, Truth.UNKNOWN, "risk_or_quality", prior.input_refs)
            continue
        assert price.value is not None
        notional = Decimal(cfg.quantity) * Decimal(price.value)
        total_notional = notional + sum((Decimal(x.notional_usd) for x in emitted), Decimal(0))
        if not 0 < notional or total_notional > Decimal(risk.max_notional_usd):
            record(i, Truth.UNKNOWN, "notional_limit", prior.input_refs)
            pending.pop(i, None)
            continue
        request = pending.get(i)
        if request:
            if repeat_activation and (
                activation is None
                or activation.armed
                or request.activation_id != activation.activation_id
                or request.action_ordinal != 0
            ):
                raise ValueError("pending action activation mismatch")
            if now >= request.deadline_at or (
                event.refresh
                and event.refresh.generation == request.generation
                and event.refresh.status == "failed"
            ):
                pending.pop(i)
                record(i, Truth.UNKNOWN, "refresh_failed_or_expired", prior.input_refs)
            elif (
                event.refresh
                and event.refresh.generation == request.generation
                and event.refresh.status == "completed"
            ):
                intent = Intent(
                    intent_id=canonical_sha256(
                        [
                            "DRY_RUN",
                            None,
                            graph.workflow_id,
                            graph.workflow_version,
                            state.run_id,
                            epoch,
                            request.activation_id,
                            i,
                            request.action_ordinal,
                        ]
                        if repeat_activation
                        else [state.run_id, graph.approval_hash(), i]
                        if graph.execution_policy != "repeat_per_cycle"
                        else [
                            "DRY_RUN",
                            graph.workflow_id,
                            graph.workflow_version,
                            state.run_id,
                            graph.approval_hash(),
                            epoch,
                            i,
                            0,
                        ]
                    ),
                    node_id=i,
                    instrument_id=cfg.instrument_id,
                    side=cfg.side,
                    quantity=cfg.quantity,
                    price=price.value,
                    notional_usd=decimal_string(notional),
                    observation_id=price.observation_id,
                    refresh_generation=request.generation,
                    reset_epoch=epoch,
                    activation_id=request.activation_id,
                    action_ordinal=request.action_ordinal,
                )
                pending.pop(i)
                emitted.append(intent)
                intents.append(intent)
                record(i, Truth.TRUE, "dry_run_intent", prior.input_refs)
            else:
                record(i, Truth.UNKNOWN, "refresh_pending", prior.input_refs)
        elif i not in attempted and event.refresh is None:
            if repeat_activation:
                # A response, repeated TRUE, stale input or UNKNOWN recovery
                # cannot mint another activation. Only a verified FALSE rearms.
                refs_hash = canonical_sha256(sorted(set(prior.input_refs)))
                if not prior.input_refs or (
                    activation is not None
                    and (not activation.armed or activation.trigger_refs_hash == refs_hash)
                ):
                    record(i, Truth.UNKNOWN, "activation_rearm_required", prior.input_refs)
                    continue
                activation = ActionActivation(
                    activation_id=canonical_sha256(
                        [state.run_id, graph.approval_hash(), epoch, i, event.event_id]
                    ),
                    trigger_refs_hash=refs_hash,
                )
                activations[i] = activation
            request = RefreshRequest(
                generation=canonical_sha256(
                    [state.run_id, activation.activation_id, epoch, event.event_id, i]
                    if activation is not None
                    else [state.run_id, state.reset_epoch, i, event.event_id]
                ),
                node_id=i,
                created_at=now,
                deadline_at=now + timedelta(seconds=risk.refresh_timeout_seconds),
                dependencies=tuple(sorted(deps)),
                activation_id=activation.activation_id if activation else None,
                action_ordinal=0 if activation else None,
            )
            pending[i] = request
            attempted.add(i)
            requests.append(request)
            record(i, Truth.UNKNOWN, "refresh_requested", prior.input_refs)
        else:
            record(i, Truth.UNKNOWN, "refresh_rearm_required", prior.input_refs)
    if stopped:
        pending.clear()
    if discontinuity_out is not None:
        discontinuity_out.update(discontinuous)
    return EvaluationResult(
        state=state.model_copy(
            update={
                "evaluation_seq": state.evaluation_seq + 1,
                "evaluation_at": now,
                "memory": memory,
                "children": children,
                "pending": pending,
                "emitted": tuple(emitted),
                "refresh_attempted": tuple(sorted(attempted)),
                "watermarks": watermarks,
                "action_activations": activations,
                "stopped": stopped,
                "stop_reason": stop_reason,
            }
        ),
        nodes=results,
        refresh_requests=tuple(requests),
        new_intents=tuple(intents),
        source_quality_ok=source_quality_ok,
    )


def validate_dependencies(
    graph: Graph, workflows: dict[tuple[str, int], Graph]
) -> tuple[Graph, ...]:
    """Bound expanded call tree; prohibit effects and cycles across versions."""
    found: dict[tuple[str, int], Graph] = {}
    count = 0

    def walk(current: Graph, path: tuple[str, ...]) -> None:
        nonlocal count
        count += len(current.nodes)
        if count > 300 or len(path) > 8:
            raise ValueError("workflow dependency expansion limit")
        for node in current.nodes:
            if not isinstance(node, (WorkflowConditionNode, LoopNode)):
                continue
            cfg = node.config
            key = (cfg.workflow_id, cfg.workflow_version)
            child = workflows.get(key)
            if cfg.workflow_id in path:
                raise ValueError("cross-workflow cycle")
            if (
                child is None
                or (child.workflow_id, child.workflow_version) != key
                or child.approval_hash() != cfg.approval_hash
            ):
                raise ValueError("missing or mismatched child workflow")
            if (
                any(n.node_type in {"intent", "stop"} for n in child.nodes)
                or sum(n.node_type == "condition_result" for n in child.nodes) != 1
            ):
                raise ValueError("child workflow must be condition-only")
            found[key] = child
            walk(child, (*path, child.workflow_id))

    walk(graph, (graph.workflow_id,))
    return tuple(found[k] for k in sorted(found))
