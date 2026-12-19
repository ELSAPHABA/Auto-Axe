"""A genuine signed retirement conflict must keep the original editor and its edits."""

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import child_graph, edge, node
from test_workflow_db import ISSUER, OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.canonical import canonical_sha256
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE
from autoaxe.infrastructure.sessions import create_session
from autoaxe.infrastructure.workflow_drafts import DraftRecord

DRAFT_ID = "s227-registered-draft"


def fixtures():
    target = Graph.model_validate(
        {
            **child_graph().model_dump(mode="json"),
            "workflow_id": "s227-retirement-target",
            "name": "S227 original workflow",
            "presentation": {"c": {"x": 71, "y": 52}, "out": {"x": 348, "y": 114}},
        }
    )
    draft = Graph.model_validate(
        {
            **target.model_dump(mode="json"),
            "workflow_id": "s227-dependent-draft",
            "name": "S227 exact child pin",
            "nodes": [
                node(
                    "saved-child",
                    "workflow_condition",
                    workflow_id=target.workflow_id,
                    workflow_version=1,
                    approval_hash=target.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("saved-child", "out")],
            "presentation": {},
        }
    )
    return target, draft


def observe_retirement(app, app_dsn, dry_dsn, target_path, draft_path, observed, denial_wire):
    tracked = {
        ("GET", target_path + "/references"): "advisory",
        ("PUT", draft_path): "draft",
        ("GET", draft_path): "readback",
        ("DELETE", target_path): "retirement",
    }

    async def wrapped(scope, receive, send):
        if scope["type"] != "http" or (scope["method"], scope["path"]) not in tracked:
            await app(scope, receive, send)
            return
        label = tracked[(scope["method"], scope["path"])]
        query = scope["query_string"].decode("ascii")

        def observe(phase, status):
            observed.append((label, phase, status, query, typed_roundtrip_rows(app_dsn, dry_dsn)))

        async def relay(message):
            if message["type"] == "http.response.start":
                observe("response", message["status"])
            elif label == "retirement" and message["type"] == "http.response.body":
                denial_wire.append(message.get("body", b""))
            await send(message)

        observe("entry", None)
        await app(scope, receive, relay)

    return wrapped


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
    ),
]


def test_signed_retirement_refusal_preserves_dirty_workflow(monkeypatch, tmp_path, sequence_owner):
    check_retirement_refusal(monkeypatch, tmp_path, sequence_owner, pin_during_confirm=False)


def test_signed_open_confirmation_preserves_new_draft_reference(
    monkeypatch, tmp_path, sequence_owner
):
    check_retirement_refusal(monkeypatch, tmp_path, sequence_owner, pin_during_confirm=True)


def check_retirement_refusal(monkeypatch, tmp_path, sequence_owner, *, pin_during_confirm):
    seed, app_dsn, dry_dsn = sequence_owner
    target, draft = fixtures()
    target_path = ROOT + "/workflows/" + target.workflow_id
    draft_path = ROOT + "/workflow-drafts/" + DRAFT_ID
    wire = target.model_dump(mode="json")
    saved = {"data": wire, "approval_hash": target.approval_hash()}
    draft_wire = draft.model_dump(mode="json")
    reply = seed.put(target_path, json={"expected_version": 0, "definition": wire})
    assert (reply.status_code, reply.json()) == (200, saved)
    with psycopg.connect(app_dsn) as conn:
        sid, csrf = create_session(conn, OWNER, ISSUER, datetime.now(UTC) + timedelta(hours=1))
    assert sid != seed.cookies.get(SESSION_COOKIE)
    before = typed_roundtrip_rows(app_dsn, dry_dsn)
    app_before, mode_before = before
    assert not any(mode_before.values())
    assert {table for table, rows in app_before.items() if rows} == {
        "workflows",
        "workflow_versions",
    }
    observed = []
    denial_wire = []

    def probe(app):
        return observe_retirement(
            app, app_dsn, dry_dsn, target_path, draft_path, observed, denial_wire
        )

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        payload = json.dumps(
            {
                "origin": origin,
                "spki": spki,
                "editor": [seed.cookies.get(SESSION_COOKIE), seed.cookies.get(CSRF_COOKIE)],
                "registrar": [sid, csrf],
                "saved": saved,
                "draftId": DRAFT_ID,
                "pinDuringConfirm": pin_during_confirm,
                "draft": draft_wire,
            }
        )
        try:
            finished = subprocess.run(
                ["node", "tests/strategy-retirement-conflict-real.mjs"],
                cwd=web,
                input=payload,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=90,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            trail = exc.stderr or b""
            if isinstance(trail, bytes):
                trail = trail.decode("utf-8", "replace")
            pytest.fail(
                f"{exc}; browser stages: {trail[-4200:]}\nHTTP: {[row[:4] for row in observed]}",
                pytrace=False,
            )
    assert finished.returncode == 0, (finished.stderr[-4200:], [row[:4] for row in observed])
    result = json.loads(finished.stdout)
    assert result["steps"] == (
        ["confirm", "registered", "readback", "accept"]
        if pin_during_confirm
        else ["registered", "readback", "confirm", "accept"]
    )
    record = DraftRecord.model_validate(result["registered"])
    assert (record.draft_id, record.status, record.revision, record.base_version) == (
        DRAFT_ID,
        "draft",
        1,
        0,
    )
    assert not record.execution_allowed
    assert record.definition == draft
    assert record.approval_hash == draft.approval_hash()
    assert record.content_hash == canonical_sha256(draft_wire)
    assert result["retained"] == saved
    # Match the untouched ASGI error bytes to the exact response Chromium observed.
    error = json.loads(b"".join(denial_wire))["error"]
    assert error == {
        "code": "HTTP_409",
        "reason": "definition has pinned references",
        "message": "definition has pinned references",
        "retryable": False,
        "request_id": error["request_id"],
    }
    assert error["request_id"] == result["denialRequestId"]
    [version] = result["clear"]["versions"]
    assert version == {
        "version": 1,
        "approval_hash": saved["approval_hash"],
        "created_at": version["created_at"],
        "latest": True,
        "archived": False,
        "blocked": False,
    }
    assert result["clear"] == {
        "retirement_blocked": False,
        "truncated": False,
        "incoming": [],
        "outgoing": [],
        "draft_incoming": [],
        "versions": [version],
    }
    assert result["blocked"] == {
        **result["clear"],
        "retirement_blocked": True,
        "versions": [{**version, "blocked": True}],
        "draft_incoming": [
            {
                "draft_id": DRAFT_ID,
                "revision": 1,
                "workflow_id": draft.workflow_id,
                "workflow_name": draft.name,
                "node_id": "saved-child",
                "target_version": 1,
            }
        ],
    }

    after = typed_roundtrip_rows(app_dsn, dry_dsn)
    app_after, mode_after = after
    assert mode_before == mode_after
    assert {table for table in app_after if app_after[table] != app_before[table]} == {
        "workflow_drafts",
        "workflow_draft_revisions",
        "workflow_draft_child_refs",
    }
    assert app_after["workflow_drafts"] == [
        {"draft_id": DRAFT_ID, "owner_ref": OWNER, "latest_revision": 1, "closed_at": None}
    ]
    [revision] = app_after["workflow_draft_revisions"]
    assert revision == {
        "draft_id": DRAFT_ID,
        "owner_ref": OWNER,
        "revision": 1,
        "workflow_id": draft.workflow_id,
        "base_version": 0,
        "definition": draft_wire,
        "content_hash": record.content_hash,
        "approval_hash": record.approval_hash,
        "created_at": revision["created_at"],
    }
    assert datetime.fromisoformat(revision["created_at"]) == record.created_at
    assert app_after["workflow_draft_child_refs"] == [
        {
            "draft_id": DRAFT_ID,
            "owner_ref": OWNER,
            "revision": 1,
            "node_id": "saved-child",
            "child_id": target.workflow_id,
            "child_version": 1,
        }
    ]
    [head] = app_after["workflows"]
    assert (head["workflow_id"], head["latest_version"], head["retired_at"]) == (
        target.workflow_id,
        1,
        None,
    )
    assert observed == [
        ("advisory", "entry", None, "", before),
        ("advisory", "response", 200, "", before),
        ("draft", "entry", None, "", before),
        ("draft", "response", 200, "", after),
        ("readback", "entry", None, "", after),
        ("readback", "response", 200, "", after),
        ("retirement", "entry", None, "expected_version=1", after),
        ("retirement", "response", 409, "expected_version=1", after),
        ("advisory", "entry", None, "", after),
        ("advisory", "response", 200, "", after),
    ]
