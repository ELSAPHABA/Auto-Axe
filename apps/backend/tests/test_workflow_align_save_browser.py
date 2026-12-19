"""A signed ordinary save versions only the aligned Workflow presentation."""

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


def definitions():
    child = child_graph().model_copy(
        update={"workflow_id": "s266-layout-child", "name": "S266 retained child"}
    )
    parent = Graph.model_validate(
        {
            **child.model_dump(mode="json"),
            "workflow_id": "s266-layout-parent",
            "name": "S266 Workflow alignment save",
            "nodes": [
                node(
                    "nested",
                    "workflow_condition",
                    workflow_id=child.workflow_id,
                    workflow_version=1,
                    approval_hash=child.approval_hash(),
                ),
                node("unselected", "latch", hits=1, expires_seconds=60),
                node("out", "condition_result"),
            ],
            "edges": [edge("nested", "unselected"), edge("unselected", "out")],
            "presentation": {
                "nested": {"x": 249, "y": 217},
                "out": {"x": 503, "y": 329},
                "unselected": {"x": 42, "y": 73},
            },
        }
    )
    initial = parent.model_dump(mode="json")
    aligned = {
        **initial,
        "presentation": {
            **initial["presentation"],
            "out": {
                **initial["presentation"]["out"],
                "x": initial["presentation"]["nested"]["x"],
            },
        },
    }
    return child, parent, Graph.model_validate({**aligned, "workflow_version": 2})


def observe_parent(app, endpoint, rows, replies):
    targets = {
        ("GET", endpoint, b"version=1"): "checkpoint",
        ("PUT", endpoint, b""): "save",
        ("GET", endpoint, b"version=2"): "exactV2",
    }

    async def wrapped(scope, receive, send):
        kind = targets.get((scope.get("method"), scope.get("path"), scope.get("query_string")))
        if scope["type"] != "http" or kind is None:
            await app(scope, receive, send)
            return
        before = rows()
        status, headers, body = None, {}, []

        async def relay(message):
            nonlocal status, headers
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            elif message["type"] == "http.response.body":
                body.append(message.get("body", b""))
                if not message.get("more_body"):
                    replies.append((kind, status, headers, b"".join(body), before, rows()))
            await send(message)

        await app(scope, receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_workflow_align_save_creates_only_layout_version(
    sequence_owner, monkeypatch, tmp_path
):
    owner, app_dsn, dry_dsn = sequence_owner
    child, v1, v2 = definitions()
    child_record, original, expected = (
        {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        for graph in (child, v1, v2)
    )
    endpoint = ROOT + "/workflows/" + v1.workflow_id
    for graph, record in ((child, child_record), (v1, original)):
        seeded = owner.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": 0, "definition": record["data"]},
        )
        assert (seeded.status_code, seeded.json()) == (200, record)

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    old_app, old_mode = before
    assert {k for k, data in old_app.items() if data} == {
        "workflows",
        "workflow_versions",
        "workflow_references",
    }
    assert not any(old_mode.values())
    assert {
        (r["workflow_id"], r["owner_ref"], r["latest_version"], r["retired_at"])
        for r in old_app["workflows"]
    } == {(g.workflow_id, OWNER, 1, None) for g in (child, v1)}
    assert {
        (r["workflow_id"], r["version"]): (r["definition"], r["checksum"])
        for r in old_app["workflow_versions"]
    } == {(g.workflow_id, 1): (g.model_dump(mode="json"), g.approval_hash()) for g in (child, v1)}
    old_link = {
        "workflow_id": v1.workflow_id,
        "workflow_version": 1,
        "child_id": child.workflow_id,
        "child_version": 1,
    }
    assert old_app["workflow_references"] == [old_link]
    replies = []

    def probe(app):
        return observe_parent(app, endpoint, rows, replies)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
            result = subprocess.run(
                ["node", "tests/strategy-align-save-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "child": child_record,
                        "original": original,
                        "expected": expected,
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
        stages = [line for line in stderr.splitlines() if line.startswith("s266: ")]
        pytest.fail(
            f"Native timeout at {exc.timeout}s; stages={stages}, replies={[r[:2] for r in replies]}"
        )
    if result.returncode:
        first = "\n".join(result.stderr.splitlines()[:28])
        pytest.fail(
            f"Native exit {result.returncode}; replies={[r[:2] for r in replies]}\n{first}",
            pytrace=False,
        )

    observed = json.loads(result.stdout)
    unchanged = v1.model_dump(mode="json", exclude={"presentation"})
    aligned = Graph.model_validate_json(observed["aligned"])
    reopened = Graph.model_validate_json(observed["reopened"])
    assert aligned.model_dump(mode="json") == {**expected["data"], "workflow_version": 1}
    assert aligned.model_dump(mode="json", exclude={"presentation"}) == unchanged
    assert aligned.approval_hash() == original["approval_hash"]
    assert reopened == v2 and observed["savedExport"] == observed["reopened"]
    assert reopened.model_dump(mode="json", exclude={"presentation"}) == {
        **unchanged,
        "workflow_version": 2,
    }
    same_v2_before_alignment = Graph.model_validate({**original["data"], "workflow_version": 2})
    assert reopened.presentation != same_v2_before_alignment.presentation
    assert reopened.approval_hash() == same_v2_before_alignment.approval_hash()
    assert reopened.approval_hash() != aligned.approval_hash()

    after = rows()
    app, mode = after
    assert mode == old_mode
    p = v1.workflow_id
    assert app["workflows"] == [
        {**r, "latest_version": 2} if r["workflow_id"] == p else r for r in old_app["workflows"]
    ]
    [created] = [r for r in app["workflow_versions"] if r not in old_app["workflow_versions"]]
    assert created == {
        "workflow_id": p,
        "version": 2,
        "definition": expected["data"],
        "checksum": expected["approval_hash"],
        "created_at": created["created_at"],
    }
    assert created["created_at"] is not None
    assert [r for r in app["workflow_versions"] if r != created] == old_app["workflow_versions"]
    assert app["workflow_references"] == [old_link, {**old_link, "workflow_version": 2}]
    assert all(
        app[k] == old_app[k]
        for k in app.keys() - {"workflows", "workflow_versions", "workflow_references"}
    )

    table = (
        ("checkpoint", original, before, before),
        ("save", expected, before, after),
        ("exactV2", expected, after, after),
    )
    request_ids = set()
    assert observed["savedRequest"] == {"expected_version": 1, "definition": expected["data"]}
    for (kind, status, headers, body, entry, exit_), (key, record, pre, post) in zip(
        replies, table, strict=True
    ):
        wire = observed["wire"][key]
        request_ids.add(wire["id"])
        assert (kind, status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            key,
            200,
            b"no-store",
            wire["id"].encode("ascii"),
        )
        assert body.decode("utf-8") == wire["body"] and json.loads(body) == record
        assert (entry, exit_) == (pre, post)
    assert len(request_ids) == 3

    # Separate signed exact versions from the browser's ordinary fresh catalogue reopen.
    for version, record in ((1, original), (2, expected)):
        retained = owner.get(endpoint, params={"version": version})
        assert (retained.status_code, retained.headers["cache-control"], retained.json()) == (
            200,
            "no-store",
            record,
        )
    assert rows() == after
