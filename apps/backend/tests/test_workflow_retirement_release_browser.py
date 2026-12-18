"""A signed advisory releases a superseded fixture pin before one soft retirement."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import child_graph, edge, node
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure.sessions import create_session

DRAFT_ID = "s231-corrected-fixture-draft"


def definitions():
    base = child_graph().model_dump(mode="json")
    target = Graph.model_validate(
        {**base, "workflow_id": "s231-fixture-retire-target", "name": "S231 fixture target"}
    )
    sentinel = Graph.model_validate(
        {**base, "workflow_id": "s231-catalog-sentinel", "name": "S231 catalogue sentinel"}
    )
    draft = {
        **base,
        "workflow_id": "s231-unsubmitted-draft",
        "name": "S231 registered fixture draft",
        "edges": [edge("source", "out")],
    }
    old = Graph.model_validate(
        {
            **draft,
            "nodes": [
                node(
                    "source",
                    "workflow_condition",
                    workflow_id=target.workflow_id,
                    workflow_version=1,
                    approval_hash=target.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
        }
    )
    replacement = node(
        "source",
        "indicator",
        series_id="s231-fixture-independent",
        unit="index",
        threshold="1",
    )
    new = Graph.model_validate({**draft, "nodes": [replacement, node("out", "condition_result")]})
    return target, sentinel, old, new


def assert_disposable(app_dsn, dry_dsn):
    # Only the loopback port assigned to the disposable sequence_owner container may be used.
    assert os.getenv("AUTOAXE_DISPOSABLE_DB") == "true"
    app, dry = conninfo_to_dict(app_dsn), conninfo_to_dict(dry_dsn)
    assert app["host"] == dry["host"] and app["host"] in {"localhost", "127.0.0.1", "::1"}
    assert app["port"] == dry["port"] and app["port"] != "5432"
    assert (app["dbname"], app["user"]) == ("autoaxe_app", "autoaxe_app_runtime")
    assert (dry["dbname"], dry["user"]) == ("autoaxe_dry_run", "autoaxe_dry_run_runtime")


def draft_row(record, definition, revision):
    created = record["created_at"]
    assert datetime.fromisoformat(created).tzinfo is not None
    wire = definition.model_dump(mode="json")
    digest = canonical_sha256(wire)
    approved = definition.approval_hash()
    assert record == {
        "draft_id": DRAFT_ID,
        "revision": revision,
        "base_version": 0,
        "definition": wire,
        "content_hash": digest,
        "approval_hash": approved,
        "created_at": created,
        "status": "draft",
        "execution_allowed": False,
    }
    return {
        "owner_ref": OWNER,
        "draft_id": DRAFT_ID,
        "revision": revision,
        "workflow_id": definition.workflow_id,
        "base_version": 0,
        "definition": wire,
        "content_hash": digest,
        "approval_hash": approved,
    }


def assert_revisions(rows, *records):
    ordered = sorted(rows, key=lambda r: r["revision"])
    for row, (definition, record) in zip(ordered, records, strict=True):
        expected = draft_row(record, definition, row["revision"])
        assert {k: v for k, v in row.items() if k != "created_at"} == expected
        assert datetime.fromisoformat(row["created_at"]) == datetime.fromisoformat(
            record["created_at"]
        )


def observe_soft_retirement(app, app_dsn, dry_dsn, target, draft, observed):
    tracked = {("GET", target + "/references"): "advisory", ("PUT", draft): "replace"}
    tracked[("DELETE", target)] = "soft-retire"

    async def wrapped(scope, receive, send):
        label = tracked.get((scope.get("method"), scope.get("path")))
        if scope["type"] != "http" or label is None:
            await app(scope, receive, send)
            return
        query = scope["query_string"].decode("ascii")

        def sample(stage, status):
            observed.append((label, stage, status, query, typed_roundtrip_rows(app_dsn, dry_dsn)))

        async def relay(message):
            if message["type"] == "http.response.start":
                sample("response", message["status"])
            await send(message)

        sample("entry", None)
        await app(scope, receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_advisory_releases_current_draft_pin_before_soft_retire(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    assert_disposable(app_dsn, dry_dsn)
    target, sentinel, old, replacement = definitions()
    catalogue = ROOT + "/workflows"
    target_path = catalogue + "/" + target.workflow_id
    draft_path = ROOT + "/workflow-drafts/" + DRAFT_ID
    records = {}
    for graph in (target, sentinel):
        wire = graph.model_dump(mode="json")
        saved = {"data": wire, "approval_hash": graph.approval_hash()}
        response = owner.put(
            catalogue + "/" + graph.workflow_id,
            json={"expected_version": 0, "definition": wire},
        )
        assert (response.status_code, response.json()) == (200, saved)
        records[graph.workflow_id] = saved
    seeded = owner.put(
        draft_path,
        json={"expected_revision": 0, "base_version": 0, "definition": old.model_dump(mode="json")},
    )
    assert seeded.status_code == 200, seeded.json()
    initial = seeded.json()
    with psycopg.connect(app_dsn) as conn:
        sid, csrf = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    assert sid != owner.cookies.get(SESSION_COOKIE)
    before = typed_roundtrip_rows(app_dsn, dry_dsn)
    old_app, old_mode = before
    assert not any(old_mode.values())
    assert {key for key, rows in old_app.items() if rows} == {
        "workflows",
        "workflow_versions",
        "workflow_drafts",
        "workflow_draft_revisions",
        "workflow_draft_child_refs",
    }
    assert {
        (row["workflow_id"], row["owner_ref"], row["latest_version"], row["retired_at"])
        for row in old_app["workflows"]
    } == {
        (target.workflow_id, OWNER, 1, None),
        (sentinel.workflow_id, OWNER, 1, None),
    }
    assert {
        (row["workflow_id"], row["version"], row["checksum"])
        for row in old_app["workflow_versions"]
    } == {(graph.workflow_id, 1, graph.approval_hash()) for graph in (target, sentinel)}
    assert old_app["workflow_drafts"] == [
        {"owner_ref": OWNER, "draft_id": DRAFT_ID, "latest_revision": 1, "closed_at": None}
    ]
    assert_revisions(old_app["workflow_draft_revisions"], (old, initial))
    assert old_app["workflow_draft_child_refs"] == [
        {
            "owner_ref": OWNER,
            "draft_id": DRAFT_ID,
            "revision": 1,
            "node_id": "source",
            "child_id": target.workflow_id,
            "child_version": 1,
        }
    ]
    observed = []

    def probe(app):
        return observe_soft_retirement(app, app_dsn, dry_dsn, target_path, draft_path, observed)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        finished = subprocess.run(
            ["node", "tests/strategy-retirement-release-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "editor": [owner.cookies.get(SESSION_COOKIE), owner.cookies.get(CSRF_COOKIE)],
                    "registrar": [sid, csrf],
                    "saved": records[target.workflow_id],
                    "sentinel": records[sentinel.workflow_id],
                    "prior": initial,
                    "replacement": replacement.model_dump(mode="json"),
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert finished.returncode == 0, (finished.stderr[-4200:], [row[:4] for row in observed])
    result = json.loads(finished.stdout)
    revised = result["registered"]
    assert revised["revision"] == 2
    assert draft_row(revised, replacement, 2)["workflow_id"] == old.workflow_id

    [v1] = result["clear"]["versions"]
    assert v1 == {
        "version": 1,
        "approval_hash": target.approval_hash(),
        "created_at": v1["created_at"],
        "latest": True,
        "archived": False,
        "blocked": False,
    }
    [stored_v1] = [
        row for row in old_app["workflow_versions"] if row["workflow_id"] == target.workflow_id
    ]
    assert datetime.fromisoformat(v1["created_at"]) == datetime.fromisoformat(
        stored_v1["created_at"]
    )
    assert stored_v1["definition"] == records[target.workflow_id]["data"]
    assert result["clear"] == {
        "versions": [v1],
        "retirement_blocked": False,
        "incoming": [],
        "outgoing": [],
        "draft_incoming": [],
        "truncated": False,
    }
    assert result["locked"] == {
        **result["clear"],
        "versions": [{**v1, "blocked": True}],
        "retirement_blocked": True,
        "draft_incoming": [
            {
                "draft_id": DRAFT_ID,
                "revision": 1,
                "workflow_id": old.workflow_id,
                "workflow_name": old.name,
                "node_id": "source",
                "target_version": 1,
            }
        ],
    }

    after = typed_roundtrip_rows(app_dsn, dry_dsn)
    assert len(observed) == 8
    middle = observed[3][4]  # normal response start, after the registrar's real r2 commit
    changed_app, changed_mode = middle
    final_app, final_mode = after
    assert old_mode == changed_mode == final_mode
    assert {key for key in old_app if old_app[key] != changed_app[key]} == {
        "workflow_drafts",
        "workflow_draft_revisions",
    }
    assert changed_app["workflow_drafts"] == [
        {**old_app["workflow_drafts"][0], "latest_revision": 2}
    ]
    assert_revisions(
        changed_app["workflow_draft_revisions"], (old, initial), (replacement, revised)
    )
    assert [
        row for row in changed_app["workflow_draft_revisions"] if row["revision"] == 1
    ] == old_app["workflow_draft_revisions"]
    assert {key for key in final_app if changed_app[key] != final_app[key]} == {"workflows"}
    heads = {row["workflow_id"]: row for row in changed_app["workflows"]}
    final_heads = {row["workflow_id"]: row for row in final_app["workflows"]}
    marker = final_heads[target.workflow_id]["retired_at"]
    assert marker is not None and datetime.fromisoformat(marker).tzinfo is not None
    assert final_heads == {
        **heads,
        target.workflow_id: {**heads[target.workflow_id], "retired_at": marker},
    }
    assert final_app["workflow_version_archives"] == []
    assert observed == [
        ("advisory", "entry", None, "", before),
        ("advisory", "response", 200, "", before),
        ("replace", "entry", None, "", before),
        ("replace", "response", 200, "", middle),
        ("advisory", "entry", None, "", middle),
        ("advisory", "response", 200, "", middle),
        ("soft-retire", "entry", None, "expected_version=1", middle),
        ("soft-retire", "response", 204, "expected_version=1", after),
    ]
    obscured = owner.get(target_path, params={"version": 1})
    assert obscured.status_code == 404
    final_advisory = owner.get(target_path + "/references")
    assert (final_advisory.status_code, final_advisory.json()) == (
        200,
        {**result["clear"], "versions": [{**v1, "archived": True}]},
    )
    assert owner.get(draft_path).json() == revised
    assert typed_roundtrip_rows(app_dsn, dry_dsn) == after
