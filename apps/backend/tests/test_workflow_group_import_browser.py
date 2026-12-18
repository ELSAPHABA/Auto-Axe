"""Real signed Chromium re-imports a Group locally before one new version save."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, group_reweight_rows
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.stock_groups import GroupPolicy, StockGroup
from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE


def group_versions():
    a = {"instrument_id": "fixture:S221-A:equity", "exchange": "XNYS", "weight": "1.125"}
    b = {
        "instrument_id": "fixture:S221-B:etf",
        "exchange": "ARCX",
        "instrument_type": "etf",
        "weight": "3.75",
    }
    c = {
        "instrument_id": "fixture:S221-C:equity",
        "exchange": "XNAS",
        "weight": "0.625000000000000013",
    }
    original = {
        "group_id": "s221-source-group",
        "version": 1,
        "name": "S221 historical roster",
        "description": "Historical two-member fixed definition",
        "tags": ["history", "fixture"],
        "weighting_method": "fixed",
        "members": [a, b],
    }
    latest = {
        **original,
        "version": 2,
        "name": "S221 ordered decimals",
        "description": "Three ordered members with distinct decimal weights",
        "tags": ["weight-order", "fixture-v2"],
        "members": [b, c, {**a, "weight": "1.375"}],
    }
    return tuple(StockGroup.model_validate(group) for group in (original, latest))


def seed_source_and_pins(owner):
    t0 = datetime(2026, 11, 27, 15, tzinfo=UTC)
    policy = GroupPolicy(
        as_of=t0, reference_at=t0 - timedelta(minutes=2), session_id="2026-11-27", min_count=2
    )
    records = []
    for value in group_versions():
        data = value.model_dump(mode="json")
        record = {"data": data, "checksum": value.checksum()}
        saved = owner.put(
            ROOT + "/groups/" + value.group_id,
            json={"expected_version": value.version - 1, "definition": data},
        )
        assert (saved.status_code, saved.json()) == (200, record)
        graph = Graph.model_validate(
            {
                "workflow_id": "s221-pinned-roster",
                "workflow_version": value.version,
                "name": f"S221 original roster pin v{value.version}",
                "reset_policy": {"calendar_version": XNYS_VERSION},
                "nodes": [
                    node(
                        "weighted",
                        "group_condition",
                        group_id=value.group_id,
                        group_version=value.version,
                        group_checksum=record["checksum"],
                        policy_checksum=policy.checksum(),
                        metric="GROUP_WEIGHTED_RETURN",
                        threshold="0",
                        freshness_seconds=20,
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("weighted", "out")],
            }
        )
        definition = graph.model_dump(mode="json")
        bound = owner.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": value.version - 1, "definition": definition},
        )
        assert (bound.status_code, bound.json()) == (
            200,
            {"data": definition, "approval_hash": graph.approval_hash()},
        )
        records.append(record)
    return records


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_group_json_roundtrip_creates_only_new_v1(monkeypatch, tmp_path, sequence_owner):
    seed, app_dsn, dry_dsn = sequence_owner
    older, source = seed_source_and_pins(seed)
    old_id = source["data"]["group_id"]
    assert older["checksum"] != source["checksum"]
    before = group_reweight_rows(app_dsn, dry_dsn)
    app_before, mode_before = before
    assert not any(mode_before.values())
    assert len(app_before["stock_groups"]) == 1
    assert len(app_before["stock_group_versions"]) == 2
    assert {
        (ref["workflow_id"], ref["workflow_version"], ref["group_id"], ref["group_version"])
        for ref in app_before["group_references"]
    } == {("s221-pinned-roster", n, old_id, n) for n in (1, 2)}
    observed = []

    def probe(app):
        async def wrapped(scope, receive, send):
            label = None
            if scope["type"] == "http":
                path = scope["path"]
                if (
                    scope["method"] == "GET"
                    and path == ROOT + "/groups"
                    and scope["query_string"] == b"limit=20"
                ):
                    label = "local-check"
                elif scope["method"] == "PUT" and path.startswith(ROOT + "/groups/"):
                    label = "save"
            if label is None:
                await app(scope, receive, send)
                return

            async def observe_reply(message):
                if message["type"] == "http.response.start":
                    observed.append(
                        (
                            label + "-response",
                            path,
                            message["status"],
                            group_reweight_rows(app_dsn, dry_dsn),
                        )
                    )
                await send(message)

            observed.append((label + "-entry", path, None, group_reweight_rows(app_dsn, dry_dsn)))
            await app(scope, receive, observe_reply)

        return wrapped

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        finished = subprocess.run(
            ["node", "tests/strategy-group-import-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "sid": seed.cookies.get(SESSION_COOKIE),
                    "csrf": seed.cookies.get(CSRF_COOKIE),
                    "older": older,
                    "source": source,
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert finished.returncode == 0, finished.stderr[:4200]
    result = json.loads(finished.stdout)
    assert result["exported"] == source["data"]
    imported = result["imported"]
    new_id = imported["group_id"]
    assert new_id.startswith("group-") and new_id != old_id
    assert imported == {**source["data"], "group_id": new_id, "version": 1}
    stored = {"data": imported, "checksum": StockGroup.model_validate(imported).checksum()}
    assert stored["checksum"] != source["checksum"]
    assert result["request"] == {"expected_version": 0, "definition": imported}
    assert result["saved"] == result["reloaded"] == stored
    assert result["historical"] == [older, source]

    after = group_reweight_rows(app_dsn, dry_dsn)
    clone_path = ROOT + "/groups/" + new_id
    assert observed == [
        ("local-check-entry", ROOT + "/groups", None, before),
        ("local-check-response", ROOT + "/groups", 200, before),
        ("save-entry", clone_path, None, before),
        ("save-response", clone_path, 200, after),
    ]
    app_after, mode_after = after
    assert mode_after == mode_before
    assert {k for k in app_before if app_before[k] != app_after[k]} == {
        "stock_groups",
        "stock_group_versions",
    }
    assert len(app_after["stock_groups"]) == 2
    assert len(app_after["stock_group_versions"]) == 3
    for table in ("stock_groups", "stock_group_versions"):
        assert [row for row in app_after[table] if row["group_id"] == old_id] == app_before[table]
    [head] = [row for row in app_after["stock_groups"] if row["group_id"] == new_id]
    assert (head["owner_ref"], head["latest_version"], head["retired_at"]) == (OWNER, 1, None)
    [version] = [row for row in app_after["stock_group_versions"] if row["group_id"] == new_id]
    assert (version["version"], version["definition"], version["checksum"]) == (
        1,
        stored["data"],
        stored["checksum"],
    )
    assert version["created_at"]
