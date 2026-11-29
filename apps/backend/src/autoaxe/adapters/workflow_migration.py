"""Explicit v1 fixture contract -> new, unsaved v2 condition-only draft."""

from typing import Annotated, Literal

from pydantic import Field

from autoaxe.adapters.contracts import IndicatorNode, Workflow
from autoaxe.domain.canonical import strict_json
from autoaxe.domain.stock_groups import Id, Model
from autoaxe.domain.types import decimal_string
from autoaxe.domain.workflow_core import Graph, Hash


class SeriesMapping(Model):
    indicator_id: Id
    series_id: Id
    unit: Id


class DraftMigration(Model):
    source_json: Annotated[str, Field(min_length=1, max_length=256 * 1024)]
    new_workflow_id: Id
    mappings: Annotated[tuple[SeriesMapping, ...], Field(max_length=100)]


class MigratedDraft(Model):
    status: Literal["unsaved_fixture_draft"] = "unsaved_fixture_draft"
    source_workflow_id: str
    source_version: int
    source_approval_hash: Hash
    draft: Graph
    draft_approval_hash: Hash
    warnings: tuple[str, ...]


def migrate_draft(request: DraftMigration) -> MigratedDraft:
    try:
        source = Workflow.model_validate(strict_json(request.source_json))
    except RecursionError as exc:
        raise ValueError("invalid legacy graph depth") from exc
    if (
        source.mode != "DRY_RUN"
        or source.risk_profile_ref != "fixture"
        or source.dependency_refs
        or request.new_workflow_id == source.workflow_id
    ):
        raise ValueError("only independent v1 DRY_RUN fixture drafts can be migrated")
    mappings = {m.indicator_id: m for m in request.mappings}
    required = {n.config.indicator_id for n in source.nodes if isinstance(n, IndicatorNode)}
    if len(mappings) != len(request.mappings) or set(mappings) != required:
        raise ValueError("explicit unique indicator mapping required")
    nodes = []
    for node in source.nodes:
        value = node.model_dump(mode="json")
        if isinstance(node, IndicatorNode):
            m = mappings[node.config.indicator_id]
            value["config"] = {
                "series_id": m.series_id,
                "unit": m.unit,
                "operator": node.config.operator,
                # Match the validated v1 float value, not a guessed source unit.
                "threshold": decimal_string(str(node.config.threshold)),
                "freshness_seconds": node.config.freshness_seconds,
            }
        nodes.append(value)
    draft = Graph.model_validate(
        {
            "workflow_id": request.new_workflow_id,
            "workflow_version": 1,
            "name": source.name,
            "priority": source.priority,
            "reset_policy": source.reset_policy.model_dump(mode="json"),
            "nodes": nodes,
            "edges": [e.model_dump(mode="json") for e in source.edges],
            "presentation": {
                k: v.model_dump(mode="json")
                for k, v in (source.presentation.positions if source.presentation else {}).items()
            },
        }
    )
    return MigratedDraft(
        source_workflow_id=source.workflow_id,
        source_version=source.workflow_version,
        source_approval_hash=source.approval_hash(),
        draft=draft,
        draft_approval_hash=draft.approval_hash(),
        warnings=(
            "thresholds_converted_from_validated_v1_float",
            "explicit_mapping_is_fixture_only_not_market_authorization",
            "fixture_risk_profile_replaced_with_zero_intent_limits",
            "new_approval_required_original_unchanged",
        ),
    )
