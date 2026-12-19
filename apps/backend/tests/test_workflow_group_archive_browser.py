"""A historical saved Workflow reference still protects the Group editor's latest version."""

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

TARGET = "s239-historically-pinned"
CONTROL = "s239-unreferenced"
PARENT = "s239-saved-workflow"


def seed_versions(owner):
    def member(label):
        return {"instrument_id": f"fixture:S239-{label}:equity", "exchange": "XNYS"}

    groups = [
        StockGroup.model_validate(
            {"group_id": id_, "version": version, "name": name, "members": members}
        )
        for id_, version, name, members in (
            (TARGET, 1, "S239 historical group", [member("A")]),
            (TARGET, 2, "S239 current group", [member("B"), member("A")]),
            (CONTROL, 1, "S239 unreferenced group", [member("C")]),
        )
    ]
    group_records = []
    for group in groups:
        data = group.model_dump(mode="json")
        record = {"data": data, "checksum": group.checksum()}
        saved = owner.put(
            ROOT + "/groups/" + group.group_id,
            json={"expected_version": group.version - 1, "definition": data},
        )
        assert (saved.status_code, saved.json()) == (200, record)
        group_records.append(record)

    now = datetime(2026, 11, 27, 15, tzinfo=UTC)
    policy = GroupPolicy(
        as_of=now, reference_at=now - timedelta(minutes=1), session_id="2026-11-27"
    )
    parents = []
    for version, condition in (
        (
            1,
            node(
                "condition",
                "group_condition",
                group_id=TARGET,
                group_version=1,
                group_checksum=groups[0].checksum(),
                policy_checksum=policy.checksum(),
                metric="GROUP_AVG_RETURN",
                threshold="1",
            ),
        ),
        (
            2,
            node(
                "condition",
                "indicator",
                series_id="s239-independent-fixture",
                unit="index",
                threshold="10",
            ),
        ),
    ):
        graph = Graph.model_validate(
            {
                "workflow_id": PARENT,
                "workflow_version": version,
                "name": f"S239 saved parent v{version}",
                "reset_policy": {"calendar_version": XNYS_VERSION},
                "nodes": [condition, node("out", "condition_result")],
                "edges": [edge("condition", "out")],
            }
        )
        data = graph.model_dump(mode="json")
        record = {"data": data, "approval_hash": graph.approval_hash()}
        saved = owner.put(
            ROOT + "/workflows/" + PARENT,
            json={"expected_version": version - 1, "definition": data},
        )
        assert (saved.status_code, saved.json()) == (200, record)
        parents.append(record)
    return group_records, parents


def observe_group_archive(app, app_dsn, dry_dsn, observed, denial_body):
    paths = {ROOT + "/groups/" + id_: id_ for id_ in (TARGET, CONTROL)}

    async def wrapped(scope, receive, send):
        id_ = paths.get(scope.get("path"))
        if scope["type"] != "http" or scope["method"] != "DELETE" or id_ is None:
            await app(scope, receive, send)
            return
        query = scope["query_string"].decode("ascii")

        async def relay(message):
            if message["type"] == "http.response.start":
                observed.append(
                    (
                        id_,
                        "reply",
                        query,
                        message["status"],
                        group_reweight_rows(app_dsn, dry_dsn),
                    )
                )
            elif id_ == TARGET and message["type"] == "http.response.body":
                denial_body.append(message.get("body", b""))
            await send(message)

        observed.append((id_, "entry", query, None, group_reweight_rows(app_dsn, dry_dsn)))
        await app(scope, receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_group_archive_keeps_dirty_editor_when_only_historical_pin_remains(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    groups, parents = seed_versions(owner)
    older, latest, control = groups
    before = group_reweight_rows(app_dsn, dry_dsn)
    app_before, mode_before = before
    assert not any(mode_before.values())
    assert {table for table, rows in app_before.items() if rows} == {
        "stock_groups",
        "stock_group_versions",
        "workflows",
        "workflow_versions",
        "group_references",
        "user_grants",
    }
    [parent_head] = app_before["workflows"]
    assert (
        parent_head["workflow_id"],
        parent_head["owner_ref"],
        parent_head["latest_version"],
    ) == (
        PARENT,
        OWNER,
        2,
    )
    assert parent_head["retired_at"] is None
    assert {
        (row["group_id"], row["owner_ref"], row["latest_version"], row["retired_at"])
        for row in app_before["stock_groups"]
    } == {(TARGET, OWNER, 2, None), (CONTROL, OWNER, 1, None)}
    [pin] = app_before["group_references"]
    assert (pin["workflow_id"], pin["workflow_version"], pin["group_id"], pin["group_version"]) == (
        PARENT,
        1,
        TARGET,
        1,
    )
    for table, values, hash_key in (
        ("stock_group_versions", groups, "checksum"),
        ("workflow_versions", parents, "approval_hash"),
    ):
        rows = app_before[table]
        assert len(rows) == len(values) and all(row["created_at"] for row in rows)
        assert all({"data": row["definition"], hash_key: row["checksum"]} in values for row in rows)
    observed, denial_body = [], []

    def probe(app):
        return observe_group_archive(app, app_dsn, dry_dsn, observed, denial_body)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        finished = subprocess.run(
            ["node", "tests/strategy-group-archive-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "sid": owner.cookies.get(SESSION_COOKIE),
                    "csrf": owner.cookies.get(CSRF_COOKIE),
                    "older": older,
                    "latest": latest,
                    "control": control,
                    "parents": parents,
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert finished.returncode == 0, (finished.stderr[-5800:], [row[:4] for row in observed])
    result = json.loads(finished.stdout)
    assert result["retained"] == [older, latest, *parents]
    assert result["dirty"] == {**latest["data"], "name": "S239 unsaved group name"}
    assert result["refusalCatalogueReads"] == []
    assert result["active"] == {"data": [latest], "next_cursor": None}
    assert json.loads(b"".join(denial_body))["error"] == {
        "code": "HTTP_409",
        "reason": "definition has pinned references",
        "message": "definition has pinned references",
        "retryable": False,
        "request_id": result["denialId"],
    }

    after = group_reweight_rows(app_dsn, dry_dsn)
    assert observed == [
        (TARGET, "entry", "expected_version=2", None, before),
        (TARGET, "reply", "expected_version=2", 409, before),
        (CONTROL, "entry", "expected_version=1", None, before),
        (CONTROL, "reply", "expected_version=1", 204, after),
    ]
    app_after, mode_after = after
    assert mode_after == mode_before
    [retired] = [row for row in app_after["stock_groups"] if row["group_id"] == CONTROL]
    assert retired["retired_at"]
    assert {
        **app_after,
        "stock_groups": [
            {**head, "retired_at": None} if head["group_id"] == CONTROL else head
            for head in app_after["stock_groups"]
        ],
    } == app_before
