"""A genuine validation response cannot return after an edit and byte-identical Undo."""

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import child_graph, edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

VALIDATE = ROOT + "/workflows/validate"


def seed_definitions(owner):
    child = child_graph()
    child_id, parent_id = "s241-pinned-child", "s241-validation-parent"
    v1 = child.model_copy(update={"workflow_id": child_id, "name": "S241 historical child"})
    v2 = v1.model_copy(update={"workflow_version": 2, "name": "S241 latest child"})
    parent = Graph.model_validate(
        {
            **v1.model_dump(mode="json"),
            "workflow_id": parent_id,
            "name": "S241 saved parent",
            "nodes": [
                node(
                    "child-pin",
                    "workflow_condition",
                    workflow_id=child_id,
                    workflow_version=1,
                    approval_hash=v1.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("child-pin", "out")],
        }
    )
    records = []
    for graph in (v1, v2, parent):
        data = graph.model_dump(mode="json")
        record = {"data": data, "approval_hash": graph.approval_hash()}
        response = owner.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": graph.workflow_version - 1, "definition": data},
        )
        assert (response.status_code, response.json()) == (200, record)
        records.append(record)
    return records


def delay_first_validation(app, rows, ready, release, entries, produced):
    count = 0

    async def wrapped(scope, receive, send):
        nonlocal count
        if scope["type"] != "http" or (scope["path"], scope["method"]) != (VALIDATE, "POST"):
            await app(scope, receive, send)
            return
        count += 1
        attempt = count
        entries.append((attempt, rows()))
        submitted, body, original = [], [], []
        status, headers = None, {}

        async def tee_receive():
            message = await receive()
            if message["type"] == "http.request":
                submitted.append(message.get("body", b""))
            return message

        async def relay(message):
            nonlocal status, headers
            if attempt == 1:
                original.append(message)
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            if message["type"] == "http.response.body":
                body.append(message.get("body", b""))
                if not message.get("more_body"):
                    produced.append(
                        (
                            attempt,
                            status,
                            headers.get(b"x-request-id", b"").decode("ascii"),
                            headers.get(b"cache-control"),
                            b"".join(submitted),
                            b"".join(body),
                            rows(),
                        )
                    )
                    if attempt == 1:
                        # Release is controlled only by the isolated browser fixture.
                        # The runner's finally always unblocks shutdown, including failures.
                        ready.touch(exist_ok=False)
                        while not release.exists():
                            await asyncio.sleep(0.01)
                        for chunk in original:
                            await send(chunk)
            if attempt != 1:
                await send(message)

        await app(scope, tee_receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_late_workflow_validation_does_not_reappear_after_edit_and_undo(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    records = seed_definitions(owner)
    old, newer, parent = records
    parent_id = parent["data"]["workflow_id"]
    child_id = old["data"]["workflow_id"]

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    app_rows, mode_rows = before
    assert not any(mode_rows.values())
    assert {table for table, data in app_rows.items() if data} == {
        "workflows",
        "workflow_versions",
        "workflow_references",
    }
    assert {
        (r["workflow_id"], r["owner_ref"], r["latest_version"], r["retired_at"])
        for r in app_rows["workflows"]
    } == {(parent_id, OWNER, 1, None), (child_id, OWNER, 2, None)}
    assert {
        (r["workflow_id"], r["version"], r["checksum"]) for r in app_rows["workflow_versions"]
    } == {
        (r["data"]["workflow_id"], r["data"]["workflow_version"], r["approval_hash"])
        for r in records
    }
    [ref] = app_rows["workflow_references"]
    assert (ref["workflow_id"], ref["workflow_version"], ref["child_id"], ref["child_version"]) == (
        parent_id,
        1,
        child_id,
        1,
    )

    ready, release = tmp_path / "validation-produced", tmp_path / "validation-release"
    entries, produced = [], []

    def probe(app):
        return delay_first_validation(app, rows, ready, release, entries, produced)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        try:
            result = subprocess.run(
                ["node", "tests/strategy-validation-undo-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "ready": str(ready),
                        "release": str(release),
                        "parent": parent,
                        "children": [old, newer],
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
        finally:
            release.touch(exist_ok=True)
    assert result.returncode == 0, (
        result.stderr[-4000:],
        [row[:2] for row in produced],
        ready.exists(),
    )
    observed = json.loads(result.stdout)
    assert observed["readback"] == [parent, old, newer]
    assert json.loads(observed["initialExport"]) == parent["data"]
    assert observed["initialExport"] == observed["restoredExport"]
    assert entries == [(1, before), (2, before)] and len(produced) == 2
    for ordinal, (attempt, status, request_id, cache, raw, body, ledger) in enumerate(produced, 1):
        wire = observed["wire"][ordinal - 1]
        assert (attempt, status, request_id, cache) == (ordinal, 200, wire["id"], b"no-store")
        assert json.loads(raw) == {"definition": parent["data"]} and raw.decode() == wire["request"]
        assert json.loads(body) == {"code": "valid"} and body.decode() == wire["body"]
        assert ledger == before
    assert produced[0][4:6] == produced[1][4:6]
    assert observed["wire"][0]["id"] != observed["wire"][1]["id"]
    assert rows() == before
