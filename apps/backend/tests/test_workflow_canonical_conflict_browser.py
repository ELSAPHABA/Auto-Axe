"""A normal canonical version conflict preserves the editor's unsaved v1 draft."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import child_graph
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure.sessions import create_session


def versions_and_draft():
    v1 = child_graph().model_copy(
        update={"workflow_id": "s250-canonical", "name": "S250 canonical original"}
    )
    original = v1.model_dump(mode="json")

    def change(name, threshold, version):
        data = {**original, "name": name, "workflow_version": version}
        data["nodes"] = [
            {**n, "config": {**n["config"], "threshold": threshold}}
            if n["node_type"] == "indicator"
            else n
            for n in original["nodes"]
        ]
        return Graph.model_validate(data)

    winner = change("S250 committed winner", "26", 2)
    draft = change("S250 unsaved losing edit", "37", 1)
    return (
        {"data": original, "approval_hash": v1.approval_hash()},
        {"data": winner.model_dump(mode="json"), "approval_hash": winner.approval_hash()},
        draft.model_dump(mode="json"),
    )


def observe_saves(app, path, rows, entries, replies):
    async def wrapped(scope, receive, send):
        if scope["type"] != "http" or (scope["method"], scope["path"]) != ("PUT", path):
            await app(scope, receive, send)
            return

        entries.append(rows())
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


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_canonical_save_conflict_preserves_v1_draft_and_history(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    original, winner, draft = versions_and_draft()
    id_ = original["data"]["workflow_id"]
    path = ROOT + "/workflows/" + id_
    seeded = owner.put(path, json={"expected_version": 0, "definition": original["data"]})
    assert (seeded.status_code, seeded.json()) == (200, original)
    editor = (owner.cookies.get(SESSION_COOKIE), owner.cookies.get(CSRF_COOKIE))
    with psycopg.connect(app_dsn) as conn:
        writer = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    if not editor[0] or not editor[1] or writer[0] == editor[0]:
        pytest.fail("Two independently issued fixture sessions required")

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    app_before, mode_before = before
    assert {k for k, v in app_before.items() if v} == {"workflows", "workflow_versions"}
    assert not any(mode_before.values())
    [head] = app_before["workflows"]
    assert (head["workflow_id"], head["owner_ref"], head["latest_version"], head["retired_at"]) == (
        id_,
        OWNER,
        1,
        None,
    )
    [old] = app_before["workflow_versions"]
    assert (old["workflow_id"], old["version"], old["definition"], old["checksum"]) == (
        id_,
        1,
        original["data"],
        original["approval_hash"],
    )
    assert winner["approval_hash"] != original["approval_hash"]
    entries, replies = [], []

    def probe(app):
        return observe_saves(app, path, rows, entries, replies)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
            result = subprocess.run(
                ["node", "tests/strategy-canonical-conflict-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "editor": editor,
                        "writer": writer,
                        "original": original,
                        "winner": winner,
                        "draft": draft,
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
        stages = [label for label in stderr.splitlines() if label.startswith("s250: ")]
        pytest.fail(
            f"Native timeout at {exc.timeout}s; stages={stages}, replies={[r[0] for r in replies]}"
        )
    assert result.returncode == 0, (result.stderr[-4200:], [r[0] for r in replies])
    observed = json.loads(result.stdout)
    assert observed["winnerRead"] == winner
    assert observed["finalReads"] == [original, winner, 404]
    assert json.loads(observed["dirty"]) == draft
    assert observed["dirty"] == observed["retained"] == observed["redo"]

    assert len(entries) == len(replies) == len(observed["wire"]) == 2
    committed, refused = replies
    post_b = committed[-1]
    assert entries == [before, post_b] and refused[-1] == rows() == post_b
    app_after_b, mode_after_b = post_b
    assert mode_after_b == mode_before
    assert app_after_b.keys() == app_before.keys()
    assert {table for table in app_before if app_after_b[table] != app_before[table]} == {
        "workflows",
        "workflow_versions",
    }
    assert app_after_b["workflows"] == [{**head, "latest_version": 2}]
    physical = {r["version"]: r for r in app_after_b["workflow_versions"]}
    assert set(physical) == {1, 2} and physical[1] == old
    assert physical[2] == {
        "workflow_id": id_,
        "version": 2,
        "definition": winner["data"],
        "checksum": winner["approval_hash"],
        "created_at": physical[2]["created_at"],
    }
    assert physical[2]["created_at"] is not None
    writes = [
        {"expected_version": 1, "definition": winner["data"]},
        {"expected_version": 1, "definition": {**draft, "workflow_version": 2}},
    ]
    for reply, wire, expected, status in zip(
        replies, observed["wire"], writes, (200, 409), strict=True
    ):
        code, headers, submitted, _, _ = reply
        assert (code, headers[b"cache-control"], headers[b"x-request-id"]) == (
            status,
            b"no-store",
            wire["id"].encode("ascii"),
        )
        assert json.loads(submitted) == expected and submitted.decode() == wire["request"]
    assert observed["wire"][0]["id"] != observed["wire"][1]["id"]
    assert committed[3].decode() == observed["wire"][0]["body"]
    assert json.loads(committed[3]) == winner
    assert json.loads(refused[3]) == {
        "error": {
            "code": "HTTP_409",
            "message": "version already exists",
            "reason": "version already exists",
            "retryable": False,
            "request_id": observed["wire"][1]["id"],
        }
    }
