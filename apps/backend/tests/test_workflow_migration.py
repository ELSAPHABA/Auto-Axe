"""Legacy draft migration preserves source and refuses unresolved semantics."""

import json
from pathlib import Path

import pytest
from test_workflow_core import event

from autoaxe.adapters.contracts import Workflow
from autoaxe.adapters.workflow_migration import DraftMigration, migrate_draft
from autoaxe.domain.workflow_core import RunState, Truth, evaluate


def fixture():
    return json.loads(
        (Path(__file__).resolve().parents[3] / "tests/fixtures/workflow-v1.json").read_text()
    )


def request_for(data, **updates):
    return DraftMigration.model_validate(
        {
            "source_json": json.dumps(data),
            "new_workflow_id": "migrated-fixture",
            "mappings": [{"indicator_id": "VIX", "series_id": "signal", "unit": "index"}],
            **updates,
        }
    )


def test_migration_new_draft_and_original_hash():
    source = fixture()
    source["presentation"] = {"positions": {"c1": {"x": 1.5, "y": 2}}}
    original = json.dumps(source)
    report = migrate_draft(request_for(source))
    assert json.dumps(source) == original
    assert report.source_approval_hash == Workflow.model_validate(source).approval_hash()
    graph = report.draft
    assert graph.workflow_id == "migrated-fixture" and graph.workflow_version == 1
    assert graph.risk.max_intents == 0
    assert graph.presentation["c1"].x == 1.5
    assert graph.reset_policy.business_days == 5
    assert report.draft_approval_hash == graph.approval_hash()
    assert report.source_approval_hash != report.draft_approval_hash
    result = evaluate(graph, RunState(run_id="migrated"), event(0))
    assert result.nodes["n2"].effective == Truth.TRUE
    assert not result.new_intents


@pytest.mark.parametrize(
    "change",
    [
        {"mode": "LIVE"},
        {"risk_profile_ref": "other"},
        {"dependency_refs": ["unresolved"]},
        {
            "reset_policy": {
                "calendar_id": "XNYS",
                "calendar_version": "not-reviewed",
                "business_days": 1,
                "timezone": "America/New_York",
            }
        },
    ],
)
def test_migration_rejects_unsupported_source(change):
    with pytest.raises(ValueError):
        migrate_draft(request_for({**fixture(), **change}))


@pytest.mark.parametrize(
    "mapping",
    [
        [],
        [{"indicator_id": "other", "series_id": "signal", "unit": "index"}],
        [{"indicator_id": "VIX", "series_id": "signal", "unit": "index"}] * 2,
    ],
)
def test_migration_rejects_mapping(mapping):
    with pytest.raises(ValueError):
        migrate_draft(request_for(fixture(), mappings=mapping))


def test_migration_rejects_same_identity_and_duplicate_json_keys():
    with pytest.raises(ValueError):
        migrate_draft(request_for(fixture(), new_workflow_id="wf_fixture"))
    with pytest.raises(ValueError):
        migrate_draft(request_for(fixture(), source_json='{"schema_version":1,"schema_version":2}'))
