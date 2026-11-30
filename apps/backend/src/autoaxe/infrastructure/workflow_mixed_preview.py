"""One verified market snapshot for scalar and multi-group conditions.

Read-only, fresh evaluation: no market input or state is written to a mode DB.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

from psycopg import Connection
from pydantic import Field

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.catalog import catalog
from autoaxe.domain.stock_groups import GroupPolicy, Id, Model, StockGroup, Time, Version
from autoaxe.domain.types import decimal_string, utc_string
from autoaxe.domain.volume import NEW_YORK
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_committed_actions import condition_graph, mapped_symbol, stop_graphs
from autoaxe.domain.workflow_core import (
    CommittedGroupSnapshot,
    CommittedMixedEvaluation,
    CommittedObservation,
    Graph,
    GroupCompareNode,
    GroupMemberNode,
    GroupNode,
    Hash,
    IndicatorNode,
    IntentNode,
    NodeResult,
    RunState,
    evaluate,
    group_pins,
    supports_committed_mixed,
    validate_dependencies,
)
from autoaxe.infrastructure import workflow_group_sequence as groups
from autoaxe.infrastructure import workflow_ingress_evaluation as scalar
from autoaxe.infrastructure import workflow_intraday_market as price
from autoaxe.infrastructure import workflow_market as market_preview
from autoaxe.infrastructure import workflow_market_ingress as ingress
from autoaxe.infrastructure import workflow_store as store
from autoaxe.infrastructure.market_store import PermissionDenied


class PinnedPolicy(Model):
    group_id: Id
    version: Version
    policy: GroupPolicy


class MixedPreviewInput(Model):
    policies: Annotated[tuple[PinnedPolicy, ...], Field(min_length=1, max_length=8)]


class MixedPreview(Model):
    mode: Literal["committed_mixed_condition_preview"] = "committed_mixed_condition_preview"
    execution_allowed: Literal[False] = False
    run_id: Id
    approval_hash: Hash
    as_of: Time
    snapshot_hash: Hash
    result_hash: Hash
    source_quality_ok: bool
    scalar_status: dict[Id, str]
    group_status: tuple[dict[str, str], ...]
    nodes: dict[Id, NodeResult]


def read_scalar(
    market: Connection[Any],
    sid: str,
    unit: str,
    ttl: int,
    now: datetime,
) -> tuple[CommittedObservation | None, dict[str, Any]]:
    point = market_preview.read_point(market, sid, {unit}, ttl, now)
    evidence: dict[str, Any] = point.model_dump(mode="json", exclude={"value"})
    if point.status != "ready":
        return None, evidence
    expected = ingress.binding(market, sid, unit)
    if market.execute(
        "SELECT version FROM market.series_versions WHERE series_id=%s", (sid,)
    ).fetchone() != (point.series_version,):
        evidence["reason"] = "series_head_mismatch"
        return None, evidence
    event = market.execute(
        "SELECT event_id::text,envelope FROM market.workflow_observation_events "
        "WHERE series_id=%s AND series_version=%s",
        (sid, point.series_version),
    ).fetchone()
    if event is None or point.series_version is None:
        raise store.Conflict("mixed scalar original event missing")
    checked = ingress.read_reference(
        market, event[0], sid, point.series_version, event[1], expected, ttl, now
    )
    keys = (
        "series_id",
        "series_version",
        "event_id",
        "observation_id",
        "revision",
        "permission_version",
        "mapping_version",
        "source_event_at",
        "available_at",
        "ingested_at",
        "envelope_hash",
        "status",
        "reason",
    )
    receipt = dict(zip(keys, checked, strict=True))
    if (receipt["observation_id"], receipt["revision"]) != (point.observation_id, point.revision):
        raise store.Conflict("mixed scalar observation mismatch")
    observation = scalar.resolve(market, receipt, expected, unit, ttl, now, now, current=True)
    if observation is not None:
        original = market.execute(
            """SELECT e.payload_hash,o.value,o.source_event_at,o.quality,o.metadata,
                      o.mapping_version
               FROM market.source_events e JOIN market.observations o
                 ON (o.partition_at,o.observation_id)=(e.partition_at,e.observation_id)
               WHERE e.series_id=%s AND o.series_id=e.series_id AND e.observation_id=%s""",
            (sid, observation.observation_id),
        ).fetchone()
        if original is None or original[0] != canonical_sha256(
            {
                "value": decimal_string(original[1]),
                "source_event_at": utc_string(original[2]),
                "quality": original[3],
                "metadata": original[4],
                "mapping_version": original[5],
            }
        ):
            raise store.Conflict("mixed scalar payload hash mismatch")
        evidence["payload_hash"] = original[0]
    evidence["event_id"] = event[0]
    evidence["envelope_hash"] = receipt["envelope_hash"]
    evidence["reason"] = receipt["reason"] if observation is None else "ready"
    return observation, evidence


def workflows(payload: store.Imported) -> dict[tuple[str, int], Graph]:
    children = {(g.workflow_id, g.workflow_version): g for g in payload.children}
    referenced = validate_dependencies(payload.graph, children)
    if (
        len(children) != len(payload.children)
        or set(children) != {(g.workflow_id, g.workflow_version) for g in referenced}
        or any(
            not supports_committed_mixed(g) or g.reset_policy.calendar_version != XNYS_VERSION
            for g in (condition_graph(payload.graph), *referenced)
        )
    ):
        raise store.Conflict("unsupported mixed condition dependency tree")
    return children


def contracts(
    payload: store.Imported,
    body: MixedPreviewInput,
) -> tuple[
    dict[tuple[str, int], GroupPolicy],
    dict[tuple[str, int], StockGroup],
    dict[str, tuple[str, int]],
]:
    graph = payload.graph
    children = workflows(payload)
    nodes = tuple(n for g in (graph, *children.values()) for n in g.nodes)
    policies = {(p.group_id, p.version): p.policy for p in body.policies}
    definitions = {(g.group_id, g.version): g for g in payload.groups}
    pins = {(p.group_id, p.group_version) for n in nodes for p in group_pins(n)}
    if (
        not pins
        or len(policies) != len(body.policies)
        or policies.keys() != definitions.keys()
        or policies.keys() != pins
        or sum(len(g.members) for g in definitions.values()) > 64
    ):
        raise store.Conflict("mixed group policy set mismatch or capacity")
    deps: dict[str, tuple[str, int]] = {}
    for node in nodes:
        if isinstance(node, IndicatorNode):
            c = node.config
            series = catalog().get(c.series_id)
            if (
                series is None
                or series.source_id == "fixture"
                or series.unit != c.unit
                or series.ttl is None
            ):
                raise store.Conflict("unverified mixed scalar dependency")
            deps[c.series_id] = (
                c.unit,
                min(
                    c.freshness_seconds, series.ttl, deps.get(c.series_id, (c.unit, series.ttl))[1]
                ),
            )
        elif isinstance(node, (GroupNode, GroupMemberNode, GroupCompareNode)):
            for pin in group_pins(node):
                key = pin.group_id, pin.group_version
                policy, definition = policies[key], definitions[key]
                if (
                    policy.checksum() != pin.policy_checksum
                    or definition.checksum() != pin.group_checksum
                    or policy.partial
                    or policy.adjustment != "unadjusted"
                    or policy.max_age_seconds != price.TTL
                    or policy.max_skew_seconds != price.MAX_SKEW
                    or policy.min_count > len(definition.members)
                    or node.config.freshness_seconds < price.TTL
                    or policy.session_id
                    != policy.reference_at.astimezone(NEW_YORK).date().isoformat()
                ):
                    raise store.Conflict("unsupported or unpinned mixed group policy")
    if len(deps) > 32:
        raise store.Conflict("mixed scalar capacity")
    stop_graphs(
        graph, children, allow_scalar_stateful=True, allow_group_stateful=True, allow_temporal=True
    )
    for node in graph.nodes:
        if isinstance(node, IntentNode):
            mapped_symbol(node)
            if not any(
                m.instrument_id == node.config.instrument_id
                for g in definitions.values()
                for m in g.members
            ):
                raise store.Conflict("committed action requires pinned price group member")
    return policies, definitions, deps


@dataclass
class Capture:
    evidence: list[dict[str, Any]]
    observations: list[CommittedObservation]
    snapshots: list[CommittedGroupSnapshot]
    scalar_status: dict[str, str]
    group_status: list[dict[str, str]]


def capture(
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    body: MixedPreviewInput,
    now: datetime,
) -> Capture:
    graph = payload.graph
    policies, definitions, deps = contracts(payload, body)
    observations = []
    evidence = []
    scalar_status = {}
    for sid, (unit, ttl) in sorted(deps.items()):
        observation, ref = read_scalar(market, sid, unit, ttl, now)
        if observation is not None:
            observations.append(observation)
        scalar_status[sid] = ref["reason"]
        evidence.append(ref)
    snapshots: list[CommittedGroupSnapshot] = []
    group_status = []
    for key, definition in sorted(definitions.items()):
        policy = policies[key].model_copy(update={"as_of": now})
        status = "ready"
        try:
            info = groups.bindings(market, definition)
            view = price.preview_at(market, definition, policy.reference_at, now)
            pairs = {
                i: groups.PairRef(current=p.current, baseline=p.baseline)
                for i, p in view.pairs.items()
            }
            if view.quality != "committed_regular_prices":
                status = "incomplete_group"
            elif any(
                market.execute(
                    "SELECT version FROM market.series_versions WHERE series_id=%s",
                    (p.current.series_id,),
                ).fetchone()
                != (p.current.series_version,)
                for p in pairs.values()
            ):
                status = "series_head_mismatch"
            else:
                frame = groups.Frame(
                    run_id=run_id,
                    request_id="mixed-preview",
                    ordinal=1,
                    approval_hash=graph.approval_hash(),
                    group_checksum=definition.checksum(),
                    policy=policy,
                    permissions={i: v["permission_version"] for i, v in info.items()},
                    pairs=pairs,
                    reason="ready",
                )
                snapshot = groups.resolve(market, definition, frame, info, now)
                assert snapshot is not None
                snapshots.append(
                    snapshot.model_copy(
                        update={
                            "baseline_times": {
                                i: p.baseline.source_event_at for i, p in pairs.items()
                            }
                        }
                    )
                )
                evidence.append(frame.model_dump(mode="json"))
        except PermissionDenied:
            status = "source_permission_denied"
        group_status.append({"group_id": key[0], "version": str(key[1]), "status": status})
    return Capture(evidence, observations, snapshots, scalar_status, group_status)


def preview(
    market: Connection[Any],
    payload: store.Imported,
    run_id: str,
    body: MixedPreviewInput,
) -> MixedPreview:
    graph = payload.graph
    policies, definitions, _ = contracts(payload, body)
    now = ingress.market_snapshot(market)
    captured = capture(market, payload, run_id, body, now)
    evidence, observations, snapshots, scalar_status, group_status = (
        captured.evidence,
        captured.observations,
        captured.snapshots,
        captured.scalar_status,
        captured.group_status,
    )
    digest = canonical_sha256(
        {
            "run_id": run_id,
            "approval_hash": graph.approval_hash(),
            "as_of": now.isoformat(),
            "policies": [
                PinnedPolicy(
                    group_id=k[0], version=k[1], policy=v.model_copy(update={"as_of": now})
                ).model_dump(mode="json")
                for k, v in sorted(policies.items())
            ],
            "evidence": evidence,
            "scalar_status": scalar_status,
            "group_status": group_status,
        }
    )
    result = evaluate(
        condition_graph(graph),
        RunState(run_id=run_id),
        CommittedMixedEvaluation(
            event_id=digest,
            evaluation_at=now,
            observations=tuple(observations),
            snapshots=tuple(snapshots),
        ),
        groups=definitions,
        workflows=workflows(payload),
    )
    if result.new_intents or result.refresh_requests or result.state.stopped:
        raise store.Conflict("mixed preview condition side effect")
    return MixedPreview(
        run_id=run_id,
        approval_hash=graph.approval_hash(),
        as_of=now,
        snapshot_hash=digest,
        result_hash=canonical_sha256(result.model_dump(mode="json")),
        source_quality_ok=result.source_quality_ok,
        scalar_status=scalar_status,
        group_status=tuple(group_status),
        nodes={k: v.model_copy(update={"value": None}) for k, v in result.nodes.items()},
    )
