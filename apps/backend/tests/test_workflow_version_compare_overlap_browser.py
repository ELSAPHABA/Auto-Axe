"""An older actual comparison cannot replace a newly selected version pair."""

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


def definitions():
    original = child_graph().model_dump(mode="json")
    attributes = (
        ("S262 retained early", "10", 50, 120, 120),
        ("S262 retained early", "12", 50, 120, 180),
        ("S262 retained comparator", "12", 50, 210, 180),
        ("S262 updated compared version", "12", 70, 280, 180),
        ("S262 latest editor", "14", 70, 340, 180),
    )
    return [
        Graph.model_validate(
            {
                **original,
                "workflow_id": "s262-version-comparison",
                "workflow_version": version,
                "name": name,
                "priority": priority,
                "nodes": [
                    node(
                        "signal",
                        "indicator",
                        series_id="s262-fixture",
                        unit="index",
                        threshold=value,
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("signal", "out")],
                "presentation": {"signal": {"x": x, "y": y}},
            }
        )
        for version, (name, value, priority, x, y) in enumerate(attributes, 1)
    ]


def hold_original_v2(app, endpoint, ready, release, rows, entered, produced, sent):
    targets = {f"version={n}".encode(): n for n in range(1, 5)}

    async def wrapped(scope, receive, send):
        version = targets.get(scope.get("query_string"))
        if (
            scope["type"] != "http"
            or (scope["method"], scope["path"]) != ("GET", endpoint)
            or version is None
        ):
            await app(scope, receive, send)
            return
        entered.append((version, rows()))
        hold = version == 2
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
                    while not release.exists():
                        await asyncio.sleep(0.01)
                    for chunk in original:
                        await send(chunk)
            if not hold:
                await send(message)
            if complete:
                sent.append(version)

        await app(scope, receive, relay)

    return wrapped


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_retained_version_compare_keeps_new_pair_after_old_reply(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    versions = definitions()
    endpoint = ROOT + "/workflows/" + versions[0].workflow_id
    records = []
    for graph in versions:
        record = {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}
        put = owner.put(
            endpoint,
            json={"expected_version": graph.workflow_version - 1, "definition": record["data"]},
        )
        assert (put.status_code, put.json()) == (200, record)
        records.append(record)
    assert len({record["approval_hash"] for record in records}) == 5

    def rows():
        return typed_roundtrip_rows(app_dsn, dry_dsn)

    before = rows()
    app, mode = before
    id_ = versions[0].workflow_id
    assert {key for key, data in app.items() if data} == {"workflows", "workflow_versions"}
    assert not any(mode.values())
    [head] = app["workflows"]
    assert (head["workflow_id"], head["owner_ref"], head["latest_version"], head["retired_at"]) == (
        id_,
        OWNER,
        5,
        None,
    )
    assert {
        r["version"]: (r["workflow_id"], r["checksum"], r["definition"])
        for r in app["workflow_versions"]
    } == {n: (id_, r["approval_hash"], r["data"]) for n, r in enumerate(records, 1)}

    ready, release = tmp_path / "v2-produced", tmp_path / "v2-release"
    entered, produced, sent = [], [], []

    def probe(app):
        return hold_original_v2(app, endpoint, ready, release, rows, entered, produced, sent)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    try:
        with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
            try:
                result = subprocess.run(
                    ["node", "tests/strategy-version-compare-overlap-real.mjs"],
                    cwd=web,
                    input=json.dumps(
                        {
                            "origin": origin,
                            "spki": spki,
                            "sid": owner.cookies.get(SESSION_COOKIE),
                            "csrf": owner.cookies.get(CSRF_COOKIE),
                            "records": records,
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
        stages = [line for line in stderr.splitlines() if line.startswith("s262: ")]
        pytest.fail(f"Native timeout at {exc.timeout}s; stages={stages}; sent={sent}")
    if result.returncode:
        first = "\n".join(result.stderr.splitlines()[:28])
        pytest.fail(f"Native exit {result.returncode}; sent={sent}\n{first}", pytrace=False)
    observed = json.loads(result.stdout)
    dirty = {**records[-1]["data"], "name": "S262 untouched local v5 edit"}
    assert json.loads(observed["dirty"]) == dirty
    assert observed["dirty"] == observed["retained"] == observed["redo"]
    assert json.loads(observed["undo"]) == records[-1]["data"]
    assert sorted(entered[:2]) == [(1, before), (2, before)]
    assert sorted(entered[2:]) == [(3, before), (4, before)]
    assert sorted(sent[1:3]) == [3, 4] and sent[0] == 1 and sent[-1] == 2
    assert {item[0] for item in produced[:2]} == {1, 2}
    assert {item[0] for item in produced[2:]} == {3, 4}
    assert len(produced) == len(sent) == len(observed["wire"]) == 4
    ids = set()
    for version, status, headers, body, post in produced:
        wire = observed["wire"][str(version)]
        ids.add(wire["id"])
        assert (status, headers[b"cache-control"], headers[b"x-request-id"], post) == (
            200,
            b"no-store",
            wire["id"].encode("ascii"),
            before,
        )
        assert json.loads(body) == records[version - 1]
        if version != 2:
            assert body.decode() == wire["body"]
    assert len(ids) == 4
    assert rows() == before
