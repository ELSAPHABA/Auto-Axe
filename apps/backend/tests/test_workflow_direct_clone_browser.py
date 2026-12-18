"""Native Workflow toolbar Clone preserves a maximum-length name and exact typed pin."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_workflow_browser import fixture_https, typed_roundtrip_graphs, typed_roundtrip_rows
from test_workflow_db import OWNER, ROOT
from test_workflow_retirement_release_browser import assert_disposable
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE

CATALOGUE = ROOT + "/workflows"
VALIDATE = CATALOGUE + "/validate"
RETAINED = "S235-" + "가" * 119 + "🧪"
FULL_NAME = RETAINED + "끝한값"
CLONE_NAME = RETAINED + " 복제"


def definitions():
    pin, latest_pin, older, latest = typed_roundtrip_graphs()

    def wire(graph):
        return {
            **graph.model_dump(mode="json"),
            "workflow_id": graph.workflow_id.replace("s209-", "s235-", 1),
        }

    child, child_v2 = (Graph.model_validate(wire(g)) for g in (pin, latest_pin))
    parent = {**wire(latest), "name": FULL_NAME}
    [pinned] = [n for n in parent["nodes"] if n["node_type"] == "workflow_condition"]
    pinned["config"].update(workflow_id=child.workflow_id, approval_hash=child.approval_hash())
    short = {**wire(older), "workflow_id": "s235-short-workflow", "name": "짧은 Workflow"}
    return (
        child,
        child_v2,
        Graph.model_validate(wire(older)),
        Graph.model_validate(parent),
        Graph.model_validate(short),
    )


def record(graph):
    return {"data": graph.model_dump(mode="json"), "approval_hash": graph.approval_hash()}


def observe_validation_and_save(app, app_dsn, dry_dsn, observed):
    async def wrapped(scope, receive, send):
        method, path = scope.get("method"), scope.get("path", "")
        if scope["type"] != "http" or not (
            (method == "POST" and path == VALIDATE)
            or (method == "PUT" and path.startswith(CATALOGUE + "/"))
        ):
            await app(scope, receive, send)
            return

        async def relay(message):
            if message["type"] == "http.response.start":
                observed.append(
                    (method, path, message["status"], typed_roundtrip_rows(app_dsn, dry_dsn))
                )
            await send(message)

        observed.append((method, path, None, typed_roundtrip_rows(app_dsn, dry_dsn)))
        await app(scope, receive, relay)

    return wrapped


def assert_app_delta(before, after, definitions, saved):
    old_app, old_mode = before
    app, mode = after
    clone = saved["data"]
    clone_id = clone["workflow_id"]
    child, child_v2, older, source, short = definitions
    assert mode == old_mode and not any(old_mode.values())
    assert {key for key in old_app if old_app[key] != app[key]} == {
        "workflows",
        "workflow_versions",
        "workflow_references",
    }
    for name in ("workflows", "workflow_versions", "workflow_references"):
        assert len(app[name]) == len(old_app[name]) + 1
        assert [r for r in app[name] if r["workflow_id"] != clone_id] == old_app[name]
    assert {
        (r["workflow_id"], r["owner_ref"], r["latest_version"]) for r in old_app["workflows"]
    } == {(g.workflow_id, OWNER, g.workflow_version) for g in (child_v2, source, short)}
    assert {
        (r["workflow_id"], r["version"]): (r["definition"], r["checksum"])
        for r in old_app["workflow_versions"]
    } == {
        (g.workflow_id, g.workflow_version): (g.model_dump(mode="json"), g.approval_hash())
        for g in (child, child_v2, older, source, short)
    }
    prior_pin = {
        "workflow_id": source.workflow_id,
        "workflow_version": 2,
        "child_id": child.workflow_id,
        "child_version": 1,
    }
    assert old_app["workflow_references"] == [prior_pin]
    assert [r for r in app["workflow_references"] if r["workflow_id"] == clone_id] == [
        {**prior_pin, "workflow_id": clone_id, "workflow_version": 1}
    ]
    [head] = [r for r in app["workflows"] if r["workflow_id"] == clone_id]
    [version] = [r for r in app["workflow_versions"] if r["workflow_id"] == clone_id]
    assert (head["owner_ref"], head["latest_version"], head["retired_at"]) == (OWNER, 1, None)
    assert (version["version"], version["checksum"], version["definition"]) == (
        1,
        saved["approval_hash"],
        clone,
    )
    assert head["created_at"] and version["created_at"]


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_direct_workflow_clone_retains_unicode_typed_pin_and_saves_only_new_v1(
    monkeypatch, tmp_path, sequence_owner
):
    owner, app_dsn, dry_dsn = sequence_owner
    assert_disposable(app_dsn, dry_dsn)
    assert len(FULL_NAME) == len(CLONE_NAME) == 128
    assert FULL_NAME[124] == CLONE_NAME[124] == "🧪"
    assert len(FULL_NAME.encode("utf-16-le")) == len(CLONE_NAME.encode("utf-16-le")) == 258
    graphs = definitions()
    records = [record(g) for g in graphs]
    child, child_v2, older, source, short = records
    assert child["approval_hash"] != child_v2["approval_hash"]
    source_wire = source["data"]
    hypothetical = {
        **source_wire,
        "workflow_id": "s235-independent-clone-oracle",
        "workflow_version": 1,
    }
    with pytest.raises(ValidationError) as old_name:
        Graph.model_validate({**hypothetical, "name": FULL_NAME + " 복제"})
    assert [(e["loc"], e["type"]) for e in old_name.value.errors(include_input=False)] == [
        (("name",), "string_too_long")
    ]
    assert Graph.model_validate({**hypothetical, "name": CLONE_NAME}).name == CLONE_NAME
    for graph, saved in zip(graphs, records, strict=True):
        reply = owner.put(
            CATALOGUE + "/" + graph.workflow_id,
            json={"expected_version": graph.workflow_version - 1, "definition": saved["data"]},
        )
        assert (reply.status_code, reply.json()) == (200, saved)

    before = typed_roundtrip_rows(app_dsn, dry_dsn)
    observed = []

    def probe(app):
        return observe_validation_and_save(app, app_dsn, dry_dsn, observed)

    web = Path(__file__).resolve().parents[3] / "apps/web"
    with fixture_https(monkeypatch, tmp_path, web / "dist", wrap_app=probe) as (origin, spki):
        finished = subprocess.run(
            ["node", "tests/strategy-workflow-direct-clone-real.mjs"],
            cwd=web,
            input=json.dumps(
                {
                    "origin": origin,
                    "spki": spki,
                    "sid": owner.cookies.get(SESSION_COOKIE),
                    "csrf": owner.cookies.get(CSRF_COOKIE),
                    "records": records,
                    "desiredName": CLONE_NAME,
                }
            ),
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    assert finished.returncode == 0, (
        finished.stderr[-5600:],
        [row[:3] for row in observed],
        {"sampled_ledgers_unchanged": typed_roundtrip_rows(app_dsn, dry_dsn) == before},
    )
    result = json.loads(finished.stdout)
    clone, short_clone = result["clone"], result["shortClone"]
    clone_id, short_id = clone["workflow_id"], short_clone["workflow_id"]
    assert len({clone_id, short_id, *(g.workflow_id for g in graphs)}) == 5
    assert clone == {
        **source_wire,
        "workflow_id": clone_id,
        "workflow_version": 1,
        "name": CLONE_NAME,
    }
    assert short_clone == {
        **short["data"],
        "workflow_id": short_id,
        "workflow_version": 1,
        "name": short["data"]["name"] + " 복제",
    }
    accepted = record(Graph.model_validate(clone))
    assert accepted["approval_hash"] != source["approval_hash"]
    assert result["request"] == {"expected_version": 0, "definition": clone}
    assert result["saved"] == result["reloaded"] == accepted
    assert result["historical"] == [child, child_v2, older, source, short]

    after = typed_roundtrip_rows(app_dsn, dry_dsn)
    assert observed == [
        ("POST", VALIDATE, None, before),
        ("POST", VALIDATE, 200, before),
    ] * 3 + [
        ("PUT", CATALOGUE + "/" + clone_id, None, before),
        ("PUT", CATALOGUE + "/" + clone_id, 200, after),
    ]
    assert_app_delta(before, after, graphs, accepted)
