"""Ordinary signed paste/save preserves both copies' exact older child pin."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_workflow_align_save_browser import observe_parent
from test_workflow_browser import fixture_https, typed_roundtrip_rows
from test_workflow_core import edge, node
from test_workflow_db import OWNER, ROOT
from test_workflow_sequence_db import sequence_owner as sequence_owner

from autoaxe.domain.workflow_calendar import XNYS_VERSION
from autoaxe.domain.workflow_core import Graph
from autoaxe.entrypoints.auth import CSRF_COOKIE, SESSION_COOKIE


def definitions():
    children = tuple(
        Graph.model_validate(
            {
                "workflow_id": "s274-copy-child",
                "workflow_version": version,
                "name": f"S274 retained child criterion {value}",
                "reset_policy": {"calendar_version": XNYS_VERSION},
                "nodes": [
                    node(
                        "signal",
                        "indicator",
                        series_id="s274-fixture",
                        unit="index",
                        threshold=value,
                    ),
                    node("out", "condition_result"),
                ],
                "edges": [edge("signal", "out")],
            }
        )
        for version, value in ((1, "10"), (2, "12"))
    )
    old, latest = children
    assert old.approval_hash() != latest.approval_hash()
    parent = Graph.model_validate(
        {
            "workflow_id": "s274-copy-parent",
            "workflow_version": 1,
            "name": "S274 copy a pinned call and terminal",
            "reset_policy": {"calendar_version": XNYS_VERSION},
            "nodes": [
                node(
                    "call",
                    "workflow_condition",
                    workflow_id=old.workflow_id,
                    workflow_version=1,
                    approval_hash=old.approval_hash(),
                ),
                node("out", "condition_result"),
            ],
            "edges": [edge("call", "out")],
            "presentation": {"call": {"x": 249, "y": 217}, "out": {"x": 503, "y": 329}},
        }
    )
    return old, latest, parent


def expected_paste(original, pasted):
    """Use only the three generated IDs from the actual draft to derive the expected shape."""
    first, terminal = original["nodes"]
    [retained_edge] = original["edges"]
    [copy_call, copy_out] = [n["node_id"] for n in pasted["nodes"][2:]]
    [copy_edge] = [e["edge_id"] for e in pasted["edges"][1:]]
    assert (
        len(
            {
                first["node_id"],
                terminal["node_id"],
                retained_edge["edge_id"],
                copy_call,
                copy_out,
                copy_edge,
            }
        )
        == 6
    )
    return {
        **original,
        "nodes": [
            first,
            terminal,
            {**first, "node_id": copy_call},
            {**terminal, "node_id": copy_out},
        ],
        "edges": [
            retained_edge,
            {
                **retained_edge,
                "edge_id": copy_edge,
                "source_node_id": copy_call,
                "target_node_id": copy_out,
            },
        ],
        "presentation": {
            **original["presentation"],
            **{
                new: {axis: value + 30 for axis, value in original["presentation"][old].items()}
                for old, new in ((first["node_id"], copy_call), (terminal["node_id"], copy_out))
            },
        },
    }


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("AUTOAXE_PHASE3_BROWSER") != "1", reason="explicit local browser opt-in"
)
def test_signed_workflow_paste_save_deduplicates_exact_child_reference(
    sequence_owner, monkeypatch, tmp_path
):
    owner, app_dsn, dry_dsn = sequence_owner
    child, latest, v1 = definitions()
    old_child, latest_child, original = (
        {"data": g.model_dump(mode="json"), "approval_hash": g.approval_hash()}
        for g in (child, latest, v1)
    )
    child_path = ROOT + "/workflows/" + child.workflow_id
    endpoint = ROOT + "/workflows/" + v1.workflow_id
    for address, expected_version, record in (
        (child_path, 0, old_child),
        (child_path, 1, latest_child),
        (endpoint, 0, original),
    ):
        response = owner.put(
            address, json={"expected_version": expected_version, "definition": record["data"]}
        )
        assert (response.status_code, response.json()) == (200, record)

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
    } == {(child.workflow_id, OWNER, 2, None), (v1.workflow_id, OWNER, 1, None)}
    assert {
        (r["workflow_id"], r["version"]): (r["definition"], r["checksum"])
        for r in old_app["workflow_versions"]
    } == {
        (g.workflow_id, g.workflow_version): (record["data"], record["approval_hash"])
        for g, record in ((child, old_child), (latest, latest_child), (v1, original))
    }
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
        with (
            monkeypatch.context() as native_scope,
            fixture_https(native_scope, tmp_path, web / "dist", wrap_app=probe) as (origin, spki),
        ):
            process = subprocess.run(
                ["node", "tests/strategy-paste-save-real.mjs"],
                cwd=web,
                input=json.dumps(
                    {
                        "origin": origin,
                        "spki": spki,
                        "sid": owner.cookies.get(SESSION_COOKIE),
                        "csrf": owner.cookies.get(CSRF_COOKIE),
                        "latestChild": latest_child,
                        "original": original,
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
        stages = [line for line in stderr.splitlines() if line.startswith("s274: ")]
        pytest.fail(
            f"Native timeout at {exc.timeout}s; stages={stages}, replies={[r[:2] for r in replies]}"
        )
    if process.returncode:
        excerpt = "\n".join(process.stderr.splitlines()[:28])
        pytest.fail(
            f"Native exit {process.returncode}; replies={[r[:2] for r in replies]}\n{excerpt}",
            pytrace=False,
        )

    observed = json.loads(process.stdout)
    pasted = json.loads(observed["pasted"])
    expected_local = expected_paste(original["data"], pasted)
    assert pasted == expected_local
    assert Graph.model_validate(pasted).model_dump(mode="json") == expected_local
    v2 = Graph.model_validate({**expected_local, "workflow_version": 2})
    expected = {"data": v2.model_dump(mode="json"), "approval_hash": v2.approval_hash()}
    assert expected["approval_hash"] != original["approval_hash"]
    assert observed["savedRequest"] == {"expected_version": 1, "definition": expected["data"]}
    for source in ("savedExport", "reopened"):
        assert json.loads(observed[source]) == expected["data"]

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
        app[key] == old_app[key]
        for key in app.keys() - {"workflows", "workflow_versions", "workflow_references"}
    )

    table = (
        ("checkpoint", original, before, before),
        ("save", expected, before, after),
        ("exactV2", expected, after, after),
    )
    ids = set()
    for (kind, status, headers, body, entry, exit_), (key, record, pre, post) in zip(
        replies, table, strict=True
    ):
        wire = observed["wire"][key]
        ids.add(wire["id"])
        assert (kind, status, headers[b"cache-control"], headers[b"x-request-id"]) == (
            key,
            200,
            b"no-store",
            wire["id"].encode("ascii"),
        )
        assert body.decode("utf-8") == wire["body"] and json.loads(body) == record
        assert (entry, exit_) == (pre, post)
    assert len(ids) == 3

    # Native catalogue reopen and exact owner reads are independent witnesses.
    for address, version, record in (
        (endpoint, 1, original),
        (endpoint, 2, expected),
        (child_path, 1, old_child),
        (child_path, 2, latest_child),
    ):
        retained = owner.get(address, params={"version": version})
        assert (retained.status_code, retained.headers["cache-control"], retained.json()) == (
            200,
            "no-store",
            record,
        )
    assert rows() == after
