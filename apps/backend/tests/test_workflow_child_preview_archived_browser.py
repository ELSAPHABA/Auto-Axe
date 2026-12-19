"""A signed reread of a newly archived child clears its prior local preview."""

import json
import os
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import child_graph, edge, node
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure.sessions import create_session


def definitions():
    child = child_graph().model_copy(
        update={"workflow_id": "s258-preview-child", "name": "S258 original child"}
    )
    newer = Graph.model_validate(
        {
            **child.model_dump(mode="json"),
            "workflow_version": 2,
            "name": "S258 current child",
            "nodes": [
                node(
                    "new-signal", "indicator", series_id="s258-other", unit="index", threshold="20"
                ),
                node("invert", "logic", operator="NOT"),
                node("out", "condition_result"),
            ],
            "edges": [edge("new-signal", "invert"), edge("invert", "out")],
        }
    )
    local = Graph.model_validate(
        {
            **child.model_dump(mode="json"),
            "workflow_id": "s258-import-input",
            "name": "S258 never-saved local parent",
            "nodes": [
                node(
                    "nested",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("nested", "out")],
        }
    )
    return child, newer, local


def observe_exact_child(app, endpoint, rows, entries, replies):
    targets = {
        ("GET", endpoint, b"version=1"): "v1",
        ("DELETE", endpoint + "/versions/1", b""): "archive",
        ("GET", endpoint, b"version=2"): "v2",
    }

    async def wrapped(scope, receive, send):
        kind = targets.get((scope.get("method"), scope.get("path"), scope.get("query_string")))
        if scope["type"] != "http" or kind is None:
            await app(scope, receive, send)
            return
        entries.append((kind, rows()))
        status, headers, body = None, {}, []

        async def relay(message):
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            elif message["type"] == "http.response.body":
                body.append(message.get("body", b""))
                if not message.get("more_body"):
                    replies.append((kind, status, headers, b"".join(body), rows()))
            await send(message)

        await app(scope, receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_child_preview_reread_clears_archived_v1_without_fallback(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    v1, v2, local = definitions()
    endpoint = ROOT + "/workflows/" + v1.workflow_id
    records = []
    for graph in (v1, v2):
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        saved = owner.put(
            endpoint,
            json={"expected_version": graph.workflow_version - 1, "definition": record["data"]},
        )
        assert (saved.status_code, saved.headers["cache-control"], saved.json()) == (
            200,
            "no-store",
            record,
        )
        records.append(record)
    old, newer = records
    assert old["approval_hash"] != newer["approval_hash"]
    reader = owner.cookies.get(SESSION_COOKIE), owner.cookies.get(CSRF_COOKIE)
    with psycopg.connect(app_dsn) as conn:
        archiver = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    if not all(reader) or any(a == b for a, b in zip(reader, archiver, strict=True)):
        pytest.fail("Two independently issued fixture sessions required")

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    app, mode = before
    assert {k for k, v in app.items() if v} == {"workflows", "workflow_versions"}
    assert not any(mode.values())
    [head] = app["workflows"]
    assert (head["workflow_id"], head["owner_ref"], head["latest_version"], head["retired_at"]) == (
        v1.workflow_id,
        OWNER,
        2,
        None,
    )
    assert {
        r["version"]: (r["workflow_id"], r["checksum"], r["definition"])
        for r in app["workflow_versions"]
    } == {
        n: (v1.workflow_id, record["approval_hash"], record["data"])
        for n, record in enumerate(records, 1)
    }
    entries, replies = [], []

    def probe(app):
        return observe_exact_child(app, endpoint, rows, entries, replies)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
            result = subprocess.run(
                ["node", "tests/strategy-child-preview-archived-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "reader": reader,
                        "archiver": archiver,
                        "old": old,
                        "newer": newer,
                        "local": local.model_dump(mode="json"),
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
        stages = [line for line in stderr.splitlines() if line.startswith("s258: ")]
        pytest.fail(
            f"Native timeout at {exc.timeout}s; stages={stages}, replies={[r[:2] for r in replies]}"
        )
    assert result.returncode == 0, (result.stderr[-4200:], [r[:2] for r in replies])
    observed = json.loads(result.stdout)
    draft = json.loads(observed["before"])
    assert re.fullmatch(r"workflow-[0-9a-f-]{36}", draft["workflow_id"])
    assert draft == {**local.model_dump(mode="json"), "workflow_id": draft["workflow_id"]}
    assert observed["after"] == observed["before"]

    assert len(replies) == len(observed["wire"]) == 4
    archived = replies[1][-1]
    [marker] = archived[0]["workflow_version_archives"]
    assert (marker["workflow_id"], marker["workflow_version"]) == (v1.workflow_id, 1)
    assert marker["archived_at"] is not None
    assert archived == ({**app, "workflow_version_archives": [marker]}, mode)
    assert entries == [("v1", before), ("archive", before), ("v2", archived), ("v1", archived)]
    ids = []
    for index, (reply, wire, (kind, code, ledger)) in enumerate(
        zip(
            replies,
            observed["wire"],
            (
                ("v1", 200, before),
                ("archive", 204, archived),
                ("v2", 200, archived),
                ("v1", 404, archived),
            ),
            strict=True,
        )
    ):
        actual, status, headers, body, db = reply
        ids.append(wire["id"])
        assert (actual, status, headers[b"cache-control"], headers[b"x-request-id"], db) == (
            kind,
            code,
            b"no-store",
            wire["id"].encode("ascii"),
            ledger,
        )
        if index != 3:
            assert body.decode() == wire["body"]
    assert len(set(ids)) == 4
    assert json.loads(replies[0][3]) == old and replies[1][3] == b""
    assert json.loads(replies[2][3]) == newer
    assert json.loads(replies[3][3]) == {
        "error": {
            "code": "HTTP_404",
            "message": "strategy resource not found",
            "reason": "strategy resource not found",
            "retryable": False,
            "request_id": ids[-1],
        }
    }
    assert rows() == archived
