"""Shape-only Workflow validation does not let a draft save an archived child pin."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import child_graph, edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

WORKFLOWS = ROOT + "/workflows"
VALIDATE = WORKFLOWS + "/validate"


def capture_definition_attempts(app, rows, entries, replies):
    async def wrapped(scope, receive, send):
        path, method = scope.get("path", ""), scope.get("method", "")
        if scope["type"] != "http" or not (
            (method, path) == ("POST", VALIDATE)
            or (method == "PUT" and path.startswith(WORKFLOWS + "/workflow-"))
        ):
            await app(scope, receive, send)
            return

        entries.append((method, path, rows()))
        submitted, body = [], []
        status, headers = None, {}

        async def tee_receive():
            message = await receive()
            if message["type"] == "http.request":
                submitted.append(message.get("body", b""))
            return message

        async def relay(message):
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            elif message["type"] == "http.response.body":
                body.append(message.get("body", b""))
                if not message.get("more_body"):
                    replies.append((status, headers, b"".join(submitted), b"".join(body), rows()))
            await send(message)

        await app(scope, tee_receive, relay)

    return wrapped


def seed_child_and_build_parent(owner):
    old = child_graph().model_copy(
        update={"workflow_id": "s245-exact-child", "name": "S245 historical child"}
    )
    current = Graph.model_validate(
        {
            **old.model_dump(mode="json"),
            "workflow_version": 2,
            "name": "S245 current child",
            "nodes": [
                node("c", "indicator", series_id="signal", unit="index", threshold="20"),
                node("out", "condition_result"),
            ],
        }
    )
    pin = {
        "workflow_id": old.workflow_id,
        "workflow_version": 1,
        "approval_hash": old.approval_hash(),
    }
    parent = Graph.model_validate(
        {
            **old.model_dump(mode="json"),
            "workflow_id": "s245-parent-input-file",
            "name": "S245 unsaved parent",
            "nodes": [
                node("archived-pin", "workflow_condition", **pin),
                node("out", "condition_result"),
            ],
            "edges": [edge("archived-pin", "out")],
        }
    ).model_dump(mode="json")
    child_path = WORKFLOWS + "/" + old.workflow_id
    records = []
    for graph in (old, current):
        data = graph.model_dump(mode="json")
        record = {"data": data, "approval_hash": graph.approval_hash()}
        response = owner.put(
            child_path, json={"expected_version": graph.workflow_version - 1, "definition": data}
        )
        assert (response.status_code, response.headers["cache-control"], response.json()) == (
            200,
            "no-store",
            record,
        )
        records.append(record)
    assert records[0]["approval_hash"] != records[1]["approval_hash"]
    return child_path, records, parent


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_shape_valid_workflow_cannot_save_archived_child(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    child_path, (old, current), parent = seed_child_and_build_parent(owner)
    child_id = old["data"]["workflow_id"]

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    app_before, mode_before = rows()
    assert {name for name, records in app_before.items() if records} == {
        "workflows",
        "workflow_versions",
    }
    assert not any(mode_before.values())
    [child] = app_before["workflows"]
    assert (
        child["workflow_id"],
        child["owner_ref"],
        child["latest_version"],
        child["retired_at"],
    ) == (child_id, OWNER, 2, None)
    assert {
        r["version"]: (r["workflow_id"], r["checksum"], r["definition"])
        for r in app_before["workflow_versions"]
    } == {i: (child_id, r["approval_hash"], r["data"]) for i, r in enumerate((old, current), 1)}
    active_old = owner.get(child_path + "?version=1")
    assert (active_old.status_code, active_old.json()) == (200, old)
    archived = owner.delete(child_path + "/versions/1")
    assert (archived.status_code, archived.headers["cache-control"], archived.content) == (
        204,
        "no-store",
        b"",
    )
    initial = rows()
    [marker] = initial[0]["workflow_version_archives"]
    assert (marker["workflow_id"], marker["workflow_version"]) == (child_id, 1)
    assert marker["archived_at"]
    # Soft archive changes only the marker; both physical definitions remain exact.
    assert initial == ({**app_before, "workflow_version_archives": [marker]}, mode_before)
    inactive_old = owner.get(child_path + "?version=1")
    assert (inactive_old.status_code, inactive_old.headers["cache-control"]) == (404, "no-store")
    live_v2 = owner.get(child_path + "?version=2")
    assert (live_v2.status_code, live_v2.headers["cache-control"], live_v2.json()) == (
        200,
        "no-store",
        current,
    )

    entries, replies = [], []

    def probe(app):
        return capture_definition_attempts(app, rows, entries, replies)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
            result = subprocess.run(
                ["node", "tests/strategy-workflow-archived-child-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "parent": parent,
                        "current": current,
                    }
                ),
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        stages = [line for line in stderr.splitlines() if line.startswith("s245: ")]
        pytest.fail(
            f"Native timeout at {exc.timeout}s, stages {stages}, replies {[r[0] for r in replies]}"
        )
    assert result.returncode == 0, (result.stderr[-4000:], [r[0] for r in replies])
    observed = json.loads(result.stdout)
    draft = json.loads(observed["draft"])
    assert draft == {**parent, "workflow_id": draft["workflow_id"]}
    assert re.fullmatch(r"workflow-[0-9a-f-]{36}", draft["workflow_id"])
    assert observed["after"] == observed["draft"]
    assert observed["readback"] == [404, 404, current]
    assert entries == [
        ("POST", VALIDATE, initial),
        ("PUT", WORKFLOWS + "/" + draft["workflow_id"], initial),
    ]
    assert len(replies) == len(observed["wire"]) == 2
    for i, (reply, wire) in enumerate(zip(replies, observed["wire"], strict=True)):
        status, headers, request_body, response_body, ledger = reply
        assert (status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            (200, 404)[i],
            b"no-store",
            wire["id"].encode("ascii"),
        )
        assert request_body.decode() == wire["request"]
        if i == 0:
            assert response_body.decode() == wire["body"]
        assert ledger == initial
    (valid, rejected) = observed["wire"]
    assert valid["id"] != rejected["id"]
    assert json.loads(valid["request"]) == {"definition": draft}
    assert json.loads(valid["body"]) == {"code": "valid"}
    assert json.loads(rejected["request"]) == {"expected_version": 0, "definition": draft}
    assert json.loads(replies[1][3]) == {
        "error": {
            "code": "HTTP_404",
            "message": "strategy resource not found",
            "reason": "strategy resource not found",
            "retryable": False,
            "request_id": rejected["id"],
        }
    }
    assert rows() == initial
