"""Real Chromium HTTPS migration preview must stay with its submitting editor."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import child_graph
from test_workflow_db import OWNER, ROOT
from test_workflow_migration import fixture as legacy_fixture
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.adapters.contracts import Workflow
from autoaxe.adapters.workflow_migration import DraftMigration, migrate_draft
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_migration_preview_reply_stays_with_its_editor(
    monkeypatch, tmp_path, sequence_owner
):
    seed, app_dsn, dry_dsn = sequence_owner
    web = Path(__file__).resolve().parents[3] / "apps/web"
    lanes = []
    for key, threshold in (("a", 20), ("b", 25)):
        source = legacy_fixture()
        source.update(workflow_id=f"s219-legacy-{key}", name=f"S219 legacy {key.upper()}")
        source["nodes"][0]["config"]["threshold"] = threshold
        pinned = child_graph().model_copy(
            update={"workflow_id": f"s219-editor-{key}", "name": f"S219 editor {key.upper()}"}
        )
        record = {"data": pinned.model_dump(mode="json"), "approval_hash": pinned.approval_hash()}
        saved = seed.put(
            ROOT + f"/workflows/{pinned.workflow_id}",
            json={"expected_version": 0, "definition": record["data"]},
        )
        assert (saved.status_code, saved.json()) == (200, record)
        lanes.append(
            {
                "record": record,
                "source": json.dumps(source, indent=2),
                "mappings": [
                    {"indicator_id": "VIX", "series_id": f"s219-{key}-fixture", "unit": "index"}
                ],
                "threshold": str(threshold),
            }
        )
    before = typed_roundtrip_rows(app_dsn, dry_dsn)
    app_rows, dry_rows = before
    ids = {lane["record"]["data"]["workflow_id"] for lane in lanes}
    assert {
        (r["workflow_id"], r["owner_ref"], r["latest_version"]) for r in app_rows["workflows"]
    } == {(key, OWNER, 1) for key in ids}
    assert {
        (r["workflow_id"], r["version"], r["checksum"]) for r in app_rows["workflow_versions"]
    } == {
        (lane["record"]["data"]["workflow_id"], 1, lane["record"]["approval_hash"])
        for lane in lanes
    }
    assert not any(
        value for kind, value in app_rows.items() if kind not in {"workflows", "workflow_versions"}
    )
    assert not any(dry_rows.values())

    seen = []

    def probe(app):
        async def wrapped(scope, receive, send):
            if (
                scope["type"] != "http"
                or scope["method"] != "POST"
                or scope["path"] != ROOT + "/workflow-migration"
            ):
                await app(scope, receive, send)
                return

            async def record_response(message):
                if message["type"] == "http.response.start":
                    seen.append((message["status"], typed_roundtrip_rows(app_dsn, dry_dsn)))
                await send(message)

            await app(scope, receive, record_response)

        return wrapped

    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        result = subprocess.run(
            ["node", "tests/strategy-migration-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "sid": seed.cookies.get(SESSION_COOKIE),
                    "csrf": seed.cookies.get(CSRF_COOKIE),
                    "lanes": lanes,
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert result.returncode == 0, result.stderr[:3600]
    received = json.loads(result.stdout)
    generated = set()
    for lane, observed in zip(lanes, received["previews"], strict=True):
        raw, body = observed["request"], observed["report"]
        assert raw["source_json"] == lane["source"] and raw["mappings"] == lane["mappings"]
        new_id = raw["new_workflow_id"]
        assert new_id.startswith("workflow-") and new_id not in ids | generated
        generated.add(new_id)
        source = Workflow.model_validate_json(raw["source_json"])
        assert (
            body["status"],
            body["source_workflow_id"],
            body["source_version"],
            body["source_approval_hash"],
        ) == ("unsaved_fixture_draft", source.workflow_id, 1, source.approval_hash())
        assert body == migrate_draft(DraftMigration.model_validate(raw)).model_dump(mode="json")
        draft = body["draft"]
        assert (draft["workflow_id"], draft["mode"], draft["fixture_only"]) == (
            new_id,
            "DRY_RUN",
            True,
        )
        assert draft["risk"]["max_intents"] == 0
        assert draft["nodes"][0]["config"]["series_id"] == lane["mappings"][0]["series_id"]
        assert draft["nodes"][0]["config"]["threshold"] == lane["threshold"]

    assert seen == [(200, before), (200, before)]
    # Identity session freshness is deliberately not part of this business ledger.
    assert typed_roundtrip_rows(app_dsn, dry_dsn) == before
    assert received["late_projection"] == {
        "old_report": 0,
        "available_apply": 0,
    }, "S219: A's genuine migration report became visible in dirty editor B"
