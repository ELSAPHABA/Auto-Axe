"""A genuine older child preview cannot replace the current locally applied pin."""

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


def seed_child_versions_and_parent(owner):
    original = child_graph().model_dump(mode="json")
    child = "s248-preview-child"
    v1 = Graph.model_validate(
        {
            **original,
            "workflow_id": child,
            "name": "S248 historical preview child",
            "nodes": [
                node("v1-signal", "indicator", series_id="s248-old", unit="index", threshold="10"),
                node("out", "condition_result"),
            ],
            "edges": [edge("v1-signal", "out")],
        }
    )
    v2 = Graph.model_validate(
        {
            **v1.model_dump(mode="json"),
            "workflow_version": 2,
            "name": "S248 current preview child",
            "nodes": [
                node("v2-signal", "indicator", series_id="s248-new", unit="index", threshold="20"),
                node("invert", "logic", operator="NOT"),
                node("out", "condition_result"),
            ],
            "edges": [edge("v2-signal", "invert"), edge("invert", "out")],
        }
    )
    parent = Graph.model_validate(
        {
            **original,
            "workflow_id": "s248-preview-parent",
            "name": "S248 saved preview parent",
            "nodes": [
                node(
                    "nested",
                    "workflow_condition",
                    workflow_id=child,
                    workflow_version=1,
                    approval_hash=v1.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("nested", "out")],
        }
    )
    records = []
    for graph in (v1, v2, parent):
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        saved = owner.put(
            ROOT + "/workflows/" + graph.workflow_id,
            json={"expected_version": graph.workflow_version - 1, "definition": record["data"]},
        )
        assert (saved.status_code, saved.json()) == (200, record)
        records.append(record)
    return records


def hold_original_preview(app, endpoint, ready, release, rows, entries, produced, deliveries):
    versions = {b"version=1": 1, b"version=2": 2}

    async def wrapped(scope, receive, send):
        version = versions.get(scope.get("query_string"))
        if (
            scope["type"] != "http"
            or (scope["method"], scope["path"]) != ("GET", endpoint)
            or version is None
        ):
            await app(scope, receive, send)
            return
        hold = version == 1 and all(seen != 1 for seen, _ in entries)
        entries.append((version, rows()))
        original, body = [], []
        status, headers = None, {}

        async def relay(message):
            nonlocal status, headers
            if hold:
                original.append(message)
            if message["type"] == "http.response.start":
                status, headers = message["status"], dict(message["headers"])
            complete = message["type"] == "http.response.body" and not message.get("more_body")
            if message["type"] == "http.response.body":
                body.append(message.get("body", b""))
            if complete:
                produced.append((version, status, headers, b"".join(body), rows()))
                if hold:
                    ready.touch(exist_ok=False)
                    # Hold only the actual completed v1 response from the fixture server.
                    while not release.exists():
                        await asyncio.sleep(0.01)
                    for chunk in original:
                        await send(chunk)
            if not hold:
                await send(message)
            if complete:
                deliveries.append(version)

        await app(scope, receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_late_child_preview_cannot_overwrite_local_repin(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    old, newer, parent = seed_child_versions_and_parent(owner)
    child_id = old["data"]["workflow_id"]
    parent_id = parent["data"]["workflow_id"]
    endpoint = ROOT + "/workflows/" + child_id

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    app, mode = before
    assert {k for k, v in app.items() if v} == {
        "workflows",
        "workflow_versions",
        "workflow_references",
    }
    assert not any(mode.values())
    assert {
        (r["workflow_id"], r["owner_ref"], r["latest_version"], r["retired_at"])
        for r in app["workflows"]
    } == {(child_id, OWNER, 2, None), (parent_id, OWNER, 1, None)}
    assert {
        (r["workflow_id"], r["version"]): (r["checksum"], r["definition"])
        for r in app["workflow_versions"]
    } == {
        (r["data"]["workflow_id"], r["data"]["workflow_version"]): (r["approval_hash"], r["data"])
        for r in (old, newer, parent)
    }
    [ref] = app["workflow_references"]
    assert (ref["workflow_id"], ref["workflow_version"], ref["child_id"], ref["child_version"]) == (
        parent_id,
        1,
        child_id,
        1,
    )
    ready, release = tmp_path / "child-produced", tmp_path / "child-release"
    entries, produced, deliveries = [], [], []

    def probe(app):
        return hold_original_preview(
            app, endpoint, ready, release, rows, entries, produced, deliveries
        )

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
            try:
                result = subprocess.run(
                    ["node", "tests/strategy-child-repin-real.mjs"],
                    cwd=web,
                    input=json.dumps(
                        {
                            "origin": origin,
                            "spki": spki,
                            "sid": owner.cookies.get(SESSION_COOKIE),
                            "csrf": owner.cookies.get(CSRF_COOKIE),
                            "old": old,
                            "newer": newer,
                            "parent": parent,
                            "ready": str(ready),
                            "release": str(release),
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
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr or ""
        if isinstance(stderr, bytes):
            stderr = stderr.decode("utf-8", errors="replace")
        stages = [line for line in stderr.splitlines() if line.startswith("s248: ")]
        pytest.fail(f"Native timeout at {exc.timeout}s; stages={stages}, sent={deliveries}")
    assert result.returncode == 0, (
        result.stderr[-4000:],
        [row[:2] for row in produced],
        deliveries,
    )
    observed = json.loads(result.stdout)
    assert observed["readback"] == parent
    assert observed["beforeRelease"] == observed["afterRelease"]
    assert json.loads(observed["afterRelease"]) == {
        **parent["data"],
        "name": "S248 unsaved parent title",
        "nodes": [
            {
                **parent["data"]["nodes"][0],
                "config": {
                    "workflow_id": child_id,
                    "workflow_version": 2,
                    "approval_hash": newer["approval_hash"],
                },
            },
            parent["data"]["nodes"][1],
        ],
    }
    assert entries == [(1, before), (2, before)] and deliveries == [2, 1]
    assert len(produced) == len(observed["wire"]) == 2
    for n, (reply, wire, expected) in enumerate(
        zip(produced, observed["wire"], (old, newer), strict=True), 1
    ):
        version, status, headers, body, ledger = reply
        assert (version, status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            n,
            200,
            b"no-store",
            wire["id"].encode("ascii"),
        )
        assert json.loads(body) == expected and ledger == before
        if n == 2:
            assert body.decode() == wire["body"]
    assert observed["wire"][0]["id"] != observed["wire"][1]["id"]
    assert rows() == before
